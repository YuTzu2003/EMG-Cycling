"""兩次測試的身體穩定度對照：各部位的數值與差異，以及每圈重複移動的曲線。"""
from __future__ import annotations

from modules.services import video_store

from .analysis import CHART_SIGNALS, saved_stability
from .stability import BINS, NAMES

METRICS = {"scatter_sd": "逐圈散佈 SD", "cycle_amp": "隨踩踏移動幅度", "slow_range": "緩慢位移範圍"}
VIEWS = {"side": ("側面：前後與上下移動", "% 軀幹長"), "front": ("正面：左右移動", "% 肩寬")}


def _load(tag: str, session_id: str, baseline: bool) -> dict:
    """一次測試的穩定度；沒有資料時在 notes 說明原因，analyse 表示分析影片後就會有。"""
    _slot, result = video_store.latest_video_analysis(session_id) or (None, {})
    views = saved_stability(session_id, result)
    test = {"tag": tag, "session_id": session_id, "analyse": not views and not baseline,
            "views": {name: {row["key"]: row for row in view.get("signals") or []} for name, view in views.items()}}
    if baseline:
        test["notes"] = [f"測試 {tag} 是基準測量，沒有影片分析。"]
    elif not result:
        test["notes"] = [f"測試 {tag} 還沒有分析影片。"]
    elif not views:
        test["notes"] = [f"測試 {tag} 的影片需要重新分析才有穩定度。"]
    else:
        test["notes"] = [f"測試 {tag}：{view['error']}" for view in views.values() if view.get("error")]
        if "front" not in views:
            test["notes"].append(f"測試 {tag} 沒有正面影片。")
    if cycles := result.get("cycles"):
        test["cadence_rpm"] = 60 * len(cycles) / (cycles[-1][1] - cycles[0][0])
        test["turns"] = len(cycles)
    return test


def compare_stability(first: tuple[str, bool], second: tuple[str, bool]) -> dict:
    """first、second 為（測試編號, 是否為基準測量）；差異以第二次減第一次計算。"""
    tests = [_load(tag, *test) for tag, test in (("A", first), ("B", second))]
    views = []
    for name, (title, unit) in VIEWS.items():
        found = [test["views"].get(name) or {} for test in tests]
        rows, charts = [], []
        for key, label in NAMES[name].items():
            pair = [signals.get(key) for signals in found]
            if not any(pair):
                continue
            metrics = [[row and row[metric] for row in pair] for metric in METRICS]
            rows.append({"label": label, "unit": unit if next(filter(None, pair))["unit"] == "%" else "度",
                         "metrics": [(a, b, b - a if None not in (a, b) else None) for a, b in metrics]})
            if key in CHART_SIGNALS:
                charts.append({"id": f"stability-{name}-{key}", "title": label, "unit": unit,
                               "series": [[[(index + .5) * 360 / BINS, value] for index, value in enumerate(row["cycle"])]
                                          if row else None for row in pair]})
        if rows:
            views.append({"title": title, "rows": rows, "charts": charts})
    return {"tests": tests, "views": views, "metrics": list(METRICS.values())}
