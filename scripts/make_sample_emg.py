"""產生一份測試用的原始 EMG CSV（time_seconds + 多通道，單位：伏特）。

格式與收集端 StreamWorker 寫出的相同：第一欄 time_seconds，其後為各 EMG 通道。
僅供入庫與下載流程的 demo／測試，不是真實量測資料。

用法：
    python scripts/make_sample_emg.py --out sample_emg.csv --seconds 30 --rate 1000
"""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

import numpy as np

MUSCLES = [
    "股直肌L", "股外側肌L", "股二頭肌L", "腓腸肌L",
    "股直肌R", "股外側肌R", "股二頭肌R", "腓腸肌R",
]


def generate(seconds: float, rate: float, channels: int, seed: int) -> tuple[np.ndarray, np.ndarray, list[str]]:
    rng = np.random.default_rng(seed)
    n = int(round(seconds * rate))
    t = np.arange(n) / rate
    cadence_hz = 70 / 60.0  # 約 70 rpm
    names = MUSCLES[:channels]
    data = np.empty((n, channels), dtype=np.float64)
    for c in range(channels):
        # 基線雜訊（伏特）+ 隨踩踏相位的活化包絡，各通道相位略不同
        phase = 2 * np.pi * (c / channels)
        envelope = 0.0003 + 0.0012 * np.clip(np.sin(2 * np.pi * cadence_hz * t + phase), 0, None)
        noise = rng.standard_normal(n)
        data[:, c] = envelope * noise
    return t, data, names


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--seconds", type=float, default=30.0)
    ap.add_argument("--rate", type=float, default=1000.0)
    ap.add_argument("--channels", type=int, default=8)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    t, data, names = generate(args.seconds, args.rate, args.channels, args.seed)
    out = Path(args.out)
    with out.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["time_seconds", *names])
        for i in range(len(t)):
            writer.writerow([f"{t[i]:.4f}", *(f"{v:.6f}" for v in data[i])])
    print(f"WROTE {out}  rows={len(t)}  channels={len(names)}  rate={args.rate}Hz  seconds={args.seconds}")


if __name__ == "__main__":
    main()
