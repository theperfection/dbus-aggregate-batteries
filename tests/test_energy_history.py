"""Synthetic counter-domain and driver regression tests (no hardware)."""

import unittest

import dbus

from test_monitor_only import AggregateTestCase, BAT1, BAT2, SHUNT, FakeMonitor

from energyhistory import ENERGY_PATHS, SmartShuntEnergyHistory


class TestCounterDomains(unittest.TestCase):
    def setUp(self):
        self.monitor = FakeMonitor()
        self.history = SmartShuntEnergyHistory()
        self.monitor.set_service(SHUNT, {"/Connected": 1, "/DeviceInstance": 41, "/Serial": "SYNTHETIC-BANK"})
        self.monitor.set_value(SHUNT, ENERGY_PATHS[0], 120.125)
        self.monitor.set_value(SHUNT, ENERGY_PATHS[1], 87.625)

    def read(self, selected=None, battery_count=1):
        return self.history.read(self.monitor, [SHUNT] if selected is None else selected, battery_count)

    def test_initial_totals_are_original_not_zero_or_delta(self):
        self.assertEqual(list(self.read().values()), [120.125, 87.625])

    def test_charge_increments_independently(self):
        self.read()
        self.monitor.set_value(SHUNT, ENERGY_PATHS[0], 120.375)
        self.assertEqual(list(self.read().values()), [120.375, 87.625])

    def test_discharge_increments_independently(self):
        self.read()
        self.monitor.set_value(SHUNT, ENERGY_PATHS[1], 87.875)
        self.assertEqual(list(self.read().values()), [120.125, 87.875])

    def test_either_counter_can_be_missing(self):
        for missing_path in ENERGY_PATHS:
            with self.subTest(path=missing_path):
                self.setUp()
                del self.monitor.values[(SHUNT, missing_path)]
                values = self.read()
                self.assertIsNone(values[missing_path])
                self.assertIsNotNone(values[next(path for path in ENERGY_PATHS if path != missing_path)])

    def test_invalid_values_never_become_zero(self):
        for invalid_value in (None, [], dbus.Array([], signature="i"), "1.5", True, dbus.Boolean(True), -1, float("nan"), float("inf")):
            with self.subTest(value=repr(invalid_value)):
                for energy_path in ENERGY_PATHS:
                    self.monitor.set_value(SHUNT, energy_path, invalid_value)
                self.assertEqual(self.read(), dict.fromkeys(ENERGY_PATHS))

    def test_numeric_dbus_values_and_zero_preserved(self):
        self.monitor.set_value(SHUNT, ENERGY_PATHS[0], dbus.Double(120.123456789))
        self.monitor.set_value(SHUNT, ENERGY_PATHS[1], dbus.UInt64(0))
        self.assertEqual(list(self.read().values()), [120.123456789, 0])

    def test_disconnect_clears_previous_publication(self):
        self.read()
        self.monitor.remove_service(SHUNT)
        self.assertEqual(self.read(), dict.fromkeys(ENERGY_PATHS))

    def test_connected_zero_invalidates_even_cached_counters(self):
        self.read()
        self.monitor.set_value(SHUNT, "/Connected", 0)
        self.assertEqual(self.read(), dict.fromkeys(ENERGY_PATHS))

    def test_same_source_reconnects(self):
        self.read()
        self.monitor.set_value(SHUNT, "/Connected", 0)
        self.read()
        self.monitor.set_value(SHUNT, "/Connected", 1)
        self.monitor.set_value(SHUNT, ENERGY_PATHS[0], 121.0)
        self.assertEqual(self.read()[ENERGY_PATHS[0]], 121.0)

    def test_multiple_selected_shunts_are_ambiguous(self):
        self.assertEqual(self.read([SHUNT, "com.victronenergy.battery.synthetic_other"], 2), dict.fromkeys(ENERGY_PATHS))

    def test_dc_meter_part_of_current_has_no_single_counter_domain(self):
        self.assertEqual(self.read([SHUNT, "com.victronenergy.dcload.synthetic_other"]), dict.fromkeys(ENERGY_PATHS))

    def test_unselected_extra_shunt_is_ignored(self):
        self.monitor.set_service("com.victronenergy.battery.synthetic_other", {ENERGY_PATHS[0]: 9999.0})
        self.assertEqual(self.read()[ENERGY_PATHS[0]], 120.125)

    def test_source_service_change_refused(self):
        self.read()
        other_service = "com.victronenergy.battery.synthetic_other"
        self.monitor.set_service(other_service, {"/Connected": 1, "/DeviceInstance": 42, "/Serial": "SYNTHETIC-OTHER"})
        self.assertEqual(self.read([other_service]), dict.fromkeys(ENERGY_PATHS))

    def test_replacement_at_same_service_refused(self):
        for identity_path, replacement_value in (("/Serial", "SYNTHETIC-REPLACEMENT"), ("/DeviceInstance", 42)):
            with self.subTest(path=identity_path):
                self.setUp()
                self.read()
                self.monitor.set_value(SHUNT, identity_path, replacement_value)
                self.assertEqual(self.read(), dict.fromkeys(ENERGY_PATHS))

    def test_missing_identity_is_not_pinned(self):
        self.monitor.set_value(SHUNT, "/Serial", None)
        self.assertEqual(self.read(), dict.fromkeys(ENERGY_PATHS))
        self.assertIsNone(self.history.source)

    def test_reset_of_either_counter_suspends_both_until_restart(self):
        for energy_path in ENERGY_PATHS:
            with self.subTest(path=energy_path):
                self.setUp()
                self.read()
                self.monitor.set_value(SHUNT, energy_path, 0.125)
                self.assertEqual(self.read(), dict.fromkeys(ENERGY_PATHS))
                self.monitor.set_value(SHUNT, energy_path, 1000.0)
                self.assertEqual(self.read(), dict.fromkeys(ENERGY_PATHS))

    def test_reset_after_invalid_gap_is_detected(self):
        self.read()
        self.monitor.set_value(SHUNT, ENERGY_PATHS[0], None)
        self.read()
        self.monitor.set_value(SHUNT, ENERGY_PATHS[0], 0)
        self.assertEqual(self.read(), dict.fromkeys(ENERGY_PATHS))

    def test_restart_republishes_original_totals(self):
        original_values = self.read()
        self.history = SmartShuntEnergyHistory()
        self.assertEqual(self.read(), original_values)

    def test_read_exception_invalidates_only_affected_counter(self):
        original_get = self.monitor.get_value

        def read_with_missing_path(service, path):
            if path == ENERGY_PATHS[0]:
                raise dbus.DBusException("synthetic read failure")
            return original_get(service, path)

        self.monitor.get_value = read_with_missing_path
        self.assertEqual(list(self.read().values()), [None, 87.625])


class TestDriverEnergyHistory(AggregateTestCase):
    publish_limits = False

    def setUp(self):
        super().setUp()
        self.monitor.set_service(SHUNT, {"/Connected": 1, "/Serial": "SYNTHETIC-BANK", ENERGY_PATHS[0]: 120.125, ENERGY_PATHS[1]: 87.625})

    def test_history_uses_shunt_not_physical_batteries(self):
        for battery_service in (BAT1, BAT2):
            self.monitor.set_service(battery_service, {ENERGY_PATHS[0]: 900.0, ENERGY_PATHS[1]: 800.0})
        self.svc._update()
        self.assertEqual([self.bus[path] for path in ENERGY_PATHS], [120.125, 87.625])
        self.assertEqual(self.bus["/Soc"], 70.0)
        self.assertEqual(self.bus["/InstalledCapacity"], 628)
        self.assertAlmostEqual(self.bus["/ConsumedAmphours"], -188.4)
        self.assertEqual(self.bus["/Dc/0/Current"], 10.0)

    def test_no_source_does_not_sum_battery_counters(self):
        self.svc._smartShunt_list = []
        self.svc._num_battery_shunts = 0
        self.svc._update()
        self.assertTrue(all(self.bus[path] is None for path in ENERGY_PATHS))

    def test_disabled_authoritative_mode_keeps_paths_absent(self):
        self.settings.SMARTSHUNT_AS_BATTERY_CURRENT = False
        self.svc._update()
        self.assertTrue(all(path not in self.bus for path in ENERGY_PATHS))

    def test_bms_current_mode_keeps_paths_absent(self):
        self.settings.CURRENT_FROM_VICTRON = False
        self.svc._update()
        self.assertTrue(all(path not in self.bus for path in ENERGY_PATHS))

    def test_bms_failure_still_refreshes_history(self):
        self.svc._update()
        self.monitor.set_value(BAT1, "/Dc/0/Voltage", None)
        self.monitor.set_value(SHUNT, ENERGY_PATHS[0], 120.375)
        self.svc._update()
        self.assertEqual(self.bus[ENERGY_PATHS[0]], 120.375)
        if self.publish_limits:
            self.assertEqual(self.bus["/Soc"], 70.0)  # upstream retains the last BMS values
        else:
            self.assertIsNone(self.bus["/Soc"])

    def test_monitor_only_control_paths_remain_absent(self):
        self.svc._update()
        self.assertFalse(any(path.startswith("/Info/Max") for path in self.bus))


class TestPublishModeEnergyHistory(TestDriverEnergyHistory):
    publish_limits = True

    def test_monitor_only_control_paths_remain_absent(self):
        self.svc._update()
        self.assertEqual(self.bus["/Info/MaxChargeVoltage"], 13.8)


if __name__ == "__main__":
    unittest.main()
