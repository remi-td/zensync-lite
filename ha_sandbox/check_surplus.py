"""Run in the Home Assistant image with a temporary config and simulated battery."""
import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory


from homeassistant import config_entries, loader
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.bootstrap import async_load_base_functionality
from homeassistant.setup import async_setup_component

from custom_components.zensync_lite import services
from custom_components.zensync_lite.coordinator import ZendureCoordinator


class Device:
    transport_type = "local_http"

    def __init__(self):
        self.props = dict(acMode=1, inputLimit=0, outputLimit=0, electricLevel=65,
                          minSoc=15, socSet=95, gridInputPower=0, outputHomePower=0)
        self.writes = []

    async def async_fetch_state(self):
        return {"properties": self.props.copy(), "product": "SolarFlow2400 AC+"}

    async def async_write_properties(self, props):
        self.writes.append(props)
        self.props.update(props)


async def main():
    with TemporaryDirectory() as tmp:
        hass = HomeAssistant(tmp)
        hass.config_entries = config_entries.ConfigEntries(hass, {})
        await hass.config_entries.async_initialize()
        loader.async_setup(hass)
        await async_load_base_functionality(hass)
        device = Device()
        coord = ZendureCoordinator(hass, device, "test", "SolarFlow2400 AC+")
        coord.data = await coord._async_update_data()
        hass.data["zensync_lite"] = {"test": {"coordinator": coord}}
        await services.async_setup_services(hass)
        registry = er.async_get(hass)
        entry = config_entries.ConfigEntry(
            entry_id="test", domain="zensync_lite", title="test", data={}, options={},
            unique_id="test", version=1, minor_version=1, source="user",
            discovery_keys={}, subentries_data=[]
        )
        hass.config_entries._entries["test"] = entry
        registry.async_get_or_create("sensor", "zensync_lite", "zensync_lite_test_battery_soc",
                                     suggested_object_id="soc", config_entry=entry)
        path = Path(tmp, "blueprints/automation/zensync_lite")
        path.mkdir(parents=True)
        name = "surplus_controller_v2.yaml"
        (path / name).write_bytes(Path("blueprints/automation", name).read_bytes())
        config = {"automation": [{"id": "test", "alias": "test", "use_blueprint": {
            "path": "zensync_lite/" + name, "input": {
                "grid_power_sensor": "sensor.grid", "battery_soc_sensor": "sensor.soc",
                "enable_switch": "input_boolean.run", "observe": False}}}]}
        config["automation"].append({"id": "shadow", "alias": "shadow", "use_blueprint": {
            "path": "zensync_lite/" + name, "input": {
                "grid_power_sensor": "sensor.grid", "battery_soc_sensor": "sensor.soc"}}})
        hass.states.async_set("input_boolean.run", "on")
        hass.states.async_set("sensor.soc", "65", {"unit_of_measurement": "%"})
        hass.states.async_set("sensor.grid", "800", {"unit_of_measurement": "W"})
        assert await async_setup_component(hass, "automation", config)
        await hass.async_start()
        await hass.async_block_till_done()
        assert coord.ac_control and not device.writes
        assert hass.states.get("automation.shadow").state == "on"
        await hass.services.async_call("automation", "trigger", {"entity_id": "automation.shadow"}, blocking=True)
        assert not device.writes
        coord.data = await coord._async_update_data()
        hass.states.async_set("sensor.grid", "801", {"unit_of_measurement": "W"})
        await hass.async_block_till_done()
        assert device.writes == [{"inputLimit": 801, "smartMode": 1}], device.writes
        hass.states.async_set("input_boolean.run", "off")
        await hass.async_block_till_done()
        assert device.writes[-1] == {"inputLimit": 0, "smartMode": 1}
        hass.states.async_set("input_boolean.run", "on")
        await hass.async_block_till_done()
        assert len(device.writes) == 2
        coord.data = await coord._async_update_data()
        coord.ac_control.require_fresh = coord.ac_control.last_write = 0
        hass.states.async_set("sensor.grid", "500", {"unit_of_measurement": "W"})
        await hass.async_block_till_done()
        assert device.writes[-1]["inputLimit"] == 500
        device.props.update(electricLevel=95, gridInputPower=500)
        coord.data = await coord._async_update_data()
        hass.states.async_set("sensor.soc", "95", {"unit_of_measurement": "%"})
        await hass.async_block_till_done()
        assert device.writes[-1]["inputLimit"] == 0
        hass.bus.async_fire("automation_reloaded")
        await hass.async_block_till_done()
        assert len(device.writes) == 4
        print("HA blueprint startup, grid trigger, disable, re-enable, SOC and reload event passed")
        await hass.async_stop()


asyncio.run(main())
