"""Retarget recorded joint deltas without changing the recording's time scale."""

import bisect
import csv
import hashlib
import io
import json
import math
from collections import OrderedDict
from pathlib import Path

from .behavior.performance import mark
from .demo_motion import JOINTS

RECORDINGS_DIR = Path(__file__).parent / "recordings"
AI_MOTION_DIR = RECORDINGS_DIR / "motions"
MOTION_REGISTRY = RECORDINGS_DIR / "motion_registry.json"
NUMBERED_HEADER = ["time", "joint1", "joint2", "joint3", "joint4", "joint5"]
RECORDING_HEADER = ["timestamp", *JOINTS]
VOICE_RECORDINGS = {name: name for name in (
    "nod", "headshake", "curious", "excited", "happy_wiggle", "sad",
    "scanning", "shock", "shy", "wake_up", "idle",
)}
VOICE_RECORDINGS["greet"] = "happy_wiggle"


def _recording_paths(recordings_dir):
    if recordings_dir is not None:
        return {path.stem: path for path in recordings_dir.glob("*.csv")}

    # Prefer top-level user recordings and curated motions over archived originals.
    paths = {}
    for folder in (RECORDINGS_DIR / "raw", AI_MOTION_DIR, RECORDINGS_DIR):
        paths.update((path.stem, path) for path in folder.glob("*.csv"))
    return paths


def available_recordings(recordings_dir=None):
    return sorted(_recording_paths(recordings_dir))


def load_preview_motions(registry_path=None):
    """Validate the preview library against its manifest."""
    path = registry_path or MOTION_REGISTRY
    registry = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(registry, dict) or not registry:
        raise ValueError("Motion preview registry must be a nonempty object")
    for name, entry in registry.items():
        filename = f"motions/{name}.csv"
        if not name.isidentifier() or not isinstance(entry, dict) or entry.get("file") != filename:
            raise ValueError(f"Invalid preview recording entry for {name}")
        duration, fps = entry.get("duration"), entry.get("fps")
        if any(type(value) not in (int, float) or not math.isfinite(value) or value <= 0
               for value in (duration, fps)):
            raise ValueError(f"Invalid preview duration or frame rate for {name}")
        with (path.parent / filename).open(encoding="utf-8", newline="") as source:
            reader = csv.reader(source)
            header = next(reader, None)
            timestamped = header == RECORDING_HEADER
            if not timestamped and header != NUMBERED_HEADER:
                raise ValueError(f"Invalid preview CSV header for {name}")
            frame_count = 0
            first = previous = 0.0
            for index, row in enumerate(reader):
                frame = [float(value) for value in row]
                if (len(frame) != 6 or not all(math.isfinite(value) for value in frame)
                        or (not timestamped and not math.isclose(frame[0], index / fps, rel_tol=0, abs_tol=1e-6))
                        or (timestamped and index and not math.isclose(frame[0] - previous, 1 / fps, rel_tol=.02))):
                    raise ValueError(f"Invalid preview frame {index} for {name}")
                if not index:
                    first = frame[0]
                previous = frame[0]
                frame_count += 1
            if frame_count < 2 or not math.isclose(previous - first, duration, abs_tol=1e-6):
                raise ValueError(f"Preview duration does not match the CSV for {name}")
    return registry


class RecordingCache:
    """Store immutable, validated poses for one runtime's authorized recordings."""

    def __init__(self):
        self._entries = OrderedDict()

    def get(self, key):
        if key in self._entries:
            poses, info = self._entries[key]
            self._entries.move_to_end(key)
            return [dict(zip(JOINTS, pose)) for pose in poses], info.copy()
        return None

    def store(self, key, frames, info):
        if len(frames) <= 8192:
            self._entries[key] = tuple(tuple(frame[joint] for joint in JOINTS) for frame in frames), info.copy()
            if len(self._entries) > 16:
                self._entries.popitem(last=False)


def adapt_recording(profile, name, scale=0.25, fps=30, *, expected_sha256=None, recordings_dir=None,
                    cache=None):
    """Use one uniform scale for positions AND velocities, preserving coordination.

    The requested scale is a ceiling. Further shrink it to retain 20% of the
    available positional margin and 10% of the configured speed budget.
    """
    path = _recording_paths(recordings_dir).get(name)
    if path is None:
        raise ValueError(f"Unknown recording: {name}")
    if not math.isfinite(scale) or not 0 < scale <= 1:
        raise ValueError("Recording scale must be > 0 and <= 1")
    if not isinstance(fps, int) or fps <= 0:
        raise ValueError("fps must be a positive integer")
    raw = path.read_bytes()
    if expected_sha256 is None:
        return _adapt_csv(raw, profile, name, scale, fps)
    digest = hashlib.sha256(raw).hexdigest()
    if digest != expected_sha256:
        raise ValueError("Recording differs from the locally verified file")
    if cache is None:
        return _adapt_csv(raw, profile, name, scale, fps)

    from .behavior.capabilities import profile_fingerprint

    effective_limits = tuple((profile.neutral[j], tuple(profile.limits[j]), profile.speeds[j]) for j in JOINTS)
    key = (name, digest, profile_fingerprint(profile), profile.data["calibration_sha256"],
           effective_limits, scale, fps)
    if hit := cache.get(key):
        return hit
    frames, info = _adapt_csv(raw, profile, name, scale, fps)
    cache.store(key, frames, info)
    return frames, info


def _adapt_csv(raw, profile, name, scale, fps):
    with io.StringIO(raw.decode("utf-8"), newline="") as source:
        reader = csv.reader(source)
        columns = next(reader, [])
        if columns == NUMBERED_HEADER:
            # Numbered positions use the same normalized units and follow motor ID order.
            columns = RECORDING_HEADER
        if len(columns) != len(RECORDING_HEADER) or set(columns) != set(RECORDING_HEADER):
            raise ValueError("Recording must contain a timestamp and exactly five joint columns")
        rows = [{key: float(value) for key, value in zip(columns, row, strict=True)}
                for row in reader if row]
    if len(rows) < 2 or any(not math.isfinite(v) for row in rows for v in row.values()):
        raise ValueError("Recording requires at least two finite frames")
    times = [row["timestamp"] - rows[0]["timestamp"] for row in rows]
    if any(b <= a for a, b in zip(times, times[1:])):
        raise ValueError("Recording timestamps must be strictly increasing")
    deltas = [{j: row[j] - rows[0][j] for j in JOINTS} for row in rows]
    actual_scale = scale
    for j in JOINTS:
        low, high = profile.limits[j]
        neutral = profile.neutral[j]
        for row in deltas:
            delta = row[j]
            if delta > 0:
                actual_scale = min(actual_scale, 0.8 * (high - neutral) / delta)
            elif delta < 0:
                actual_scale = min(actual_scale, 0.8 * (neutral - low) / -delta)
        for index in range(1, len(rows)):
            velocity = abs(deltas[index][j] - deltas[index - 1][j]) / (times[index] - times[index - 1])
            if velocity:
                actual_scale = min(actual_scale, 0.9 * profile.speeds[j] / velocity)
    if actual_scale <= 0 or not math.isfinite(actual_scale):
        raise ValueError("No motion margin around neutral; adjust the validated neutral pose")
    count = math.ceil(times[-1] * fps)
    frames = []
    for index in range(count + 1):
        t = min(index / fps, times[-1])
        right = min(bisect.bisect_right(times, t), len(times) - 1)
        left = max(0, right - 1)
        weight = (t - times[left]) / (times[right] - times[left])
        pose = {j: profile.neutral[j] + actual_scale * (
            deltas[left][j] + weight * (deltas[right][j] - deltas[left][j])) for j in JOINTS}
        profile.validate(pose)
        frames.append(pose)
    return frames, {"recording": name, "requested_scale": scale, "actual_scale": actual_scale,
                    "source_seconds": times[-1], "adapted_seconds": count / fps}


def recording_trajectory(profile, start, name, scale=0.25, fps=30, *, expected_sha256=None,
                         recordings_dir=None, cache=None):
    mark("adaptation_started")
    frames, info = adapt_recording(profile, name, scale, fps, expected_sha256=expected_sha256,
                                   recordings_dir=recordings_dir, cache=cache)
    mark("adaptation_finished")
    intro = profile.trajectory(start, "", fps, targets=[profile.neutral])
    outro = profile.trajectory(frames[-1], "", fps, targets=[profile.neutral])
    return intro + frames[1:] + outro[1:], info
def load_adapted_actions(csv_path):
    """
    自适应读取 CSV 动作文件，自动兼容 joint1..joint5 与 *.pos 两类格式。
    返回: list of dict，每个 dict 都是 send_action 可以直接识别的 { 'base_yaw.pos': ..., ... }
    """
    import csv
    with open(csv_path, mode="r", encoding="utf-8", newline="") as f:
        reader = csv.reader(f)
        header = next(reader, [])
        if not header:
            return []
        
        # 如果是 joint1..joint5 格式，自动对齐转换为 5 个硬件舵机名
        if header == NUMBERED_HEADER or header[0] == "time":
            field_map = dict(zip(NUMBERED_HEADER[1:], JOINTS))
            actions = []
            for row in reader:
                if not row or len(row) < 6:
                    continue
                # 提取 joint1..joint5 并映射为 *.pos
                actions.append({field_map[k]: float(v) for k, v in zip(NUMBERED_HEADER[1:], row[1:])})
            return actions
        
        # 如果本来就是 *.pos 格式
        col_names = header[1:]
        actions = []
        for row in reader:
            if not row:
                continue
            actions.append({k: float(v) for k, v in zip(col_names, row[1:]) if k.endswith(".pos")})
        return actions
