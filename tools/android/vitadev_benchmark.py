#!/usr/bin/env python3
"""Measure 60 seconds of VITAdev gameplay over USB. Requires Python 3 and adb."""

import argparse
from bisect import bisect_left
from collections import defaultdict
import csv
import io
import math
import re
import shutil
from statistics import mean, median
import subprocess
import sys
import time
import zipfile
from datetime import datetime
from pathlib import Path


PACKAGE = "org.vita3k.emulator.debug"
ROOT = f"/sdcard/Android/data/{PACKAGE}/files"
SECONDS = 60
US = 1_000_000
HEADERS = {
    "frames": "steady_us,title_id",
    "presents": "steady_us,result",
    "scenes": "steady_us,draws,record_us",
    "gpu_frames": "steady_us,frame,segments,measured,skipped,gpu_span_us",
    "gpu_segments": "steady_us,frame,draws,width,height,gpu_us",
    "gpu_phases": "steady_us,frame,passes,pipeline_changes,feedback_barriers,visibility_ranges,surface_sync,setup_us,render_us,visibility_us,surface_sync_us",
    "render_loop": "steady_us,queue_us,sync_us,commands_us,display_us",
    "render_cpu": "steady_us,batch_cpu_us",
    "slow_operations": "steady_us,operation,elapsed_us",
    "guest_scenes": "steady_us,build_us,finish_us,snapshot_us,submit_us",
    "index_scans": "steady_us,deferred,scans,indices,bytes,snapshots_off,scan_ns",
    "index_skips": "steady_us,skipped,indices,bytes",
    "replay_copies": "steady_us,frame,width,height,live,snapshot,reused",
    "render_passes": "steady_us,frame,width,height,passes,feedback_barriers,ordered_fetches,target_copies,other_copies,macroblocks,replays,interlocks,other_restarts,repack_draws",
    "texture_uploads": "steady_us,frame,tail_reuses,allocations,waits,flushes,wait_us,allocation_us,image_us,layout_us",
    "present_calls": "steady_us,present_id,acquire_us,image_wait_us,submit_us,present_us,surface_transform,pre_transform,present_mode",
    "display": "steady_us,present_id",
    "display_queries": "steady_us,present_id,returned,valid,incomplete",
    "renderer_frames": "steady_us,frame,lookups,misses,evictions,uploads,source_bytes,upload_us,fence_wait_us,boundary_us",
}
GPU_SAMPLE_HEADER = "elapsed_ms,gpu_busy_pct,gpuclk_hz,max_gpuclk_hz,throttling"
SLOW_OPERATIONS = {
    "draw", "texture", "pipeline_wait", "pipeline_probe", "pipeline_compile", "queue_submit",
    "surface_sync", "vertex_wait", "texture_config", "texture_upload", "texture_protect", "texture_finish",
}


def adb(*args, optional=False, timeout=30):
    p = subprocess.run(["adb", *args], stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=timeout)
    if p.returncode:
        if optional:
            return ""
        raise RuntimeError("ADB failed. Check the USB cable and run adb devices. "
                           "Authorize one device or set ANDROID_SERIAL.")
    return p.stdout.decode("utf-8", errors="replace")


def read_rows(name):
    text = adb("exec-out", "cat", ROOT + "/perf/" + name + ".csv",
               optional=name != "frames")
    # The logger may be writing its last line during a read.
    lines = text[:text.rfind("\n") + 1].splitlines()
    if not lines or lines[0] != HEADERS[name]:
        if name == "frames":
            raise RuntimeError("No frame log. Enable Performance Log before launching the game.")
        return []
    rows = list(csv.reader(lines[1:]))
    width = len(HEADERS[name].split(","))
    for row in rows:
        if len(row) != width or not row[0].isdigit():
            raise RuntimeError("Incomplete data in " + name + ".csv. Try the run again.")
        if name == "frames":
            if not re.fullmatch(r"[A-Za-z0-9._-]{1,24}", row[1]):
                raise RuntimeError("Unexpected game ID.")
        elif name == "slow_operations":
            if row[1] not in SLOW_OPERATIONS or not row[2].isdigit() or int(row[2]) < 2000:
                raise RuntimeError("Unexpected value in slow_operations.csv.")
        elif name in {"present_calls", "display", "display_queries", "renderer_frames", "render_loop",
                      "render_cpu", "replay_copies", "index_skips",
                      "guest_scenes", "texture_uploads", "index_scans", "render_passes"}:
            if not all(v.isdigit() for v in row[1:]):
                raise RuntimeError("Unexpected value in " + name + ".csv.")
            if name == "render_passes" and sum(map(int, row[7:13])) != max(0, int(row[4]) - 1):
                raise RuntimeError("Inconsistent restart counts in render_passes.csv.")
            if name == "index_scans" and (row[1] not in ("0", "1") or int(row[5]) > int(row[2])):
                raise RuntimeError("Inconsistent counts in index_scans.csv.")
            if name == "index_skips":
                skipped, indices, size = map(int, row[1:])
                if not 0 < skipped <= indices or not 2 * indices <= size <= 4 * indices or size % 2:
                    raise RuntimeError("Inconsistent counts in index_skips.csv.")
        elif name == "gpu_phases":
            if not all(v.isdigit() for v in row[1:7]) or not all(re.fullmatch(r"\d+(?:\.\d+)?", v) for v in row[7:]):
                raise RuntimeError("Unexpected value in gpu_phases.csv.")
        elif any(not re.fullmatch(r"-?\d+(?:\.\d+)?", v) for v in row[1:] if v):
            raise RuntimeError("Unexpected value in " + name + ".csv.")
    if name == "frames" and not rows:
        raise RuntimeError("No frames yet. Start the game and wait for gameplay.")
    return rows


def sample_gpu():
    """Read optional Adreno counters over USB during the existing capture window."""
    command = ('kg=/sys/class/kgsl/kgsl-3d0; '
               'echo "$(cat $kg/gpu_busy_percentage 2>/dev/null),$(cat $kg/gpuclk 2>/dev/null),'
               '$(cat $kg/max_gpuclk 2>/dev/null),$(cat $kg/throttling 2>/dev/null)"')
    # The host clock schedules the samples. Do not equate it with the device's
    # steady clock or attribute a sample to an individual frame.
    start = time.monotonic() + 2
    samples = []
    for second in range(SECONDS):
        delay = start + second - time.monotonic()
        if delay < -1:
            continue
        time.sleep(max(0, delay))
        elapsed_ms = round((time.monotonic() - start) * 1000)
        try:
            text = adb("shell", command, optional=True, timeout=2).strip()
        except subprocess.TimeoutExpired:
            break
        values = text.split(",")
        if len(values) != 4:
            break
        values[0] = values[0].rstrip("% ").strip()
        values = [v if re.fullmatch(r"[0-9]{1,12}", v) else "" for v in values]
        if values[0] and int(values[0]) > 100:
            values[0] = ""
        if not any(values):
            break
        samples.append([str(elapsed_ms), *values])
    time.sleep(max(0, start + SECONDS + 2 - time.monotonic()))
    return samples


def gpu_sample_report(samples):
    busy = [int(row[1]) for row in samples if row[1]]
    clocks = [int(row[2]) / 1e6 for row in samples if row[2]]
    throttling = [int(row[4]) for row in samples if row[4]]
    result = []
    if busy:
        result.append(f"Device GPU busy  {mean(busy):.1f}% average, {max(busy)}% peak across {len(busy)} samples")
    else:
        result.append("Device GPU utilization unavailable.")
    if clocks:
        result.append(f"Device GPU clock  {min(clocks):.0f} to {max(clocks):.0f} MHz")
    if throttling:
        result.append(f"Device GPU throttling flag set  {sum(v != 0 for v in throttling)}/{len(throttling)} samples")
    return result


def check_limits():
    """Read only VITAdev's Game Mode settings and the system battery saver flag."""
    modes = {"1": "standard", "2": "performance", "3": "battery", "4": "custom"}

    def query(command):
        try:
            return adb("shell", command, optional=True).strip()
        except subprocess.TimeoutExpired:
            return ""

    active = query(f"cmd game list-modes {PACKAGE}")
    config = query(f"cmd game list-configs {PACKAGE}")
    overlay = query(f"device_config get game_overlay {PACKAGE}")
    saver = query("settings get global low_power")
    current = re.search(r"current mode:\s*(standard|performance|battery|custom|[1-4])\b", active, re.I)
    name = current[1].lower() if current else "unavailable"
    name = modes.get(name, name)
    result = [f"Android Game Mode for VITAdev  {name}"]
    # Older Android releases may expose only the device_config defaults.
    limits = {}
    for entry in overlay.split(":"):
        mode = re.search(r"(?:^|,)\s*mode=([1-4])\s*(?:,|$)", entry)
        fps = re.search(r"(?:^|,)\s*fps=(\d{1,3})\s*(?:,|$)", entry)
        if mode and fps:
            limits[modes[mode[1]]] = int(fps[1])
    for mode, fps in re.findall(r"Game Mode:\s*([1-4])\s*,[^\]]*?Fps:\s*(\d{1,3})\s*[,\]]", config, re.I):
        limits[modes[mode]] = int(fps)
    if limits:
        for mode, fps in limits.items():
            rate = f"{fps} FPS" if fps else "no override"
            selected = " (current mode)" if mode == name else ""
            result.append(f"Configured {mode} limit{selected}  {rate}")
    elif overlay == "null" or "No interventions found for " + PACKAGE in config:
        result.append("Android reports no Game Mode FPS configuration for VITAdev.")
    else:
        result.append("Android Game Mode FPS configuration unavailable.")
    if saver in ("0", "1"):
        result.append("Android battery saver  " + ("on" if saver == "1" else "off"))
    result.append("AYANEO-specific limits may be separate from Android Game Mode.")
    return result


def details():
    # Retain only the build and rendering settings. Never save the device log.
    command = ("grep -E 'Vita3K[+] v|Booting game|driverID:|Resolution multiplier:|"
               "support_rasterized_order_access=|Using the following memory mapping method:' " + ROOT + "/vita3k.log")
    # Several launches can share one build header. Use only the last launch's settings.
    log = adb("shell", command, optional=True).rsplit("Vita3K+ v", 1)[-1]
    launch = log.rsplit("Booting game", 1)[-1]
    fields = [
        ("Build", r"^([0-9.]+(?:-dev\.\d+)? \d+-[a-fA-F0-9]{7,40})"),
        ("driverID", r"driverID: ([a-zA-Z0-9_]+)"),
        ("Rasterization order access", r"support_rasterized_order_access=(true|false)\b"),
        ("Resolution multiplier", r"Resolution multiplier: ([0-9.]+)"),
        ("Memory mapping", r"Using the following memory mapping method: ([a-zA-Z0-9 _-]+)"),
    ]
    result = []
    for label, pattern in fields:
        values = re.findall(pattern, log if label == "Build" else launch)
        if values:
            result.append(label + "  " + values[-1].strip())
    return result


def check_progress(old, new):
    if len(new) < len(old) or new[:len(old)] != old:
        raise RuntimeError("The game or log restarted. Repeat the run.")
    if int(new[-1][0]) <= int(old[-1][0]):
        raise RuntimeError("The log stopped updating. Check that the game is running "
                           "and Performance Log was enabled before launch.")


def worst_second(times, start):
    # A window's count can only fall when its left edge passes a frame.
    last_start = start + (SECONDS - 1) * US
    windows = [start] + [t + 1 for t in times if t < last_start]
    return min((bisect_left(times, t + US) - bisect_left(times, t), t) for t in windows)


def gpu_report(captured, target):
    # The window can cut through a frame. Only compare fully captured frames
    # with a complete set of GPU timestamps.
    segments = defaultdict(list)
    for row in captured.get("gpu_segments", []):
        segments[row[1]].append(row)
    phases = {(row[1], row[0]): row for row in captured.get("gpu_phases", [])}
    totals, longest, sampled = [], [], []
    with_phases, without_phases = [], []
    rejected = 0
    for start, frame, count, measured, skipped, span in captured.get("gpu_frames", []):
        rows = segments.get(frame, [])
        if (not rows or not span or skipped != "0" or count != measured or str(len(rows)) != count
                or rows[0][0] != start or any(not row[5] for row in rows)):
            continue
        times = [float(row[5]) / 1000 for row in rows]
        # A reversed GPU timestamp can look like nearly a full counter period.
        # Keep the original data in the ZIP and exclude it from the averages.
        if not 0 <= float(span) <= SECONDS * US or any(not 0 <= ms <= SECONDS * 1000 for ms in times):
            rejected += 1
            continue
        totals.append(sum(times))
        index = times.index(max(times))
        longest.append(times[index])
        row = rows[index]
        phase = phases.get((frame, row[0]))
        if phase and sum(r[0] == row[0] for r in rows) == 1:
            sampled.append((row, phase))
            with_phases.append(totals[-1])
        elif not any((frame, r[0]) in phases for r in rows):
            without_phases.append(totals[-1])
    warning = [f"GPU frames excluded for implausible timestamps  {rejected}"] if rejected else []
    if not totals or not sum(totals):
        return warning
    p95 = sorted(totals)[math.ceil(0.95 * len(totals)) - 1]
    over = sum(total > 1000 / target for total in totals)
    result = warning + [
        f"Sum of GPU segment times  {mean(totals):.2f} ms average, {p95:.2f} ms at the 95th percentile",
        f"GPU segment sums over {1000 / target:.2f} ms  {over}/{len(totals)} complete frames",
        f"Longest segment per frame  {mean(longest):.2f} ms average, {sum(longest) / sum(totals):.1%} of summed time",
        "GPU timestamps include waits. They do not measure hardware utilization.",
    ]
    # Older builds recorded the dimensions before selecting the framebuffer.
    # Only use dimensions from recordings with the new phase measurements.
    if sampled:
        if without_phases:
            result.append(f"Average GPU sum on frames with phase data  {mean(with_phases):.2f} ms, without phase data {mean(without_phases):.2f} ms")
        groups = defaultdict(list)
        for segment, phase in sampled:
            groups[(segment[3], segment[4])].append(phase)
        width, height = max(groups, key=lambda size: len(groups[size]))
        rows = groups[(width, height)]
        result.append(f"Most frequent framebuffer for the longest segment  {width}x{height} in {len(rows)}/{len(sampled)} sampled frames")
        passes, changes, barriers = (mean(int(row[i]) for row in rows) for i in (2, 3, 4))
        result.append(f"Average counts for that segment  {passes:.1f} passes, {changes:.1f} pipeline changes, {barriers:.1f} framebuffer feedback barriers")
        for column, label in enumerate(("Setup", "Rendering", "Visibility queries", "Surface sync"), 7):
            ms = mean(float(row[column]) for row in rows) / 1000
            result.append(f"{label} in that segment  {ms:.3f} ms average")
    return result


def render_pass_report(rows):
    if not rows:
        return []
    groups = defaultdict(list)
    for row in rows:
        groups[tuple(row[2:4])].append(tuple(map(int, row[4:])))
    barriers, ordered, repacked = (sum(int(row[i]) for row in rows) for i in (5, 6, 13))
    result = [
        f"Framebuffer synchronization across {len(rows)} sampled segments  "
        f"{ordered} barriers skipped with rasterization order, {barriers} explicit barriers",
        f"Draws with repacked vertex streams across those segments  {repacked}",
    ]
    for (width, height), samples in sorted(groups.items()):
        causes = [sum(row[i] for row in samples) for i in range(3, 9)]
        if not sum(causes):
            continue
        labels = ("target copies", "other copies", "macroblocks", "tile replay", "interlock", "other")
        breakdown = ", ".join(f"{label} {count}" for label, count in zip(labels, causes) if count)
        passes = mean(row[0] for row in samples)
        result.append(f"Render passes at {width}x{height}  {passes:.2f} per segment across {len(samples)} samples, "
                      f"{sum(causes)} total restarts ({breakdown})")
    return result


def index_scan_report(rows):
    if not rows:
        return []
    scans, indices, size, disabled, duration = (sum(int(row[i]) for row in rows) for i in range(2, 7))
    deferred = sum(int(row[2]) for row in rows if row[1] == "1")
    peak = max(int(row[6]) for row in rows)
    return [
        f"Guest index scans  {scans} total, {deferred} in deferred lists, {disabled} with snapshots disabled",
        f"Index data scanned  {indices} indices, {size / 2**20:.1f} MiB",
        f"Index scan time  {duration / 1e6:.2f} ms total, {peak / 1e6:.2f} ms maximum in one scene or list",
    ]


def replay_copy_report(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[tuple(row[2:4])].append(tuple(map(int, row[4:])))
    result = []
    for (width, height), samples in sorted(groups.items()):
        live, snapshot, reused = map(sum, zip(*samples))
        result.append(f"Tile replay at {width}x{height} across {len(samples)} sampled segments with copy requests  "
                      f"{live} live copies, {snapshot} snapshot copies, {reused} snapshot copies avoided")
    return result


def stall_report(captured, start):
    loops = captured.get("render_loop", [])
    operations = captured.get("slow_operations", [])
    if not operations and not captured.get("render_cpu"):
        return []
    result = []
    if loops:
        loop = max(loops, key=lambda row: int(row[3]))
        begin, queue, sync, commands = map(int, loop[:4])
        elapsed = queue + sync + commands
        result.append(f"Most time processing commands  {commands / 1000:.2f} ms at {(begin - start) / US:.3f} s")
        cpu = next((int(row[1]) for row in captured.get("render_cpu", []) if int(row[0]) == begin), None)
        if cpu is not None:
            result.append(f"Same batch including queue and sync waits  {elapsed / 1000:.2f} ms elapsed, "
                          f"{cpu / 1000:.2f} ms of render thread CPU time")
        # An upload can be nested inside a texture bind. Never sum nested intervals.
        inside = [row for row in operations if begin <= int(row[0]) and int(row[0]) + int(row[2]) <= begin + elapsed]
        if inside:
            peaks = {}
            for _, name, duration in inside:
                peaks[name] = max(peaks.get(name, 0), int(duration))
            result.append("Longest operations in that batch (may overlap)  " + ", ".join(
                f"{name.replace('_', ' ')} {value / 1000:.2f} ms" for name, value in sorted(peaks.items())))
    grouped = defaultdict(list)
    for timestamp, name, duration in operations:
        grouped[name].append((int(duration), int(timestamp)))
    for name, values in sorted(grouped.items()):
        duration, timestamp = max(values)
        result.append(f"Operations lasting at least 2 ms ({name.replace('_', ' ')})  {len(values)} recorded, "
                      f"longest {duration / 1000:.2f} ms at {(timestamp - start) / US:.3f} s")
    return result


def guest_scene_report(rows, start):
    if not rows:
        return []
    scenes = sorted(tuple(map(int, row)) for row in rows)
    longest = max(scenes, key=lambda row: sum(row[1:]))
    when, build, finish, snapshot, submit = longest
    result = [
        f"Longest guest scene  {sum(longest[1:]) / 1000:.2f} ms starting at {(when - start) / US:.3f} s",
        f"Time in that scene  build {build / 1000:.2f} ms, finish {finish / 1000:.2f} ms, "
        f"vertex snapshot {snapshot / 1000:.2f} ms, submit {submit / 1000:.2f} ms",
    ]
    # Do not count a partial gap at the start of the window. Scenes from
    # different guest threads can overlap and finish out of order.
    last_end = sum(scenes[0])
    gap, at = 0, last_end
    for row in scenes[1:]:
        if row[0] - last_end > gap:
            gap, at = row[0] - last_end, last_end
        last_end = max(last_end, sum(row))
    if gap:
        result.append(f"Longest gap between guest scenes  {gap / 1000:.2f} ms starting at {(at - start) / US:.3f} s")
    return result


def upload_report(rows, renderer):
    if not rows:
        return []
    reused, allocations, waits, flushes = (sum(int(row[i]) for row in rows) for i in range(2, 6))
    result = [f"Texture staging  earlier buffer reuses {reused}, allocations {allocations}, waits {waits}, flushes {flushes}"]
    if renderer:
        worst = max(renderer, key=lambda row: int(row[7]))
        detail = next((row for row in rows if row[:2] == worst[:2]), None)
        if detail and int(worst[7]):
            wait, allocation, image, layout = (int(value) / 1000 for value in detail[6:])
            result.append(f"Longest upload frame  staging wait {wait:.2f} ms, buffer allocation {allocation:.2f} ms, "
                          f"image creation {image:.2f} ms, texture layout conversion {layout:.2f} ms")
    return result


def diagnostics(captured, start, target=30):
    result = []
    presents = captured.get("presents", [])
    if presents:
        suboptimal = sum(row[1] == "1000001003" for row in presents)
        errors = sum(int(row[1]) < 0 for row in presents)
        result.append(f"Vulkan presents  {len(presents)} total, {suboptimal} suboptimal, {errors} failed")
    calls = captured.get("present_calls", [])
    if calls:
        mismatches = sum(row[6] != row[7] for row in calls)
        transforms = {"1": "Identity", "2": "Rotate90", "4": "Rotate180", "8": "Rotate270"}
        modes = {"0": "Immediate", "1": "Mailbox", "2": "FIFO", "3": "FIFO relaxed"}
        for surface, used, mode in sorted({tuple(row[6:9]) for row in calls}):
            result.append(f"Vulkan  {modes.get(mode, mode)}, surface {transforms.get(surface, surface)}, "
                          f"swapchain {transforms.get(used, used)}")
        result.append(f"Surface and swapchain transforms differed  {mismatches}/{len(calls)}")
        for column, label in enumerate(("Image acquisition", "Image fence wait", "Queue submit", "Queue present"), 2):
            elapsed, when = max((int(row[column]), int(row[0])) for row in calls)
            result.append(f"Longest {label.lower()}  {elapsed / 1000:.2f} ms at {(when - start) / US:.3f} s")
    display = sorted((int(row[0]), int(row[1])) for row in captured.get("display", []) if int(row[0]) and int(row[1]))
    if display:
        times = sorted({t for t, _ in display})
        result.append(f"Vulkan display timestamps  {len(times)} distinct, {len(times) / SECONDS:.2f} per second")
        if len(times) > 1:
            intervals = [(b - a) / 1000 for a, b in zip(times, times[1:])]
            result.append(f"Reported display intervals  median {median(intervals):.2f} ms, longest {max(intervals):.2f} ms")
        # A missing ID can mean the driver did not report a timestamp.
        gaps = [((b - a) / 1000, b) for (a, i), (b, j) in zip(display, display[1:]) if j == i + 1]
        if gaps:
            elapsed, when = max(gaps)
            result.append(f"Longest display interval between consecutive IDs  {elapsed:.2f} ms at {(when - start) / US:.3f} s")
        if len(display) > 1:
            skipped = sum(j > i + 1 for (_, i), (_, j) in zip(display, display[1:]))
            if skipped:
                result.append(f"Display intervals with missing present IDs  {skipped}/{len(display) - 1}. Some timestamps may be unavailable.")
    else:
        result.append("Display timing unavailable. Present calls alone cannot measure screen cadence.")
    queries = captured.get("display_queries", [])
    if queries:
        returned, valid, incomplete = (sum(int(row[i]) for row in queries) for i in (2, 3, 4))
        result.append(f"Vulkan timing queries  {returned} records, {returned - valid} invalid, {incomplete} incomplete batches")
    result.extend(gpu_report(captured, target))
    result.extend(render_pass_report(captured.get("render_passes", [])))
    result.extend(replay_copy_report(captured.get("replay_copies", [])))
    result.extend(guest_scene_report(captured.get("guest_scenes", []), start))
    result.extend(index_scan_report(captured.get("index_scans", [])))
    skips = captured.get("index_skips", [])
    if skips:
        skipped, indices, size = (sum(int(row[i]) for row in skips) for i in range(1, 4))
        result.append(f"Guest index scans avoided  {skipped} draws, {indices} indices, {size / 2**20:.1f} MiB")
    loops = captured.get("render_loop", [])
    if loops:
        loop = max(loops, key=lambda row: sum(map(int, row[1:])))
        queue, sync, commands, display_ms = [int(value) / 1000 for value in loop[1:]]
        result.append(f"Longest render loop  {queue + sync + commands + display_ms:.2f} ms starting at {(int(loop[0]) - start) / US:.3f} s")
        result.append(f"Time in that loop  queue {queue:.2f} ms, sync {sync:.2f} ms, commands {commands:.2f} ms, display {display_ms:.2f} ms")
    result.extend(stall_report(captured, start))
    renderer = captured.get("renderer_frames", [])
    if renderer:
        totals = [sum(int(row[i]) for row in renderer) for i in range(2, 7)]
        lookups, misses, evictions, uploads, source_bytes = totals
        result.append(f"Texture cache  {lookups} lookups, {misses} misses, {evictions} evictions")
        result.append(f"Texture uploads  {uploads} using {source_bytes / (1024 ** 2):.1f} MiB of source data")
        for column, label in ((7, "texture upload work"), (8, "renderer fence wait"), (9, "frame transition")):
            elapsed, when = max((int(row[column]), int(row[0])) for row in renderer)
            result.append(f"Longest {label} in one frame  {elapsed / 1000:.2f} ms at {(when - start) / US:.3f} s")
    result.extend(upload_report(captured.get("texture_uploads", []), renderer))
    return result


def summarize(rows, start, target):
    times = [int(row[0]) for row in rows]
    if len(times) < 2 or any(a > b for a, b in zip(times, times[1:])):
        raise RuntimeError("Too few frames or invalid timestamps.")
    counts = [0] * SECONDS
    for t in times:
        counts[(t - start) // US] += 1
    gaps = sorted((b - a) / 1000 for a, b in zip(times, times[1:]))
    p99 = gaps[math.ceil(0.99 * len(gaps)) - 1]
    threshold = 1500 / target
    lowest, when = worst_second(times, start)
    return [
        f"Game  {rows[0][1]}",
        f"Duration  {SECONDS} seconds",
        f"Target  {target} FPS",
        f"Guest average  {len(times) / SECONDS:.2f} FPS",
        f"Slowest one-second window  {lowest} frames starting at {(when - start) / US:.3f} s",
        f"Seconds at {target - 1} FPS or higher  {sum(c >= target - 1 for c in counts)}/{SECONDS}",
        f"99th percentile frame interval  {p99:.2f} ms",
        f"Longest frame interval  {gaps[-1]:.2f} ms",
        f"Intervals over {threshold:g} ms  {sum(g > threshold for g in gaps)}",
    ]


def capture(target, limits_only=False):
    if not shutil.which("adb"):
        raise RuntimeError("Install Android platform tools and put adb on your PATH.")
    adb("get-state")
    limits = check_limits()
    print("\n".join(limits))
    if limits_only:
        return
    print("Enable Performance Log before launching the game. Load your checkpoint.")
    input("When you are in gameplay, press Enter and keep playing. ")
    first = read_rows("frames")
    time.sleep(2)
    baseline = read_rows("frames")
    check_progress(first, baseline)
    # Use the device's steady clock. Allow for the once-per-second log flush.
    start = int(baseline[-1][0]) + 2 * US
    end = start + SECONDS * US
    print("Play the same route for about 65 seconds. Keep playing until collection starts.", flush=True)
    samples = sample_gpu()
    print("Collecting results. Keep the game open.", flush=True)
    frames = read_rows("frames")
    check_progress(baseline, frames)
    if int(frames[-1][0]) < end:
        raise RuntimeError("The log ended early. Check for a pause or crash and try again.")
    if any(row[1] != baseline[-1][1] for row in frames[len(baseline):]):
        raise RuntimeError("The game changed during the run.")
    captured = {}
    for name in HEADERS:
        rows = frames if name == "frames" else read_rows(name)
        selected = [r for r in rows if start <= int(r[0]) < end]
        if selected:
            captured[name] = selected
    summary = summarize(captured.get("frames", []), start, target) + diagnostics(captured, start, target)
    summary += gpu_sample_report(samples) + details() + limits
    if samples:
        captured["gpu_samples"] = samples
    summary.append("Recorded CSV files  " + ", ".join(captured))
    missing = [name for name in HEADERS if name not in captured]
    if missing:
        summary.append("Unavailable CSV files  " + ", ".join(missing))
    summary.append(f"Window in device microseconds  [{start}, {end})")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    path = Path.cwd() / ("VITAdev-" + stamp + ".zip")
    with zipfile.ZipFile(path, "x", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("summary.txt", "\n".join(summary) + "\n")
        for name, rows in captured.items():
            output = io.StringIO()
            output.write((GPU_SAMPLE_HEADER if name == "gpu_samples" else HEADERS[name]) + "\n")
            csv.writer(output, lineterminator="\n").writerows(rows)
            archive.writestr(name + ".csv", output.getvalue())
    print("\n".join(summary))
    print("Saved", path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=int, choices=(30, 60), default=30)
    parser.add_argument("--check-limits", action="store_true", help="Read Android's FPS settings without recording gameplay.")
    try:
        args = parser.parse_args()
        capture(args.target, args.check_limits)
    except (OSError, EOFError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        sys.exit(str(exc))
    except KeyboardInterrupt:
        sys.exit("Cancelled.")
