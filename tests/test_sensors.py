"""gputaskman --sensors: raw temperature-source capture for bug reports (hardware-independent)."""
from __future__ import annotations

import os
import tempfile
import unittest
from types import SimpleNamespace

from gputaskman.dxgi import Adapter
from gputaskman.sensors import amdsmi_temps, cpu_hwmons, report
from gputaskman.telemetry import DeviceTelemetry


def write(path, text):
    with open(path, "w") as f:
        f.write(text)


def make_hwmon(root, name, files):
    os.makedirs(root)
    write(os.path.join(root, "name"), name)
    for file, text in files.items():
        if text is None:
            os.makedirs(os.path.join(root, file))  # unreadable as a file: stands in for a sysfs read error
        else:
            write(os.path.join(root, file), text)


class SensorsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_hwmon_capture_keeps_values_and_read_errors(self):
        device = os.path.join(self.tmp.name, "device")
        make_hwmon(os.path.join(device, "hwmon", "hwmon3"), "amdgpu",
                   {"temp1_label": "edge", "temp1_input": None, "power1_average": "5000000"})
        card = SimpleNamespace(sysfs=device, device_id=0x1681, integrated=True)
        collector = SimpleNamespace(
            adapter=Adapter(1, "AMD Radeon Graphics", 0x1002, 512 << 20, 0, False), drm_card=card,
            backend="drm", amdsmi=None, adl=None,
            sample=lambda: SimpleNamespace(nv=DeviceTelemetry(index=0, source="AMD sysfs"),
                                           driver="amdgpu", counter_status=""))
        out = report(collector)
        self.assertIsNone(out["shown"]["temp"])  # unknown stays null, never 0
        self.assertEqual(out["gpu"]["device_id"], "0x1681")
        hwmon = out["sources"]["drm_hwmon"][0]
        self.assertEqual(hwmon["name"], "amdgpu")
        self.assertEqual(hwmon["files"]["temp1_label"], "edge")
        self.assertIn("error", hwmon["files"]["temp1_input"])
        self.assertNotIn("power1_average", hwmon["files"])

    def test_cpu_capture_lists_only_cpu_sensors(self):
        make_hwmon(os.path.join(self.tmp.name, "hwmon0"), "k10temp", {"temp1_label": "Tctl", "temp1_input": "61000"})
        make_hwmon(os.path.join(self.tmp.name, "hwmon1"), "nvme", {"temp1_input": "40000"})
        found = cpu_hwmons(self.tmp.name)
        self.assertEqual([h["name"] for h in found], ["k10temp"])
        self.assertEqual(found[0]["files"], {"temp1_label": "Tctl", "temp1_input": "61000"})

    def test_amdsmi_capture_records_each_value_or_error(self):
        def metric(handle, sensor, which):
            if which == 2:
                raise RuntimeError("not supported")
            return 0

        api = SimpleNamespace(AmdSmiTemperatureType=SimpleNamespace(EDGE=1),
                              AmdSmiTemperatureMetric=SimpleNamespace(CURRENT=1, CRITICAL=2),
                              amdsmi_get_temp_metric=metric)
        out = amdsmi_temps(SimpleNamespace(api=api, handle="gpu"))
        self.assertEqual(out["readings"]["EDGE.CURRENT"], "0")
        self.assertEqual(out["readings"]["EDGE.CRITICAL"], {"error": "RuntimeError: not supported"})
        self.assertNotIn("HOTSPOT.CURRENT", out["readings"])  # absent from this wrapper's enum

    def test_adl_capture_dumps_supported_pmlog_sensors_and_overdrive_edge(self):
        from gputaskman.sensors import adl_temps

        def pmlog(context, index, metrics):
            metrics._obj.sensors[8].supported, metrics._obj.sensors[8].value = 1, 52
            return 0

        def caps(context, index, supported, enabled, version):
            supported._obj.value, version._obj.value = 1, 7
            return 0

        def edge(context, index, kind, temp):
            temp._obj.value = -1  # ADL's unsupported-sensor value, recorded raw
            return 0

        exports = {"ADL2_New_QueryPMLogData_Get": pmlog, "ADL2_Overdrive_Caps": caps,
                   "ADL2_OverdriveN_Temperature_Get": edge}
        adl = SimpleNamespace(index=0, context=None, _optional=lambda name, argtypes: exports.get(name))
        out = adl_temps(adl)
        self.assertEqual(out["pmlog"], {"status": 0, "supported": {"8": 52}})
        self.assertEqual(out["overdrive_n"]["version"], 7)
        self.assertEqual(out["overdrive_n"]["edge_millidegrees"], -1)

    def test_amd_sources_only_for_amd_and_integrated_unknown_off_drm(self):
        collector = SimpleNamespace(
            adapter=Adapter(1, "NVIDIA", 0x10de, 8 << 30, 0, False), drm_card=None, backend="wddm",
            amdsmi=SimpleNamespace(), adl=SimpleNamespace(),
            sample=lambda: SimpleNamespace(nv=DeviceTelemetry(index=0, temp=40, source="NVML"),
                                           driver="", counter_status=""))
        out = report(collector)
        self.assertNotIn("amdsmi", out["sources"])
        self.assertNotIn("adl", out["sources"])
        self.assertIsNone(out["gpu"]["integrated"])
        self.assertEqual(out["shown"]["temp"], 40)


if __name__ == "__main__":
    unittest.main()
