# -*- coding: utf-8 -*-
"""Regression tests for PUBLISH_CHARGE_CONTROL_LIMITS (monitor-only) and the unchanged default behaviour.

Run with: python -m unittest discover -s tests
The driver needs dbus-python and PyGObject to import, but no D-Bus service is used here.
"""

import os
import tempfile
import time
import types
import unittest

from aggregate_test_support import load_driver, load_settings

BAT1 = "com.victronenergy.battery.ttyB1"
BAT2 = "com.victronenergy.battery.ttyB2"
SHUNT = "com.victronenergy.battery.ttySHUNT"
MULTI = "com.victronenergy.vebus.ttyMULTI"
LIMIT_PATHS = ("/Info/MaxChargeCurrent", "/Info/MaxDischargeCurrent", "/Info/MaxChargeVoltage")


class FakeService(dict):
    """Stands in for VeDbusService: paths are dict keys, `with service as bus` returns itself."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def add_path(self, path, value, **kwargs):
        self[path] = value


class FakeMonitor:
    """Stands in for velib's DbusMonitor: values per (service, path), None if missing."""

    def __init__(self):
        self.values = {}

    def get_value(self, service, path, default_value=None):
        value = self.values.get((service, path))
        return default_value if value is None else value

    def seen(self, service, path):
        # as velib: True if the path exists on the service, also while its value is invalid (None)
        return (service, path) in self.values

    def set_value(self, service, path, value):
        self.values[(service, path)] = value
        return 0

    def set_service(self, service, values):
        for path, value in values.items():
            self.values[(service, path)] = value

    def remove_service(self, service):
        for key in [k for k in self.values if k[0] == service]:
            del self.values[key]


def battery_values(name, voltage, current, soc, capacity, with_limits):
    values = {
        "/CustomName": name,
        "/Dc/0/Voltage": voltage,
        "/Dc/0/Current": current,
        "/Dc/0/Power": voltage * current,
        "/InstalledCapacity": capacity,
        "/Capacity": capacity * soc / 100,
        "/ConsumedAmphours": -capacity * (100 - soc) / 100,
        "/Soc": soc,
        "/TimeToGo": None,
        "/Dc/0/Temperature": 20.0,
        "/System/MaxTemperatureCellId": "T1",
        "/System/MaxCellTemperature": 21.0,
        "/System/MinTemperatureCellId": "T2",
        "/System/MinCellTemperature": 19.0,
        "/System/MaxVoltageCellId": "C1",
        "/System/MaxCellVoltage": 3.34,
        "/System/MinVoltageCellId": "C2",
        "/System/MinCellVoltage": 3.31,
        "/Voltages/Sum": voltage,
        "/System/NrOfModulesOnline": 1,
        "/System/NrOfModulesOffline": 0,
        "/System/NrOfModulesBlockingCharge": 0,
        "/System/NrOfModulesBlockingDischarge": 0,
        "/Io/AllowToCharge": 1,
        "/Io/AllowToDischarge": 1,
        "/Io/AllowToBalance": 1,
        "/Info/ChargeMode": "Bulk",
    }
    for cell in range(1, 5):
        values["/Voltages/Cell%d" % cell] = 3.32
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
        values.update({"/Info/MaxChargeVoltage": 13.8, "/Info/MaxChargeCurrent": 100.0, "/Info/MaxDischargeCurrent": 150.0})
    return values


class AggregateTestCase(unittest.TestCase):
    publish_limits = True

    @classmethod
    def setUpClass(cls):
        cls.settings = load_settings()
        cls.driver = load_driver(cls.settings)

    def setUp(self):
        s = self.settings
        self._saved = dict(vars(s))
        s.PUBLISH_CHARGE_CONTROL_LIMITS = self.publish_limits
        s.CURRENT_FROM_VICTRON = True
        s.USE_SMARTSHUNTS = True
        s.SMARTSHUNT_AS_BATTERY_CURRENT = True
        s.IGNORE_SMARTSHUNT_ABSENCE = False
        s.MULTI_KEYWORD = ""
        s.NR_OF_MPPTS = 0
        s.SEND_CELL_VOLTAGES = 1
        s.LOG_PERIOD = 1

        tmp = tempfile.mkdtemp(prefix="aggregate-state-")
        self.driver._STATE_FILE_CHARGE = os.path.join(tmp, "storedvalue_charge")
        self.driver._STATE_FILE_BALANCING = os.path.join(tmp, "storedvalue_last_balancing")

        self.monitor = FakeMonitor()
        # two 314 Ah batteries at different SoC, so the weighting is visible
        self.monitor.set_service(BAT1, battery_values("B1", 13.30, 4.0, 80, 314, self.publish_limits))
        self.monitor.set_service(BAT2, battery_values("B2", 13.20, 5.0, 60, 314, self.publish_limits))
        self.monitor.set_service(SHUNT, {"/ProductName": "SmartShunt 500A/50mV", "/Dc/0/Current": 10.0, "/DeviceInstance": 279})

        svc = object.__new__(self.driver.DbusAggBatService)
        svc._fn = self.driver.Functions()
        svc._dbusMon = types.SimpleNamespace(dbusmon=self.monitor)
        svc._dbusservice = FakeService()
        svc._batteries_dict = {"B1": BAT1, "B2": BAT2}
        svc._smartShunt_list = [SHUNT]
        svc._num_battery_shunts = 1
        svc._multi = None
        svc._multi_connected = True
        svc._mppts_list = []
        svc._readTrials = 1
        svc._ownCharge = 400.0
        svc._ownCharge_old = 400.0
        svc._timeOld = time.time()
        svc._logLastPrintTimeStamp = 0
        svc._balancing = 0
        svc._fullyDischarged = False
        svc._bank_data_valid = True
        svc._bank_current_valid = True
        svc._cell_voltage_paths = ["/Voltages/B%d_Cell%d" % (b, c) for b in (1, 2) for c in range(1, 5)]
        svc._energy_history = self.driver.SmartShuntEnergyHistory()
        self.svc = svc
        self.bus = svc._dbusservice

    def tearDown(self):
        vars(self.settings).clear()
        vars(self.settings).update(self._saved)


class TestDefaultBehaviourUnchanged(AggregateTestCase):
    publish_limits = True

    def test_limits_are_read_and_published(self):
        self.assertTrue(self.svc._update())
        self.assertEqual(self.bus["/Info/MaxChargeVoltage"], 13.8)
        self.assertEqual(self.bus["/Info/MaxChargeCurrent"], 100.0 * 2)
        self.assertEqual(self.bus["/Info/MaxDischargeCurrent"], 150.0 * 2)
        self.assertEqual(self.bus["/Dc/0/Current"], 10.0)

    def test_missing_battery_limit_uses_read_trials_without_publishing(self):
        self.monitor.set_value(BAT2, "/Info/MaxChargeVoltage", None)
        self.bus["/Dc/0/Voltage"] = 13.0  # last published value
        self.assertTrue(self.svc._update())
        self.assertEqual(self.svc._readTrials, 2)
        self.assertEqual(self.bus["/Dc/0/Voltage"], 13.0)
        self.assertNotIn("/Alarms/BmsCable", self.bus)

    def test_missing_battery_value_keeps_last_values(self):
        self.monitor.set_value(BAT2, "/Dc/0/Voltage", None)
        self.bus["/Dc/0/Voltage"] = 13.0
        self.assertTrue(self.svc._update())
        self.assertEqual(self.svc._readTrials, 2)
        self.assertEqual(self.bus["/Dc/0/Voltage"], 13.0)

    def test_smartshunt_failure_uses_read_trials(self):
        self.monitor.set_value(SHUNT, "/Dc/0/Current", None)
        self.assertTrue(self.svc._update())
        self.assertEqual(self.svc._readTrials, 2)
        self.assertNotIn("/Dc/0/Current", self.bus)

    def test_smartshunt_failure_ignored_falls_back_to_bms_current(self):
        self.settings.IGNORE_SMARTSHUNT_ABSENCE = True
        self.monitor.set_value(SHUNT, "/Dc/0/Current", None)
        self.assertTrue(self.svc._update())
        self.assertEqual(self.bus["/Dc/0/Current"], 4.0 + 5.0)


class TestMonitorOnly(AggregateTestCase):
    publish_limits = False

    def assert_bank_valid(self):
        self.assertAlmostEqual(self.bus["/Dc/0/Voltage"], 13.25)
        self.assertEqual(self.bus["/InstalledCapacity"], 628)
        self.assertAlmostEqual(self.bus["/Soc"], 70.0)
        self.assertEqual(self.bus["/System/MaxCellVoltage"], 3.34)
        self.assertEqual(self.bus["/Voltages/B1_Cell1"], 3.32)
        self.assertEqual(self.bus["/Alarms/BmsCable"], 0)
        self.assertEqual(self.bus["/Io/AllowToCharge"], 1)

    def test_no_limits_required_nor_published(self):
        self.assertTrue(self.svc._update())
        self.assertEqual(self.svc._readTrials, 1)
        for path in LIMIT_PATHS:
            self.assertNotIn(path, self.bus)
        self.assert_bank_valid()

    def test_weighted_soc_with_different_capacities(self):
        self.monitor.set_value(BAT2, "/InstalledCapacity", 100)
        self.assertTrue(self.svc._update())
        self.assertAlmostEqual(self.bus["/Soc"], (80 * 314 + 60 * 100) / 414)

    def test_smartshunt_is_authoritative_current_and_power_follows(self):
        self.assertTrue(self.svc._update())
        self.assertEqual(self.bus["/Dc/0/Current"], 10.0)
        self.assertAlmostEqual(self.bus["/Dc/0/Power"], 13.25 * 10.0)

    def test_smartshunt_current_ignores_multi_read_failure(self):
        self.svc._multi = MULTI  # /Connected not available: Multi read fails
        self.assertTrue(self.svc._update())
        self.assertEqual(self.bus["/Dc/0/Current"], 10.0)

    def test_battery_lost_invalidates_bank_values(self):
        self.assertTrue(self.svc._update())
        self.monitor.set_value(BAT2, "/Dc/0/Voltage", None)
        self.assertTrue(self.svc._update())
        self.assertEqual(self.svc._readTrials, 2)
        for path in self.driver.MONITOR_ONLY_BANK_VALUE_PATHS + tuple(self.svc._cell_voltage_paths):
            self.assertIsNone(self.bus[path], path)
        self.assertEqual(self.bus["/Alarms/BmsCable"], 2)

    def test_battery_service_gone_invalidates_bank_values(self):
        self.assertTrue(self.svc._update())
        self.monitor.remove_service(BAT1)
        self.assertTrue(self.svc._update())
        self.assertIsNone(self.bus["/Soc"])
        self.assertIsNone(self.bus["/Dc/0/Current"])
        self.assertEqual(self.bus["/Alarms/BmsCable"], 2)

    def test_battery_recovery_publishes_again(self):
        self.monitor.set_value(BAT2, "/Dc/0/Voltage", None)
        self.svc._update()
        self.monitor.set_value(BAT2, "/Dc/0/Voltage", 13.20)
        self.assertTrue(self.svc._update())
        self.assertEqual(self.svc._readTrials, 1)
        self.assertTrue(self.svc._bank_data_valid)
        self.assert_bank_valid()

    def test_battery_lost_still_restarts_after_read_trials(self):
        self.driver.tt.sleep = lambda seconds: None
        self.monitor.set_value(BAT2, "/Dc/0/Voltage", None)
        self.svc._readTrials = self.settings.READ_TRIALS
        with self.assertRaises(SystemExit):
            self.svc._update()

    def test_smartshunt_lost_invalidates_current_and_power_only(self):
        charge_before = self.svc._ownCharge
        self.monitor.set_value(SHUNT, "/Dc/0/Current", None)
        self.assertTrue(self.svc._update())
        self.assertEqual(self.svc._readTrials, 1)
        self.assertIsNone(self.bus["/Dc/0/Current"])
        self.assertIsNone(self.bus["/Dc/0/Power"])
        self.assertEqual(self.svc._ownCharge, charge_before)
        self.assert_bank_valid()

    def test_smartshunt_lost_does_not_fall_back_to_bms_current(self):
        self.settings.IGNORE_SMARTSHUNT_ABSENCE = True
        self.monitor.remove_service(SHUNT)
        self.assertTrue(self.svc._update())
        self.assertIsNone(self.bus["/Dc/0/Current"])

    def test_smartshunt_recovery(self):
        self.monitor.set_value(SHUNT, "/Dc/0/Current", None)
        self.svc._update()
        self.monitor.set_value(SHUNT, "/Dc/0/Current", -20.0)
        self.assertTrue(self.svc._update())
        self.assertEqual(self.bus["/Dc/0/Current"], -20.0)
        self.assertAlmostEqual(self.bus["/Dc/0/Power"], 13.25 * -20.0)

    def test_own_soc_without_current(self):
        self.settings.OWN_SOC = True
        self.monitor.set_value(SHUNT, "/Dc/0/Current", None)
        self.assertTrue(self.svc._update())
        self.assertIsNone(self.bus["/TimeToGo"])
        self.assertAlmostEqual(self.bus["/Soc"], 100 * 400.0 / 628)


class FakeConnection:
    def __init__(self, names):
        self.names = names

    def list_names(self):
        return self.names


class TestStartupSmartShuntRequirement(AggregateTestCase):
    publish_limits = False

    def find(self, names):
        self.monitor.set_value(BAT1, "/ProductName", "SerialBattery(Synthetic)")
        self.monitor.set_value(BAT2, "/ProductName", "SerialBattery(Synthetic)")
        self.monitor.set_value(BAT1, "/Serial", "B1")
        self.monitor.set_value(BAT2, "/Serial", "B2")
        for service in (BAT1, BAT2):
            self.monitor.set_value(service, "/System/NrOfCellsPerBattery", 4)
        self.svc._dbusConn = FakeConnection(names)
        self.svc._searchTrials = 1
        self.svc._ownCharge = 0.0
        scheduled = []
        self.driver.GLib = types.SimpleNamespace(timeout_add_seconds=lambda *args: scheduled.append(args))
        return self.svc._find_batteries(), scheduled

    def test_monitor_only_waits_for_smartshunt(self):
        retry, scheduled = self.find([BAT1, BAT2])
        self.assertTrue(retry)
        self.assertEqual(scheduled, [])

    def test_monitor_only_starts_with_smartshunt(self):
        retry, scheduled = self.find([BAT1, BAT2, SHUNT])
        self.assertFalse(retry)
        self.assertEqual(len(scheduled), 1)
        self.assertEqual(self.svc._num_battery_shunts, 1)

    def test_default_starts_without_smartshunt(self):
        self.settings.PUBLISH_CHARGE_CONTROL_LIMITS = True
        retry, scheduled = self.find([BAT1, BAT2])
        self.assertFalse(retry)
        self.assertEqual(len(scheduled), 1)


class TestSettings(unittest.TestCase):
    def test_default_is_true(self):
        self.assertTrue(load_settings().PUBLISH_CHARGE_CONTROL_LIMITS)

    def test_false_disables(self):
        for value in ("False", "false", " FALSE "):
            self.assertFalse(load_settings({"PUBLISH_CHARGE_CONTROL_LIMITS": value}).PUBLISH_CHARGE_CONTROL_LIMITS, value)

    def test_invalid_or_empty_keeps_true(self):
        for value in ("True", "", "no", "0", "Flase"):
            self.assertTrue(load_settings({"PUBLISH_CHARGE_CONTROL_LIMITS": value}).PUBLISH_CHARGE_CONTROL_LIMITS, value)

    def test_monitor_only_with_own_charge_parameters_is_rejected(self):
        with self.assertRaises(SystemExit):
            load_settings({"PUBLISH_CHARGE_CONTROL_LIMITS": "False", "OWN_CHARGE_PARAMETERS": "True"})

    def test_monitor_only_with_own_soc_is_accepted(self):
        settings = load_settings({"PUBLISH_CHARGE_CONTROL_LIMITS": "False", "OWN_SOC": "True"})
        self.assertFalse(settings.PUBLISH_CHARGE_CONTROL_LIMITS)


if __name__ == "__main__":
    unittest.main()
