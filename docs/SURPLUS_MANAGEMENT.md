# Solar surplus controller v2

ZenSync Lite 0.2.0 includes [surplus_controller_v2.yaml](../blueprints/automation/surplus_controller_v2.yaml). The original path remains available for existing automations. Its residual-only algorithm can oscillate, so migrate explicitly.

## Check the installation

Use a SolarFlow 2400 AC or AC+ with local HTTP, volatile writes enabled and a verified AC-only connection. The integration can still monitor other models. The controller excludes hybrid devices, direct PV input and active pass-through. A home output feeding a separate backup circuit can invalidate the power balance.

Select a signed whole-house **net grid meter** in W that includes the battery. Check its source in Home Assistant and confirm the sign with a known household load. Select `export_positive` when exports are positive, or `import_positive` when imports are positive. Compare report cadence against the physical meter. Changing Hoymiles polling affects the grid reading only if its source depends on that integration.

Check the ZenSync Lite Grid Input Power and Home Output Power sensors during idle, charging and discharging. Confirm that the signed AC contribution equals `gridInputPower - outputHomePower` and that the net meter moves by the corresponding amount. The pack channels `outputPackPower` and `packInputPower` measure battery-side flows. Conversion losses and direct solar input can change their relationship to the AC channels. Check the [ZenSDK properties](https://github.com/Zendure/zenSDK/blob/main/docs/en_properties.md) and [example AC+ report](https://github.com/Zendure/zenSDK/issues/51).

## Migration

1. Save the original automation YAML, existing SOC thresholds, power limits, sign and enable settings. Check for other automation writers and device schedules. Give one automation exclusive control of the battery and meter.
2. Install 0.2.0, restart Home Assistant and import the new blueprint under a new path. Create a separate automation with **Observation only** enabled. Keep the original running only during observation if its behavior is acceptable.
3. Map the raw meter and Battery SOC sensor. The SOC entity identifies the device. The service reads the AC channels, limits and mode directly from the same device report. Remove the old charge, output and mode entity mappings and the `moving_average_sensor` input. Carry over your policy values explicitly.
4. Compare proposed targets with physical readings and the original automation traces through a load change, sunset and SOC boundary. Verify firmware behavior, including zero limits, inactive limit retention, mode readback and volatile settings, before unattended use.
5. Disable the old automation, set both limits to zero and verify both readbacks. Enable writes by clearing **Observation only**. Start with conservative caps and a supervised run. Watch a transition in each direction and check the enable switch stop. Only then restore the intended caps.
6. For rollback, turn off the enable helper and verify both limits. Without a helper, disable the automation and manually zero both limits. Confirm the device state before handing control to another automation. Revert to observation if the AC balance or readbacks disagree.

Example for the reference installation, with the old 50% discharge policy and 50 W step retained. Replace entity IDs and match the actual blueprint path.

```yaml
alias: Solar surplus v2
use_blueprint:
  path: zensync_lite/surplus_controller_v2.yaml
  input:
    grid_power_sensor: sensor.power_to_grid
    battery_soc_sensor: sensor.pantry_zendure_2400ac_battery_soc
    sign_convention: export_positive
    minimum_soc: 50
    maximum_soc: 95
    max_charge_watts: 1200
    max_discharge_watts: 800
    min_change_watts: 50
    observe: true
```

## Feedback and limits

With export-positive grid power G and charging-positive battery AC power B, the underlying household surplus is G + B. For example, 600 W export while charging at 200 W means 800 W available. The next target is `B + gain × (G - grid_target)`. A 200 W import while charging at 800 W calls for a reduction to 600 W at unit gain.

The default target is 0 W. A positive target leaves an export margin, a negative target allows import. Requested charging is bounded by the estimated surplus even with an import bias. Sampling and response delay can still cause short grid charging intervals after sudden consumption changes.

The default gain of 1 converged in one correction in the settled simulation. Try 0.7 if measurements are noisy or responses slow. The 50 W deadband holds balanced power, the 30 W minimum change suppresses small writes and near-zero targets idle. The default 15 s interval limits ordinary changes. A fresh import reduction or stop can bypass it. A 30 s mode dwell limits switching. Hardware underdelivery suppresses further increases.

The default 15% minimum and 95% maximum are software policy. At or below the effective minimum, discharge stops. At or above the effective maximum, charging stops. The controller uses the stricter device and user boundaries and the lower of configured, model and reported power maxima. It never writes SOC settings. A 50% minimum reserves energy for later use and creates no charging demand.

## Meter timing

Use the raw meter. A moving average introduces a lag and can combine pre-command grid readings with post-command battery power. V2 has no filtered input or automatic fallback. Tune the deadband and gain first.

| Report interval | Expected response |
| --- | --- |
| 1–5 s | Responsive, subject to battery sampling |
| 5–15 s | Generally suitable |
| 15–30 s | Usable with delayed load correction |
| 30–60 s | Reduced responsiveness |
| Over 60 s | Poor for dynamic loads |

The default 60 s grid age allows a 20 s meter some variation. Set the age above the normal reporting interval plus jitter. Home Assistant's `last_reported` includes repeated identical reports. A report timestamp can lag actual acquisition. The battery age uses the last successful local report, with a limit of three poll intervals. A pair must be within one battery poll interval plus two seconds. Startup, reconnect, re-enable and writes require fresh samples. After readback the controller waits two additional seconds before accepting a new pair.

Grid and SOC changes, helper changes, startup, reload and a five-second watchdog request reconciliation. The queue holds one pending run and reads the latest state at execution. Each grid report is consumed at most once for regulation. Safety checks run independently.

## Enable and troubleshooting

An optional enable helper defaults to stop on disable. The controller attempts to clear both limits and confirms readback. **Relinquish on disable** leaves settings in place for a deliberate handoff. Observation mode never writes. Turning off the automation itself prevents further actions, including a stop. A disconnected device may retain the last command.

Inspect the `decision` response in the automation trace or enable debug logs for `custom_components.zensync_lite.surplus`. Compare grid and battery ages, normalized grid, actual power, estimated surplus, target, limits, mode and the individual write steps. A confirmed limit is a setting. Check actual power separately.

- `invalid_grid` or `invalid_battery` requests zero limits when controls are readable. Check units, unavailable states, missing raw properties and the device's error or pass-through status.
- `device_unreachable` or `unknown_controls` means the stop cannot be verified. Check the device directly. Failed transitions back off for 60 s. A mode change clears the limits before switching and waits for a new pair before applying power.
- `awaiting_fresh_pair`, `sample_skew`, `cooldown` and `direction_dwell` explain deferred changes. Check the actual cadence and whether unchanged meter values are reported.
- `uncommanded_charge` flags AC input materially above the active command. Check other writers, device schedules, low-SOC recovery and delayed telemetry. This cannot identify the cause by itself. Leave autonomous protection in place.
- `different_owner` indicates another active automation or meter mapping. Stop or release the original owner before changing the mapping. Ownership is local to the running integration.

For production comparison, collect several sunny and variable days at each available baseline cadence and filter setting. Use historical 120 s observations where available. Compare the old 20 s configuration, old raw control and validated v2 only in separate runs. Record SOC policy, firmware limits, solar production, grid import and export, AC power and write counts. Exclude periods without usable battery headroom from avoidable export. The 26 December change to 50% complicates discharge comparisons.
