"""影片分析：自動分辨側面與正面影片並找出騎乘者，算出踩踏週期、膝角度、踩踏角度與身體穩定度。"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import numpy as np

from modules.services import video_store

from . import stability
from .joint_angles import analyze_rider
from .people import Clip, detect, find_side_rider, MIN_CONFIDENCE
from .video_clock import camera_lag

logger = logging.getLogger(__name__)
CHART_SIGNALS = {"head_x", "shoulder_x", "hip_y", "head", "shoulders", "hips"}   # 頁面與 PDF 畫出時間曲線的部位


def right_crank(result: dict, times: np.ndarray) -> np.ndarray:
    """指定時刻（側面影片的秒數）的右腳連續踩踏角度；影片沒有量到的範圍為 NaN。"""
    travel = result.get("travel")
    if not travel:
        return np.full(len(times), np.nan)
    degrees = np.asarray(travel["turns"], float) * 360 + (0 if result["side"] == "R" else 180)
    return np.interp(times, travel["t"], degrees, left=np.nan, right=np.nan)


def analyze(paths: dict[str, Path], progress) -> tuple[str, dict]:
    """分析一筆測試的所有影片，回傳（側面影片的欄位, 分析結果）。"""
    clips = _detect_all(paths, progress)
    if not clips:
        raise ValueError("無法讀取影片，請重新上傳。")
    riders = {slot: rider for slot, clip in clips.items() if (rider := find_side_rider(clip))}
    if not riders:
        raise ValueError("影片中找不到從側面拍攝、正在踩踏的人，請確認側面影片有拍到騎乘者的腳踝。")
    slot = max(riders, key=lambda name: riders[name][2])
    rider, side, _steadiness = riders[slot]
    result = {"analysis_id": uuid4().hex, **analyze_rider(clips[slot], rider, side)}
    result["stability"] = {"side": _side(clips[slot], rider, result)}
    front = next((name for name in paths if name != slot), None)
    result["front"] = None
    result["poses"] = {slot: pose_track(paths[slot], clips[slot], rider)}
    if front:
        lag = camera_lag(paths[slot], paths[front])
        result["front"] = {"slot": front, "file": _file(paths[front]), "lag_s": lag or 0.0, "by_sound": lag is not None}
        result["stability"]["front"] = _front(paths[front], clips.get(front), result)
        result["front_pose_checked"] = True
    return slot, result


def _detect_all(paths: dict[str, Path], progress) -> dict[str, Clip]:
    """同時辨識每支影片；讀不到的影片略過。"""
    done = dict.fromkeys(paths, 0.0)

    def run(slot: str) -> Clip | None:
        def report(fraction: float) -> None:
            done[slot] = fraction
            progress(sum(done.values()) / len(done))
        try:
            return detect(paths[slot], report)
        except ValueError as exc:
            logger.warning("Video could not be read (%s): %s", paths[slot].name, exc)
            return None

    with ThreadPoolExecutor(len(paths)) as executor:
        return {slot: clip for slot, clip in zip(paths, executor.map(run, paths)) if clip is not None}


def _file(path: Path) -> list:
    return [path.name, path.stat().st_size]


def analyzed_front(session_id: str, result: dict) -> dict | None:
    """分析時使用的正面影片；影片之後更換或刪除就不再適用。"""
    front = result.get("front")
    path = video_store.get_web_path(session_id, front["slot"]) if front else None
    return front if path and _file(path) == front["file"] else None


def saved_stability(session_id: str, result: dict) -> dict:
    """已儲存的穩定度，加上部位名稱與正面每圈的左右晃動範圍；正面影片更換後就不再適用。"""
    views = {kind: {key: value for key, value in view.items() if key != "picture"}
             for kind, view in (result.get("stability") or {}).items()}
    if result.get("front") and not analyzed_front(session_id, result):
        views["front"] = {"error": "正面影片已更換或刪除，請重新分析影片。"}
    for name, view in views.items():
        if view.get("signals"):
            views[name] = {**view, "signals": [{**row, "name": stability.NAMES[name][row["key"]]} for row in view["signals"]]}
    if views.get("front", {}).get("signals"):
        views["front"]["turns"] = {key: _turns(points, result) for key, points in views["front"]["series"].items()}
    return views


def _turns(points: list, result: dict) -> list:
    """由儲存的位置曲線算出每一圈的移動範圍；時間從分析起點起算。"""
    times, values = np.array(points, float).T
    degrees = right_crank(result, times + result["source_start_s"])
    shown = stability.riding_frames(times, degrees) & np.isfinite(values)
    return [[round(time, 2), round(size, 2)]
            for time, size in stability.turn_ranges(times[shown], values[shown], degrees[shown])] if shown.sum() > 1 else []


def _side(clip, rider, result: dict) -> dict:
    try:
        return _in_clip_time(stability.measure_side(clip, rider, result["side"], right_crank(result, clip.times)), result)
    except ValueError as exc:
        return {"error": str(exc)}


def _front(path: Path, clip, result: dict) -> dict:
    """正面影片用側面影片量到的踩踏角度；兩支影片的時間差由聲音求得。"""
    if clip is None:
        return {"error": "無法讀取正面影片。"}
    lag = result["front"]["lag_s"]
    angle = right_crank(result, clip.times + lag)
    rider = stability.find_front_rider(clip, angle)
    if rider is None:
        return {"error": "正面影片中找不到正在踩踏的人。"}
    result.setdefault("poses", {})[result["front"]["slot"]] = pose_track(path, clip, rider)
    try:
        measured = _in_clip_time(stability.measure_front(clip, rider, angle), result, lag)
    except ValueError as exc:
        return {"error": str(exc)}
    return measured


def pose_track(path: Path, clip: Clip, rider: np.ndarray) -> dict:
    """儲存原片時間與正規化關節座標，兩個視角由同一個播放器開關疊圖。"""
    points = np.round(rider[:, :, :2] / np.array([clip.width, clip.height]), 5)
    valid = (rider[:, :, 2] >= MIN_CONFIDENCE) & np.isfinite(points).all(axis=2)
    return {"file": _file(path), "rows": [
        [round(float(time), 4), [point.tolist() if seen else None
                              for point, seen in zip(frame, visible)]]
        for time, frame, visible in zip(clip.times, points, valid)]}


def saved_pose_tracks(session_id: str, slot: str, result: dict) -> dict:
    """只回傳目前原片的骨架；舊版側面資料沿用已存的四個關節。"""
    tracks = {}
    front = analyzed_front(session_id, result)
    for kind, track in result.get("poses", {}).items():
        path = video_store.get_web_path(session_id, kind)
        if path and track.get("file") == _file(path) and (kind == slot or front and kind == front["slot"]):
            tracks[kind] = {"rows": track["rows"]}
    if slot not in tracks and result.get("rows"):
        side = result.get("side") or "R"
        joints = {"shoulder": 6, "hip": 12, "knee": 14, "ankle": 16} if side == "R" else {
            "shoulder": 5, "hip": 11, "knee": 13, "ankle": 15}
        rows = []
        for row in result["rows"]:
            points = [None] * 17
            for name, index in joints.items():
                point = row[4].get(name) if len(row) > 4 and isinstance(row[4], dict) else None
                if point:
                    points[index] = point
            rows.append([round(row[0] + result.get("source_start_s", 0), 4), points])
        tracks[slot] = {"rows": rows}
    return tracks


def _in_clip_time(measured: dict, result: dict, lag: float = 0.0) -> dict:
    """整理成可儲存的內容；時間改為從分析起點起算，與骨架影片一致。"""
    series = {}
    for key, points in measured["series"].items():
        if key in CHART_SIGNALS:
            times = points[:, 0] + lag - result["source_start_s"]
            shown = (times >= 0) & (times <= result["analysis_end_s"])
            series[key] = [[round(float(time), 2), round(float(value), 2) if np.isfinite(value) else None]
                           for time, value in zip(times[shown], points[shown, 1])]
    signals = [{key: np.round(value, 2).tolist() if isinstance(value, (float, np.ndarray)) else value
                for key, value in signal.items()} for signal in measured["signals"]]
    return {"signals": signals, "series": series}
