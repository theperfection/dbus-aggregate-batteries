# -*- coding: utf-8 -*-
"""Isolated D-Bus replay for PUBLISH_CHARGE_CONTROL_LIMITS (no hardware, private session bus only).

Run inside a private session bus with a dbus-systemcalc-py checkout (tested with v2.257):
    dbus-run-session -- python tests/dbus_replay_monitor_only.py <path to dbus-systemcalc-py> <publish|monitor-only>

The script starts, each in its own process:
  - synthetic services: com.victronenergy.settings, two dbus-serialbattery batteries (with the charge control
    limits in "publish" mode, without them in "monitor-only" mode, as dbus-serialbattery publishes them with its
    own PUBLISH_CHARGE_CONTROL_LIMITS) and a battery-mode SmartShunt measuring the bank current;
  - the real aggregator from this checkout, with a synthetic config.ini in a temporary copy.
It then reads all battery services with velib's DbusMonitor and evaluates SystemCalc's own code on them:
  - delegates/batteryservice.py: Battery.is_bms;
  - dbus_systemcalc.py: SystemCalc._autoselect_battery_service;
  - delegates/dvcc.py: Dvcc._legacy_update_solarchargers (DVCC off), on a synthetic solar charger.
In "monitor-only" mode it also removes the SmartShunt current and one battery voltage, and checks that the
aggregated values become invalid and recover. It prints one JSON line and exits non-zero on a failed check.
Nothing outside the private bus and a temporary directory is touched.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_DIR = os.path.abspath(os.path.join(TESTS_DIR, ".."))

AGGREGATE = "com.victronenergy.battery.aggregate"
BAT1 = "com.victronenergy.battery.ttyB1"
BAT2 = "com.victronenergy.battery.ttyB2"
SHUNT = "com.victronenergy.battery.ttySHUNT"
SETTINGS = "com.victronenergy.settings"
SHUNT_CURRENT = 10.0
LIMIT_PATHS = ["/Info/MaxChargeVoltage", "/Info/MaxChargeCurrent", "/Info/MaxDischargeCurrent"]
# paths SystemCalc's BatteryService delegate subscribes to (delegates/batteryservice.py, get_input), plus
# /Connected, /Mgmt/Connection (SystemCalc service tree) and values checked here
MONITORED_PATHS = [
    "/Connected",
    "/Mgmt/Connection",
    "/DeviceInstance",
    "/Info/MaxChargeVoltage",
    "/Info/BatteryLowVoltage",
    "/Info/MaxChargeCurrent",
    "/Info/MaxDischargeCurrent",
    "/Dc/0/Voltage",
    "/Dc/0/Current",
    "/Dc/0/Power",
    "/Dc/0/Temperature",
    "/ProductId",
    "/ProductName",
    "/CustomName",
    "/InstalledCapacity",
    "/Soc",
    "/System/MinCellVoltage",
    "/System/MaxCellVoltage",
    "/Capabilities/ChargeVoltageControl",
    "/Alarms/BmsCable",
    "/Voltages/Sum",
] + ["/Voltages/B%d_Cell%d" % (battery_number, cell_number) for battery_number in (1, 2) for cell_number in range(1, 5)] + [
    # format 2 cell paths of the synthetic batteries: the replay writes them through this monitor
    "/Cell/%d/Volts" % cell_number for cell_number in range(1, 5)
]

# Optional third argument: cell voltage format of the two synthetic batteries (dbus-serialbattery
# BATTERY_CELL_DATA_FORMAT). "1" (default, unchanged replay): /Voltages/..., "2": /Cell/... as the Humsienk
# batteries publish it, "mixed": B1 in format 1 and B2 in format 2.
CELL_FORMAT_MODES = {"1": (1, 1), "2": (2, 2), "mixed": (1, 2)}
REPLAY_CELL_VOLTAGES = {"B1": (3.311, 3.312, 3.313, 3.310), "B2": (3.309, 3.326, 3.318, 3.306)}


def battery_paths(name, instance, voltage, current, soc, with_limits, cell_format=1):
    values = {
        "/Mgmt/ProcessName": "synthetic",
        "/Mgmt/ProcessVersion": "1",
        "/Mgmt/Connection": "Synthetic",
        "/DeviceInstance": instance,
        "/ProductId": 0xBA77,
        "/ProductName": "SerialBattery(Synthetic)",
        "/CustomName": name,
        "/Serial": name,
        "/Connected": 1,
        "/Dc/0/Voltage": voltage,
        "/Dc/0/Current": current,
        "/Dc/0/Power": voltage * current,
        "/Dc/0/Temperature": 20.0,
        "/InstalledCapacity": 314.0,
        "/Capacity": 314.0 * soc / 100,
        "/ConsumedAmphours": -314.0 * (100 - soc) / 100,
        "/Soc": soc,
        "/TimeToGo": None,
        "/System/MaxTemperatureCellId": "T1",
        "/System/MaxCellTemperature": 21.0,
        "/System/MinTemperatureCellId": "T2",
        "/System/MinCellTemperature": 19.0,
        "/System/MaxVoltageCellId": "C1",
        "/System/MaxCellVoltage": 3.34,
        "/System/MinVoltageCellId": "C2",
        "/System/MinCellVoltage": 3.31,
        "/System/NrOfCellsPerBattery": 4,
        "/System/NrOfModulesOnline": 1,
        "/System/NrOfModulesOffline": 0,
        "/System/NrOfModulesBlockingCharge": 0,
        "/System/NrOfModulesBlockingDischarge": 0,
        "/Io/AllowToCharge": 1,
        "/Io/AllowToDischarge": 1,
        "/Io/AllowToBalance": 1,
        "/Info/ChargeMode": "Bulk",
    }
    if cell_format == 1:
        values["/Voltages/Sum"] = voltage
        values["/Voltages/Diff"] = 0.03
        for cell_number, cell_voltage in enumerate(REPLAY_CELL_VOLTAGES[name], start=1):
            values["/Voltages/Cell%d" % cell_number] = cell_voltage
    else:
        values["/Cell/Sum"] = voltage
        values["/Cell/Diff"] = 0.02
        for cell_number, cell_voltage in enumerate(REPLAY_CELL_VOLTAGES[name], start=1):
            values["/Cell/%d/Volts" % cell_number] = cell_voltage
    for alarm in (
        "LowVoltage",
        "HighVoltage",
        "LowCellVoltage",
        "HighCellVoltage",
        "LowSoc",
        "HighChargeCurrent",
        "HighDischargeCurrent",
        "CellImbalance",
        "InternalFailure",
        "HighChargeTemperature",
        "LowChargeTemperature",
        "HighTemperature",
        "LowTemperature",
        "BmsCable",
    ):
        values["/Alarms/" + alarm] = 0
    if with_limits:
        values.update({"/Info/MaxChargeVoltage": 13.8, "/Info/MaxChargeCurrent": 100.0, "/Info/MaxDischargeCurrent": 150.0, "/Info/BatteryLowVoltage": 12.0})
    return values


def run_fixtures(publish, cell_mode="1"):
    sys.path.insert(0, os.path.join(REPO_DIR, "ext", "velib_python"))
    import dbus
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib
    from vedbus import VeDbusService

    DBusGMainLoop(set_as_default=True)
    first_cell_format, second_cell_format = CELL_FORMAT_MODES[cell_mode]
    services = {
        SETTINGS: {"/Settings/CGwacs/OvervoltageFeedIn": 0},
        BAT1: battery_paths("B1", 1, 13.30, 4.0, 80, publish, first_cell_format),
        BAT2: battery_paths("B2", 2, 13.20, 5.0, 60, publish, second_cell_format),
        SHUNT: {
            "/Mgmt/ProcessName": "synthetic",
            "/Mgmt/ProcessVersion": "1",
            "/Mgmt/Connection": "Synthetic",
            "/DeviceInstance": 279,
            "/ProductId": 0xA389,
            "/ProductName": "SmartShunt 500A/50mV",
            "/CustomName": "Bank shunt",
            "/Connected": 1,
            "/Dc/0/Voltage": 13.26,
            "/Dc/0/Current": SHUNT_CURRENT,
            "/Dc/0/Power": 13.26 * SHUNT_CURRENT,
            "/Soc": 71.0,
        },
    }
    keep = []
    for name, paths in services.items():
        # one connection per service, as each service exports the same object paths
        service = VeDbusService(name, dbus.SessionBus(private=True), register=False)
        for path, value in paths.items():
            service.add_path(path, value, writeable=True)
        service.register()
        keep.append(service)
    print("READY", flush=True)
    GLib.timeout_add(120000, lambda: sys.exit(0))
    GLib.MainLoop().run()


def run_aggregator(work_dir):
    sys.path.insert(0, work_dir)
    import importlib.util
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib

    DBusGMainLoop(set_as_default=True)
    spec = importlib.util.spec_from_file_location("aggregate_under_test", os.path.join(work_dir, "dbus-aggregate-batteries.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module._STATE_FILE_CHARGE = os.path.join(work_dir, "storedvalue_charge")
    module._STATE_FILE_BALANCING = os.path.join(work_dir, "storedvalue_last_balancing")
    module.DbusAggBatService()
    GLib.timeout_add(120000, lambda: sys.exit(0))
    GLib.MainLoop().run()


def prepare_aggregator(publish):
    work_dir = tempfile.mkdtemp(prefix="aggregate-replay-")
    for name in ("dbus-aggregate-batteries.py", "energyhistory.py", "settings.py", "functions.py", "dbusmon.py", "config.default.ini"):
        shutil.copy(os.path.join(REPO_DIR, name), work_dir)
    shutil.copytree(os.path.join(REPO_DIR, "ext"), os.path.join(work_dir, "ext"))
    config = {
        "NR_OF_BATTERIES": 2,
        "NR_OF_CELLS_PER_BATTERY": 4,
        "NR_OF_MPPTS": 0,
        "MULTI_KEYWORD": "",
        "CURRENT_FROM_VICTRON": True,
        "USE_SMARTSHUNTS": True,
        "SMARTSHUNT_AS_BATTERY_CURRENT": True,
        "SEND_CELL_VOLTAGES": 1,
        "LOG_PERIOD": 0,
        "PUBLISH_CHARGE_CONTROL_LIMITS": publish,
    }
    with open(os.path.join(work_dir, "config.ini"), "w") as f:
        f.write("[DEFAULT]\n" + "".join("%s = %s\n" % item for item in config.items()))
    return work_dir


class Replay:
    def __init__(self, systemcalc_dir):
        sys.path.insert(0, systemcalc_dir)
        sys.path.insert(1, os.path.join(systemcalc_dir, "ext", "velib_python"))
        from dbus.mainloop.glib import DBusGMainLoop
        from gi.repository import GLib

        DBusGMainLoop(set_as_default=True)
        from dbusmonitor import DbusMonitor

        self.GLib = GLib
        self.monitor = DbusMonitor({"com.victronenergy.battery": {p: {} for p in MONITORED_PATHS}})
        self.checks = {}

    def pump(self, seconds):
        end = time.monotonic() + seconds
        context = self.GLib.MainContext.default()
        while time.monotonic() < end:
            while context.pending():
                context.iteration(False)
            time.sleep(0.05)

    def wait_for(self, condition, timeout=20):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.pump(0.2)
            if condition():
                return True
        return False

    def get(self, service, path):
        return self.monitor.get_value(service, path)

    def check(self, name, ok):
        self.checks[name] = bool(ok)

    def systemcalc_view(self):
        """Evaluate SystemCalc v2.257's own code on the services seen on the private bus."""
        from delegates.batteryservice import Battery, BatteryService
        from delegates.dvcc import Dvcc
        from dbus_systemcalc import SystemCalc

        batteries = self.monitor.get_service_list("com.victronenergy.battery")

        system = types.SimpleNamespace(_dbusmonitor=self.monitor)
        system._remove_unconnected_services = lambda services: SystemCalc._remove_unconnected_services(system, services)
        system._get_connected_service_list = lambda classfilter=None: SystemCalc._get_connected_service_list(system, classfilter)
        autoselected = SystemCalc._autoselect_battery_service(system)

        class SolarCharger:
            networkmode = 0  # has /Link/NetworkMode
            chargevoltage = None
            maxchargecurrent = None

        class ChargeSystem(list):
            has_vecan_chargers = False

        charger = SolarCharger()
        # BatteryService.instance reads _instance (delegates/base.py, TrackInstance)
        BatteryService._instance = types.SimpleNamespace(batteries=[Battery(self.monitor, s, i) for s, i in batteries.items()])
        dvcc = types.SimpleNamespace(
            _multi=types.SimpleNamespace(active=False, service=None),
            _dbusmonitor=self.monitor,
            _chargesystem=ChargeSystem([charger]),
            _vecan_services=[],
        )
        written = Dvcc._legacy_update_solarchargers(dvcc)
        return {
            "aggregate_is_bms": Battery(self.monitor, AGGREGATE, batteries.get(AGGREGATE)).is_bms,
            "aggregate_limit_paths_seen": {p: self.monitor.seen(AGGREGATE, p) for p in LIMIT_PATHS},
            "autoselected_battery_service": autoselected,
            "legacy_written_voltage_current": list(written),
            "legacy_solarcharger_networkmode": charger.networkmode,
            "legacy_solarcharger_maxchargecurrent": charger.maxchargecurrent,
        }

    def snapshot(self):
        return {p: self.get(AGGREGATE, p) for p in ("/Dc/0/Voltage", "/Dc/0/Current", "/Dc/0/Power", "/Soc", "/InstalledCapacity", "/Alarms/BmsCable")}


def run_replay(systemcalc_dir, publish, cell_mode="1"):
    replay = Replay(systemcalc_dir)
    result = replay_steps(replay, publish, cell_mode)
    result["checks"] = replay.checks
    return result


def aggregated_cells(replay):
    return {"B%d" % battery_number: [replay.get(AGGREGATE, "/Voltages/B%d_Cell%d" % (battery_number, cell_number))
                                     for cell_number in range(1, 5)] for battery_number in (1, 2)}


def replay_steps(replay, publish, cell_mode="1"):
    started = replay.wait_for(lambda: replay.get(AGGREGATE, "/Dc/0/Voltage") is not None, timeout=30)
    replay.check("aggregate_publishes", started)
    result = {"mode": "publish" if publish else "monitor-only", "cell_format": cell_mode, "steady": replay.snapshot()}
    if not started:
        return result
    replay.pump(2)
    steady = replay.snapshot()
    result["steady"] = steady
    result["systemcalc"] = view = replay.systemcalc_view()
    replay.check("current_from_smartshunt", steady["/Dc/0/Current"] == SHUNT_CURRENT)
    replay.check("power_is_voltage_times_current", abs(steady["/Dc/0/Power"] - steady["/Dc/0/Voltage"] * SHUNT_CURRENT) < 1e-6)
    replay.check("weighted_soc", abs(steady["/Soc"] - 70.0) < 1e-6)
    result["cells"] = cells = aggregated_cells(replay)
    replay.check("cell_voltages_per_battery", cells == {name: list(voltages) for name, voltages in REPLAY_CELL_VOLTAGES.items()})
    replay.check("voltage_sum_average", abs((replay.get(AGGREGATE, "/Voltages/Sum") or 0) - (13.30 + 13.20) / 2) < 1e-6)

    if publish:
        replay.check("aggregate_is_bms", view["aggregate_is_bms"])
        replay.check("legacy_remote_bms_control", view["legacy_solarcharger_networkmode"] == 1 | 8)
        return result

    replay.check("aggregate_not_bms", not view["aggregate_is_bms"])
    replay.check("aggregate_limit_paths_absent", not any(view["aggregate_limit_paths_seen"].values()))
    replay.check("legacy_no_charger_control", view["legacy_written_voltage_current"] == [0, 0] and view["legacy_solarcharger_networkmode"] == 0)

    # SmartShunt current lost: current and power invalid, the rest of the bank stays valid
    replay.monitor.set_value(SHUNT, "/Dc/0/Current", None)
    lost = replay.wait_for(lambda: replay.get(AGGREGATE, "/Dc/0/Current") is None)
    result["smartshunt_lost"] = snap = replay.snapshot()
    replay.check("smartshunt_lost_current_invalid", lost and snap["/Dc/0/Power"] is None)
    replay.check("smartshunt_lost_bank_still_valid", snap["/Soc"] is not None and snap["/Dc/0/Voltage"] is not None)
    replay.monitor.set_value(SHUNT, "/Dc/0/Current", SHUNT_CURRENT)
    replay.check("smartshunt_recovered", replay.wait_for(lambda: replay.get(AGGREGATE, "/Dc/0/Current") == SHUNT_CURRENT))

    # one cell of a format 2 battery temporarily invalid: that aggregated cell invalid, no stale value, bank valid
    if CELL_FORMAT_MODES[cell_mode][1] == 2:
        replay.monitor.set_value(BAT2, "/Cell/2/Volts", None)
        cell_lost = replay.wait_for(lambda: replay.get(AGGREGATE, "/Voltages/B2_Cell2") is None)
        replay.check("format2_cell_unavailable_invalid", cell_lost and replay.get(AGGREGATE, "/Soc") is not None
                     and replay.get(AGGREGATE, "/Voltages/B2_Cell1") == REPLAY_CELL_VOLTAGES["B2"][0])
        replay.monitor.set_value(BAT2, "/Cell/2/Volts", 3.327)
        replay.check("format2_cell_recovered", replay.wait_for(lambda: replay.get(AGGREGATE, "/Voltages/B2_Cell2") == 3.327))

    # one battery lost: all aggregated bank values invalid, BMS cable alarm
    replay.monitor.set_value(BAT2, "/Dc/0/Voltage", None)
    lost = replay.wait_for(lambda: replay.get(AGGREGATE, "/Soc") is None)
    result["battery_lost"] = snap = replay.snapshot()
    replay.check("battery_lost_bank_invalid", lost and all(snap[p] is None for p in ("/Dc/0/Voltage", "/Dc/0/Current", "/Dc/0/Power", "/InstalledCapacity")))
    replay.check("battery_lost_alarm", snap["/Alarms/BmsCable"] == 2)
    replay.monitor.set_value(BAT2, "/Dc/0/Voltage", 13.20)
    replay.check("battery_recovered", replay.wait_for(lambda: replay.get(AGGREGATE, "/Soc") is not None))
    result["recovered"] = snap = replay.snapshot()
    replay.check("recovered_alarm_cleared", snap["/Alarms/BmsCable"] == 0)
    return result


def main():
    if sys.argv[1] == "--fixtures":
        run_fixtures(sys.argv[2] == "publish", sys.argv[3] if len(sys.argv) > 3 else "1")
        return 0
    if sys.argv[1] == "--aggregator":
        run_aggregator(sys.argv[2])
        return 0
    if "DBUS_SESSION_BUS_ADDRESS" not in os.environ:
        print("needs a private session bus: run with dbus-run-session", file=sys.stderr)
        return 2
    systemcalc_dir, mode = os.path.abspath(sys.argv[1]), sys.argv[2]
    cell_mode = sys.argv[3] if len(sys.argv) > 3 else "1"
    if cell_mode not in CELL_FORMAT_MODES:
        print("cell format must be one of %s" % sorted(CELL_FORMAT_MODES), file=sys.stderr)
        return 2
    publish = mode == "publish"
    work_dir = prepare_aggregator(publish)
    log = open(os.path.join(work_dir, "aggregator.log"), "w")
    fixtures = subprocess.Popen([sys.executable, "-B", __file__, "--fixtures", mode, cell_mode], stdout=subprocess.PIPE, text=True)
    aggregator = None
    try:
        if "READY" not in fixtures.stdout.readline():
            print("fixtures did not start", file=sys.stderr)
            return 1
        aggregator = subprocess.Popen([sys.executable, "-B", __file__, "--aggregator", work_dir], stdout=log, stderr=subprocess.STDOUT)
        result = run_replay(systemcalc_dir, publish, cell_mode)
        result["checks_failed"] = sorted(name for name, ok in result.get("checks", {}).items() if not ok)
        print(json.dumps(result, sort_keys=True))
        return 1 if result["checks_failed"] else 0
    finally:
        for process in (aggregator, fixtures):
            if process is not None:
                process.kill()
                process.wait()
        log.close()
        if os.environ.get("KEEP_REPLAY_DIR"):
            print("aggregator log: %s" % os.path.join(work_dir, "aggregator.log"), file=sys.stderr)
        else:
            shutil.rmtree(work_dir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
