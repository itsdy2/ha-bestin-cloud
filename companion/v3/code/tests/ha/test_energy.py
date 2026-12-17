from datetime import UTC, datetime

import pytest

from custom_components.bestin_cloud.energy import (
    KINDS,
    KST,
    decode_month,
    month_start,
    monthly_request,
)

MONTH = datetime(2027, 1, 1, tzinfo=KST)
ROW = {
    "energyYear": "2027",
    "energyMonth": "01",
    **{f"energyUse0{i}": str(i) for i in range(1, 7)},
}


def response(*rows):
    return {"isSuccess": True, "energyList": list(rows)}


def test_month_change_in_korea():
    before = datetime(2026, 12, 31, 14, 59, tzinfo=UTC)
    assert month_start(before) == datetime(2026, 12, 1, tzinfo=KST)
    assert month_start(before.replace(hour=15)) == MONTH
    assert monthly_request(MONTH) == {
        "viewType": "all",
        "energyType": "monthly",
        "year": "2027",
        "month": "",
        "day": "",
        "limit": "",
        "skip": "",
    }


@pytest.mark.parametrize("count", [3, 5, 6])
def test_current_month_and_supported_kinds(count):
    result = decode_month(
        response(
            {**ROW, "energyYear": 2026, "energyUse01": 99},
            {**ROW, "energyMonth": 1, "energyUse01": "0"},
            {**ROW, "energyMonth": "2", "energyUse01": 88},
        ),
        MONTH,
        count,
    )
    assert tuple(result) == KINDS[:count]
    assert [r.usage for r in result.values()] == [0, *range(2, count + 1)]
    assert all(r.month == MONTH for r in result.values())


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"isSuccess": True, "energyList": "invalid"},
        {**response(ROW), "isSuccess": False},
        response(),
        response(None),
        response(ROW, {**ROW, "energyMonth": 1}),
        response({**ROW, "energyYear": None}),
        response({**ROW, "energyMonth": True}),
        response({**ROW, "deletedAt": "deleted"}),
    ],
)
def test_missing_or_ambiguous_month(body):
    assert decode_month(body, MONTH, 6) == {}


@pytest.mark.parametrize("bad", [None, True, "", "nan", "inf", -1, {}, []])
def test_bad_usage_does_not_replace_zero_or_hide_other_readings(bad):
    body = response({**ROW, "energyUse01": bad, "energyUse02": "0.00"})
    data = decode_month(body, MONTH, 3)
    assert "electricity" not in data and data["water"].usage == 0


def test_attribute_permissions_are_independent():
    values = {
        "pyeAvg01": "2.7",
        "allAvg01": "3",
        "pyeRank01": "4",
        "allRank01": "2",
        "charge01": "0",
        "energyCnt01": "123",
        "chargeUse": "N",
        "allRankUse": True,
    }
    assert not decode_month(response({**ROW, **values}), MONTH, 3)[
        "electricity"
    ].attributes
    row = {**ROW, **values, "chargeUse": "Y", "pyeAvgUse": "Y", "allRankUse": "Y"}
    data = decode_month(response(row), MONTH, 3)
    assert data["electricity"].attributes == {
        "same_size_average": 2.7,
        "complex_rank": 2,
        "charge": 0,
    }
    assert not data["water"].attributes
    row.update(
        pyeRankUse="Y", allAvgUse="Y", allRank01="0", pyeAvg01="nan", charge01=""
    )
    assert decode_month(response(row), MONTH, 3)["electricity"].attributes == {
        "complex_average": 3,
        "same_size_rank": 4,
    }
