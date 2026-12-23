"""Regression tests for the VITAdev capture and frame pacing report."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import vitadev_benchmark as benchmark


class BenchmarkTests(unittest.TestCase):
    def test_sliding_window_can_cross_two_full_seconds(self):
        times = [t * 1_000_000 + offset for t in range(60) for offset in (0, 500_000)]
        times[3] = 1_100_000
        times[4] = 2_400_000
        self.assertEqual(benchmark.worst_second(times, 0), (0, 1_100_001))

    def test_present_results_do_not_imply_display_times(self):
        result = benchmark.diagnostics({"presents": [["1", "1000001003"], ["2", "-1"]]}, 0)
        self.assertIn("1 suboptimal, 1 failed", result[0])
        self.assertIn("unavailable", result[1])

    def test_display_gaps_skip_missing_ids_and_use_display_order(self):
        data = {"display": [["500000", "8"], ["10000", "2"], ["76600", "3"]]}
        result = benchmark.diagnostics(data, 0)
        self.assertIn("66.60 ms", result[1])

    def test_build_header_can_precede_several_game_launches(self):
        log = "Vita3K+ v1.3.8-dev.42 1030842-28832577b\n" + "Booting game\ndriverID: Previous\n" * 10
        with patch.object(benchmark, "adb", return_value=log + "Booting game\nResolution multiplier: 2\n"):
            self.assertEqual(benchmark.details(), ["Build  1.3.8-dev.42 1030842-28832577b", "Resolution multiplier  2"])

    def test_collects_only_the_selected_window_and_known_fields(self):
        def lines(name, *rows):
            return "\n".join([benchmark.HEADERS[name], *rows]) + "\n"

        games = ["0,PCSA00107", "1000000,PCSA00107", "3000000,PCSA00107",
                 "3033333,PCSA00107", "63000000,PCSA00107"]
        frames = iter([lines("frames", *games[:1]), lines("frames", *games[:2]), lines("frames", *games)])
        channels = {
            "present_calls": lines("present_calls", "3000000,1,1,2,3,4000,2,1,1"),
            "display": lines("display", "3030000,1") + "3100000,2",
            "renderer_frames": lines("renderer_frames", "3035000,10,15,12,4,8,4096,6500,500,700"),
        }

        def fake_adb(*args, **kwargs):
            if args[0] == "shell":
                return "Vita3K+ v1.3.8-dev.42 1030842-28832577b\ndriverID: MesaTurnip\nUnrelated log text"
            name = Path(args[-1]).stem
            return next(frames) if name == "frames" else channels.get(name, "")

        with tempfile.TemporaryDirectory() as tmp, patch.object(benchmark, "adb", fake_adb), \
                patch.object(benchmark.shutil, "which", return_value="adb"), patch.object(benchmark.time, "sleep"), \
                patch("builtins.input"), patch("builtins.print"), patch.object(Path, "cwd", return_value=Path(tmp)):
            benchmark.capture(30)
            with zipfile.ZipFile(next(Path(tmp).glob("*.zip"))) as archive:
                report = archive.read("summary.txt").decode()
                self.assertIn("4 evictions", report)
                self.assertIn("Mailbox, surface Rotate90, swapchain Identity", report)
                self.assertIn("4.00 ms", report)
                self.assertIn("MesaTurnip", report)
                self.assertNotIn("Unrelated log text", report)
                self.assertEqual(archive.read("frames.csv").decode(), lines("frames", *games[2:4]))
                self.assertEqual(archive.read("display.csv").decode(), lines("display", "3030000,1"))


if __name__ == "__main__":
    unittest.main()
