"""Monthly household usage. Only the requested KST month is retained."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .codec import number

KST = timezone(timedelta(hours=9))
KINDS = ("electricity", "water", "gas", "hot_water", "heating", "carbon")


@dataclass(frozen=True, repr=False)
class Reading:
    month: datetime
    usage: float
    attributes: dict[str, float | int]


def month_start(now: datetime) -> datetime:
    local = now.astimezone(KST)
    return datetime(local.year, local.month, 1, tzinfo=KST)


def monthly_request(month: datetime) -> dict[str, str]:
    return {
        "viewType": "all",
        "energyType": "monthly",
        "year": str(month.year),
        "month": "",
        "day": "",
        "limit": "",
        "skip": "",
    }


def _nonnegative(raw):
    value = number(raw)
    return value if value is not None and value >= 0 else None


def _attributes(row, suffix):
    attributes = {}
    for prefix, label in (("pye", "same_size"), ("all", "complex")):
        if row.get(prefix + "AvgUse") == "Y":
            avg = _nonnegative(row.get(prefix + "Avg" + suffix))
            if avg is not None:
                attributes[label + "_average"] = avg
        if row.get(prefix + "RankUse") == "Y":
            rank = _nonnegative(row.get(prefix + "Rank" + suffix))
            if rank and rank.is_integer():
                attributes[label + "_rank"] = int(rank)
    if row.get("chargeUse") == "Y":
        charge = _nonnegative(row.get("charge" + suffix))
        if charge is not None:
            attributes["charge"] = charge
    return attributes


def decode_month(body, month: datetime, count: int) -> dict[str, Reading]:
    if count not in (3, 5, 6) or body.get("isSuccess") is not True:
        return {}
    rows = body.get("energyList")
    if not isinstance(rows, list):
        return {}
    matches = [
        row
        for row in rows
        if isinstance(row, dict)
        and str(row.get("energyYear")) == str(month.year)
        and str(row.get("energyMonth")) in (str(month.month), f"{month.month:02d}")
    ]
    if len(matches) != 1 or matches[0].get("deletedAt"):
        return {}
    row = matches[0]
    readings = {}
    for index, kind in enumerate(KINDS[:count], 1):
        suffix = f"{index:02d}"
        usage = _nonnegative(row.get("energyUse" + suffix))
        if usage is not None:
            readings[kind] = Reading(month, usage, _attributes(row, suffix))
    return readings
