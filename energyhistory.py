"""Read cumulative kWh from one already-selected bank-current SmartShunt."""

import logging
import math

import dbus


ENERGY_PATHS = ("/History/ChargedEnergy", "/History/DischargedEnergy")


class SmartShuntEnergyHistory:
    """Keep counter domains separate without offsets, integration or persistence.

    A source is pinned for this process. A decreasing counter suspends publication
    until an operator has checked the reset and restarted the aggregator.
    """

    def __init__(self):
        self.source = None
        self.previous = {}
        self.reset_detected = False
        self.status = None

    @staticmethod
    def _valid_energy(value):
        return isinstance(value, (int, float)) and not isinstance(value, (bool, dbus.Boolean)) and math.isfinite(value) and value >= 0

    def _result(self, status, values=None):
        if status != self.status:
            logging.warning("SmartShunt energy history: %s", status)
            self.status = status
        return values if values is not None else dict.fromkeys(ENERGY_PATHS)

    def read(self, monitor, selected_shunts, battery_shunt_count):
        """Return original values or invalid; never substitute another domain.

        The existing current calculation can combine battery and DC-meter shunts.
        Such a configuration has no single authoritative pair of energy counters.
        """
        if self.reset_detected:
            return self._result("counter decreased; operator review and restart required")
        if battery_shunt_count != 1 or len(selected_shunts) != 1:
            return self._result("bank-current source is not a single battery shunt")
        source_service = selected_shunts[0]
        try:
            if monitor.get_value(source_service, "/Connected") != 1:
                return self._result("source disconnected or unavailable")
            source_instance = monitor.get_value(source_service, "/DeviceInstance")
            source_serial = monitor.get_value(source_service, "/Serial")
            if not isinstance(source_instance, int) or isinstance(source_instance, (bool, dbus.Boolean)) or source_instance < 0:
                return self._result("source identity unavailable")
            if not isinstance(source_serial, str) or not source_serial.strip():
                return self._result("source identity unavailable")
            source_identity = (source_service, source_instance, source_serial)
            if self.source is not None and source_identity != self.source:
                return self._result("source changed; automatic substitution refused")
            if self.source is None:
                self.source = source_identity
            energy_values = {}
            for energy_path in ENERGY_PATHS:
                try:
                    source_value = monitor.get_value(source_service, energy_path)
                except (dbus.DBusException, KeyError):
                    source_value = None
                energy_values[energy_path] = source_value if self._valid_energy(source_value) else None
        except (dbus.DBusException, KeyError):
            return self._result("source unavailable during read")

        for energy_path, source_value in energy_values.items():
            if source_value is not None and energy_path in self.previous and source_value < self.previous[energy_path]:
                self.reset_detected = True
                return self._result("counter decreased; operator review and restart required")
        for energy_path, source_value in energy_values.items():
            if source_value is not None:
                self.previous[energy_path] = source_value
        status = "forwarding source counters" if all(value is not None for value in energy_values.values()) else "counter unavailable"
        return self._result(status, energy_values)
