from unittest.mock import Mock, patch

import pytest

from custom_components.bestin_cloud.config_flow import BestinFlow, clean


@pytest.mark.parametrize(
    "extra",
    [
        {"heat_id": "x"},
        {"heat_id": "2"},
        {"light_id": "21"},
        {"light_id": "0"},
        {"light_id": "01"},
        {"device_info": "[]"},
        {"mqtt_topic": "home/#"},
        {"mqtt_topic": "+/a"},
        {"member": " "},
        {"member": "test"},
    ],
)
def test_invalid(extra):
    with pytest.raises(ValueError):
        clean({"member": "1", "refresh": "fake", **extra})


@pytest.mark.asyncio
async def test_flow():
    flow = BestinFlow()
    with patch.object(flow, "_async_current_entries", return_value=[]):
        form = await flow.async_step_user()
        values = form["data_schema"](
            {"member": "1", "refresh": "dummy", "device_info": "{}"}
        )
        result = await flow.async_step_user(values)
        assert result["data"]["device_info"] == {}
        assert result["title"] == "Bestin Cloud"
    with patch.object(
        flow, "_get_reauth_entry", return_value=Mock(data={"member": "other"})
    ):
        assert (await flow.async_step_reauth_confirm(values))[
            "reason"
        ] == "wrong_account"


def test_same_number_in_distinct_features():
    data = clean({"member": "1", "refresh": "dummy", "light_id": "1", "heat_id": "1"})
    assert data["light_id"] == data["heat_id"] == "1"
