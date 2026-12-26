"""PYTHONPATH=. python tests/simulate_surplus.py

One-second plant model. Compare the legacy residual law with the production
decision function using the same exogenous profiles, clocks and hardware.
"""
from statistics import mean, median, quantiles

from custom_components.zensync_lite.surplus import Feedback, Policy, decide

INTERVALS = (1, 5, 10, 20, 30, 60, 120)


def profile(t, scenario):
    if scenario in ("constant", "restricted", "slow", "missing", "recovery"):
        return 1100, 300
    if scenario in ("night", "floor", "failure"):
        return 0, 300
    solar = min(1500, 200 + t * 3)
    if 600 <= t < 900 and t % 60 < 25:
        solar //= 4
    if t >= 1500:
        solar = max(0, 1500 - (t - 1500) * 5)
    load = 300 + (1100 if 900 <= t < 1100 else 0)
    if 1200 <= t < 1500 and t % 30 < 10:
        load += 900
    return solar, load


def simulate(interval, legacy=False, scenario="variable", gain=1):
    policy = Policy(gain=gain, max_grid_age=max(60, interval * 2))
    soc = {"ceiling": 94.8, "floor": 15.2}.get(scenario, 55)
    limit = actual = battery = 0
    if scenario == "constant":
        limit = actual = battery = 200
    mode = 1
    write = switch = -1000
    pending = None
    stamp = consumed = -1000
    export = imports = charge = discharge = solar_wh = grid_charge = recovery = 0
    changes = writes = degraded = failures = 0
    errors = []
    response = 18 if scenario == "slow" else 2
    for t in range(2400):
        sun, load = profile(t, scenario)
        surplus = sun - load
        if pending and t >= pending[0]:
            _, limit, mode = pending
            pending = None
        if t >= write + response + 1:
            actual = limit
        if scenario == "restricted":
            actual = min(actual, 400)
        autonomous = scenario == "recovery" and 30 <= t < 120
        if autonomous:
            actual = 2044
            recovery += actual / 3600
        if actual > 0 and soc >= 95 or actual < 0 and soc <= 15:
            actual = 0
        soc += (actual * .94 if actual > 0 else actual / .94) / 86400
        grid = surplus - actual
        export += max(0, grid) / 3600
        imports += max(0, -grid) / 3600
        charge += max(0, actual) / 3600
        discharge += max(0, -actual) / 3600
        solar_wh += sun / 3600
        if not autonomous:
            grid_charge += max(0, actual - max(0, surplus)) / 3600
        errors.append(abs(grid))
        missing = scenario == "missing" and 300 <= t < 900
        if t % interval == 0 and not missing:
            sample, stamp = previous_grid if t else grid, t
        previous_grid = grid
        if t % 10 == 0:
            battery, battery_time = actual, t
        if pending:
            continue
        stale = t - stamp > policy.max_grid_age
        degraded += stale
        if stale or limit > 0 and soc >= 95 or limit < 0 and soc <= 15:
            target = 0
        elif legacy:
            if stamp == consumed or t < write + 15:
                continue
            consumed = stamp
            if abs(sample) <= 50:
                continue
            target = max(-800, min(1200, sample))
            if target < 0 and soc <= 15 or target > 0 and soc >= 95:
                target = 0
        else:
            if (stamp <= max(consumed, write + 3) or battery_time <= write + 3
                    or abs(stamp - battery_time) > 12):
                continue
            if battery > max(0, limit) + 100:
                continue
            target, reason = decide(Feedback(sample, battery, limit, soc, 15, 95, 1200, 800), policy)
            if target and reason != "reduce_import" and t < write + 15:
                continue
            consumed = stamp
        if target == limit:
            continue
        new_mode = (1 if target > 0 else -1) if target else mode
        if new_mode != mode:
            if not legacy and t < switch + 30:
                continue
            if scenario == "failure":
                failures += 1
                break
            changes += 1
            switch = t
            if not legacy:
                target = 0
        writes += 1
        write = t
        pending = t + 1, target, new_mode
    return dict(export=export, imports=imports, charge=charge, discharge=discharge,
                solar=solar_wh, grid_charge=grid_charge, recovery=recovery, soc=soc,
                mae=mean(errors), median=median(errors), p95=quantiles(errors, n=100)[94],
                writes=writes, modes=changes, degraded=degraded, failures=failures,
                tail=max(errors[-120:]))


if __name__ == "__main__":
    for scenario in ("constant", "variable", "night", "ceiling", "floor", "missing",
                     "slow", "restricted", "recovery", "failure"):
        for interval in INTERVALS:
            for legacy in (True, False):
                data = simulate(interval, legacy, scenario)
                print(scenario, interval, "old" if legacy else "v2",
                      " ".join(f"{key}={value:.2f}" for key, value in data.items()))
