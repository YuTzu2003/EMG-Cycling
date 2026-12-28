"""影片分析頁同步播放的資料：EMG 強度曲線，以及每支影片在 EMG 時間軸上的起點與踩踏角度。"""
from __future__ import annotations

from pathlib import Path

import numpy as np
from flask import url_for

from modules.blueprints.analysis.emg.timebase import emg_timebase
from modules.blueprints.analysis.video.analysis import analyzed_front
from modules.blueprints.analysis.video.cycle_emg import _emg, _filter
from modules.blueprints.analysis.video.video_clock import CAMERA_START_S, emg_first_sample
from modules.services import video_store

STEP_S = .02      # EMG 曲線的點距；約等於影片一格，足以看出敲擊感測器的尖峰
WINDOW_S = .05
MV_PER_VOLT = 1000


def emg_curves(emg_path: Path, pedal_path: Path | None) -> dict:
    """各通道濾波後的 RMS 曲線（mV），時間以 EMG 第一筆為 0 秒。"""
    t, raw, names, fs_file, clock = _emg(emg_path)
    timebase = emg_timebase(t, clock)
    fs = fs_file / timebase["scale"]
    filtered, _envelope = _filter(raw, fs)
    duration = len(t) / fs
    centres = np.arange(0, duration, STEP_S)
    first = np.clip(((centres - WINDOW_S / 2) * fs).astype(int), 0, len(t) - 1)
    last = np.clip(((centres + WINDOW_S / 2) * fs).astype(int), first + 1, len(t))
    power = np.vstack([np.zeros(len(names)), np.cumsum(filtered ** 2, axis=0)])
    rms = np.sqrt((power[last] - power[first]) / (last - first)[:, None]) * MV_PER_VOLT
    return {"duration_s": round(duration, 3), "step_s": STEP_S,
            "first_sample_s": emg_first_sample(timebase["wall0"], pedal_path),
            "channels": {name: {"values": np.round(rms[:, index], 5).tolist(),
                                "scale": round(float(np.percentile(rms[:, index], 99.5)) * 1.15, 6)}
                         for index, name in enumerate(names)}}


def videos(session_id: str, emg_sha: str, first_sample_s: float) -> list[dict]:
    """可播放的影片；offset_s 是影片第 0 秒對應的 EMG 秒數，還沒對齊的影片以平常的開始時間播放。"""
    found = {}
    labels = video_store.view_slots(session_id)
    for kind, status in video_store.present(session_id).items():
        if status["state"] != "ready":
            continue
        report = video_store.load_slot_cycle_report(session_id, kind) or {}
        video = report.get("video") or {}
        alignment = report.get("alignment") or {}
        if report.get("emg_sha256") not in (None, emg_sha):
            alignment = {}
        clip_start = float(video.get("source_start_s") or 0)
        anchor = alignment.get("anchor_s")
        crank = video.get("crank")
        other_side = 0 if (video.get("side") or "R") == "R" else 180
        found[kind] = {
            "kind": kind, "label": labels[kind], "name": status.get("name") or "",
            "url": url_for("analysis.watch_video", session_id=session_id, kind=kind),
            "align_url": url_for("analysis.video_emg_align", session_id=session_id, kind=kind),
            "clip_start_s": clip_start, "can_save": bool(video.get("cycles")),
            "offset_s": round(CAMERA_START_S - first_sample_s if anchor is None else anchor - clip_start, 3),
            "aligned": anchor is not None, "manual": alignment.get("method") == "manual",
            "uncertainty_s": alignment.get("uncertainty_s"),
            "crank": {"t": [round(value + clip_start, 3) for value in crank["t"]],
                      "right": [round((value + other_side) % 360, 1) for value in crank["angle"]]} if crank else None}
    _place_front(session_id, found)
    slot, result = video_store.latest_video_analysis(session_id) or (None, {})
    if slot in found:
        revision = result.get("skeleton_revision")
        if video_store.get_skeleton_path(session_id, slot, revision) and not result.get("skeleton_error"):
            found[slot]["url"] = url_for("analysis.watch_skeleton", session_id=session_id, kind=slot,
                                         **({"revision": revision} if revision else {}))
            found[slot]["shift"] = result.get("skeleton_start_s", result.get("source_start_s", 0))
        found[slot]["primary"] = True
    front = analyzed_front(session_id, result)
    if front and front["slot"] in found:
        revision = result.get("front_skeleton_revision")
        if revision and video_store.get_skeleton_path(session_id, front["slot"], revision):
            found[front["slot"]]["url"] = url_for("analysis.watch_skeleton", session_id=session_id,
                                                   kind=front["slot"], revision=revision)
            found[front["slot"]]["shift"] = 0
    return list(found.values())


def _place_front(session_id: str, found: dict[str, dict]) -> None:
    """影片分析已由聲音求出兩台攝影機的時間差時，正面影片跟著側面影片的時間。"""
    slot, result = video_store.latest_video_analysis(session_id) or (None, {})
    placed = analyzed_front(session_id, result)
    side, front = found.get(slot), found.get(placed["slot"]) if placed and placed["by_sound"] else None
    if side and front and side["aligned"] and not front["aligned"]:
        front.update(offset_s=round(side["offset_s"] + placed["lag_s"], 3), aligned=True,
                     uncertainty_s=side["uncertainty_s"])


def pedal_curves(rows: list[dict], first_sample_s: float) -> dict:
    rows = [row for row in rows if row.get("time_s") is not None]
    return {"t": [round(row["time_s"] - first_sample_s, 3) for row in rows],
            "power": [row.get("power_w") for row in rows], "cadence": [row.get("cadence_rpm") for row in rows]}
