# 0.2.0

- Added the opt-in v2 surplus blueprint for verified AC-only SolarFlow 2400 AC and AC+ systems. Observation is the default. Existing configurations retain the legacy path.
- Added signed feedback, raw meter freshness checks, SOC and hardware caps, bounded reconciliation and explicit stop or release behavior.
- Serialized volatile mode transitions and tightened readback verification for missing fields, failed polls and rejected commands.
- Added decision traces, regression tests, an offline Home Assistant sandbox check, simulation and historical reconstruction tools.

Follow the [migration guide](docs/SURPLUS_MANAGEMENT.md) before enabling writes. See the [validation report](docs/SURPLUS_VALIDATION.md) for measured simulation results and outstanding hardware checks.
