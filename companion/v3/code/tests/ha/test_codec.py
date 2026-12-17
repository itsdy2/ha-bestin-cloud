import pytest

from custom_components.bestin_cloud.codec import DeviceCodec, InvalidData


def detail(*states):
    return {
        "roomList": [
            {
                "roomName": f"zone{i}",
                "unitList": [{"unitName": "sample", "unitState": s}],
            }
            for i, s in enumerate(states)
        ]
    }


def decode(kind, *states):
    return list(
        DeviceCodec.decode({"features": []}, {(kind, "8"): detail(*states)}).values()
    )


def test_climate():
    (d,) = decode("thermostat", "on/21.5/19.6/off/on")
    assert (d.active, d.current, d.target) == (True, 19.6, 21.5)
    assert DeviceCodec.command(d, False)["unitState"] == "off/21.5"
    assert DeviceCodec.command(d, True, 22)["unitState"] == "on/22"
    for t in (True, 0, 42, 20.25, float("nan"), float("inf")):
        with pytest.raises(InvalidData):
            DeviceCodec.command(d, True, t)


def test_light():
    (d,) = decode("light", "off")
    assert DeviceCodec.command(d, True) == {
        "featureId": "8",
        "featureName": "light",
        "isAll": "N",
        "mode": "",
        "unitName": "sample",
        "unitState": "on",
    }
    for d in decode("light", "on", "off"):
        with pytest.raises(InvalidData):
            DeviceCodec.command(d, True)


def test_invalid():
    assert not decode("thermostat", "off/23/22", "on/nan/23/off/off", "on/63/63/off/on")
    with pytest.raises(InvalidData):
        DeviceCodec.decode({})


def test_snapshot():
    row = {"unit": "lamp", "state": "on", "unit_dimming": "60", "unit_color": None}
    f = {"name": "light", "map": [{"units": [row]}]}
    (d,) = DeviceCodec.decode({"features": [f]}).values()
    assert d.attributes == {"unit_dimming": 60}
    with pytest.raises(InvalidData):
        DeviceCodec.command(d, False)
    with pytest.raises(InvalidData):
        DeviceCodec.decode({"features": [f, f]})
    assert "lamp" not in d.key and "lamp" not in repr(d)


def test_room_fallback_and_fan():
    rows = [
        {"name": label, "unit": "1", "state": "on/22/20/off/on"} for label in ("a", "b")
    ]
    feature = {"name": "thermostat", "map": [{"name": None, "units": rows}]}
    fan = {
        "name": "ventil",
        "map": [
            {
                "units": [
                    {
                        "unit": "1",
                        "state": "high",
                        "unit_mode": "normal",
                        "wind": "high",
                    }
                ]
            }
        ],
    }
    devices = DeviceCodec.decode({"features": [feature, fan]})
    first, second, ventil = devices.values()
    assert first.key != second.key
    assert ventil.attributes == {"unit_mode": "normal", "wind": "high"}


def test_ambiguous_catalog():
    f = {"name": "light"}
    with pytest.raises(InvalidData):
        DeviceCodec.catalog({"features": [f, f]})


def test_contacts_are_scoped_by_feature():
    features = [
        {"name": kind, "map": [{"units": [{"unit": "1", "magnetic": "on"}]}]}
        for kind in ("a", "b")
    ]
    devices = DeviceCodec.decode({"features": features})
    assert len(devices) == 2
    assert {d.source for d in devices.values()} == {"a", "b"}


def test_observed_ventilation_and_unknown_light_metadata():
    features = [
        {
            "name": "ventil",
            "map": [{"units": [{"unit": "1", "state": "high", "mode": "normal/auto"}]}],
        },
        {
            "name": "light",
            "map": [
                {"units": [{"unit": "2", "state": "off", "unit_color": "unknown"}]}
            ],
        },
    ]
    fan, lamp = DeviceCodec.decode({"features": features}).values()
    assert fan.attributes == {"mode": "normal/auto"}
    assert lamp.attributes == {}


def test_outlier_temperature_is_unknown():
    (device,) = decode("thermostat", "on/21/999/off/on")
    assert device.current is None and device.target == 21


def test_feature_numbering():
    from custom_components.bestin_cloud.codec import feature_ids

    assert feature_ids("light", {"quantity": "3"}) == ("1", "2", "3")
    assert feature_ids("thermostat", {"quantity": 3}) == ("1",)
    assert feature_ids("smartlight", {"quantity": 1}) == ()
    assert feature_ids("light", {"quantity": 3}, "2") == ("2",)
    for invalid in (None, "", True, 0, -1, 21, "bad", "1" * 5000):
        assert feature_ids("light", {"quantity": invalid}) == ()
    with pytest.raises(InvalidData):
        feature_ids("light", {"quantity": "2"}, "3")
    with pytest.raises(InvalidData):
        feature_ids("light", {"quantity": "2", "featureId": "1"}, "2")


def test_fan_speed_only_for_confirmed_ventilation():
    from custom_components.bestin_cloud.codec import Device

    fan = Device("ventil", "", "v", "mid", feature_id="1")
    for speed in ("law", "auto", "on", "off", "high ", "", [], True, 50):
        with pytest.raises(InvalidData):
            DeviceCodec.command(fan, True, speed=speed)
    for kind, fid in (
        ("light", "1"),
        ("thermostat", "1"),
        ("ventil", "2"),
        ("ventil", ""),
    ):
        with pytest.raises(InvalidData):
            DeviceCodec.command(
                Device(kind, "", "v", "off", feature_id=fid), True, speed="low"
            )
    with pytest.raises(InvalidData):
        DeviceCodec.command(fan, False, speed="low")
    with pytest.raises(InvalidData):
        DeviceCodec.command(fan, True, 21)


def test_multiple_snapshot_fans_never_gain_control():
    rows = [{"unit": name, "state": "low"} for name in ("a", "b")]
    snapshot = {"features": [{"name": "ventil", "map": [{"units": rows}]}]}
    details = {("ventil", "1"): {"isSuccess": True, **detail("low")}}
    devices = DeviceCodec.decode(snapshot, details)
    assert len(devices) == 2 and all(not d.feature_id for d in devices.values())
