"""前後段比較的統計檢定：把相鄰取樣併成互不重疊的時間區塊，再依肌肉數校正 p 值。

重疊的視窗與連續幾圈彼此相關，直接當成獨立樣本會把正常起伏誤判成變化；
每個區塊只算一個樣本，樣本數才符合實際的獨立資訊量。
"""
from __future__ import annotations

import numpy as np
from scipy.stats import ttest_ind

BLOCK_S = 5.0
MIN_BLOCKS = 3


def _block_means(times: np.ndarray, values: np.ndarray, window: tuple[float, float]) -> np.ndarray:
    """把時間範圍等分成每段約 5 秒，各取平均；範圍太短時回傳空陣列。"""
    start, stop = window
    count = round((stop - start) / BLOCK_S)
    if count < MIN_BLOCKS:
        return np.array([])
    usable = (times >= start) & (times <= stop) & np.isfinite(values)
    block = np.minimum(count - 1, ((times[usable] - start) / (stop - start) * count).astype(int))
    return np.array([values[usable][block == index].mean() for index in np.unique(block)])


def change_p_value(times, values, early: tuple[float, float], late: tuple[float, float]) -> float | None:
    """前段與後段平均是否不同（Welch t 檢定）；任一段不足 3 個區塊時不檢定。"""
    times, values = np.asarray(times, float), np.asarray(values, float)
    first, last = (_block_means(times, values, window) for window in (early, late))
    if min(len(first), len(last)) < MIN_BLOCKS:
        return None
    # 區塊平均完全沒有起伏時（頻率解析度有限時可能發生）無法估計誤差，不檢定。
    if min(first.std(), last.std()) <= 1e-6 * max(abs(first.mean()), abs(last.mean())):
        return None
    p_value = float(ttest_ind(first, last, equal_var=False).pvalue)
    return p_value if np.isfinite(p_value) else None


def adjust_for_count(p_values: list[float | None]) -> list[float | None]:
    """Holm 校正：同時檢定多條肌肉時，讓「至少一條誤報」的機率維持在設定值。"""
    adjusted: list[float | None] = [None] * len(p_values)
    ranked = sorted((p, index) for index, p in enumerate(p_values) if p is not None)
    running = 0.0
    for rank, (p, index) in enumerate(ranked):
        running = max(running, min(1.0, p * (len(ranked) - rank)))
        adjusted[index] = running
    return adjusted
