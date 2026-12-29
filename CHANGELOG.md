# Changelog

All notable changes to **SunAllocator** are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/).
Versions before `1.1.0` are reconstructed from commit history, so their grouping
is approximate. This project tracks its version in
`custom_components/sun_allocator/manifest.json` (used by HACS) and, from
`1.1.0` onward, in matching `vX.Y.Z` git release tags.

## [Unreleased]

### Fixed

- **Relay firmware examples: `Off` did not switch the relay off.** The mode select acted on the
  previous option instead of the new one, and its `turn_off()` was never performed, so `On` →
  `Off` switched the relay back on, also in the fail-safe for a lost Home Assistant connection.
  The files did not build as published (`select.set_option` is not an ESPHome action), so this
  concerns relays running an adapted copy: **if yours has that mode select, update and reflash
  it.** Auto-control now also switches the relay's light off directly, which stops such a relay
  too. All seven examples are now compiled in CI and need ESPHome 2026.1.0 or newer.
- **A load could stay on while the inverter link was down** (`mppt_probe`, or `mppt` with a PV
  forecast). An unreadable battery power sensor counted as a healthy battery at 0 W, so the probe
  held running loads on with nothing watching the battery. The probe now keeps its budget for 2
  minutes, without growing it, and then releases it.
- **A lost OFF command was never repeated for ESPHome relays and dimmable lights.** If the call
  failed or timed out, the load stayed on until the next start. It is now sent again on the next
  cycles until the entity reads off, as for ordinary switches.

### Changed

- Internal: manual/timed override handling moved into one module (`core/overrides.py`); no behaviour change.
- Internal: `core/power_processor.py` split into `grid_gate.py`, `device_state.py` and `device_filters.py`; no behaviour change.
- Internal: `entry_data` keys are now constants in `core/entry_keys.py`; no behaviour change.

## [1.4.0] — 2026-12-08

### Added
- **Per-device "Requires grid" safety gate** (Advanced Device Settings) — when enabled, the
  device may run only while the grid-voltage sensor reports mains present; a blackout forces
  it off. This outranks everything, including a manual force-on and a timed run (a timed run
  deliberately bypasses battery protection, so without this gate a blackout could empty the
  battery through a heavy load such as floor heating). It also works for devices with
  **auto-control disabled** — the intended "I drive this from the vendor app, just cut it
  when the mains die" setup. Requires the grid-voltage sensor on the **Battery** page; with
  no sensor configured the gate is inert. If the sensor itself becomes unreadable the gate
  keeps its last reading for 2 minutes before treating it as a blackout — so a sensor
  blip neither sheds the load nor, mid-blackout, briefly lets it back on. The grid
  sensor is now watched so a blackout is acted on within seconds instead of at the next
  excess-sensor change — but only a change of *verdict* (present ↔ absent) runs the
  allocator, never the constant voltage jitter, so nothing that depends on the loop's rate
  (debounce, probe dwell, retry throttle) changes for installs that merely have the sensor
  configured for the 1.3.1 manual bypass.
- **Symmetric restore when the grid comes back** — the gate undoes its own cut rather than
  leaving the device dead until someone notices. It switches a device back on when *we* were
  the one who cut it, it is still off (the vendor app or the user did not get there first),
  and the grid has been back continuously for 2 minutes (a flickering mains must not flap a
  heavy relay). There is no time limit — a thermostat comes back in the hvac mode it was cut
  from, so one running its own weekly program stays on that program. The restore state is
  kept across Home Assistant restarts. For auto-controlled devices the same applies to a
  manual or timed force-on: the gate *freezes* it for the blackout and hands it back
  afterwards; a timed run that expired meanwhile is not resurrected, and a stale manual
  choice is retired by its usual daily reset.
- **The gate does not chatter on a weak or flaky grid** — once the grid is judged gone it
  takes 10 V above the threshold (210 V by default) to call it back, so a mains hovering
  around 200 V no longer flips the verdict — while a weak but steady grid that never reaches
  that (common at the end of a long line) still counts as back after 10 minutes at or above
  the threshold, so the device is never held off for hours; and after a cut caused by the voltage *sensor*
  dropping out (rather than a real low reading) the restore waits for 10 minutes of steady
  readings, so a sensor that comes and goes does not cycle the relay every few minutes.
- **`No grid (forced off)` device status** — the gate's refusal is now its own status on the
  device status sensor, with the measured voltage as the reason, instead of a bland
  `Filtered` / `Auto control off`. Without it a vendor-app-driven device cut by a blackout
  just looked idle and there was no way to tell why it was not running.
- **Repairs warning when an input sensor disappears** — a configured input (PV power or
  voltage, consumption, battery power or SOC, grid voltage, PV forecast, temperature) that no
  longer exists in Home Assistant for 15 minutes, or stays unavailable for 24 hours, now raises
  an issue in *Settings → Repairs* and a log warning. Until now a missing input was read as 0
  and failed safe but silently: when a firmware change removed the PV-voltage entity, the
  MPPT method reported "Invalid voltage or Vmp" for days, the excess stayed at 0 and nothing
  was allocated, with no hint why. A sensor that goes unavailable overnight (common for cloud
  inverter integrations) is not flagged. The issue clears itself once the sensor reports a
  value again or is replaced in the configuration.

### Fixed
- **A device whose entity went unavailable could no longer be edited** — the entity picker
  lists only live entities, but uses the stored one as its default, so once that entity
  was unavailable (device offline, or its integration replaced — e.g. `xtend_tuya` →
  `tuya` renames every entity) the form failed with *"value must be one of …"* and the
  device could not be saved at all, not even to pick the replacement. The stored entity
  now stays selectable, marked `⚠ … (unavailable)`, next to the live list; a plain
  re-save also keeps its stored name instead of wiping it.
- **Device status flipped between `Debouncing (turning on)` and `Filtered` every ~30 s** while
  the battery was discharging below a device's stop SOC (e.g. stop SOC 100 = "never
  discharge"). The discharge-side battery floor was only checked for a device already
  running, so a candidate in its turn-on debounce showed no refusal; when the debounce ended
  the floor vetoed the start and the cycle began again — up to ~600 status changes a day
  in the recorder. The floor now reports its refusal while the candidate waits, so the
  status stays `Filtered`. What the device actually does is unchanged.
- **Excess sensor attributes froze while the value stayed at 0** — the write deadband
  skipped every update whose value did not move, so at night (and by day below the sharing
  SOC) the published attributes stuck at their last real change: `battery_discharging`
  showed `false` and `battery_power` 0 while the battery was discharging hundreds of watts.
  The probe reads its headroom inputs (`current_max_power`, `pv_power`,
  `forecast_untapped_w`) from these attributes, so it could also work from stale numbers.
  A write is now skipped only when neither the value nor any significant attribute moved.
  The discharge debounce also counted each reading twice and confirmed after 2 readings
  instead of 3. Device control was not affected — it reads the battery sensor directly.
- **One hung device could stop the watchdog fail-safe** — it switches devices off one after
  another with its own copy of the OFF command, which had no timeout: a relay that never
  answered stalled it, and every device after that one stayed on. It now uses the shared
  command, which bounds each call.
- **Manual choices and timed runs could be lost across a restart** — four writers (relay
  state, manual overrides/timed runs, on-time total, startup grace) shared one storage file,
  each doing load → change its own part → save, and they routinely run at the same moment:
  starting a timer switches the relay and ends a control cycle together. The last save
  discarded the others, so a 30-minute timed run started shortly before a restart was gone
  after it. Writes to that file are now serialized.
- **Every Home Assistant restart re-commanded devices that were already on** — the
  startup restore took its "set level" branch for every device, because a level is stored
  for relays and thermostats too (0/100), and that branch skipped the "already in the
  target state" check. For a thermostat "on" is sent as a hvac mode, so each restart (and
  each return from `unavailable`) knocked a Tuya floor thermostat off its weekly program
  into a fixed manual setpoint. The level is now restored only for proportional devices;
  everything else restores on/off and leaves a device that is already in the right state
  alone.
- **The hvac mode picked for a climate device was ignored** (regression since a May 2026
  refactor) — the device form stores the mode next to the entity, but every runtime path
  only read it from an old `entity|mode` suffix, so each turn-on fell back to
  auto-detection (the first of `heat` → `heat_cool` → `auto` the device offers). Auto
  control, the per-device switch, timed runs and state restore now use the chosen mode;
  older entries that still carry the suffix behave exactly as before.
- **A settings step re-shown after a validation error threw away what you had typed** —
  every field snapped back to the stored value, so a corrected field (e.g. the fixed
  template) was reverted on each retry and looked as if it would not save. Your input is
  now kept on every step (device, hub, MPPT, advanced, temperature).
- **The auto-control switch could show a state that was never saved** — editing a device
  synced the switch as soon as the Basic step was submitted, before anything was written;
  abandoning the flow on a later step left the switch disagreeing with the config the
  allocator actually reads. It is now synced only after the device is saved.
- **Usable-condition template errors showed "Translation error: MALFORMED_ARGUMENT"** —
  the error text contained a Jinja example with `{{ }}`, which the HA frontend parses as
  message arguments, so the real error was never shown. It now says what usually causes
  it: the template reads an entity that is unavailable right now, and filters need a
  default (`|float(0)` instead of `|float`).
- **Enabling auto-control on a device was a dead end after a "no auto devices" startup**
  (contributed in [#8](https://github.com/ange007/ha-sun-allocator/pull/8)) — if no device
  had auto-control at startup, the excess-sensor listener, probe and watchdog timers were
  never created, and turning the switch on later had no effect until Home Assistant was
  restarted. The switch now bootstraps that infrastructure itself.
- **`KeyError: 'power_allocation'` on the first manual or timed run of such an install**
  (same PR) — the allocation map was only created inside the auto-control setup that had
  returned early. It is now seeded when the entry loads.
- **Auto-control switch no longer diverges from the allocator** (same PR) — it was a
  `RestoreEntity`, so a restored state could disagree with `auto_control_enabled` in the
  config entry, which is what the control loop actually reads: the UI showed one thing and
  the allocator did another. The config entry is now the single source of truth; every
  toggle is written to it, so state still survives a restart.

## [1.3.2] — 2026-09-08

### Fixed
- **Auto-control resumes cleanly after being re-enabled** — toggling a device's
  **Automatic control** switch off and back on could leave it stuck in `manual_override`,
  never auto-controlled again. A state change the device made on its own while auto-control
  was off (e.g. a climate thermostat cycling) was misread as a user toggle on the first
  cycle back, sticking a phantom manual override. Re-enabling now clears that device's stale
  bookkeeping, and both toggles trigger an immediate re-evaluation, so the switch takes
  effect at once instead of waiting for the excess sensor to move (which could be many
  minutes when excess sits at a steady 0 W).

## [1.3.1] — 2026-08-03

### Added
- **Grid-availability manual bypass** — an optional grid-voltage sensor on the **Battery**
  page. When it reads at/above the threshold (default `200 V`), a manually-forced device
  ignores the battery-protection force-off: the grid carries the load, so the inverter's
  own low-SOC cutoff protects the battery. Auto-control is unaffected; leave the sensor
  empty to disable.
- **Configurable daily reset time** (Advanced Settings, time picker, default `06:00`) —
  the sticky manual overrides and the on-time / `max_on_time_per_day` accumulators now roll
  over on this "logical day" boundary instead of calendar midnight, so a manual choice made
  late in the evening survives past midnight and only clears in the morning. Set to `00:00`
  for the old midnight behaviour.

### Fixed
- **Watchdog no longer forces everything OFF at night** — the fail-safe that turns every
  device off when the excess-power sensor goes stale now re-derives liveness from the
  sensor's actual state. A live reading that merely holds steady (0 W all night with the PV
  dark, or a deadbanded flat value) is no longer mistaken for a dead sensor, so it stops
  force-clearing manual overrides and cutting a manually-run load every few minutes after
  dark. Only a genuinely `unavailable`/`unknown` sensor (real inverter/integration loss)
  still trips the fail-safe.
- **Devices no longer flap on brief connection drops** — a controlled entity that
  momentarily reads `unavailable` (WiFi/Modbus hiccup) no longer wipes its state or manual
  override. The last known state is held through outages shorter than 120 s, so the relay
  stops turning off/on around comms glitches. A manual force-on now genuinely survives a
  restart, which a startup blip used to clear.
- **Run-time survives a restart during a continuous run** — the in-progress on-time
  session is persisted, so a device running unbroken across a HA restart keeps its
  accumulated run-time instead of resetting to zero.

## [1.3.0] — 2026-07-19

### Added
- **Timed run** — a per-device **"Run Timer (min)"**: force a device ON for N minutes,
  ignoring the battery limits and the schedule; it resets to `0` and releases back to
  auto when the timer ends. Companion sensors **"Run Time (today)"** and **"Time Until
  Off"**; distinct `manual_timer` status.
- **Per-device "Switch"** — a card toggle that drives the controlled entity; turning it
  off releases an active override to auto, or sets a sticky manual-off.
- **Sticky manual control** (`manual_active`) — a manual toggle holds for the rest of the
  local day (cleared on daily rollover, auto-control re-toggle, or battery protection) and
  overrides the schedule + usable-condition template; only battery-SOC protection can
  force a manual-ON device off.
- **Asymmetric per-device battery-SOC thresholds** — `start_battery_soc` (charge-side
  start gate; renamed from `min_battery_soc`, auto-migrated) and `stop_battery_soc`
  (discharge-side stop floor; default `100` = never discharge the battery for that device).
- **Global battery-protection floor** (`battery_protection_soc`) — an absolute SOC floor:
  below it every device is forced off, and the hard minimum any per-device stop floor may take.
- **Per-device "Allow Speculative Surplus"** (`allow_probe`) — gates whether a device may
  use probe/forecast headroom or only genuine (cautious) excess.
- **Dedicated Battery settings page.**
- **`unreachable` device status** — a device commanded ON that never confirms after
  throttled retries (suppressed for climate, whose reported OFF is usually a satisfied
  thermostat).

### Changed
- **Control mode is chosen from the entity picker** — dimmable lights and ESPHome relays
  appear as **(Switch)** and **(Dimmer)**; the old device-type selector is gone and
  existing devices are auto-migrated to a per-device `control_mode`.
- **Probe recovers curtailed solar in more setups** — the active probe now runs with
  `calculation_method = mppt_probe` **or** with plain `mppt` plus a PV forecast sensor;
  each device's `allow_probe` gates use of the headroom.
- **Per-device configuration split into Basic + Advanced steps.**

### Removed
- Dead options `ramp_up_step` / `ramp_down_step` / `ramp_deadband` / `min_excess_power`,
  and the legacy `device_type` shim (superseded by `control_mode`). Existing installs are
  migrated automatically on first launch after upgrade.

### Fixed
- **No phantom manual-off** — a stale expected/actual mismatch after a quiet period or a
  restart is no longer misread as a user toggle that sticks a device in manual-off.
- **On-time accounting is consistent across every off-path** (schedule/usable filter,
  discharge stop-floor) — previously that time was silently dropped, under-counting the
  run-time sensor and the `max_on_time_per_day` budget.
- **No phantom session / grace churn on a vetoed start** — the session and startup-grace
  deadline are recorded only after every gate confirms the start survives.
- **Battery SOC no longer falsely "stale"** — a flat reading (e.g. a full battery at 100 %
  for hours) is trusted as the last known value; genuine `unavailable`/`unknown` is still handled.
- **Command retries are throttled** (~once every 2 minutes, not every cycle) and never
  permanently abandoned, so a device recovers on its own when it comes back online.
- **Excess no longer flickers on battery noise** — a discharge must persist for several
  ticks before it zeroes the excess.
- **Manual / timed overrides persist across a HA restart.**
- `device_power` sensor now declares the power device-class + measurement state-class
  (correct formatting + long-term statistics).
- **Config UX:** panel spec fields (Vmp/Imp/Voc/Isc/count) no longer pre-fill misleading
  example values; the Schedule-Helper picker now accepts `input_boolean` / `switch` helpers.
- Documentation and the example cards were corrected.

## [1.2.0] — 2026-06-29

### Added
- **Selectable excess-calculation method** (Advanced Settings): `mppt` (cautious,
  default), `mppt_probe` (active probing), `export` (energy-balance for grid-export
  inverters). Existing setups are migrated to `mppt`.
- **Active probe controller** (`mppt_probe`) — discovers curtailed solar empirically
  by growing a headroom budget and validating it against the battery, recovering the
  potential the cautious estimate leaves on the table when the battery is full and the
  house load is low. Per-device opt-out via `allow_probe`.
- **PV production forecast sensor** (optional) — surfaces `forecast_potential_w` /
  `forecast_untapped_w`, and when set becomes the probe's battery-validated growth
  target. The published excess stays cautious in every method.
- **Curtailment detection** — `curtailment_detected` diagnostic attribute on the
  excess sensor.
- **Probe battery-assist tolerance** (`probe_battery_assist_w`, default 100 W) — how
  much battery draw a probe-driven load may use before backing off, kept separate from
  the strict base excess discharge guard.
- **Hub device metadata** — model, software version (read from `manifest.json`),
  service entry type and icon.

### Changed
- **Probe trusts the forecast at the start-gate** — under curtailment the MPPT
  back-estimate collapses, so the probe now sizes the start-gate from the forecast
  (when present); a large load such as an air conditioner is no longer gated out by
  the curtailed under-estimate.
- **Probe adopts an already-running load** — a device kept on by manual control (or
  held through a transient excess dip) is floored into the budget instead of being
  dropped and rediscovered.
- **Probe charge handling aligned with battery-sharing SOC** — at/above the sharing
  threshold a charge no longer stands the probe down (solar covers the load and tops
  up the battery); below it the battery keeps absolute priority. Only a discharge ever
  backs the headroom off.
- **Manual-override lockout** shortened from 300 s to 120 s, so a manual toggle (or a
  self-cycling device whose switch flip reads as user-initiated) no longer suppresses
  auto-control for long.
- Probe settle interval between steps lengthened 20 s → 30 s.
- `VERSION` is now read from `manifest.json` at runtime instead of being hardcoded.

## [1.1.1] — 2026-06-25

### Added
- **Battery discharge tolerance** (`battery_discharge_tolerance_w`, default 20 W) —
  small battery oscillations within this band (typical inverter self-draw jitter)
  are treated as neutral instead of forcing excess to 0. Previously *any* discharge
  blocked the excess calculation, so a load covered mostly by solar with a few watts
  of battery dip was wrongly reported as having no surplus. Set to 0 for the old
  strict behaviour; increase if your battery oscillates more.
- **Excess-power write deadband** — the excess sensor now suppresses sub-threshold
  fluctuations (`max(10 W, 1.5% of current_max_power)`), cutting recorder/listener
  churn while always publishing zero-crossings.
- **Battery-sign sanity warning** — logs once if the configured battery power sensor
  only ever reports non-negative values while reversal is off, which indicates a
  magnitude (unsigned) sensor was chosen and would skew the excess calculation.

### Changed
- **Power-percent entity renamed** — the per-device `Power (%)` sensor is now
  `Power Percent`, fixing the duplicate-slug collision that produced confusing
  `_power_2` entity IDs. Existing `*_power_2` entities are migrated automatically to
  `*_power_percent` on the first launch after upgrade.
- **`current_max_power` clamped to nameplate Pmax** with near-Voc back-estimate
  damping, so the estimated maximum can no longer overshoot the physical panel rating.
- Excess sensor state is rounded to 1 decimal (previously surfaced as a long raw
  float, e.g. `159.323368872324 W`).

### Fixed
- **Stale battery SOC** readings (older than 30 min) are now treated as unavailable,
  so SOC-based logic follows its fail-open / fail-safe paths instead of acting on
  stale data.
- **Usable-condition template** is validated when the device form is saved; an
  invalid Jinja template now surfaces a form error instead of failing silently at
  runtime.
- **Orphan per-device entities** are reconciled against the current device list and
  removed from the entity registry on reload.
- Missing device-form translation labels (`actual_power_sensor`,
  `actual_power_threshold_w`, `max_on_time_per_day`, `check_usable_template`,
  `min_on_time`) added in English and Ukrainian.
- Documentation corrected: removed the inaccurate "Parallel Mode auto-activates"
  claim — there is a single MPPT-based calculation that a consumption sensor refines;
  removed dead `is_excess_possible` helper.

## [1.1.0] — 2026-06-18

### Added
- **Per-device actual power sensor** (`actual_power_sensor`) — account a device's
  real draw instead of its declared `min_expected_w`, giving a more accurate
  remaining-power budget for the rest of the devices.
- **`idle` device status** — a relay that is commanded ON but drawing below the
  configurable threshold (`actual_power_threshold_w`, default 10 W) now reports
  `idle` instead of `active` (e.g. a boiler that reached temperature).
- **Battery SOC gating** (`battery_soc_sensor` at hub level, `min_battery_soc`
  per device) — block new device starts until the battery reaches a charge level,
  with sticky hysteresis (`[min, min + 2%]`) and fail-safe behaviour when the
  configured SOC sensor is unavailable.
- **Battery charge priority / SOC-modulated reserve** (`battery_sharing_soc`, %) —
  below this SOC the battery takes absolute charge priority (`reserve_battery_power`
  is effectively set to 0, so no surplus reaches devices). At or above the threshold
  the configured `reserve_battery_power` applies as usual: the battery keeps that
  many watts, the rest goes to devices. Set to 0 (default) to keep the previous
  behaviour. Fail-open: if the SOC sensor is unavailable the threshold is ignored.
- **Turn off on auto-control disable** (`turn_off_on_auto_control_disable`) —
  optionally send a turn-off command when a device's auto-control is switched off.
- **Max on-time per day** (`max_on_time_per_day`, minutes) — cap a device's daily
  runtime; blocks new starts and turns a running device off once the budget is hit.
- **Usable-condition template** (`check_usable_template`) — an arbitrary Jinja
  template that gates device usability beyond the schedule (e.g. tank temperature).
- **Simulation mode** (debug-only) — when the `custom_components.sun_allocator`
  logger is set to `DEBUG`, a hidden **Simulation [DEBUG]** option appears in the
  settings menu. It replaces live PV power/voltage readings with fixed values so
  you can verify allocation logic without sunlight. Consumption, battery power, and
  SOC sensors still read from their real HA entities.

### Changed
- **Shared sensor snapshot cache** — the four hub sensors now build their common
  input snapshot once per source change (event-invalidated), instead of each
  reading and recomputing independently. Scales with MPPT-tracker count.
- **Serialized + coalesced processing** — overlapping allocator triggers are
  serialized through a lock and rapid bursts collapse into a single trailing run
  on the most recent value.
- Boolean config options (temperature compensation, advanced settings, etc.) now
  render as toggle switches; panel count accepts a plain integer.

### Fixed
- Reduced journal log spam (no longer logs every sensor read; HA "logging too
  frequently" warning gone).
- Auto-generated entity IDs are now lowercase — fixes the HA "invalid entity ID"
  warning for ULID-based entry IDs.
- Optional entity selectors (consumption, battery power, battery SOC) pre-fill with
  the saved value when reopening settings.
- Test suite migrated to the `async_setup` config-entry pattern (HA core no longer
  allows forwarding setup from a `NOT_LOADED` entry).

## [1.0.8] — Multi-MPPT

### Added
- **Multi-MPPT (N-MPPT) support** — configure 1–4 independent MPPT trackers, each
  with its own power/voltage sensors and panel parameters. Hub sensors aggregate
  per-tracker readings with per-panel-set temperature compensation.
- Migration that wraps a legacy flat single-MPPT config into the new
  `mppt_inputs[]` list.

## [1.0.5] — Stability & tests

### Changed
- Code optimization, expanded test coverage, documentation updates.

## [1.0.4] — Climate & schedule fixes

### Fixed
- Climate devices: auto-detect `hvac_mode` from supported modes
  (`heat` → `heat_cool` → `auto`); handle non-standard mode lists.
- Schedule save error.

## [1.0.3] — Scheduling & per-device entities

### Added
- Scheduling per device: time-based windows or a Home Assistant helper entity.
- Per-device sensors (allocated power, power percent, device status ENUM).
- Per-device auto-control toggle switch (state restored across restarts).

## [1.0.2] — Devices & localization

### Changed
- Device handling and settings fixes; documentation translated to Ukrainian.

## [1.0.1] — Algorithm & tests

### Changed
- MPPT/allocation algorithm refinements and additional tests.

## [1.0.0] — First public release

### Added
- Solar excess (untapped potential) estimation from PV power/voltage and panel
  datasheet (Vmp/Imp/Voc/Isc) via an MPPT model.
- Estimated current maximum power and usage-percentage hub sensors.
- Priority-based automatic control of devices (switches, lights, climate,
  ESPHome relays), on/off and proportional modes.
- Configurable debounce, hysteresis and minimum on-time.
- Temperature compensation.
- Full configuration through the Home Assistant UI.
