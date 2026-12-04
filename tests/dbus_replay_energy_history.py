"""Synthetic integration on a private dbus-python bus; never run on a GX bus.

Usage: dbus-run-session -- python tests/dbus_replay_energy_history.py SYSTEMCALC_DIR [1|2|mixed] [monitor-only|publish]
The legacy replay checks SystemCalc's actual BMS/legacy-control methods. This
replay also checks complete SystemCalc calculations from bus snapshots using its
upstream test harness, when its test dependencies are available.
"""

import json
import os
import shutil
import subprocess
import sys

import dbus_replay_monitor_only as baseline

sys.path.insert(0, baseline.REPO_DIR)
from energyhistory import ENERGY_PATHS  # noqa: E402


def run_fixtures(cell_mode, publish):
    import dbus
    from dbus.mainloop.glib import DBusGMainLoop
    from gi.repository import GLib
    from vedbus import VeDbusService

    DBusGMainLoop(set_as_default=True)
    fixture_services = {}
    fixture_connections = {}
    charger_writes = []

    def create_service(service_name, paths, charger=False):
        connection = dbus.SessionBus(private=True)
        connection.set_exit_on_disconnect(False)
        fixture_connections[service_name] = connection
        service = VeDbusService(service_name, connection, register=False)

        def record_write(path, value):
            charger_writes.append((path, value))
            fixture_services[baseline.SETTINGS]["/Test/ChargerWrites"] = len(charger_writes)
            return True

        for path, value in paths.items():
            service.add_path(path, value, writeable=True, onchangecallback=record_write if charger else None)
        service.register()
        fixture_services[service_name] = service

    first_format, second_format = baseline.CELL_FORMAT_MODES[cell_mode]
    create_service(baseline.SETTINGS, {"/Settings/CGwacs/OvervoltageFeedIn": 0, "/Test/ChargerWrites": 0})
    for service_name, battery_name, instance, voltage, current, soc, cell_format in (
        (baseline.BAT1, "B1", 1, 13.30, 4.0, 80, first_format),
        (baseline.BAT2, "B2", 2, 13.20, 5.0, 60, second_format),
    ):
        paths = baseline.battery_paths(battery_name, instance, voltage, current, soc, publish, cell_format)
        paths.update(dict.fromkeys(ENERGY_PATHS, 900.0))
        create_service(service_name, paths)
    shunt_paths = {
        "/ProductName": "SmartShunt Synthetic",
        "/ProductId": 0xA389,
        "/Mgmt/Connection": "Synthetic",
        "/DeviceInstance": 41,
        "/Serial": "SYNTHETIC-BANK",
        "/Connected": 1,
        "/Dc/0/Voltage": 13.25,
        "/Dc/0/Current": 10.0,
        ENERGY_PATHS[0]: 120.125,
        ENERGY_PATHS[1]: 87.625,
    }
    create_service(baseline.SHUNT, shunt_paths)
    create_service(
        "com.victronenergy.charger.synthetic",
        {
            "/Connected": 1,
            "/DeviceInstance": 51,
            "/ProductName": "Synthetic autonomous charger",
            "/Mgmt/Connection": "Synthetic",
            "/Dc/0/Voltage": 13.25,
            "/Dc/0/Current": 3.0,
            "/Link/NetworkMode": 0,
            "/Link/ChargeVoltage": None,
            "/Link/ChargeCurrent": None,
        },
        charger=True,
    )
    create_service(
        "com.victronenergy.solarcharger.synthetic",
        {
            "/Connected": 1,
            "/DeviceInstance": 52,
            "/ProductName": "Synthetic solar",
            "/Mgmt/Connection": "Synthetic",
            "/Dc/0/Voltage": 13.25,
            "/Dc/0/Current": 12.0,
            "/Yield/User": 600.0,
            "/Link/NetworkMode": 0,
            "/Link/ChargeVoltage": None,
            "/Link/ChargeCurrent": None,
        },
        charger=True,
    )

    def apply_command(command):
        action = command["action"]
        if action == "set":
            service_name = command.get("service", baseline.SHUNT)
            fixture_services[service_name][command["path"]] = command.get("value")
            if service_name == baseline.SHUNT:
                shunt_paths[command["path"]] = command.get("value")
        elif action == "disconnect":
            fixture_services.pop(baseline.SHUNT).__del__()
            fixture_connections.pop(baseline.SHUNT).close()
        elif action == "reconnect":
            create_service(baseline.SHUNT, shunt_paths)
        elif action == "second":
            create_service("com.victronenergy.battery.synthetic_other", dict(shunt_paths, **{"/DeviceInstance": 42, "/Serial": "SYNTHETIC-OTHER"}))

    pending_commands = ""

    def handle_command(stream, condition):
        nonlocal pending_commands
        pending_commands += os.read(stream.fileno(), 65536).decode()
        while "\n" in pending_commands:
            command_line, pending_commands = pending_commands.split("\n", 1)
            apply_command(json.loads(command_line))
        return True

    GLib.io_add_watch(sys.stdin, GLib.IO_IN, handle_command)
    print("READY", flush=True)
    GLib.MainLoop().run()


def systemcalc_snapshot_integration(systemcalc_dir, replay):
    snapshot = {}
    for service_name in (baseline.AGGREGATE, "com.victronenergy.charger.synthetic", "com.victronenergy.solarcharger.synthetic"):
        snapshot[service_name] = {path: replay.get(service_name, path) for path in baseline.MONITORED_PATHS}
    result = subprocess.run(
        [sys.executable, "-B", __file__, "--systemcalc", systemcalc_dir], input=json.dumps(snapshot), capture_output=True, text=True, check=True
    )
    return json.loads(result.stdout.strip().splitlines()[-1])


def run_systemcalc_snapshot(systemcalc_dir):
    """Use unmodified 2.257 calculations in a separate mock-timer process."""
    sys.path.insert(0, systemcalc_dir)
    sys.path.insert(0, os.path.join(systemcalc_dir, "ext", "velib_python"))
    sys.path.insert(0, os.path.join(systemcalc_dir, "tests"))
    sys.path.insert(0, os.path.join(systemcalc_dir, "ext", "velib_python", "test"))
    import base
    import patches  # noqa: F401 -- upstream synthetic portal id and timer harness

    test_system = base.TestSystemCalcBase()
    test_system.setUp()
    monitor_tree = test_system._system_calc._dbusmonitor._tree
    for service_name, snapshot_values in json.load(sys.stdin).items():
        service_class = ".".join(service_name.split(".")[:3])
        paths = monitor_tree.get(service_class, {})
        values = {path: snapshot_values.get(path) for path in paths}
        # Snapshot measurements are read from the actual private bus above.
        test_system._add_device(service_name, values)
    test_system._set_setting("/Settings/SystemSetup/BatteryService", "com.victronenergy.battery/99")
    test_system._set_setting("/Settings/SystemSetup/HasDcSystem", 1)
    test_system._update_values()
    result = {
        "battery_service": test_system._service["/Dc/Battery/BatteryService"],
        "battery_power": test_system._service["/Dc/Battery/Power"],
        "dc_power": test_system._service["/Dc/System/Power"],
    }
    print(json.dumps(result))


def run(systemcalc_dir, cell_mode, publish):
    import dbus

    baseline.MONITORED_PATHS.extend(ENERGY_PATHS + ("/Serial", "/ConsumedAmphours", "/Capacity"))
    replay = baseline.Replay(systemcalc_dir)
    # Add charger and settings data for read-only observation of the fixtures.
    from dbusmonitor import DbusMonitor

    replay.monitor = DbusMonitor(
        {
            "com.victronenergy.battery": {path: {} for path in baseline.MONITORED_PATHS},
            "com.victronenergy.charger": {path: {} for path in ("/Connected", "/DeviceInstance", "/Dc/0/Voltage", "/Dc/0/Current")},
            "com.victronenergy.solarcharger": {path: {} for path in ("/Connected", "/DeviceInstance", "/Dc/0/Voltage", "/Dc/0/Current", "/Yield/User")},
            "com.victronenergy.settings": {"/Test/ChargerWrites": {}},
        }
    )
    work_dir = baseline.prepare_aggregator(publish)
    fixtures = subprocess.Popen(
        [sys.executable, "-B", __file__, "--fixtures", cell_mode, str(int(publish))], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    )
    aggregator = None
    log = open(os.path.join(work_dir, "aggregator.log"), "w")

    def command(action, **values):
        fixtures.stdin.write(json.dumps(dict(values, action=action)) + "\n")
        fixtures.stdin.flush()

    def get_energy():
        return [replay.get(baseline.AGGREGATE, path) for path in ENERGY_PATHS]

    def check(name, condition):
        replay.check(name, replay.wait_for(condition))
        if not replay.checks[name]:
            raise AssertionError(name)
        print("PASS " + name, file=sys.stderr, flush=True)

    def restart(authoritative=True):
        nonlocal aggregator
        if aggregator is not None:
            aggregator.kill()
            aggregator.wait()
            replay.pump(0.5)
        config_path = os.path.join(work_dir, "config.ini")
        with open(config_path) as config_file:
            config_text = config_file.read()
        config_text = config_text.replace("SMARTSHUNT_AS_BATTERY_CURRENT = True", "SMARTSHUNT_AS_BATTERY_CURRENT = False") if not authoritative else config_text
        with open(config_path, "w") as config_file:
            config_file.write(config_text)
        aggregator = subprocess.Popen([sys.executable, "-B", baseline.__file__, "--aggregator", work_dir], stdout=log, stderr=subprocess.STDOUT)

    try:
        if fixtures.stdout.readline().strip() != "READY":
            raise RuntimeError("fixtures did not start")
        restart()
        check("initial_totals_and_precision", lambda: get_energy() == [120.125, 87.625])
        check("aggregate_bank_unchanged", lambda: replay.get(baseline.AGGREGATE, "/Soc") == 70.0 and replay.get(baseline.AGGREGATE, "/Dc/0/Current") == 10.0)
        aggregate_object = dbus.SessionBus().get_object(baseline.AGGREGATE, ENERGY_PATHS[0])
        replay.check("history_read_only", aggregate_object.SetValue(1.0, dbus_interface="com.victronenergy.BusItem") != 0)
        replay.check("physical_counters_not_summed", get_energy() == [120.125, 87.625])
        command("set", path=ENERGY_PATHS[0], value=120.375)
        check("charge_increment", lambda: get_energy() == [120.375, 87.625])
        command("set", path=ENERGY_PATHS[1], value=87.875)
        check("discharge_increment", lambda: get_energy() == [120.375, 87.875])
        command("set", path=ENERGY_PATHS[0], value=None)
        check("one_counter_invalid", lambda: get_energy() == [None, 87.875])
        command("set", path=ENERGY_PATHS[1], value="invalid")
        check("both_invalid_and_wrong_type", lambda: get_energy() == [None, None])
        command("set", path=ENERGY_PATHS[0], value=120.375)
        command("set", path=ENERGY_PATHS[1], value=87.875)
        check("recovery_after_invalid", lambda: get_energy() == [120.375, 87.875])
        command("set", path="/Connected", value=0)
        check("connected_zero", lambda: get_energy() == [None, None])
        command("set", path="/Connected", value=1)
        check("connected_recovers", lambda: get_energy() == [120.375, 87.875])
        command("disconnect")
        check("service_disappears", lambda: get_energy() == [None, None])
        # Restore the same cumulative values when recreating the hardware fixture.
        command("reconnect")
        command("set", path=ENERGY_PATHS[0], value=120.375)
        command("set", path=ENERGY_PATHS[1], value=87.875)
        check("same_source_reconnects", lambda: get_energy() == [120.375, 87.875])
        command("set", path="/Serial", value="SYNTHETIC-REPLACEMENT")
        command("set", path=ENERGY_PATHS[0], value=9000.0)
        check("replacement_does_not_inject_energy", lambda: get_energy() == [None, None])
        command("set", path="/Serial", value="SYNTHETIC-BANK")
        command("set", path=ENERGY_PATHS[0], value=120.375)
        check("original_source_recovers", lambda: get_energy() == [120.375, 87.875])
        restart()
        check("aggregator_restart_preserves_totals", lambda: get_energy() == [120.375, 87.875])
        systemcalc_values = systemcalc_snapshot_integration(systemcalc_dir, replay)
        replay.check("systemcalc_selected_aggregate", systemcalc_values["battery_service"] == baseline.AGGREGATE)
        replay.check("systemcalc_autonomous_chargers_balance", abs(systemcalc_values["dc_power"] - 66.25) < 1e-6)
        control_view = replay.systemcalc_view()
        replay.check("monitor_only_no_control_limits", publish or not any(control_view["aggregate_limit_paths_seen"].values()))
        replay.check("monitor_only_no_legacy_control", publish or control_view["legacy_written_voltage_current"] == [0, 0])
        replay.check("no_charger_writes", replay.get(baseline.SETTINGS, "/Test/ChargerWrites") == 0)
        command("set", path=ENERGY_PATHS[0], value=0.25)
        check("hardware_reset_suspends_both", lambda: get_energy() == [None, None])
        command("set", path=ENERGY_PATHS[0], value=121.0)
        replay.pump(3)
        replay.check("reset_stays_suspended", get_energy() == [None, None])
        command("second")
        replay.pump(0.5)
        restart()
        check("multiple_selected_shunts_invalid", lambda: replay.get(baseline.AGGREGATE, "/Soc") is not None and get_energy() == [None, None])
        restart(authoritative=False)
        check(
            "non_authoritative_paths_absent",
            lambda: replay.get(baseline.AGGREGATE, "/Soc") is not None and not replay.monitor.seen(baseline.AGGREGATE, ENERGY_PATHS[0]),
        )
        result = {"cell_format": cell_mode, "publish": publish, "checks": replay.checks, "systemcalc": systemcalc_values}
        result["checks_failed"] = [name for name, passed in replay.checks.items() if not passed]
        print(json.dumps(result, sort_keys=True))
        return int(bool(result["checks_failed"]))
    except Exception:
        log.flush()
        with open(os.path.join(work_dir, "aggregator.log")) as log_file:
            print(log_file.read(), file=sys.stderr)
        raise
    finally:
        for process in (aggregator, fixtures):
            if process is not None:
                process.kill()
                process.wait()
        log.close()
        shutil.rmtree(work_dir)


if __name__ == "__main__":
    if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        raise SystemExit("A private dbus-run-session bus is required")
    if sys.argv[1] == "--fixtures":
        run_fixtures(sys.argv[2], bool(int(sys.argv[3])))
    elif sys.argv[1] == "--systemcalc":
        run_systemcalc_snapshot(sys.argv[2])
    else:
        raise SystemExit(run(os.path.abspath(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else "1", len(sys.argv) > 3 and sys.argv[3] == "publish"))
