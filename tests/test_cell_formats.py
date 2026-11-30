# -*- coding: utf-8 -*-
"""Regression tests for the cell voltage formats of dbus-serialbattery (BATTERY_CELL_DATA_FORMAT 1 and 2).

Format 1: /Voltages/Sum, /Voltages/Cell<n>. Format 2: /Cell/Sum, /Cell/<n>/Volts (as published by the Humsienk
batteries of the reference installation). The format is detected per battery service. Reuses the fixtures of
test_monitor_only. Run with: python -m unittest discover -s tests
"""

import unittest

from test_monitor_only import BAT1, BAT2, LIMIT_PATHS, AggregateTestCase, battery_values

FORMAT_1_CELLS = {"B1": (3.321, 3.322, 3.323, 3.324), "B2": (3.301, 3.302, 3.303, 3.304)}
FORMAT_2_CELLS = {"B1": (3.311, 3.312, 3.313, 3.310), "B2": (3.309, 3.326, 3.318, 3.306)}


def format_1_values(name, voltage, current, soc, publish_limits):
    values = battery_values(name, voltage, current, soc, 314, publish_limits)
    for cell_number, cell_voltage in enumerate(FORMAT_1_CELLS[name], start=1):
        values["/Voltages/Cell%d" % cell_number] = cell_voltage
    return values


def format_2_values(name, voltage, current, soc, publish_limits):
    """Same battery published with BATTERY_CELL_DATA_FORMAT = 2: no /Voltages paths at all."""
    values = {path: value for path, value in battery_values(name, voltage, current, soc, 314, publish_limits).items()
              if not path.startswith("/Voltages/")}
    values["/Cell/Sum"] = voltage
    values["/Cell/Diff"] = 0.02
    for cell_number, cell_voltage in enumerate(FORMAT_2_CELLS[name], start=1):
        values["/Cell/%d/Volts" % cell_number] = cell_voltage
    return values


BATTERY_SETUP = {"B1": (BAT1, 13.30, 4.0, 80), "B2": (BAT2, 13.20, 5.0, 60)}


class CellFormatTestCase(AggregateTestCase):
    publish_limits = False
    battery_formats = {"B1": 1, "B2": 1}

    def setUp(self):
        super().setUp()
        for battery_name, cell_format in self.battery_formats.items():
            self.install_battery(battery_name, cell_format)

    def install_battery(self, battery_name, cell_format):
        service, voltage, current, soc = BATTERY_SETUP[battery_name]
        self.monitor.remove_service(service)
        builder = format_1_values if cell_format == 1 else format_2_values
        self.monitor.set_service(service, builder(battery_name, voltage, current, soc, self.publish_limits))

    def expected_cells(self, battery_name):
        cell_format = self.battery_formats[battery_name]
        return (FORMAT_1_CELLS if cell_format == 1 else FORMAT_2_CELLS)[battery_name]

    def assert_cells_published(self):
        for battery_name in ("B1", "B2"):
            for cell_number, expected_voltage in enumerate(self.expected_cells(battery_name), start=1):
                self.assertEqual(self.bus["/Voltages/%s_Cell%d" % (battery_name, cell_number)], expected_voltage,
                                 "%s cell %d" % (battery_name, cell_number))

    def assert_bank_valid(self):
        self.assertEqual(self.svc._readTrials, 1)
        self.assertTrue(self.svc._bank_data_valid)
        self.assertEqual(self.bus["/InstalledCapacity"], 628)
        self.assertAlmostEqual(self.bus["/Soc"], 70.0)
        self.assertAlmostEqual(self.bus["/Voltages/Sum"], (13.30 + 13.20) / 2)
        self.assertEqual(self.bus["/Dc/0/Current"], 10.0)
        self.assertEqual(self.bus["/Alarms/BmsCable"], 0)
        for path in LIMIT_PATHS:
            self.assertNotIn(path, self.bus)


class TestTwoFormat1Batteries(CellFormatTestCase):
    battery_formats = {"B1": 1, "B2": 1}

    def test_cells_and_sum(self):
        self.assertTrue(self.svc._update())
        self.assert_bank_valid()
        self.assert_cells_published()

    def test_format_1_detection(self):
        self.assertIs(self.svc._battery_cell_data_format(BAT1), self.driver.CELL_DATA_FORMAT_VOLTAGES)


class TestTwoFormat2Batteries(CellFormatTestCase):
    battery_formats = {"B1": 2, "B2": 2}

    def test_cells_and_sum(self):
        self.assertTrue(self.svc._update())
        self.assert_bank_valid()
        self.assert_cells_published()

    def test_format_2_detection(self):
        self.assertIs(self.svc._battery_cell_data_format(BAT2), self.driver.CELL_DATA_FORMAT_CELL)

    def test_cell_temporarily_unavailable_is_invalid_not_stale(self):
        self.assertTrue(self.svc._update())
        self.monitor.set_value(BAT2, "/Cell/2/Volts", None)
        self.assertTrue(self.svc._update())
        self.assertIsNone(self.bus["/Voltages/B2_Cell2"])
        self.assertEqual(self.bus["/Voltages/B2_Cell1"], FORMAT_2_CELLS["B2"][0])
        # still format 2: no fallback to a /Voltages path
        self.assertIs(self.svc._battery_cell_data_format(BAT2), self.driver.CELL_DATA_FORMAT_CELL)
        self.monitor.set_value(BAT2, "/Cell/2/Volts", 3.327)
        self.assertTrue(self.svc._update())
        self.assertEqual(self.bus["/Voltages/B2_Cell2"], 3.327)

    def test_missing_cell_path_is_invalid(self):
        self.monitor.remove_service(BAT2)
        values = format_2_values("B2", 13.20, 5.0, 60, False)
        del values["/Cell/4/Volts"]
        self.monitor.set_service(BAT2, values)
        self.assertTrue(self.svc._update())
        self.assertIsNone(self.bus["/Voltages/B2_Cell4"])
        self.assertEqual(self.bus["/Voltages/B2_Cell3"], FORMAT_2_CELLS["B2"][2])

    def test_sum_temporarily_unavailable_uses_read_trials_and_invalidates_bank(self):
        self.assertTrue(self.svc._update())
        self.monitor.set_value(BAT1, "/Cell/Sum", None)
        self.assertTrue(self.svc._update())
        self.assertEqual(self.svc._readTrials, 2)
        self.assertIsNone(self.bus["/Soc"])
        self.assertEqual(self.bus["/Alarms/BmsCable"], 2)
        self.monitor.set_value(BAT1, "/Cell/Sum", 13.30)
        self.assertTrue(self.svc._update())
        self.assert_bank_valid()

    def test_communication_loss_and_recovery(self):
        self.assertTrue(self.svc._update())
        self.monitor.remove_service(BAT2)
        self.assertTrue(self.svc._update())
        self.assertIsNone(self.bus["/Soc"])
        self.assertIsNone(self.bus["/Voltages/B2_Cell1"])
        self.assertEqual(self.bus["/Alarms/BmsCable"], 2)
        self.install_battery("B2", 2)
        self.assertTrue(self.svc._update())
        self.assert_bank_valid()
        self.assert_cells_published()

    def test_default_mode_with_limits_also_reads_format_2(self):
        self.settings.PUBLISH_CHARGE_CONTROL_LIMITS = True
        self.publish_limits = True
        for battery_name in ("B1", "B2"):
            self.install_battery(battery_name, 2)
        self.assertTrue(self.svc._update())
        self.assertEqual(self.svc._readTrials, 1)
        self.assertEqual(self.bus["/Info/MaxChargeVoltage"], 13.8)
        self.assert_cells_published()


class TestMixedFormats(CellFormatTestCase):
    battery_formats = {"B1": 1, "B2": 2}

    def test_each_battery_read_in_its_own_format(self):
        self.assertTrue(self.svc._update())
        self.assert_bank_valid()
        self.assert_cells_published()

    def test_service_reconnecting_with_other_format_uses_only_new_format(self):
        self.assertTrue(self.svc._update())
        self.battery_formats = {"B1": 2, "B2": 1}
        self.install_battery("B1", 2)
        self.install_battery("B2", 1)
        self.assertTrue(self.svc._update())
        self.assert_bank_valid()
        self.assert_cells_published()


class TestFormatSafety(CellFormatTestCase):
    battery_formats = {"B1": 1, "B2": 2}

    def test_both_formats_present_reads_only_format_1(self):
        for cell_number in range(1, 5):
            self.monitor.set_value(BAT1, "/Cell/%d/Volts" % cell_number, 9.99)
        self.monitor.set_value(BAT1, "/Cell/Sum", 99.9)
        self.assertTrue(self.svc._update())
        self.assertEqual(self.bus["/Voltages/B1_Cell1"], FORMAT_1_CELLS["B1"][0])
        self.assertAlmostEqual(self.bus["/Voltages/Sum"], (13.30 + 13.20) / 2)

    def test_no_sum_path_in_either_format_is_rejected(self):
        self.monitor.remove_service(BAT2)
        values = format_2_values("B2", 13.20, 5.0, 60, False)
        del values["/Cell/Sum"]
        self.monitor.set_service(BAT2, values)
        self.assertIsNone(self.svc._battery_cell_data_format(BAT2))
        self.assertTrue(self.svc._update())
        self.assertEqual(self.svc._readTrials, 2)
        self.assertIsNone(self.bus["/Voltages/B2_Cell1"])
        self.assertEqual(self.bus["/Alarms/BmsCable"], 2)

    def test_format_1_sum_invalid_does_not_fall_back_to_format_2(self):
        for cell_number in range(1, 5):
            self.monitor.set_value(BAT1, "/Cell/%d/Volts" % cell_number, 3.3)
        self.monitor.set_value(BAT1, "/Cell/Sum", 13.30)
        self.monitor.set_value(BAT1, "/Voltages/Sum", None)
        self.assertTrue(self.svc._update())
        self.assertEqual(self.svc._readTrials, 2)
        self.assertEqual(self.bus["/Alarms/BmsCable"], 2)


if __name__ == "__main__":
    unittest.main()
