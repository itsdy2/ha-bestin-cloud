"""Decode Bestin snapshots and allow only verified, individual writes."""

import json
import math
from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256

MAX_LIGHT_GROUPS = 20
VENT_SPEEDS = ("low", "mid", "high")
CONTROL = {"light", "thermostat", "ventil"}
KINDS = CONTROL | {"outlet", "doorlock", "smartlight", "livinglight"}
CONTACTS = ("magnetic", "motion_in", "motion_out")


class InvalidData(ValueError):
    """Malformed or ambiguous cloud data. Never include the payload."""


def text(value):
    return value.strip() if isinstance(value, str) else ""


def valid_pin(kind, value):
    """The same number can address a light group and the heating feature."""
    return (
        isinstance(value, str)
        and 0 < len(value) <= 2
        and value.isascii()
        and value.isdigit()
        and not value.startswith("0")
        and (
            (kind == "light" and int(value) <= MAX_LIGHT_GROUPS)
            or (kind == "thermostat" and value == "1")
        )
    )


def feature_ids(kind, feature, pin=None):
    """Use the per-kind numbering, never list order."""
    if kind == "ventil":
        if (
            pin is None
            and str(feature.get("quantity")) == "1"
            and str(feature.get("featureId", "1")) == "1"
        ):
            return ("1",)
        return ()
    if pin is not None and not valid_pin(kind, pin):
        raise InvalidData
    qty = str(feature.get("quantity", ""))
    if (
        not qty.isascii()
        or not qty.isdigit()
        or qty.startswith("0")
        or (kind == "light" and not valid_pin(kind, qty))
    ):
        # Preserve existing manual setups when a server omits quantity.
        if not pin or "quantity" in feature:
            return ()
        ids = (pin,)
    elif kind == "thermostat":
        ids = ("1",)
    elif kind == "light":
        ids = tuple(str(i) for i in range(1, int(qty) + 1))
    else:
        return ()
    if "featureId" in feature:
        declared = str(feature["featureId"])
        if declared not in ids:
            raise InvalidData
        ids = (declared,)
    if pin is not None:
        if pin not in ids:
            raise InvalidData
        return (pin,)
    return ids


def objects(value):
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        raise InvalidData
    return value


def number(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return n if math.isfinite(n) else None


@dataclass(frozen=True, repr=False)
class Device:
    kind: str
    room: str
    unit: str
    state: str
    target: float | None = None
    current: float | None = None
    active: bool | None = None
    attributes: dict = field(default_factory=dict)
    feature_id: str = ""
    source: str = ""

    @property
    def key(self):
        # Avoid exposing raw device identifiers in registry keys.
        identity = [self.kind, self.room, self.unit]
        if self.source:
            identity.append(self.source)
        parts = json.dumps(identity)
        return sha256(parts.encode()).hexdigest()[:32]


class DeviceCodec:
    @staticmethod
    def catalog(body):
        catalog = {}
        for feature in objects(body.get("features")):
            kind = text(feature.get("name"))
            if kind not in KINDS or str(feature.get("quantity")) == "0":
                continue
            if kind in catalog:
                raise InvalidData
            catalog[kind] = feature
        return catalog

    @staticmethod
    def _decode(kind, room, unit, row, feature_id="", source=""):
        state = text(row.get("state"))
        if kind == "thermostat":
            parts = state.split("/")
            if len(parts) != 5 or parts[0] not in ("on", "off"):
                return None
            target, current = map(number, parts[1:3])
            if target is None or current is None or not 5 <= target <= 40:
                return None
            # Suppress implausible indoor readings without changing the set point.
            if not -50 <= current <= 100:
                current = None
            # p4 follows the fork convention. A missing flag is not idle.
            active = {"on": True, "off": False}.get(parts[4])
            return Device(
                kind,
                room,
                unit,
                parts[0],
                target,
                current,
                active,
                feature_id=feature_id,
                source=source,
            )
        attrs = {}
        if kind in {"light", "smartlight", "livinglight"}:
            for key in ("unit_dimming", "unit_color"):
                value = number(row.get(key))
                if value is not None:
                    attrs[key] = value
        if kind == "ventil":
            for key in ("mode", "unit_mode", "wind"):
                value = text(row.get(key))
                if value in {"auto", "normal", "off", "low", "mid", "high"} or (
                    key == "mode" and value == "normal/auto"
                ):
                    attrs[key] = value
            if state not in ("off", "on", *VENT_SPEEDS):
                return None
        elif kind == "doorlock":
            attrs["status"] = state
            if state not in {"locked", "unlocked", "normal", "open", "closed"}:
                return None
        elif state not in {"on", "off"}:
            return None
        return Device(
            kind,
            room,
            unit,
            state,
            attributes=attrs,
            feature_id=feature_id,
            source=source,
        )

    @classmethod
    def _ventilation(cls, detail, previous):
        """Accept exactly one named unit. Only the detail supplies its write target."""
        if detail.get("isSuccess") is not True:
            return None
        try:
            rooms = objects(detail.get("roomList"))
            if len(rooms) != 1:
                return None
            units = objects(rooms[0].get("unitList"))
        except InvalidData:
            return None
        if len(units) != 1:
            return None
        unit = text(units[0].get("unitName"))
        if not unit or unit != units[0]["unitName"]:
            return None
        row = {**previous.attributes, "state": units[0].get("unitState")}
        return cls._decode(
            "ventil", text(rooms[0].get("roomName")), unit, row, "1", "1"
        )

    @classmethod
    def decode(cls, snapshot, details=None, *, automatic=()):
        """Prefer detail IDs for configured kinds. Never join by array position."""
        details = details or {}
        detailed = {kind for kind, _ in details if kind != "ventil"}
        vent_count = 0
        previous_fan = None
        devices = {}

        def add(device):
            if device is None:
                return
            key = device.key
            if key in devices:
                raise InvalidData
            devices[key] = device

        for feature in objects(snapshot.get("features")):
            kind = text(feature.get("name"))
            for group in objects(feature.get("map") or []):
                for row in objects(group.get("units") or []):
                    if kind == "ventil":
                        vent_count += 1
                    room = text(group.get("name")) or text(row.get("name"))
                    unit = text(row.get("unit"))
                    if not unit:
                        continue
                    if kind in KINDS and kind not in detailed:
                        device = cls._decode(kind, room, unit, row)
                        if kind == "ventil":
                            previous_fan = device
                            if str(feature.get("quantity", "1")) != "1":
                                previous_fan = None
                        add(device)
                    for sensor in CONTACTS:
                        value = text(row.get(sensor))
                        if value in {"on", "off"}:
                            add(Device(sensor, room, unit, value, source=kind))

        for (kind, feature_id), body in details.items():
            if (
                kind not in CONTROL
                or not text(feature_id).isascii()
                or not feature_id.isdigit()
            ):
                raise InvalidData
            if kind == "ventil":
                if previous_fan and vent_count == 1 and feature_id == "1":
                    fan = cls._ventilation(body, previous_fan)
                    if fan:
                        del devices[previous_fan.key]
                        add(fan)
                continue
            rows = [
                (text(room.get("roomName")), row)
                for room in objects(body.get("roomList"))
                for row in objects(room.get("unitList"))
            ]
            # Keep legacy pinned IDs. Auto groups get a distinct registry key
            # so a former read-only entity cannot silently become writable.
            source = feature_id if kind in automatic else ""
            # Only duplicate names inside the same (kind, feature_id) conflict.
            counts = Counter(text(row.get("unitName")) for _, row in rows)
            for room, row in rows:
                unit = text(row.get("unitName"))
                if not unit:
                    continue
                data = {
                    "state": row.get("unitState"),
                    "unit_color": row.get("smartlightColor"),
                    "unit_dimming": row.get("smartlightDimming"),
                }
                add(
                    cls._decode(
                        kind,
                        room,
                        unit,
                        data,
                        feature_id if counts[unit] == 1 else "",
                        source,
                    )
                )
        return devices

    @staticmethod
    def command(device, enabled, temperature=None, *, step=0.5, speed=None):
        if (
            device.kind not in CONTROL
            or not device.feature_id
            or not device.unit
            or type(enabled) is not bool
            or (device.kind == "ventil" and device.feature_id != "1")
            or (
                speed is not None
                and (device.kind != "ventil" or not enabled or speed not in VENT_SPEEDS)
            )
        ):
            raise InvalidData
        value = (speed or "on") if enabled else "off"
        if device.kind == "thermostat":
            target = number(device.target if temperature is None else temperature)
            if target is None or not 5 <= target <= 40 or not (target * 2).is_integer():
                raise InvalidData
            # HC0020 increments relative to the current set point.
            if (
                temperature is not None
                and step == 1
                and (device.target is None or not (target - device.target).is_integer())
            ):
                raise InvalidData
            value += f"/{target:g}"
        elif temperature is not None:
            raise InvalidData
        return {
            "featureId": device.feature_id,
            "featureName": device.kind,
            "isAll": "N",
            "mode": "",
            "unitName": device.unit,
            "unitState": value,
        }
