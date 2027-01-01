"""Read EMG and resistance tables whatever their exact layout.

Handles: metadata lines above the header (Delsys / Trigno exports), comma,
semicolon or tab separators, one shared time column or one per channel
("X[s]"), volts or millivolts, no time column at all."""
import io
import re

import numpy as np
import pandas as pd

_TIME_NAME = re.compile(r"^(x\s*\[|time|timestamp|datetime|date|t$|t\s*[\[(]|sec|elapsed)", re.I)
_RES_WORDS = ("angle", "crank", "torque", "resist", "power", "cadence", "rpm", "watt", "pedal", "load")


def _is_num(s):
    try:
        float(s)
        return True
    except ValueError:
        return False


def find_header(text):
    """-> (rows to skip, has_header, separator) from the first lines of a file."""
    lines = [l for l in text.splitlines()[:200]]
    sep = max([",", ";", "\t"], key=lambda s: sum(l.count(s) for l in lines[:120]))
    cells = [[c.strip().strip('"') for c in l.split(sep)] for l in lines]

    def numeric(row):
        vals = [c for c in row if c != ""]
        return len(vals) >= 2 and sum(_is_num(c) for c in vals) >= 0.8 * len(vals)

    for i in range(len(cells) - 1):
        if numeric(cells[i]) and (i + 1 >= len(cells) or numeric(cells[i + 1])):
            if i > 0 and len(cells[i - 1]) >= len([c for c in cells[i] if c != ""]) and not numeric(cells[i - 1]):
                return i - 1, True, sep
            return i, False, sep
    # no numeric row at all (e.g. datetime strings in the first column): header = first row with most cells
    width = max(len(c) for c in cells) if cells else 0
    for i, c in enumerate(cells):
        if len(c) == width:
            return i, True, sep
    return 0, True, sep


def read_table(path_or_buf, nrows=None):
    if isinstance(path_or_buf, (bytes, bytearray)):
        head = path_or_buf[:65536].decode("utf-8-sig", "replace")
        src = io.BytesIO(path_or_buf)
    else:
        with open(path_or_buf, "rb") as f:
            head = f.read(65536).decode("utf-8-sig", "replace")
        src = path_or_buf
    skip, has_header, sep = find_header(head)
    df = pd.read_csv(src, sep=sep, skiprows=skip, header=0 if has_header else None, nrows=nrows,
                     encoding="utf-8-sig", encoding_errors="replace", low_memory=False,
                     skip_blank_lines=True, on_bad_lines="skip")
    if not has_header:
        df.columns = [f"col{i + 1}" for i in range(df.shape[1])]
    df.columns = [str(c).strip() for c in df.columns]
    df = df.loc[:, [c for c in df.columns if not c.startswith("Unnamed") or df[c].notna().any()]]
    return df


def sniff_kind(df):
    """emg | resistance | other, from the header and the sampling rate."""
    cols = [c.lower() for c in df.columns]
    numeric = [c for c in df.columns if pd.to_numeric(df[c], errors="coerce").notna().mean() > 0.8]
    if len(df) < 5 or not numeric:
        return "other"                    # a text file, not a table of measurements
    if any("emg" in c for c in cols):
        return "emg"
    if any(w in c for c in cols for w in _RES_WORDS):
        return "resistance"
    tcol = next((c for c in df.columns if _TIME_NAME.match(c)), None)
    if tcol is not None:
        t = pd.to_numeric(df[tcol], errors="coerce").dropna().to_numpy()
        if len(t) > 10 and t[-1] > t[0]:
            fs = (len(t) - 1) / (t[-1] - t[0])
            fs = fs * 1000 if fs < 20 else fs
            return "emg" if fs >= 500 else "resistance"
    return "other"


def _clean_channel(col):
    """'R Vastus Lateralis: EMG 1 [V]' -> 'R Vastus Lateralis'"""
    s = re.sub(r"[\[(]\s*[mµu]?v\s*[\])]", "", col, flags=re.I)
    s2 = re.sub(r"[:\-_ ]*\bemg\b[ ._]*\d*\s*$", "", s, flags=re.I).strip(" :-_")
    return re.sub(r"\s+", " ", s2 or s).strip()[:60] or col[:60]


def parse_emg(path, default_fs=2000.0, channel_names=None):
    """-> dict(data float32 [n, channels] in mV, names, fs_file or None, unit_in, notes[])"""
    df = read_table(path)
    notes = []
    time_cols = [c for c in df.columns if _TIME_NAME.match(c)]
    # a wall-clock column (seconds since 1970, stamped by the recording PC) is not a muscle
    clock_cols = [c for c in df.columns if c not in time_cols and (
        any(w in c.lower() for w in ("clock", "epoch", "unix"))
        or pd.to_numeric(df[c], errors="coerce").median() > 1e9)]
    emg_cols = [c for c in df.columns if "emg" in c.lower() and c not in time_cols + clock_cols]
    if not emg_cols:
        emg_cols = [c for c in df.columns if c not in time_cols + clock_cols]
    num = df[emg_cols].apply(pd.to_numeric, errors="coerce")
    num = num.loc[:, num.notna().sum() > 0.5 * num.notna().sum().max()]
    emg_cols = list(num.columns)
    if not emg_cols:
        raise ValueError("No numeric EMG column found.")
    n = int(num.notna().all(axis=1).sum())           # channels may differ in length: keep full rows
    num = num[num.notna().all(axis=1)]
    data = np.array(num, dtype=np.float64)

    fs_file = None
    if time_cols:
        t = pd.to_numeric(df[time_cols[0]], errors="coerce").dropna().to_numpy()
        if len(t) > 10 and t[-1] > t[0]:
            fs_file = (len(t) - 1) / (t[-1] - t[0])
            if fs_file < 20:                         # the column was in milliseconds
                fs_file *= 1000
    if fs_file is None:
        notes.append(f"No usable time column: sampling rate assumed to be {default_fs:g} Hz.")

    header = " ".join(emg_cols).lower()
    p999 = float(np.percentile(np.abs(data), 99.9)) if data.size else 0.0
    if "mv" in header:
        unit = "mV"
    elif "uv" in header or "µv" in header:
        unit = "uV"
    elif re.search(r"[\[(:]\s*v\s*[\])]?", header):
        unit = "V"
    else:
        unit = "V" if p999 < 0.05 else "mV"
        notes.append(f"Unit not given in the header; taken as {unit} from the amplitude.")
    data *= {"V": 1000.0, "mV": 1.0, "uV": 0.001}[unit]

    names = [_clean_channel(c) for c in emg_cols]
    if channel_names and len(channel_names) == len(names):
        names = [str(c)[:60] for c in channel_names]
    clock0 = fs_clock = None
    if clock_cols:
        ck = pd.to_numeric(df[clock_cols[0]], errors="coerce").to_numpy(dtype=np.float64)
        if np.isfinite(ck).all() and len(ck) > 100 and ck[-1] - ck[0] > 5 and ck[0] > 1e9:
            if ck[0] > 1e11:
                ck = ck / 1000.0                                 # milliseconds
            fs_clock = (len(ck) - 1) / (ck[-1] - ck[0])
            # samples arrive in blocks and are stamped on arrival: the earliest a sample can be
            # placed is the tightest of "stamp - its position in the stream"
            clock0 = float(np.min(ck - np.arange(len(ck)) / fs_clock))
    return {"data": data.astype(np.float32), "names": names, "fs_file": fs_file,
            "unit_in": unit, "notes": notes, "rows": n, "clock0": clock0, "fs_clock": fs_clock}


def _to_seconds(col):
    """A time column of any kind -> seconds from its first value."""
    num = pd.to_numeric(col, errors="coerce")
    if num.notna().mean() > 0.9:
        t = num.to_numpy(dtype=np.float64)
        t0 = t[np.isfinite(t)][0]
        if t0 > 1e11:
            scale = 1e-3                             # epoch milliseconds
        elif t0 > 1e9:
            scale = 1.0                              # epoch seconds
        else:
            d = np.nanmedian(np.diff(t))
            scale = 1e-3 if d >= 2 else 1.0          # steps of 2 or more: milliseconds
        return (t - t0) * scale
    dt = pd.to_datetime(col, errors="coerce", format="mixed")
    if dt.notna().mean() > 0.9:
        return (dt - dt.dropna().iloc[0]).dt.total_seconds().to_numpy()
    td = pd.to_timedelta(col, errors="coerce")
    if td.notna().mean() > 0.9:
        return (td - td.dropna().iloc[0]).dt.total_seconds().to_numpy()
    raise ValueError("The time column could not be read.")


def parse_resistance(path, default_fs=50.0):
    """-> DataFrame with t_s, angle_deg, torque_left, torque_right, torque_total,
    cadence_rpm, power_w, resistance (NaN where absent) + extra columns; and notes."""
    df = read_table(path)
    notes = []
    low = {c: c.lower().replace(" ", "").replace("_", "") for c in df.columns}
    used = set()

    def pick(test):
        for c, l in low.items():
            if c not in used and test(l):
                used.add(c)
                return c
        return None

    c_time = pick(lambda l: bool(_TIME_NAME.match(l)))
    c_angle = pick(lambda l: "angle" in l or l in ("deg", "position"))
    # left/right torque - not a left/right balance (%) or power (W) column, which stay in "extra"
    not_torque = lambda l: any(w in l for w in ("balance", "percent", "pct", "power", "watt"))
    c_left = pick(lambda l: ("left" in l and not not_torque(l)) or l.endswith("torquel") or l in ("l", "tl"))
    c_right = pick(lambda l: ("right" in l and not not_torque(l)) or l.endswith("torquer") or l in ("r", "tr"))
    c_total = pick(lambda l: "torque" in l)
    c_cad = pick(lambda l: "cadence" in l or "rpm" in l)
    c_pow = pick(lambda l: "power" in l or "watt" in l)
    c_res = pick(lambda l: "resist" in l or "load" in l or "level" in l or "grade" in l)

    out = pd.DataFrame()
    starts_at = None
    if c_time:
        out["t_s"] = _to_seconds(df[c_time])
        first = pd.to_numeric(df[c_time], errors="coerce").dropna()
        if len(first) > 0.9 * len(df) and 0 <= first.min() < 1e6 and np.nanmedian(np.diff(first)) < 2:
            starts_at = float(first.min())            # a plain seconds column: the recording program's own clock
    else:
        out["t_s"] = np.arange(len(df)) / default_fs
        notes.append(f"No time column: {default_fs:g} rows per second assumed.")
    f = lambda c: pd.to_numeric(df[c], errors="coerce").to_numpy(dtype=np.float64) if c else np.full(len(df), np.nan)
    out["angle_deg"] = f(c_angle)
    out["torque_left"], out["torque_right"] = f(c_left), f(c_right)
    out["torque_total"] = f(c_total)
    out["cadence_rpm"], out["power_w"], out["resistance"] = f(c_cad), f(c_pow), f(c_res)
    extra = [c for c in df.columns if c not in used and pd.to_numeric(df[c], errors="coerce").notna().mean() > 0.9]
    for c in extra:
        out["x:" + c] = pd.to_numeric(df[c], errors="coerce").to_numpy()
    out = out[np.isfinite(out["t_s"])].sort_values("t_s").drop_duplicates("t_s").reset_index(drop=True)
    if len(out) < 3:
        raise ValueError("The resistance file has fewer than 3 usable rows.")
    t = out["t_s"].to_numpy()

    if c_angle:
        a = out["angle_deg"].to_numpy()
        if np.nanmax(np.abs(a)) <= 6.6:              # radians
            a = np.degrees(a)
            notes.append("Crank angle looked like radians and was converted to degrees.")
        out["angle_deg"] = np.mod(a, 360.0)
    if not c_total and (c_left or c_right):
        out["torque_total"] = np.nansum([out["torque_left"], out["torque_right"]], axis=0)

    omega = None                                      # rad/s from the crank angle
    if c_angle and out["angle_deg"].notna().sum() > 10:
        un = np.unwrap(np.radians(out["angle_deg"].interpolate().bfill().to_numpy()))
        omega = np.gradient(un, t)
        dt = float(np.median(np.diff(t)))
        k = max(3, int(round(0.5 / dt)) | 1)          # 0.5 s smoothing
        omega = pd.Series(omega).rolling(k, center=True, min_periods=1).median() \
                  .rolling(k, center=True, min_periods=1).mean().to_numpy()
    if not c_cad and omega is not None:
        out["cadence_rpm"] = np.abs(omega) * 60 / (2 * np.pi)
        notes.append("Cadence derived from the crank angle.")
    if not c_pow and omega is not None and out["torque_total"].notna().any():
        out["power_w"] = out["torque_total"].to_numpy() * np.abs(omega)
        notes.append("Power derived as torque x angular velocity.")
    cols = {"time": c_time, "angle": c_angle, "torque_left": c_left, "torque_right": c_right,
            "torque": c_total, "cadence": c_cad, "power": c_pow, "resistance": c_res, "extra": extra,
            "starts_at_s": starts_at}
    return out, notes, cols
