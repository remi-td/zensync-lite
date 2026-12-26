# Surplus controller validation

Baseline commit `7500e5516564d5920671d2fb333e1e24e9ef4021`, integration 0.1.1. Run `pytest -q` (31 passed before changes) and `PYTHONPATH=. python tests/simulate_surplus.py`. With 800 W available and 200 W charging, the original raw, uncapped, settled loop alternates 600 and 200 W for ten cycles. Mean export is 400 W. This isolates the feedback defect from sampling and filtering.

The original blueprint selects the direction from residual grid power, reads a potentially older filter on raw triggers, substitutes defaults for invalid states, checks SOC only in grid-dependent branches and sleeps in single mode. It switches mode before setting power. The coordinator serialized individual writes but accepted missing readback fields and could reuse a failed poll or debounce an unconfirmed write.

The supplied diagnostic is a stale September snapshot of a SolarFlow 2400 AC+ with 10% minimum, 100% upper limit and both AC channels at zero. It establishes property names, not live power semantics. The deployed YAML, firmware, physical meter, filter definition, other schedules, historical SOC policy and three CSVs are unavailable. The December estimates and proposed BMS explanation remain unverified.

## Reproduction

Run `python -m pytest -q` in the project environment. The Home Assistant sandbox check uses a temporary configuration, actual blueprint expansion and automation triggers, and a simulated local transport. It requires the HA image and no network or battery.

```sh
docker run --rm --network none -v "$PWD:/repo:ro" -w /repo -e PYTHONPATH=/repo \
  ghcr.io/home-assistant/home-assistant:stable python ha_sandbox/check_surplus.py
```

Verified with Core 2026.9.0. The test exercises startup, grid changes, disable, re-enable, SOC protection and the reload event. The unit tests cover failed, missing and stale readbacks, duplicate reports, transitions, protection, device caps and ownership.

## Simulation

`PYTHONPATH=. python tests/simulate_surplus.py` compares the original residual law and the new production decision function. It uses a one-second plant, 2.4 kWh battery, 94% efficiency each way, 10 s battery samples, one-second meter lag, one-second write latency, two-second response, and 15 s ordinary write spacing. It models transitions at the command level. It does not simulate HTTP retries or physical relays. Meter periods are 1, 5, 10, 20, 30, 60 and 120 s. Slow runs use an age limit of twice the meter period when greater than 60 s.

The 40-minute runs include constant surplus, ramps, cloud variation, appliance steps, cooktop pulses, sunset, SOC boundaries, missing reports, slow response, restricted charging, autonomous charging and failed mode changes. The failure scenario ends at the first failed transition. The legacy simulation uses the raw sensor and omits the optional filter.

| 20 s meter, 40 minutes | Legacy | v2 |
| --- | ---: | ---: |
| Constant 800 W surplus, export (Wh) | 266.67 | 0.50 |
| Constant, mean absolute grid error (W) | 400 | 0.75 |
| Constant, commands | 120 | 1 |
| Variable profile, export (Wh) | 282.35 | 64.05 |
| Variable, import (Wh) | 160.46 | 72.09 |
| Variable, grid charging (Wh) | 133.78 | 69.16 |
| Variable, median absolute error (W) | 597 | 25 |
| Variable, 95th percentile absolute error (W) | 2000 | 1125 |
| Variable, mode changes | 76 | 3 |

The constant run settled in three simulated seconds, exporting 0.094% of available surplus. The variable run reduced total export by 77.3%. The 20 s meter still missed short pulses. At 1 s the same profile produced 20.34 Wh of grid charging. At 120 s the median absolute error rose to 120 W. These are synthetic results. The model enforces physical SOC cutoffs and cannot establish firmware behavior or production savings.

## Historical reconstruction

For anonymized Home Assistant CSV files with `entity_id,state,last_changed`, run `python scripts/replay_surplus.py history*.csv`. Supply aliases with `--grid`, `--input`, `--output`, `--charge`, `--discharge`, `--mode` and `--counter`. Normalize grid to export-positive W and mode to 1 for charge or 2 for discharge before use. Verify the unit and reset behavior of any energy counter separately.

The script normalizes timezone-aware timestamps to UTC, preserves ordering, flags counter decreases and leaves gaps blank for unavailable or separated readings. The default 12 s skew check is conservative because HA history records changes and may omit unchanged reports. The reconstructed grid plus AC power is a candidate external load for replay. Confirm timing and topology before comparing decisions. No original exports were available for this release.

## Open hardware checks

Confirm firmware and model, actual AC channel scaling, physical meter source, acquisition latency, filter definition, device schedules and hardware SOC settings on site. Verify mode retention, zeroing and volatile writes on that firmware. Atomic multi-property changes are unverified, so the controller uses individual confirmed steps. The low-SOC recovery hypothesis requires device evidence. Hybrid configurations need separate electrical validation. See the [rollout procedure](SURPLUS_MANAGEMENT.md).
