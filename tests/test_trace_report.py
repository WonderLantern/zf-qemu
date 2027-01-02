"""Unit tests for tools/trace_report.py using a synthetic trace (no QEMU)."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("trace_report", ROOT / "tools" / "trace_report.py")
trace_report = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(trace_report)

SAMPLE = "\n".join([
    "memory_region_ops_read cpu 0 mr 0x7f addr 0x15481214 value 0x0 size 4 name 'z63-disp'",
    "memory_region_ops_read cpu 0 mr 0x7f addr 0x15481214 value 0x0 size 4 name 'z63-disp'",
    "memory_region_ops_read cpu 0 mr 0x7f addr 0x15481214 value 0x0 size 4 name 'z63-disp'",
    "memory_region_ops_read cpu 0 mr 0x7f addr 0x15481214 value 0x0 size 4 name 'z63-disp'",
    "memory_region_ops_read cpu 0 mr 0x7f addr 0x15481214 value 0x0 size 4 name 'z63-disp'",
    "memory_region_ops_read cpu 0 mr 0x7f addr 0x15481214 value 0x0 size 4 name 'z63-disp'",
    "memory_region_ops_read cpu 0 mr 0x7f addr 0x15481214 value 0x0 size 4 name 'z63-disp'",
    "memory_region_ops_read cpu 0 mr 0x7f addr 0x15481214 value 0x0 size 4 name 'z63-disp'",
    "memory_region_ops_read cpu 0 mr 0x7f addr 0x150c0064 value 0x1 size 4 name 'z63-video'",
    "memory_region_ops_read cpu 0 mr 0x7f addr 0x150c0064 value 0x2 size 4 name 'z63-video'",
    "memory_region_ops_read cpu 0 mr 0x7f addr 0x150c0064 value 0x3 size 4 name 'z63-video'",
    "memory_region_ops_write cpu 0 mr 0x7f addr 0x15481200 value 0x3 size 4 name 'z63-disp'",
]) + "\n"


class TraceReportTests(unittest.TestCase):
    def test_counts_and_stuck_candidates(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trace.log"
            path.write_text(SAMPLE, encoding="utf-8")
            report = trace_report.analyze(path)
        self.assertEqual(report["accesses"], 12)
        self.assertEqual(report["regions"], [{"region": "z63-disp", "accesses": 9},
                                             {"region": "z63-video", "accesses": 3}])
        self.assertEqual(report["stuck_candidates"],
                         [{"region": "z63-disp", "addr": "0x15481214", "reads": 8, "value": "0x0"}])
        self.assertEqual(report["most_written"],
                         [{"region": "z63-disp", "addr": "0x15481200", "writes": 1}])

    def test_no_matching_lines_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trace.log"
            path.write_text("something else\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                trace_report.analyze(path)


if __name__ == "__main__":
    unittest.main()
