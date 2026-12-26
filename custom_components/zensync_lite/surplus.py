"""Signed AC feedback and a single serialized reconciliation cycle."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import logging

from .const import (
    AC_MODE_CHARGE, AC_MODE_DISCHARGE, PROP_AC_MODE, PROP_INPUT_LIMIT,
    PROP_OUTPUT_LIMIT, PROP_SMART_MODE, TRANSPORT_LOCAL_HTTP,
)

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class Policy:
    minimum_soc: float = 15
    maximum_soc: float = 95
    max_charge_watts: int = 1200
    max_discharge_watts: int = 800
    deadband_watts: float = 50
    min_change_watts: float = 30
    update_interval_seconds: float = 15
    direction_dwell_seconds: float = 30
    grid_target: float = 0
    gain: float = 1
    max_grid_age: float = 60
    sign_convention: str = "export_positive"

    def __post_init__(self):
        if not (0 <= self.minimum_soc < self.maximum_soc <= 100
                and 0 < self.gain <= 1 and -500 <= self.grid_target <= 500
                and self.sign_convention in ("export_positive", "import_positive")
                and 1 <= self.max_grid_age <= 300
                and all(0 <= value <= 3600 for value in (
                    self.max_charge_watts, self.max_discharge_watts, self.deadband_watts,
                    self.min_change_watts, self.update_interval_seconds, self.direction_dwell_seconds))):
            raise ValueError("Invalid AC policy")


@dataclass(frozen=True)
class Feedback:
    grid: float
    actual: float
    confirmed: int
    soc: float
    floor: float
    ceiling: float
    charge_cap: int
    discharge_cap: int


def decide(f: Feedback, p: Policy) -> tuple[int, str]:
    """Positive power absorbs energy. A limit is only used for comparison."""
    current = f.confirmed
    if (current > 0 and f.soc >= f.ceiling) or (current < 0 and f.soc <= f.floor):
        return 0, "soc_stop"
    if current > f.charge_cap:
        return min(f.charge_cap, max(0, int(f.grid + f.actual))), "cap_reduction"
    if current < -f.discharge_cap:
        return -f.discharge_cap, "cap_reduction"
    surplus = f.grid + f.actual
    error = f.grid - p.grid_target
    if abs(error) <= p.deadband_watts:
        target = current
    else:
        target = f.actual + p.gain * error
    # Even with an import bias, never request more charging than measured surplus.
    if target > 0:
        target = min(target, max(0, surplus), f.charge_cap)
        if f.soc >= f.ceiling:
            return 0, "soc_ceiling"
    elif target < 0:
        target = max(target, -f.discharge_cap)
        if f.soc <= f.floor:
            return 0, "soc_floor"
    target = int(target)
    if abs(target) <= p.deadband_watts:
        return 0, "idle"
    if current * target < 0:
        return 0, "neutralize"
    if abs(target) > abs(current) and abs(current - f.actual) > p.deadband_watts:
        return current, "tracking_limited"
    if current > 0 and target < current and f.grid < -p.deadband_watts:
        return target, "reduce_import"
    if target == current or abs(target - current) < p.min_change_watts:
        return current, "hold"
    return target, "adjust"


def _number(value, low, high):
    return type(value) in (int, float) and low <= value <= high


def _grid_reading(state, now, policy):
    if state is None or state.attributes.get("unit_of_measurement") != "W":
        return None
    try:
        watts = float(state.state)
    except (ValueError, TypeError):
        return None
    reported = state.last_reported.timestamp()
    if not _number(watts, -100000, 100000) or not 0 <= now - reported <= policy.max_grid_age:
        return None
    return (watts if policy.sign_convention == "export_positive" else -watts), reported


def _limits(state, capability):
    raw = state.raw_properties
    if (type(state.ac_mode) is not int or state.ac_mode not in (AC_MODE_CHARGE, AC_MODE_DISCHARGE)
            or raw.get(PROP_AC_MODE) != state.ac_mode
            or any(type(raw.get(key)) is not int or not 0 <= raw[key] <= cap
                   for key, cap in ((PROP_INPUT_LIMIT, capability.max_charge_w),
                                    (PROP_OUTPUT_LIMIT, capability.max_discharge_w)))):
        return None
    return state.input_limit_w if state.ac_mode == AC_MODE_CHARGE else -state.output_limit_w


def _feedback(state, cap, grid, confirmed, policy):
    raw = state.raw_properties
    if (state.error or state.grid_connected is False or state.pass_through
            or raw.get("dataReady", 1) != 1
            or state.solar_input_w is not None and not _number(state.solar_input_w, 0, 10)
            or not _number(raw.get("electricLevel"), 0, 100)
            or not _number(state.grid_input_w, 0, cap.max_charge_w * 1.25)
            or not _number(state.home_output_w, 0, cap.max_discharge_w * 1.25)
            or min(state.grid_input_w, state.home_output_w) > 10
            or not _number(raw.get("socSet"), 70, 1000)
            or not _number(raw.get("minSoc"), 0, 500)):
        return None
    scale = 10 if raw["socSet"] > 100 else 1
    floor = max(policy.minimum_soc, raw["minSoc"] / scale)
    ceiling = min(policy.maximum_soc, raw["socSet"] / scale)
    if floor >= ceiling or raw["minSoc"] / scale > 50 or raw["socSet"] / scale < 70:
        return None
    charge = raw.get("chargeMaxLimit", cap.max_charge_w)
    discharge = raw.get("inverseMaxPower", cap.max_discharge_w)
    if not _number(charge, 0, 10000) or not _number(discharge, 0, 10000):
        return None
    return Feedback(grid, state.grid_input_w - state.home_output_w, confirmed,
                    state.soc_percent, floor, ceiling,
                    min(policy.max_charge_watts, cap.max_charge_w, int(charge)),
                    min(policy.max_discharge_watts, cap.max_discharge_w, int(discharge)))


class ACControl:
    """Per-device timing and ownership survive automation reloads."""

    def __init__(self, coordinator):
        self.coord = coordinator
        self.owner = None
        self.last_grid = self.last_write = self.last_mode = self.retry_after = 0
        self.require_fresh = 0
        self.reconnecting = True
        self.enabled = False

    async def reconcile(self, grid_entity, policy, *, enable="", release=False, observe=True, owner=""):
        coord = self.coord
        async with coord._write_lock:
            result = await self._cycle(grid_entity, policy, enable, release, observe, owner)
            _LOGGER.debug("AC cycle %s: %s", coord.serial, result)
            return result

    async def _cycle(self, grid_entity, policy, enable, release, observe, owner):
        c = self.coord
        now = datetime.now(timezone.utc).timestamp()
        state = c.current_state
        cap = c.capability
        trace = {"grid_entity": grid_entity, "write": "skipped"}

        def outcome(reason):
            return {**trace, "reason": reason}

        if (not c.volatile_writes or not cap.can_write(PROP_SMART_MODE)
                or cap.model_key not in ("solarflow_2400_ac", "solarflow_2400_ac_plus")
                or c.model.lower().replace(" ", "") not in ("solarflow2400ac", "solarflow2400ac+")
                or not state or state.transport != TRANSPORT_LOCAL_HTTP):
            return outcome("unsupported_or_volatile_disabled")
        age = now - state.last_seen.timestamp()
        trace["battery_age"] = age
        if (c.consecutive_failed_polls or not c.last_update_success or state.stale
                or not state.available or not 0 <= age <= 3 * c.update_interval.total_seconds()):
            self.reconnecting = True
            return outcome("device_unreachable")
        current = _limits(state, cap)
        if current is None:
            self.reconnecting = True
            return outcome("unknown_controls")
        trace.update(mode=state.ac_mode, charge_limit=state.input_limit_w,
                     output_limit=state.output_limit_w, soc=state.soc_percent)
        identity = (owner, grid_entity)
        if not observe and self.owner and self.owner != identity:
            return outcome("different_owner")
        enabled = not enable or c.hass.states.is_state(enable, "on")
        if not enabled and release:
            if not observe:
                self.owner = None
                self.enabled = False
            return outcome("released")
        if not observe:
            self.owner = identity
        meter = c.hass.states.get(grid_entity)
        reading = _grid_reading(meter, now, policy)
        if meter:
            trace.update(raw_grid=meter.state, grid_age=now - meter.last_reported.timestamp())
        feedback = _feedback(state, cap, reading[0] if reading else 0, current, policy)
        if feedback:
            trace.update(actual=feedback.actual, floor=feedback.floor, ceiling=feedback.ceiling,
                         charge_cap=feedback.charge_cap, discharge_cap=feedback.discharge_cap)
        if not enabled:
            reason, target = "disabled", 0
        elif not reading or not feedback:
            reason, target = "invalid_grid" if not reading else "invalid_battery", 0
        else:
            grid, stamp = reading
            trace.update(grid=grid, surplus=grid + feedback.actual)
            target, reason = decide(feedback, policy)
            trace["target"] = target
            if (feedback.actual > max(current, 0) + max(100, policy.deadband_watts)
                    and reason not in ("soc_stop", "cap_reduction")):
                return outcome("uncommanded_charge")
            if reason not in ("soc_stop", "cap_reduction"):
                if not observe and (self.reconnecting or not self.enabled):
                    self.last_grid = 0
                    self.require_fresh = now
                    self.reconnecting = False
                    self.enabled = True
                    return outcome("awaiting_fresh_pair")
                if stamp <= max(self.last_grid, self.require_fresh) or state.last_seen.timestamp() <= self.require_fresh:
                    return outcome("awaiting_fresh_pair")
                if abs(stamp - state.last_seen.timestamp()) > c.update_interval.total_seconds() + 2:
                    return outcome("sample_skew")
                if (target != 0 and reason != "reduce_import"
                        and now - self.last_write < policy.update_interval_seconds):
                    return outcome("cooldown")
                if not observe:
                    self.last_grid = stamp
        trace["target"] = target
        if observe:
            return outcome("observe_" + reason)
        if not enabled:
            self.enabled = False
        if not feedback or not reading:
            self.reconnecting = True
        if now < self.retry_after:
            return outcome("retry_backoff")
        if target == current and (target or not (state.input_limit_w or state.output_limit_w)):
            if not enabled:
                self.owner = None
            return outcome(reason)
        mode = AC_MODE_CHARGE if target > 0 else AC_MODE_DISCHARGE
        changing = target and mode != state.ac_mode
        if changing and now - self.last_mode < policy.direction_dwell_seconds:
            return outcome("direction_dwell")
        active = PROP_INPUT_LIMIT if state.ac_mode == AC_MODE_CHARGE else PROP_OUTPUT_LIMIT
        inactive = PROP_OUTPUT_LIMIT if active == PROP_INPUT_LIMIT else PROP_INPUT_LIMIT
        if not target or changing:
            for key in (active, inactive):
                if c.current_state.raw_properties.get(key) and not await self._write(key, 0, trace):
                    return outcome("unconfirmed_stop")
            if any(c.current_state.raw_properties.get(key) != 0 for key in (active, inactive)):
                self.retry_after = self.last_write + 60
                trace["write"] = "unconfirmed"
                return outcome("neutral_unconfirmed")
            if not changing:
                if not enabled:
                    self.owner = None
                return outcome(reason)
            # Never energize a destination from a pre-transition grid sample.
            if c.current_state.ac_mode != state.ac_mode:
                return outcome("neutral_unconfirmed")
            if enable and not c.hass.states.is_state(enable, "on"):
                return outcome("disabled_during_transition")
            if not await self._write(PROP_AC_MODE, mode, trace):
                return outcome("unconfirmed_mode")
            if any(c.current_state.raw_properties.get(key) != 0 for key in (active, inactive)):
                self.retry_after = self.last_write + 60
                self.reconnecting = True
                # A firmware preset may have reappeared on either channel.
                for key in (inactive, active):
                    if c.current_state.raw_properties.get(key) and not await self._write(key, 0, trace):
                        break
                trace["write"] = "unconfirmed"
                return outcome("unexpected_limit_after_mode")
            self.last_mode = self.last_write
            return outcome("mode_changed_waiting_for_pair")
        if not await self._write(active, abs(target), trace) or _limits(c.current_state, cap) != target:
            # A timeout may have applied the command. Attempt one volatile neutralization.
            if not c.consecutive_failed_polls:
                await self._write(active, 0, trace)
            self.retry_after = self.last_write + 60
            self.reconnecting = True
            trace["write"] = "unconfirmed"
            return outcome("unconfirmed_target")
        # Readback may contain a new SOC boundary reached during the write.
        latest = _feedback(c.current_state, cap, reading[0], target, policy)
        if (not latest or (target > 0 and (latest.soc >= latest.ceiling or target > latest.charge_cap))
                or (target < 0 and (latest.soc <= latest.floor or -target > latest.discharge_cap))
                or enable and not c.hass.states.is_state(enable, "on")):
            if not await self._write(active, 0, trace):
                return outcome("unconfirmed_stop")
            return outcome("stopped_after_readback")
        return outcome(reason)

    async def _write(self, key, value, trace):
        c = self.coord
        ok = await c._write_locked({key: value, PROP_SMART_MODE: 1}, deduplicate=False)
        self.last_write = datetime.now(timezone.utc).timestamp()
        self.require_fresh = self.last_write + 2
        if not ok:
            self.retry_after = self.last_write + 60
            self.reconnecting = True
        trace.setdefault("steps", []).append({"property": key, "requested": value, "confirmed": ok})
        trace["write"] = "confirmed" if ok and trace["write"] != "unconfirmed" else "unconfirmed"
        return ok
