"""Feedback, safety and transaction regression tests with a simulated local device."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import pytest_asyncio

from custom_components.zensync_lite import coordinator
from custom_components.zensync_lite.compat import HomeAssistant
from custom_components.zensync_lite.surplus import ACControl, Feedback, Policy, decide
from custom_components.zensync_lite.transport.base import TransportError


@pytest.mark.parametrize("grid,actual,limit,soc,expected", [
    (800, 0, 0, 55, 800), (300, 500, 500, 55, 800), (0, 800, 800, 55, 800),
    (-200, 800, 800, 55, 600), (-400, 0, 0, 55, -400), (200, -600, -600, 55, -400),
    (-800, 800, 800, 55, 0), (600, -600, -600, 55, 0), (0, 800, 800, 95, 0),
    (0, -600, -600, 50, 0), (10, 800, 800, 95.1, 0), (1500, 0, 0, 55, 1200),
    (-1100, 0, 0, 55, -800), (300, 400, 1200, 55, 700),
    (900, 400, 1200, 55, 1200), (0, 0, 0, 5, 0), (-200, 0, 0, 5, 0),
    (-100, 0, 0, 50.1, -100), (100, 0, 0, 94.9, 100), (300, -100, -100, 55, 0),
    (60, 400, 400, 55, 460), (10, 400, 400, 55, 400),
])
def test_feedback(grid, actual, limit, soc, expected):
    sample = Feedback(grid, actual, limit, soc, 50, 95, 1200, 800)
    assert decide(sample, Policy())[0] == expected


def test_import_bias_cannot_charge_at_night():
    assert decide(Feedback(0, 0, 0, 55, 15, 95, 1200, 800), Policy(grid_target=-100))[0] == 0


class Device:
    transport_type = "local_http"

    def __init__(self):
        self.props = dict(acMode=1, inputLimit=0, outputLimit=0, electricLevel=65,
                          minSoc=150, socSet=950, gridInputPower=0, outputHomePower=0)
        self.writes = []
        self.failure = None

    async def async_fetch_state(self):
        if self.failure == "poll":
            raise TransportError("offline")
        return {"properties": self.props.copy()}

    async def async_write_properties(self, props):
        assert props["smartMode"] == 1
        self.writes.append(props)
        if self.failure in props:
            raise TransportError("rejected")
        self.props.update(props)
        if self.failure == "missing":
            self.props.pop("inputLimit", None)
        if self.failure == "offline":
            self.failure = "poll"


@pytest_asyncio.fixture
async def controller(monkeypatch):
    for name in ("CONFIRMATION_DELAY", "CONFIRMATION_RETRY_DELAY"):
        monkeypatch.setattr(coordinator, name, 0)
    hass = HomeAssistant()
    hass.states = Mock()
    hass.states.is_state.return_value = True
    device = Device()
    coord = coordinator.ZendureCoordinator(hass, device, "test", "SolarFlow2400 AC+")
    control = ACControl(coord)
    control.enabled = True
    control.reconnecting = False
    return control


async def cycle(control, watts=800, *, age=0, unit="W", policy=Policy(), **kwargs):
    c = control.coord
    c.data = await c._async_update_data()
    c.hass.states.get.return_value = SimpleNamespace(
        state=str(watts), attributes={"unit_of_measurement": unit},
        last_reported=datetime.now(timezone.utc) - timedelta(seconds=age))
    return await control.reconcile("sensor.grid", policy, observe=False, **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize("watts,age,unit", [
    ("unavailable", 0, "W"), ("nan", 0, "W"), ("inf", 0, "W"),
    (800, 61, "W"), (800, 0, "kW"), (200000, 0, "W"),
])
async def test_bad_grid(controller, watts, age, unit):
    device = controller.coord.transport
    device.props.update(inputLimit=400, gridInputPower=400)
    result = await cycle(controller, watts, age=age, unit=unit)
    assert result["reason"] == "invalid_grid"
    assert device.props["inputLimit"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("key,value", [
    ("electricLevel", None), ("electricLevel", 105), ("gridInputPower", None),
    ("outputHomePower", -1), ("socSet", None), ("minSoc", 600),
    ("gridState", 0), ("is_error", 1), ("pass", 1),
])
async def test_bad_battery(controller, key, value):
    device = controller.coord.transport
    device.props.update(inputLimit=400, gridInputPower=400)
    device.props[key] = value
    assert (await cycle(controller))["reason"] == "invalid_battery"
    assert device.props["inputLimit"] == 0


@pytest.mark.asyncio
async def test_start_reconnect_and_repeat(controller):
    c = controller.coord
    controller.reconnecting = True
    assert (await cycle(controller))["reason"] == "awaiting_fresh_pair"
    assert (await cycle(controller))["write"] == "confirmed"
    c.transport.props.update(gridInputPower=800)
    assert (await cycle(controller))["reason"] == "awaiting_fresh_pair"
    controller.require_fresh = 0
    controller.last_write = 0
    assert (await cycle(controller, 0))["reason"] == "hold"
    assert (await cycle(controller, 0))["reason"] == "hold"
    c.transport.failure = "poll"
    assert (await cycle(controller))["reason"] == "device_unreachable"
    c.transport.failure = None
    assert (await cycle(controller))["reason"] == "awaiting_fresh_pair"
    assert len(c.transport.writes) == 1


@pytest.mark.asyncio
async def test_stale_battery_and_duplicate_grid(controller):
    c = controller.coord
    await cycle(controller)
    c.data.last_seen -= timedelta(seconds=31)
    assert (await controller.reconcile("sensor.grid", Policy(), observe=False))["reason"] == "device_unreachable"
    controller.reconnecting = False
    controller.require_fresh = controller.last_write = 0
    c.data = await c._async_update_data()
    assert (await controller.reconcile("sensor.grid", Policy(), observe=False))["reason"] == "awaiting_fresh_pair"
    assert len(c.transport.writes) == 1


@pytest.mark.asyncio
async def test_soc_interrupts_cooldown(controller):
    await cycle(controller)
    controller.coord.transport.props.update(electricLevel=95, gridInputPower=800)
    assert (await cycle(controller, 0))["reason"] == "soc_stop"
    assert controller.coord.transport.props["inputLimit"] == 0


@pytest.mark.asyncio
async def test_disable_and_release(controller):
    c = controller.coord
    await cycle(controller)
    c.hass.states.is_state.return_value = False
    assert (await cycle(controller, enable="switch.run", release=True))["reason"] == "released"
    assert c.transport.props["inputLimit"] == 800
    assert (await cycle(controller, enable="switch.run"))["reason"] == "disabled"
    assert c.transport.props["inputLimit"] == 0


@pytest.mark.asyncio
async def test_mode_sequence(controller):
    device = controller.coord.transport
    device.props.update(acMode=2, inputLimit=500, outputLimit=400)
    assert (await cycle(controller))["reason"] == "neutralize"
    controller.require_fresh = controller.last_write = 0
    device.props["inputLimit"] = 500
    result = await cycle(controller)
    assert result["reason"] == "mode_changed_waiting_for_pair"
    assert device.writes == [{"outputLimit": 0, "smartMode": 1},
                             {"inputLimit": 0, "smartMode": 1},
                             {"inputLimit": 0, "smartMode": 1},
                             {"acMode": 1, "smartMode": 1}]
    assert (await cycle(controller))["reason"] == "awaiting_fresh_pair"
    controller.require_fresh = controller.last_write = 0
    assert (await cycle(controller))["write"] == "confirmed"


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["inputLimit", "acMode", "offline", "missing"])
async def test_partial_transition(controller, failure):
    device = controller.coord.transport
    device.props.update(acMode=2, inputLimit=500)
    device.failure = failure
    result = await cycle(controller)
    assert result["write"] == "unconfirmed"
    assert device.props["acMode"] == 2
    assert len(device.writes) == (2 if failure == "acMode" else 1)
    await cycle(controller)
    assert len(device.writes) == (2 if failure == "acMode" else 1)


@pytest.mark.asyncio
async def test_protection_and_hardware_cap(controller):
    device = controller.coord.transport
    device.props.update(electricLevel=5, gridInputPower=2044, chargeMaxLimit=650)
    assert (await cycle(controller, -2044))["reason"] == "uncommanded_charge"
    assert not device.writes
    device.props.update(gridInputPower=0)
    assert (await cycle(controller))["target"] == 650
    assert device.props["inputLimit"] == 650


@pytest.mark.asyncio
async def test_import_positive_and_volatile_only(controller):
    result = await cycle(controller, -800, policy=Policy(sign_convention="import_positive"))
    assert result["target"] == 800
    controller.coord.volatile_writes = False
    assert (await cycle(controller, 0))["reason"] == "unsupported_or_volatile_disabled"
    assert len(controller.coord.transport.writes) == 1


@pytest.mark.asyncio
async def test_observation_ownership_and_manual_override(controller):
    c = controller.coord
    c.data = await c._async_update_data()
    c.hass.states.get.return_value = SimpleNamespace(
        state="800", attributes={"unit_of_measurement": "W"},
        last_reported=datetime.now(timezone.utc))
    result = await controller.reconcile("sensor.grid", Policy())
    assert result["reason"] == "observe_adjust"
    assert result["target"] == 800
    assert not c.transport.writes
    await cycle(controller, owner="automation.first")
    assert (await cycle(controller, owner="automation.second"))["reason"] == "different_owner"
    assert len(c.transport.writes) == 1


@pytest.mark.asyncio
async def test_cooldown_does_not_consume_latest_measurement(controller):
    c = controller.coord
    await cycle(controller)
    controller.require_fresh = 0
    c.transport.props.update(gridInputPower=800)
    assert (await cycle(controller, 200))["reason"] == "cooldown"
    controller.last_write = 0
    result = await controller.reconcile("sensor.grid", Policy(), observe=False)
    assert result["target"] == 1000
    assert len(c.transport.writes) == 2


@pytest.mark.asyncio
async def test_failed_target_is_not_confirmed_or_debounced(controller):
    c = controller.coord
    c.transport.failure = "inputLimit"
    result = await cycle(controller)
    assert result["reason"] == "unconfirmed_target"
    assert result["write"] == "unconfirmed"
    assert c.transport.writes[-1]["inputLimit"] == 0
    c.transport.failure = None
    await cycle(controller)
    controller.require_fresh = controller.last_write = 0
    assert (await cycle(controller))["reason"] == "retry_backoff"
    assert await c.async_execute_write({"inputLimit": 0})
    assert len(c.transport.writes) == 3


@pytest.mark.asyncio
async def test_mode_dwell_and_missing_controls(controller):
    device = controller.coord.transport
    device.props.update(acMode=2)
    controller.last_mode = datetime.now(timezone.utc).timestamp()
    assert (await cycle(controller))["reason"] == "direction_dwell"
    device.props.pop("acMode")
    assert (await cycle(controller))["reason"] == "unknown_controls"
    assert not device.writes


@pytest.mark.asyncio
@pytest.mark.parametrize("model", ["Hyper2000", "SolarFlow2400 Pro", "SolarFlow800"])
async def test_hybrid_excluded(controller, model):
    controller.coord.model = model
    assert (await cycle(controller))["reason"] == "unsupported_or_volatile_disabled"
    assert not controller.coord.transport.writes


@pytest.mark.asyncio
async def test_hardware_soc_limit_and_discharge_cap(controller):
    device = controller.coord.transport
    device.props.update(acMode=2, minSoc=505, inverseMaxPower=450, electricLevel=51)
    assert (await cycle(controller, -800))["reason"] == "invalid_battery"
    device.props.update(minSoc=495)
    controller.reconnecting = False
    assert (await cycle(controller, -800))["target"] == -450
    device.props.update(electricLevel=49.5, outputHomePower=450)
    assert (await cycle(controller, 0))["reason"] == "soc_stop"
    assert device.props["outputLimit"] == 0


@pytest.mark.asyncio
async def test_no_grid_increase_on_skew(controller):
    assert (await cycle(controller, age=20))["reason"] == "sample_skew"
    assert not controller.coord.transport.writes


@pytest.mark.asyncio
async def test_restored_limits_after_mode_change(controller):
    device = controller.coord.transport
    device.props.update(acMode=2)
    original_write = device.async_write_properties

    async def restore_preset(props):
        await original_write(props)
        if "acMode" in props:
            device.props.update(inputLimit=1200, outputLimit=600)

    device.async_write_properties = restore_preset
    result = await cycle(controller)
    assert result["reason"] == "unexpected_limit_after_mode"
    assert result["write"] == "unconfirmed"
    assert device.props["inputLimit"] == device.props["outputLimit"] == 0


@pytest.mark.asyncio
async def test_crossing_boundary_during_write(controller):
    device = controller.coord.transport
    original_write = device.async_write_properties

    async def update_soc(props):
        await original_write(props)
        device.props.update(electricLevel=95)

    device.async_write_properties = update_soc
    result = await cycle(controller)
    assert result["reason"] == "stopped_after_readback"
    assert device.props["inputLimit"] == 0
