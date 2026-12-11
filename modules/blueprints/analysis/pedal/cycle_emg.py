"""EMG-to-pedal clock mapping shared by the continuous pedal + EMG analysis.

The per-cycle EMG view now uses the video cycles (see ``video/cycle_emg.py``);
only the clock resolution below is still needed here.
"""

from __future__ import annotations

from modules.blueprints.analysis.pedal.angle_emg import _fit_clock, _shared_clock


def _resolve_clock(t, envelope, events, fs, emg_clock, pedal_path, settings):
    """Map EMG sample time -> pedal-session time as session_t = (t - intercept) / scale.

    Reuses the angle pipeline's clock logic, but NOT its expected-angle template
    (which only exists to pin absolute phase).  Order: manual, rhythm fit, shared
    wall clock.  Returns (session_t, meta)."""
    if settings.scale is not None:
        scale = settings.scale
        offset = settings.offset_s or 0.0
        return t / scale + offset, {"state": "手動時間比例", "scale": float(scale)}
    estimated, candidates = _fit_clock(t, envelope, events, fs)
    if estimated is not None and candidates and "intercept" in candidates[0]:
        scale = float(estimated)
        intercept = float(candidates[0]["intercept"])
        return (t - intercept) / scale, {"state": "自動校正（節奏對齊）", "scale": scale,
                                          "correlation": candidates[0].get("correlation"),
                                          "residual_std_s": candidates[0].get("residual_std_s")}
    shared = _shared_clock(emg_clock, t, pedal_path)
    if shared is not None:
        scale = shared["scale"]
        return t / scale + shared["offset_s"], {"state": "自動校正（共用時鐘）", "scale": float(scale),
                                                 "residual_std_s": shared["residual_std_s"]}
    raise ValueError("無法可靠對齊 EMG 與踏板時間。請檢查同步，或輸入已量測的時間比例。")
