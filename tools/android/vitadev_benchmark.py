#!/usr/bin/env python3
"""Measure 60 seconds of VITAdev gameplay over USB. Requires Python 3 and adb."""

import argparse
from bisect import bisect_left
import csv
import io
import math
import re
import shutil
from statistics import median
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
    "present_calls": "steady_us,present_id,acquire_us,image_wait_us,submit_us,present_us,surface_transform,pre_transform,present_mode",
    "display": "steady_us,present_id",
    "display_queries": "steady_us,present_id,returned,valid,incomplete",
    "renderer_frames": "steady_us,frame,lookups,misses,evictions,uploads,source_bytes,upload_us,fence_wait_us,boundary_us",
}


def adb(*args, optional=False):
    p = subprocess.run(["adb", *args], stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, timeout=30)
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
        elif name in {"present_calls", "display", "display_queries", "renderer_frames"}:
            if not all(v.isdigit() for v in row[1:]):
                raise RuntimeError("Unexpected value in " + name + ".csv.")
        elif any(not re.fullmatch(r"-?\d+(?:\.\d+)?", v) for v in row[1:] if v):
            raise RuntimeError("Unexpected value in " + name + ".csv.")
    if name == "frames" and not rows:
        raise RuntimeError("No frames yet. Start the game and wait for gameplay.")
    return rows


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
               "Using the following memory mapping method:' " + ROOT + "/vita3k.log")
    # Several launches can share one build header. Use only the last launch's settings.
    log = adb("shell", command, optional=True).rsplit("Vita3K+ v", 1)[-1]
    launch = log.rsplit("Booting game", 1)[-1]
    fields = [
        ("Build", r"^([0-9.]+(?:-dev\.\d+)? \d+-[a-fA-F0-9]{7,40})"),
        ("driverID", r"driverID: ([a-zA-Z0-9_]+)"),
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


def diagnostics(captured, start):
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
    renderer = captured.get("renderer_frames", [])
    if renderer:
        totals = [sum(int(row[i]) for row in renderer) for i in range(2, 7)]
        lookups, misses, evictions, uploads, source_bytes = totals
        result.append(f"Texture cache  {lookups} lookups, {misses} misses, {evictions} evictions")
        result.append(f"Texture uploads  {uploads} using {source_bytes / (1024 ** 2):.1f} MiB of source data")
        for column, label in ((7, "texture upload work"), (8, "renderer fence wait"), (9, "frame transition")):
            elapsed, when = max((int(row[column]), int(row[0])) for row in renderer)
            result.append(f"Longest {label} in one frame  {elapsed / 1000:.2f} ms at {(when - start) / US:.3f} s")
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
    time.sleep(SECONDS + 4)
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
    summary = summarize(captured.get("frames", []), start, target) + diagnostics(captured, start) + details() + limits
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
            output.write(HEADERS[name] + "\n")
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
