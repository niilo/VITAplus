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
        self.assertTrue(any("66.60 ms" in row and "consecutive" in row for row in result))
        self.assertTrue(any("longest 423.40 ms" in row for row in result))

    def test_30_presents_and_15_display_times_per_second(self):
        data = {
            "presents": [[str(i * 1_000_000 // 30), "0"] for i in range(1800)],
            "display": [[str(i * 1_000_000 // 15), str(i * 2)] for i in range(1, 901)],
            "display_queries": [["1", "4", "4", "2", "0"], ["2", "8", "4", "3", "1"]],
        }
        data["display"].append(data["display"][-1])
        summary = "\n".join(benchmark.diagnostics(data, 0))
        self.assertIn("900 distinct, 15.00 per second", summary)
        self.assertIn("median 66.67 ms", summary)
        self.assertIn("8 records, 3 invalid, 1 incomplete", summary)

    def test_check_limits_reads_game_mode_and_keeps_unrelated_output_private(self):
        values = ["current mode: PERFORMANCE, available game modes: [STANDARD,PERFORMANCE]",
                  "[Game Mode:2,Scaling:1.0,Use Angle:false,Fps:30,Loading Boost Duration:0]",
                  "mode=2,fps=60:mode=3,fps=15,other=unrelated", "0"]
        with patch.object(benchmark, "adb", side_effect=values) as adb:
            result = "\n".join(benchmark.check_limits())
        self.assertIn("performance limit (current mode)  30 FPS", result)
        self.assertIn("battery limit  15 FPS", result)
        self.assertIn("battery saver  off", result)
        self.assertNotIn("unrelated", result)
        self.assertEqual([call.args[1] for call in adb.call_args_list], [
            "cmd game list-modes " + benchmark.PACKAGE, "cmd game list-configs " + benchmark.PACKAGE,
            "device_config get game_overlay " + benchmark.PACKAGE, "settings get global low_power"])

    def test_check_limits_older_android_without_game_commands(self):
        with patch.object(benchmark, "adb", side_effect=["", "", "mode=2,fps=0:mode=3,fps=30", "1"]):
            report = "\n".join(benchmark.check_limits())
        self.assertIn("performance limit  no override", report)
        self.assertIn("battery limit  30 FPS", report)
        self.assertNotIn("(current mode)", report)
        self.assertIn("battery saver  on", report)

    def test_unavailable_configuration_does_not_claim_there_is_no_cap(self):
        with patch.object(benchmark, "adb", return_value=""):
            self.assertIn("configuration unavailable", "\n".join(benchmark.check_limits()))
        with patch.object(benchmark, "adb", side_effect=["", "", "null", "0"]):
            self.assertIn("no Game Mode FPS configuration", "\n".join(benchmark.check_limits()))

    def test_limits_only_skips_gameplay_and_does_not_pull_any_files(self):
        with patch.object(benchmark, "adb", return_value="") as adb, \
                patch.object(benchmark.shutil, "which", return_value="adb"), patch("builtins.print"):
            benchmark.capture(30, limits_only=True)
        self.assertTrue(all(call.args[0] in ("get-state", "shell") for call in adb.call_args_list))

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
