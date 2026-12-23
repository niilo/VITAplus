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

    def test_gpu_report_uses_complete_frames_and_matches_longest_by_start(self):
        data = {
            "gpu_frames": [["100", "8", "2", "2", "0", "34000"],
                           ["200", "9", "2", "2", "0", "50000"],
                           ["300", "10", "1", "1", "1", ""],
                           ["400", "11", "1", "1", "0", "19000"]],
            "gpu_segments": [["100", "8", "2", "768", "384", "6000"],
                             ["110", "8", "440", "1920", "1088", "27000"],
                             ["200", "9", "12", "480", "272", "45000"],
                             ["300", "10", "6", "480", "272", "60000"],
                             ["400", "11", "5", "960", "544", "19000"]],
            "gpu_phases": [["110", "8", "4", "5", "1", "0", "1", "1000", "24000", "0", "2000"],
                           ["100", "8", "1", "0", "0", "0", "0", "0", "6000", "0", "0"]],
        }
        report = "\n".join(benchmark.gpu_report(data, 30))
        self.assertIn("26.00 ms average", report)
        self.assertIn("0/2 complete frames", report)
        self.assertIn("23.00 ms average", report)
        self.assertIn("33.00 ms, without phase data 19.00 ms", report)
        self.assertIn("1920x1088 in 1/1", report)
        self.assertIn("4.0 passes, 5.0 pipeline changes", report)
        self.assertIn("Rendering in that segment  24.000 ms", report)
        self.assertIn("Surface sync in that segment  2.000 ms", report)
        del data["gpu_phases"]
        report = "\n".join(benchmark.gpu_report(data, 60))
        self.assertIn("2/2 complete frames", report)
        self.assertNotIn("1920x1088", report)

    def test_render_loop_reports_waits_in_the_same_loop(self):
        data = {"render_loop": [["1000", "50", "5000", "3000", "2000"],
                                ["1001000", "215000", "500", "10000", "1500"]]}
        result = "\n".join(benchmark.diagnostics(data, 1000))
        self.assertIn("227.00 ms starting at 1.000 s", result)
        self.assertIn("queue 215.00 ms, sync 0.50 ms, commands 10.00 ms, display 1.50 ms", result)

    def test_invalid_gpu_span_does_not_hide_or_distort_other_frames(self):
        data = {"gpu_frames": [["100", "9", "1", "1", "0", "14660130577482.168"]],
                "gpu_segments": [["100", "9", "340", "1920", "1088", "68815.832"]]}
        self.assertEqual(benchmark.gpu_report(data, 30), ["GPU frames excluded for implausible timestamps  1"])
        data["gpu_frames"].append(["200", "10", "1", "1", "0", "31000"])
        data["gpu_segments"].append(["200", "10", "300", "1920", "1088", "30000"])
        result = "\n".join(benchmark.gpu_report(data, 30))
        self.assertIn("30.00 ms average", result)
        self.assertIn("0/1 complete frames", result)

    def test_slow_operations_match_command_batch_and_do_not_sum_nested_work(self):
        data = {
            "render_loop": [["101000", "5000", "10000", "180000", "1000"],
                            ["301000", "250000", "0", "10000", "500"]],
            "render_cpu": [["301000", "8000"], ["101000", "46000"]],
            "slow_operations": [["152000", "pipeline_wait", "130000"], ["151000", "draw", "135000"],
                                ["120000", "draw", "3000"], ["296000", "texture", "5000"]],
        }
        result = benchmark.stall_report(data, 1000)
        self.assertIn("180.00 ms at 0.100 s", result[0])
        self.assertIn("195.00 ms elapsed, 46.00 ms of render thread CPU time", result[1])
        self.assertIn("draw 135.00 ms, pipeline wait 130.00 ms", result[2])
        self.assertNotIn("texture", result[2])
        self.assertIn("Operations lasting at least 2 ms (draw)  2 recorded", "\n".join(result))
        self.assertEqual(benchmark.stall_report({}, 0), [])

    def test_reports_skipped_scans_without_any_remaining_scans(self):
        data = {"index_skips": [["100", "7", "4096", "8192"], ["200", "3", "262144", "1048576"]]}
        result = "\n".join(benchmark.diagnostics(data, 0))
        self.assertIn("Guest index scans avoided  10 draws, 266240 indices, 1.0 MiB", result)

    def test_replay_copy_report_separates_live_targets_and_snapshots(self):
        rows = [["123", "8", "768", "1024", "10", "2", "20"],
                ["234", "16", "768", "1024", "9", "3", "20"],
                ["334", "16", "960", "544", "8", "0", "0"]]
        result = benchmark.replay_copy_report(rows)
        self.assertEqual(len(result), 2)
        self.assertIn("768x1024 across 2 sampled segments", result[0])
        self.assertIn("19 live copies, 5 snapshot copies, 40 snapshot copies avoided", result[0])
        self.assertIn("8 live copies, 0 snapshot copies, 0 snapshot copies avoided", result[1])

    def test_restart_counts_group_by_framebuffer_and_keep_single_pass_samples(self):
        rows = [r.split(",") for r in (
            "100,7,768,1024,44,0,9,10,20,7,5,1,0,3",
            "110,7,1920,1088,1,7,0,0,0,0,0,0,0,1",
            "200,8,768,1024,1,0,3,0,0,0,0,0,0,0")]
        report = "\n".join(benchmark.render_pass_report(rows))
        self.assertIn("12 barriers skipped with rasterization order, 7 explicit barriers", report)
        self.assertIn("repacked vertex streams across those segments  4", report)
        self.assertIn("768x1024  22.50 per segment across 2 samples, 43 total restarts", report)
        self.assertIn("target copies 10, other copies 20, macroblocks 7, tile replay 5, interlock 1", report)
        self.assertNotIn("1920x1088", report)
        self.assertEqual(benchmark.render_pass_report([]), [])

    def test_guest_scan_totals_cover_immediate_and_deferred_recordings(self):
        rows = [["123", "0", "7", "4096", "8192", "6", "1500000"],
                ["234", "1", "3", "262144", "1048576", "3", "2000000"]]
        report = "\n".join(benchmark.index_scan_report(rows))
        self.assertIn("10 total, 3 in deferred lists, 9 with snapshots disabled", report)
        self.assertIn("266240 indices, 1.0 MiB", report)
        self.assertIn("3.50 ms total, 2.00 ms maximum", report)
        self.assertEqual(benchmark.index_scan_report([]), [])

    def test_counter_validation_rejects_impossible_totals(self):
        for channel, row in (("render_passes", "100,7,768,1024,44,0,9,10,20,7,5,0,0,3"),
                             ("index_skips", "100,2,1,2"),
                             ("index_skips", "100,1,3,7"),
                             ("slow_operations", "100,unknown,16000"),
                             ("slow_operations", "100,draw,100"),
                             ("render_cpu", "100,-1"),
                             ("replay_copies", "100,1,768,1024,1,-1,0"),
                             ("index_scans", "100,0,3,15,30,4,500")):
            with patch.object(benchmark, "adb", return_value=benchmark.HEADERS[channel] + "\n" + row + "\n"):
                with self.assertRaisesRegex(RuntimeError, channel):
                    benchmark.read_rows(channel)

    def test_guest_scene_gaps_exclude_overlaps_and_leading_partial_time(self):
        scenes = [["206000", "1000", "0", "0", "0"],
                  ["230000", "100", "0", "0", "0"],
                  ["200000", "10000", "1000", "2000", "500"]]
        result = "\n".join(benchmark.guest_scene_report(scenes, 0))
        self.assertIn("13.50 ms starting at 0.200 s", result)
        self.assertIn("vertex snapshot 2.00 ms, submit 0.50 ms", result)
        self.assertIn("gap between guest scenes  16.50 ms", result)
        self.assertEqual(benchmark.guest_scene_report([], 0), [])

    def test_upload_details_match_the_same_frame_and_time(self):
        frames = [["1000", "10", "0", "0", "0", "4", "10", "34000", "0", "0"],
                  ["3000", "11", "0", "0", "0", "1", "10", "20", "0", "0"]]
        rows = [["3000", "11", "3", "0", "0", "0", "0", "0", "0", "20"],
                ["1000", "10", "1", "2", "1", "1", "21000", "500", "3500", "2000"]]
        result = "\n".join(benchmark.upload_report(rows, frames))
        self.assertIn("earlier buffer reuses 4, allocations 2, waits 1, flushes 1", result)
        self.assertIn("staging wait 21.00 ms, buffer allocation 0.50 ms", result)
        self.assertIn("image creation 3.50 ms, texture layout conversion 2.00 ms", result)
        rows[1][0] = "999"
        self.assertEqual(len(benchmark.upload_report(rows, frames)), 1)
        self.assertEqual(benchmark.upload_report([], frames), [])

    def test_gpu_counters_keep_valid_fields_and_ignore_unrelated_output(self):
        values = ["99 %,800000000,900000000,0", "107%,700000000,unrelated text,1", ",,,"]
        with patch.object(benchmark, "adb", side_effect=values), patch.object(benchmark.time, "sleep"):
            samples = benchmark.sample_gpu()
        self.assertEqual([row[1:] for row in samples], [["99", "800000000", "900000000", "0"],
                                                       ["", "700000000", "", "1"]])
        report = "\n".join(benchmark.gpu_sample_report(samples))
        self.assertIn("99.0% average", report)
        self.assertIn("700 to 800 MHz", report)
        self.assertIn("throttling flag set  1/2", report)

    def test_partial_gpu_phase_line_is_ignored_and_invalid_fields_fail(self):
        header = benchmark.HEADERS["gpu_phases"] + "\n"
        with patch.object(benchmark, "adb", return_value=header + "200,8,2,2,"):
            self.assertEqual(benchmark.read_rows("gpu_phases"), [])
        with patch.object(benchmark, "adb", return_value=header + "200,8,2,2,0,1,1,2.1,,0.0,1.0\n"):
            with self.assertRaisesRegex(RuntimeError, "gpu_phases"):
                benchmark.read_rows("gpu_phases")

    def test_no_gpu_access_still_waits_for_the_capture(self):
        with patch.object(benchmark, "adb", return_value=",,,"), patch.object(benchmark.time, "sleep") as sleep, \
                patch.object(benchmark.time, "monotonic", side_effect=[0, 0, 2, 2]):
            self.assertEqual(benchmark.sample_gpu(), [])
        self.assertEqual(sum(call.args[0] for call in sleep.call_args_list), benchmark.SECONDS + 4)
        self.assertIn("unavailable", benchmark.gpu_sample_report([])[0])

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
            "gpu_phases": lines("gpu_phases", "3010000,8,2,20,1,1,0,50.2,11234.0,12.0,1.3"),
            "render_loop": lines("render_loop", "3010000,900,20,10000,500"),
            "render_cpu": lines("render_cpu", "3010000,5000"),
            "slow_operations": lines("slow_operations", "3011000,pipeline_compile,8000"),
            "index_skips": lines("index_skips", "3020000,4,1000,2000"),
            "replay_copies": lines("replay_copies", "3010000,8,768,1024,2,1,3"),
            "guest_scenes": lines("guest_scenes", "3020000,300,200,100,10"),
            "index_scans": lines("index_scans", "3020000,0,7,4096,8192,6,150000"),
            "render_passes": lines("render_passes", "3010000,8,768,1024,2,1,0,0,1,0,0,0,0,1"),
            "texture_uploads": lines("texture_uploads", "3035000,10,2,1,1,0,500,700,400,300"),
        }

        def fake_adb(*args, **kwargs):
            if args[0] == "shell" and "gpu_busy_percentage" in args[1]:
                return "97%,820000000,900000000,0"
            if args[0] == "shell":
                return ("Vita3K+ v1.3.8-dev.42 1030842-28832577b\ndriverID: MesaTurnip\n"
                        "renderer flags: support_rasterized_order_access=true\nUnrelated log text")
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
                self.assertIn("97.0% average", report)
                self.assertIn("render_loop.csv", archive.namelist())
                for channel in ("render_cpu", "slow_operations", "index_skips", "replay_copies"):
                    self.assertIn(channel + ".csv", archive.namelist())
                self.assertIn("pipeline compile 8.00 ms", report)
                self.assertIn("5.00 ms of render thread CPU time", report)
                self.assertIn("Guest index scans avoided  4 draws", report)
                self.assertIn("3 snapshot copies avoided", report)
                self.assertIn("gpu_phases.csv", archive.namelist())
                self.assertIn("guest_scenes.csv", archive.namelist())
                self.assertIn("index_scans.csv", archive.namelist())
                self.assertIn("render_passes.csv", archive.namelist())
                self.assertIn("Rasterization order access  true", report)
                self.assertIn("7 total, 0 in deferred lists", report)
                self.assertIn("Render passes at 768x1024", report)
                self.assertIn("texture_uploads.csv", archive.namelist())
                self.assertIn("Longest guest scene  0.61 ms", report)
                self.assertIn("staging wait 0.50 ms", report)
                self.assertIn(",97,820000000,900000000,0", archive.read("gpu_samples.csv").decode())
                self.assertNotIn("Unrelated log text", report)
                self.assertEqual(archive.read("frames.csv").decode(), lines("frames", *games[2:4]))
                self.assertEqual(archive.read("display.csv").decode(), lines("display", "3030000,1"))


if __name__ == "__main__":
    unittest.main()
