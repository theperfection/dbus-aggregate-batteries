# SmartShunt cumulative energy monitoring

When both `CURRENT_FROM_VICTRON` and `SMARTSHUNT_AS_BATTERY_CURRENT` are true,
the aggregate battery exposes read-only `/History/ChargedEnergy` and
`/History/DischargedEnergy` before registering its service. These are cumulative
kWh, copied from the same selected battery-mode shunt that supplies bank current.
They are not daily totals, Ah, power integrals computed here, or sums of BMS history.

Other configurations retain their previous behavior: these paths are absent.
`PUBLISH_CHARGE_CONTROL_LIMITS` does not affect energy monitoring. Monitor-only
still has no standard `/Info/MaxChargeVoltage`, `/Info/MaxChargeCurrent` or
`/Info/MaxDischargeCurrent` paths. This feature writes only the aggregate service.
It does not select the GX battery monitor or control chargers.

## Source and continuity

The existing selection (`USE_SMARTSHUNTS` and the existing discovery rules) is
reused. Exactly one selected shunt must be in battery mode, with no additional
selected DC-meter shunt. Multiple selected shunts make the current a combination
of measurements rather than a single counter domain; energy is then invalid.
Unselected devices do not affect the source. Current calculation is unchanged.

The source must publish `/Connected = 1`, a nonnegative integer DeviceInstance,
and a nonempty Serial. Its service name, instance and serial are pinned in memory
for this process. A change invalidates both energy paths; there is no automatic
substitution. Reconnecting the original identity restores monitoring.

Each finite, nonnegative numeric counter is copied without rounding. A missing
path, D-Bus invalid value, wrong type, negative value or read error invalidates
that counter; the other can remain available. A disconnected source invalidates
both on the next update. Cached values from a removed service are not republished.
No timeout is inferred from an unchanged counter: no energy flow is legitimate.
This depends on the source driver correctly reporting connection loss; an upstream
driver that remains connected while silently freezing all values is not detectable
from these counters alone.

The last valid values are retained only to detect decreases. If either counter
decreases, both paths remain invalid until operator review and process restart.
There is no clamping, offset, persistence or automatic stitching across resets.
After a genuine hardware reset or replacement, check logger continuity before
restarting the aggregator; a restart accepts the current hardware totals as a new
initial sample. Resets while the aggregator was stopped cannot be detected without
additional persisted state. Devices reusing the same identity cannot always be
distinguished. No automatic recovery of historical VRM data is promised.

Startup publishes invalid, followed by the actual cumulative totals. There is no
artificial zero sample and no conversion of lifetime energy into a first-interval
delta. The consumer must establish its own initial baseline. Restarting with the
same hardware copies the same totals. VRM/logger behavior across first installation,
source selection changes and restarts still requires an installation test.

Energy updates are independent of physical battery data availability: the shunt
can still measure the bank while a BMS is unavailable. SoC, capacity, consumed Ah,
cell and temperature aggregation, current and charge-control logic are unchanged.

## Why these paths matter, and what they do not prove

The [Victron D-Bus specification](https://github.com/victronenergy/venus/wiki/dbus)
lists both paths for battery services and defines energy in kWh. The
[SmartShunt manual](https://www.victronenergy.com/media/pg/SmartShunt/en/operation.html)
describes the two separate lifetime totals and nonvolatile history.
The [VRM FAQ](https://www.victronenergy.com/media/pg/VRM_Portal_manual/en/frequently-asked-questions.html)
states that historical energy charts use device energy counters. Its DC-system
limitations distinguish the displayed DC power residual from historical accounting.

SystemCalc 2.257 (Venus OS 3.85 reference) selects a monitor and publishes its
instantaneous measurements. Its calculations and delegates do not consume these
two History counters. The current comparison checkout, 2.266, also does not add
that pipeline. Victron's historical [issue 707](https://github.com/victronenergy/venus/issues/707)
documents vrmlogger/kwhdeltas choosing battery counters through ActiveBatteryService,
including past discovery races. That closed issue is evidence of the architecture,
not evidence of an outstanding defect in Venus OS 3.85.

Missing History is a concrete compatibility defect and a plausible reason for
missing consumption bars. Publishing them does not certify VRM recovery. The
logger and backend are not exercised by these tests. The selected monitor,
supported source counters, connection state and upload pipeline must also work.
Publishing the same totals on the shunt and aggregate does not call for summing
them; selection determines the bank monitor. Confirm that there is no duplicate
bank accounting with the actual logger and VRM after installation.

PV production uses MPPT yield counters. Autonomous AC chargers and DC-DC/alternator
sources can contribute to instantaneous balance without supplying all historical
energy attributes expected by the logger. Net battery charge/discharge cannot
identify individual producers or gross DC loads during simultaneous charge and
consumption. This patch does not change those integrations or reconstruct missing
source yields. serialbattery can estimate/integrate its own history, so its totals
are neither a necessary fallback nor necessarily equivalent to the bank shunt.

Current cumulative totals cannot reconstruct past daily consumption. Timestamped
historical samples could support an offline estimate, with resets and gaps handled
explicitly. No supported automatic VRM backfill procedure was established here.

## Software verification

Use the prepared D-Bus Python environment; no dependency reinstall is needed:

```sh
python -m unittest discover -s tests -v
dbus-run-session -- python tests/dbus_replay_monitor_only.py SYSTEMCALC_DIR monitor-only 1
dbus-run-session -- python tests/dbus_replay_monitor_only.py SYSTEMCALC_DIR monitor-only 2
dbus-run-session -- python tests/dbus_replay_monitor_only.py SYSTEMCALC_DIR monitor-only mixed
dbus-run-session -- python tests/dbus_replay_energy_history.py SYSTEMCALC_DIR 1 monitor-only
dbus-run-session -- python tests/dbus_replay_energy_history.py SYSTEMCALC_DIR 2 monitor-only
dbus-run-session -- python tests/dbus_replay_energy_history.py SYSTEMCALC_DIR mixed monitor-only
dbus-run-session -- python tests/dbus_replay_energy_history.py SYSTEMCALC_DIR mixed publish
```

`SYSTEMCALC_DIR` must contain the unmodified 2.257 sources, tests, and its
velib_python submodule with test helpers. The energy replay runs the real aggregate
process and synthetic services on a private D-Bus. It exercises actual methods for
BMS recognition and legacy control. It also passes bus snapshots into SystemCalc's
unmodified upstream test harness for selection and autonomous-charger power balance.
That last calculation uses mock transport and timers in a separate process;
it is not a full SystemCalc daemon or a VRM energy-statistics simulation.

All replay data is synthetic. Do not run these fixtures on the system bus or on a
GX installation. Hardware installation and VRM validation require separate authorization.
