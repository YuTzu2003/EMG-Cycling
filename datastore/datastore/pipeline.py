"""What the worker does: unpack a ZIP into records, then process each record."""
import hashlib
import json
import shutil
import subprocess
import zipfile
from datetime import timedelta
from pathlib import Path, PurePosixPath

import numpy as np
import pandas as pd

import config
from . import analysis, db, jobs, naming, parsers

SKIP = ("__MACOSX/", ".DS_Store", "Thumbs.db", "desktop.ini")


def storage(rel=""):
    return config.STORAGE_DIR / rel


# --------------------------------------------------------------------------- ingest

def clock_start(z, files):
    """When the recording started, by its own clock: a table with a wall-clock column
    (seconds since 1970) next to a seconds-since-start column, as the pedal file has
    (timestamp, session_seconds). -> datetime in the configured zone, or None."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    for name, kind in files.items():
        if kind != "resistance":
            continue
        try:
            with z.open(name) as f:
                head = f.read(65536)
            df = parsers.read_table(head[:head.rindex(b"\n")])
        except Exception:
            continue
        num = df.apply(pd.to_numeric, errors="coerce")
        wall = [c for c in num.columns if num[c].notna().mean() > 0.9 and 1e9 < num[c].median() < 1e11]
        rel = [c for c in num.columns if c not in wall and parsers._TIME_NAME.match(c.lower().replace("session_", ""))
               and num[c].notna().mean() > 0.9 and 0 <= num[c].min() < 1e6]
        if wall and rel:
            start = float((num[wall[0]] - num[rel[0]]).median())
            return datetime.fromtimestamp(start, timezone.utc).astimezone(ZoneInfo(config.TIMEZONE))
    return None


def ingest(job, report):
    up = db.q1("SELECT * FROM upload WHERE id=%s", (job["upload_id"],))
    zpath = storage(up["stored_path"])
    report(0.02, "Reading the ZIP")
    with zipfile.ZipFile(zpath) as z:
        infos = {i.filename: i for i in z.infolist()
                 if not i.is_dir() and not any(s in i.filename for s in SKIP)}
        if not infos:
            raise ValueError("The ZIP holds no files.")
        man = next((n for n in infos if PurePosixPath(n).name.lower() == "manifest.json"), None)
        man_text = z.read(man).decode("utf-8-sig") if man else None
        recs = naming.assign(list(infos), man_text, up["form_datetime"], up["form_subject"], up["filename"])

        # tables whose name does not say what they are: look at the header
        for r in recs.values():
            for name, kind in r["files"].items():
                if kind is None:
                    with z.open(name) as f:
                        head = f.read(262144)
                    try:
                        head = head[:head.rindex(b"\n")]
                        r["files"][name] = parsers.sniff_kind(parsers.read_table(head))
                    except Exception:
                        r["files"][name] = "other"

        # records named by date only: the time of day comes from the recording's own clock
        rekeyed = {}
        for key, r in recs.items():
            notes = []
            if r.get("date_only"):
                start = clock_start(z, r["files"])
                if start is not None and start.date() == r["datetime"].date():
                    r["datetime"], r["source"] = start, "filename+clock"
                    key = naming.make_key(start, r["subject"])
                else:
                    notes.append("The file names give the date only and no clock time was found in the pedal file: "
                                 "the record is filed at 00:00:00.")
            if r.get("manifest_unused"):
                notes.append("manifest.json: not used: " + ", ".join(r["manifest_unused"]) + " (the files name the "
                             "subject and date themselves, and the offsets are measured from the recording).")
            r["ingest_notes"] = notes
            rekeyed[key] = r
        recs = rekeyed

        record_ids = []
        total = sum(i.file_size for i in infos.values()) or 1
        done = 0
        for key, r in recs.items():
            with db.conn() as c:
                c.execute("INSERT INTO subject (subject_id) VALUES (%s) ON CONFLICT DO NOTHING", (r["subject"],))
                row = c.execute(
                    """INSERT INTO record (record_key, subject_id, recorded_at, upload_id, key_source, notes, status)
                       VALUES (%s,%s,%s,%s,%s,%s,'processing')
                       ON CONFLICT (record_key) DO UPDATE SET upload_id=EXCLUDED.upload_id, status='processing',
                           notes=COALESCE(EXCLUDED.notes, record.notes)
                       RETURNING id""",
                    (key, r["subject"], r["datetime"], up["id"], r["source"], r.get("notes") or up["notes"])).fetchone()
                rid = row["id"]
                if r.get("emg_fs"):
                    c.execute("UPDATE record SET emg_fs_override=%s WHERE id=%s", (float(r["emg_fs"]), rid))
                for col in ("video_offset_s", "res_offset_s"):
                    if r.get(col) is not None:
                        c.execute(f"UPDATE record SET {col}=%s WHERE id=%s", (float(r[col]), rid))
                if r.get("channels"):
                    c.execute("INSERT INTO record_result (record_id, name, data) VALUES (%s,'channel_names',%s) "
                              "ON CONFLICT (record_id, name) DO UPDATE SET data=EXCLUDED.data",
                              (rid, json.dumps(r["channels"])))
                c.execute("INSERT INTO record_result (record_id, name, data) VALUES (%s,'ingest_notes',%s) "
                          "ON CONFLICT (record_id, name) DO UPDATE SET data=EXCLUDED.data",
                          (rid, json.dumps(r.get("ingest_notes") or [])))
            raw = storage(f"records/{key}/raw")
            raw.mkdir(parents=True, exist_ok=True)
            taken = set()
            for name, kind in r["files"].items():
                base = _safe_name(name, taken)
                h = hashlib.sha256()
                with z.open(name) as src, open(raw / base, "wb") as dst:
                    while chunk := src.read(4 << 20):
                        h.update(chunk)
                        dst.write(chunk)
                        done += len(chunk)
                        report(0.02 + 0.18 * done / total, f"Unpacking {key}: {base}")
                db.ex("""INSERT INTO record_file (record_id, kind, name, rel_path, size_bytes, sha256, meta)
                         VALUES (%s,%s,%s,%s,%s,%s,%s)
                         ON CONFLICT (record_id, name) DO UPDATE SET kind=EXCLUDED.kind, size_bytes=EXCLUDED.size_bytes,
                             sha256=EXCLUDED.sha256, rel_path=EXCLUDED.rel_path, added_at=now()""",
                      (rid, kind, base, f"records/{key}/raw/{base}", infos[name].file_size, h.hexdigest(),
                       json.dumps({"zip_path": name, **({"view": naming.view_of(name)} if kind == "video" else {})})))
            # the biggest file of each kind is the one that is processed and shown
            db.ex("""UPDATE record_file f SET is_primary = (f.id = (
                         SELECT id FROM record_file g WHERE g.record_id=f.record_id AND g.kind=f.kind
                         ORDER BY size_bytes DESC NULLS LAST, id LIMIT 1))
                     WHERE f.record_id=%s""", (rid,))
            # of several videos, the side view is the one the crank angle is measured in
            side = db.q1("""SELECT id FROM record_file WHERE record_id=%s AND kind='video' AND meta->>'view'='side'
                            ORDER BY size_bytes DESC LIMIT 1""", (rid,))
            if side:
                db.ex("UPDATE record_file SET is_primary = (id=%s) WHERE record_id=%s AND kind='video'", (side["id"], rid))
            record_ids.append((rid, key))

    errors = []
    for i, (rid, key) in enumerate(record_ids):
        lo = 0.2 + 0.8 * i / len(record_ids)
        hi = 0.2 + 0.8 * (i + 1) / len(record_ids)
        try:
            process(rid, lambda f, m: report(lo + (hi - lo) * f, f"{key}: {m}"))
        except Exception as e:                     # one bad record must not stop the others
            db.ex("UPDATE record SET status='failed' WHERE id=%s", (rid,))
            _save(rid, "error", {"message": str(e)})
            errors.append(f"{key}: {e}")
    db.ex("UPDATE job SET params = params || %s WHERE id=%s",
          (json.dumps({"records": [k for _, k in record_ids]}), job["id"]))
    if errors:
        raise RuntimeError("; ".join(errors))
    return f"{len(record_ids)} record(s): " + ", ".join(k for _, k in record_ids)


def _safe_name(zip_name, taken):
    p = PurePosixPath(zip_name)
    base = "".join(ch if ch.isalnum() or ch in "._- ()" else "_" for ch in p.name).strip(". ") or "file"
    if base.lower() in taken and len(p.parts) > 1:
        base = "".join(ch if ch.isalnum() else "_" for ch in p.parts[-2]) + "_" + base
    n = 1
    stem, suf = Path(base).stem, Path(base).suffix
    while base.lower() in taken:
        n += 1
        base = f"{stem}_{n}{suf}"
    taken.add(base.lower())
    return base


# --------------------------------------------------------------------------- process

def _save(rid, name, data):
    db.ex("""INSERT INTO record_result (record_id, name, data) VALUES (%s,%s,%s)
             ON CONFLICT (record_id, name) DO UPDATE SET data=EXCLUDED.data, created_at=now()""",
          (rid, name, json.dumps(data)))


def _emg_chunks(start, seconds=86400):
    """Chunks of emg_sample that can hold this record: [(name, is_compressed)]"""
    return db.q("""SELECT format('%%I.%%I', chunk_schema, chunk_name) AS name, is_compressed
                   FROM timescaledb_information.chunks
                   WHERE hypertable_name='emg_sample' AND range_end > %s AND range_start <= %s""",
                (start, start + timedelta(seconds=seconds)))


def _decompress(start):
    """Before rewriting a record's samples: open its chunk again."""
    for ch in _emg_chunks(start):
        if ch["is_compressed"]:
            db.ex("SELECT decompress_chunk(%s::regclass, if_compressed => true)", (ch["name"],))


def _compress(start):
    """Compress the same chunks _decompress opened (a record never runs longer than a day)."""
    if not config.COMPRESS_EMG:
        return None
    try:
        for ch in _emg_chunks(start):
            if not ch["is_compressed"]:
                db.ex("SELECT compress_chunk(%s::regclass, if_not_compressed => true)", (ch["name"],))
        return True
    except Exception as e:           # e.g. Apache edition of TimescaleDB: no compression
        return str(e).splitlines()[0]


def process(rid, report):
    """(Re)compute everything for one record from its raw files. Safe to repeat."""
    rec = db.q1("SELECT * FROM record WHERE id=%s", (rid,))
    files = db.q("SELECT * FROM record_file WHERE record_id=%s AND is_primary AND kind<>'proxy'", (rid,))
    prim = {f["kind"]: f for f in files}
    db.ex("UPDATE record SET status='processing' WHERE id=%s", (rid,))
    db.ex("DELETE FROM record_result WHERE record_id=%s AND name NOT IN ('channel_names', 'ingest_notes', 'res_offset_auto')", (rid,))
    start = rec["recorded_at"]
    start_us = db.pg_micros(start)
    duration = 0.0
    quality = {"notes": [], "warnings": []}
    kept = db.q1("SELECT data FROM record_result WHERE record_id=%s AND name='ingest_notes'", (rid,))
    quality["notes"] += (kept["data"] if kept else [])
    feat = res_df = None
    names = []

    # how long the recording lasted by the recording program's clock (from the pedal / resistance tables)
    program_s = None
    for f in db.q("SELECT rel_path FROM record_file WHERE record_id=%s AND kind='resistance'", (rid,)):
        try:
            d0, _, c0 = parsers.parse_resistance(storage(f["rel_path"]))
            if c0.get("starts_at_s") is not None:
                program_s = max(program_s or 0.0, float(d0["t_s"].iloc[-1]) + c0["starts_at_s"])
        except Exception:
            pass

    # ---- EMG
    if "emg" in prim:
        report(0.02, "Reading the EMG file")
        cn = db.q1("SELECT data FROM record_result WHERE record_id=%s AND name='channel_names'", (rid,))
        emg = parsers.parse_emg(storage(prim["emg"]["rel_path"]), config.DEFAULT_EMG_FS, cn["data"] if cn else None)
        data, names = emg["data"], emg["names"]
        fs = rec["emg_fs_override"] or emg["fs_file"] or config.DEFAULT_EMG_FS
        n, nch = data.shape
        fs_source = "set by user" if rec["emg_fs_override"] else ("time column" if emg["fs_file"] else "default")
        # Does the time column agree with how long the recording lasted? If it does not and the
        # usual rate does, the time column is wrong (seen with 1925.93 Hz written for 2000 Hz).
        if not rec["emg_fs_override"] and emg.get("fs_clock"):
            # the file carries the PC's clock for every sample: that says how fast the samples really came
            if abs(emg["fs_clock"] - config.DEFAULT_EMG_FS) < 0.01 * config.DEFAULT_EMG_FS:
                fs = config.DEFAULT_EMG_FS
            else:
                fs = round(emg["fs_clock"], 1)
            fs_source = "clock column of the EMG file"
            if emg["fs_file"] and abs(emg["fs_file"] - fs) > 0.01 * fs:
                quality["warnings"].append(
                    f"The EMG file's time column implies {emg['fs_file']:.2f} Hz, but by the clock column in the same "
                    f"file the samples came at {emg['fs_clock']:.1f} Hz. {fs:g} Hz is used.")
        elif not rec["emg_fs_override"] and emg["fs_file"] and program_s and program_s > 20:
            by_file, by_default = n / emg["fs_file"], n / config.DEFAULT_EMG_FS
            if abs(by_file - program_s) > 0.02 * program_s and abs(by_default - program_s) < 0.01 * program_s:
                fs, fs_source = config.DEFAULT_EMG_FS, "length of the recording"
                quality["warnings"].append(
                    f"The EMG file's time column implies {emg['fs_file']:.2f} Hz, which would make the EMG "
                    f"{by_file:.1f} s long, but the recording lasted {program_s:.1f} s by the recording program's "
                    f"clock. That fits {config.DEFAULT_EMG_FS:g} Hz ({by_default:.1f} s), so {config.DEFAULT_EMG_FS:g} Hz is used.")
        if emg.get("clock0"):
            p0 = _program_epoch(rid)
            if p0 is not None and abs(emg["clock0"] - p0) < 30:
                rec["_emg_delay"] = emg["clock0"] - p0
                quality["notes"].append(
                    f"EMG sample 0 was taken {rec['_emg_delay']:.3f} s after the recording program's time zero "
                    "(clock column of the EMG file against the pedal file's clock); pedal, resistance and video "
                    "are placed on the EMG clock with that in mind.")
        quality["notes"] += emg["notes"]
        quality["emg"] = {"samples": n, "channels": nch, "unit_in_file": emg["unit_in"],
                          "fs_file": round(emg["fs_file"], 3) if emg["fs_file"] else None,
                          "fs_used": round(fs, 3), "fs_source": fs_source}
        chk = analysis.check_sampling_rate(data, fs)
        if chk:
            quality["emg"]["mains_check"] = chk
            if chk.get("suggested_fs"):
                quality["warnings"].append(
                    f"Mains hum appears at {chk['peak_hz']} Hz instead of {chk['mains_hz']:g} Hz. "
                    f"The sampling rate is probably {chk['suggested_fs']:g} Hz, not {fs:g} Hz. "
                    f"Set it on the Overview page and process again.")
        t_s = np.arange(n, dtype=np.float64) / fs
        times = start_us + np.round(t_s * 1e6).astype(np.int64)
        _decompress(start)
        with db.conn() as c, c.cursor() as cur:
            cur.execute("DELETE FROM emg_sample WHERE record_id=%s", (rid,))
            cur.execute("DELETE FROM emg_feature WHERE record_id=%s", (rid,))
            cur.execute("DELETE FROM emg_channel WHERE record_id=%s", (rid,))
            cur.executemany("INSERT INTO emg_channel VALUES (%s,%s,%s)", [(rid, i, nm) for i, nm in enumerate(names)])
            cols = [("time", "timestamptz"), ("record_id", "int4"), ("channel", "int2"),
                    ("t_s", "float8"), ("mv", "float4")]
            for ch in range(nch):
                report(0.05 + 0.35 * ch / nch, f"Storing EMG channel {ch + 1} of {nch}")
                db.copy_binary(cur, "emg_sample", cols,
                               [times, np.full(n, rid), np.full(n, ch), t_s, data[:, ch]])
            report(0.42, "Computing EMG features")
            ft, rms, mav, mdf, mnf = analysis.emg_features(data, fs)
            ftimes = start_us + np.round(ft * 1e6).astype(np.int64)
            fcols = [("time", "timestamptz"), ("record_id", "int4"), ("channel", "int2"), ("t_s", "float8"),
                     ("rms", "float4"), ("mav", "float4"), ("mdf", "float4"), ("mnf", "float4")]
            m = len(ft)
            for ch in range(nch):
                db.copy_binary(cur, "emg_feature", fcols,
                               [ftimes, np.full(m, rid), np.full(m, ch), ft, rms[:, ch], mav[:, ch],
                                np.nan_to_num(mdf[:, ch]), np.nan_to_num(mnf[:, ch])])
            cur.execute("UPDATE record SET emg_fs=%s, emg_fs_file=%s, emg_channels=%s WHERE id=%s",
                        (round(fs, 6), emg["fs_file"], nch, rid))
        report(0.55, "Compressing the stored EMG")
        done = _compress(start)
        if done is not True and done is not None:
            quality["notes"].append("Raw EMG is stored uncompressed (" + done + ").")
        report(0.6, "EMG quality and summary")
        q = analysis.emg_quality(data, fs, rms)
        by_flag = {}
        for i, item in enumerate(q):
            item["name"] = names[i]
            for fl in item["flags"]:
                by_flag.setdefault(fl, []).append(names[i])
        for fl, who in by_flag.items():
            quality["warnings"].append(f"{fl.capitalize()} on {len(who)} of {nch} EMG channels: " + ", ".join(who))
        quality["emg"]["per_channel"] = q
        _save(rid, "emg_summary", analysis.emg_summary(ft, rms, mdf, names))
        feat = (ft, rms)
        duration = max(duration, n / fs)
        del data
    else:
        _decompress(start)
        with db.conn() as c:
            for t in ("emg_sample", "emg_feature", "emg_channel"):
                c.execute(f"DELETE FROM {t} WHERE record_id=%s", (rid,))
        quality["notes"].append("No EMG file in this record.")

    # ---- resistance
    db.ex("DELETE FROM resistance_sample WHERE record_id=%s", (rid,))
    if "resistance" in prim:
        report(0.65, "Reading the resistance file")
        res_df, notes, cols = parsers.parse_resistance(storage(prim["resistance"]["rel_path"]))
        quality["notes"] += notes
        quality["resistance"] = {"columns_used": cols}
        xcols = [c for c in res_df.columns if c.startswith("x:")]
        base = ["angle_deg", "torque_left", "torque_right", "torque_total", "cadence_rpm", "power_w", "resistance"]
        nn = lambda v: None if v is None or not np.isfinite(v) else float(v)
        with db.conn() as c, c.cursor() as cur:
            with cur.copy("""COPY resistance_sample ("time", record_id, t_s, angle_deg, torque_left, torque_right,
                             torque_total, cadence_rpm, power_w, resistance, extra) FROM STDIN""") as cp:
                arr = res_df[["t_s"] + base].to_numpy(dtype=float)
                xarr = res_df[xcols].to_numpy(dtype=float) if xcols else None
                for i in range(len(arr)):
                    extra = json.dumps({k[2:]: nn(xarr[i, j]) for j, k in enumerate(xcols)}) if xcols else None
                    cp.write_row([start + timedelta(seconds=arr[i, 0]), rid, arr[i, 0]]
                                 + [nn(v) for v in arr[i, 1:]] + [extra])
        _save(rid, "resistance_summary", analysis.resistance_summary(res_df))
        auto = None if cols.get("starts_at_s") is None else round(cols["starts_at_s"] - float(rec.get("_emg_delay") or 0.0), 4)
        was_auto = db.q1("SELECT data FROM record_result WHERE record_id=%s AND name='res_offset_auto'", (rid,))
        if auto is not None and auto != 0 and (rec["res_offset_s"] == 0 or (was_auto and abs(was_auto["data"]["value"] - rec["res_offset_s"]) < 1e-6)):
            # the file's time column is the recording program's clock; the EMG clock starts _emg_delay later
            rec["res_offset_s"] = auto
            _save(rid, "res_offset_auto", {"value": auto})
            db.ex("UPDATE record SET res_offset_s=%s WHERE id=%s", (rec["res_offset_s"], rid))
        duration = max(duration, float(res_df["t_s"].iloc[-1]) + rec["res_offset_s"])
        if feat is not None:
            shifted = res_df.assign(t_s=res_df["t_s"] + rec["res_offset_s"])
            prof = analysis.crank_profile(feat[0], feat[1], names, shifted)
            if prof:
                _save(rid, "crank_profile", prof)

    # ---- video
    db.ex("DELETE FROM crank_sample WHERE record_id=%s", (rid,))
    db.ex("DELETE FROM body_sample WHERE record_id=%s", (rid,))
    vids = db.q("SELECT * FROM record_file WHERE record_id=%s AND kind='video' ORDER BY is_primary DESC, id", (rid,))
    if vids:
        report(0.66, "Checking the videos")
        try:
            duration = max(duration, _videos(rec, vids, feat, names, quality,
                                             lambda f, m: report(0.66 + 0.32 * f, m)))
        except Exception as e:                      # the EMG and resistance results must survive a video problem
            quality["warnings"].append(f"The videos could not be processed: {e}")

    _save(rid, "quality", quality)
    db.ex("UPDATE record SET status='ready', duration_s=%s, processed_at=now() WHERE id=%s", (duration or None, rid))
    jobs.cache_clear(rid)
    report(1.0, "Done")


def refresh_crank_profile(rid):
    """Recompute the EMG-by-crank-angle profile from the database (after the
    resistance offset was changed in the viewer)."""
    rec = db.q1("SELECT res_offset_s FROM record WHERE id=%s", (rid,))
    names = [r["name"] for r in db.q("SELECT name FROM emg_channel WHERE record_id=%s ORDER BY channel", (rid,))]
    res = db.q("""SELECT t_s, angle_deg, torque_left, torque_right, torque_total
                  FROM resistance_sample WHERE record_id=%s ORDER BY t_s""", (rid,))
    feat = db.q("SELECT t_s, channel, rms FROM emg_feature WHERE record_id=%s ORDER BY t_s, channel", (rid,))
    db.ex("DELETE FROM record_result WHERE record_id=%s AND name='crank_profile'", (rid,))
    if not names or not feat:
        return
    source = None
    if res and any(r["angle_deg"] is not None for r in res):
        df = pd.DataFrame(res).astype(float)
        df["t_s"] += rec["res_offset_s"]
    else:                                           # no crank angle in the resistance file: the one from the video
        crk = db.q("SELECT t_s, right_deg AS angle_deg FROM crank_sample WHERE record_id=%s ORDER BY t_s", (rid,))
        if not crk:
            return
        df = pd.DataFrame(crk).astype(float)
        for col in ("torque_left", "torque_right", "torque_total"):
            df[col] = np.nan
        source = "right crank, measured in the side video"
    nch = len(names)
    rms = np.array([f["rms"] for f in feat], dtype=float).reshape(-1, nch)
    t = np.array([f["t_s"] for f in feat[::nch]], dtype=float)
    prof = analysis.crank_profile(t, rms, names, df)
    if prof:
        if source:
            prof["angle_from"] = source
        _save(rid, "crank_profile", prof)
    jobs.cache_clear(rid)


# --------------------------------------------------------------------------- videos: crank angle and sync

def _program_epoch(rid):
    """Wall-clock time (seconds since 1970) of the recording program's time zero, from a table
    that has both a wall-clock column and a seconds-since-start column (the pedal file)."""
    for f in db.q("SELECT rel_path FROM record_file WHERE record_id=%s AND kind='resistance' ORDER BY size_bytes", (rid,)):
        try:
            df = parsers.read_table(storage(f["rel_path"]))
        except Exception:
            continue
        num = df.apply(pd.to_numeric, errors="coerce")
        wall = [c for c in num.columns if num[c].notna().mean() > 0.9 and 1e9 < num[c].median() < 1e11]
        rel = [c for c in num.columns if c not in wall and parsers._TIME_NAME.match(c.lower().replace("session_", ""))
               and num[c].notna().mean() > 0.9 and 0 <= num[c].min() < 1e6]
        if wall and rel:
            return float((num[wall[0]] - num[rel[0]]).median())
    return None


def _meter_mark(rid):
    """Crank position at which the pedal power meter marks a turn: the middle of what the
    recordings placed beyond doubt say, otherwise the value in config.py.
    -> (deg or None, where it comes from)"""
    rows = db.q("""SELECT data->'video_and_pedal'->>'meter_marks_turn_at_deg' AS d FROM record_result
                   WHERE name='sync' AND record_id<>%s AND data->'video_and_pedal'->>'decisive'='true'""", (rid,))
    vals = [float(r["d"]) for r in rows if r["d"] is not None]
    if vals:
        z = np.exp(1j * np.radians(vals)).mean()
        if abs(z) < 0.94:                                  # they disagree by more than about 20 deg: the meter was
            return None, None                              # refitted or changed between recordings, so no mark is known
        return float(np.degrees(np.angle(z)) % 360), f"{len(vals)} recording(s) placed beyond doubt"
    if config.METER_MARK_DEG is not None:
        return float(config.METER_MARK_DEG), "config.py (no recording placed beyond doubt yet)"
    return None, None


def _camera_start(rid):
    """Seconds after the program's time zero at which the main camera starts, from recordings
    placed beyond doubt (their middle value), otherwise from config.py. -> (s or None, source)"""
    rows = db.q("""SELECT data->>'video_starts_at_program_s' AS d FROM record_result
                   WHERE name='sync' AND record_id<>%s AND data->'video_and_pedal'->>'decisive'='true'""", (rid,))
    vals = [float(r["d"]) for r in rows if r["d"] is not None]
    if vals:
        return float(np.median(vals)), f"{len(vals)} recording(s) placed beyond doubt"
    if config.CAMERA_START_S is not None:
        return float(config.CAMERA_START_S), "config.py (no recording placed beyond doubt yet)"
    return None, None


def _write_jpg(path, image):
    """cv2.imwrite cannot handle every Windows path: encode in memory and write the bytes."""
    import cv2
    ok, buf = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 88])
    if ok:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(buf.tobytes())
    return ok


def _videos(rec, vids, feat, names, quality, report):
    """Everything that is done with the videos of a record. vids[0] is the main one (the
    side view when there is one). -> the end of the videos on the record's clock [s]

    1. crank and pedal angle from the main video (datastore/crank.py)
    2. its place on the record's clock from the turns the pedal power meter reports
       (datastore/sync.py); the other cameras follow from the sound tracks
    3. the angles are stored (crank_sample), EMG is laid over the pedal turn
    4. browser copies of the videos"""
    from . import crank, sync
    rid, start = rec["id"], rec["recorded_at"]
    main = vids[0]
    end = 0.0
    out = {"main_video": main["name"], "method": None}
    delay = float(rec.get("_emg_delay") or 0.0)        # EMG sample 0 comes this long after the program's time zero
    derived = storage(f"records/{rec['record_key']}/derived")
    for old in ("rider_side.jpg", "rider_front.jpg"):
        (derived / old).unlink(missing_ok=True)

    # 1. the angle
    res = None
    view = (main["meta"] or {}).get("view")
    if view in (None, "side"):
        try:
            res = crank.analyse_side(storage(main["rel_path"]), lambda f, m: report(0.4 * f, m))
            _save(rid, "video_analysis", res["found"])
            if res.get("_preview") is not None:
                _write_jpg(derived / "rider_side.jpg", res["_preview"])
        except Exception as e:
            quality["notes"].append(f"No crank angle from {main['name']}: {e}")
    else:
        quality["notes"].append(f"No side-view video: the crank angle is not measured ({main['name']} is a {view} view).")

    # 2. where the video sits on the record's clock
    offset, how = rec["video_offset_s"], "as set before (manifest or viewer)"
    ev = ev_file = None
    for f in db.q("SELECT name, rel_path FROM record_file WHERE record_id=%s AND kind='resistance' ORDER BY size_bytes", (rid,)):
        try:
            ev = sync.crank_events(parsers.read_table(storage(f["rel_path"])))
        except Exception:
            ev = None
        if ev:
            ev_file = f["name"]
            break
    if res is not None and ev:
        cam_start, cam_from = _camera_start(rid)
        # the crank position at which the meter marks a turn is only a last resort: it has been
        # seen to differ from one recording day to the next
        mark, mark_from = (None, None) if cam_start is not None else _meter_mark(rid)
        v = sync.video_to_meter(res["t_s"], res["right_deg"], ev, mark)
        p = sync.meter_to_program(ev, v["b"])
        if v["decisive"]:
            cam_start = None
        clear = v["decisive"] or cam_start is not None or (v["scatter_deg"] < 20 and v["placed_by"] == "the meter's mark")
        v["mark_known_from"] = mark_from
        out["video_and_pedal"] = {**{k: (round(x, 4) if isinstance(x, float) else x) for k, x in v.items() if k not in ("a", "b")},
                                  "pedal_file": ev_file, "accepted": clear, **p}
        out["video_and_pedal"].pop("c", None)
        if clear:
            by_turns = p["c"] - v["a"]                 # on the program's clock
            if v["decisive"]:
                program_start, how = by_turns, "crank turns: video against the pedal power meter"
            elif cam_start is not None:
                program_start = cam_start
                how = (f"the usual start of the camera, {cam_start:.3f} s after the recording program (from {cam_from}): "
                       "the cadence was too steady, or the turns too few, for the crank turns to fix it")
                if v["placed_by"] == "the meter's mark":
                    out["video_and_pedal"]["by_meter_mark_s"] = round(by_turns - delay, 3)
                    out["video_and_pedal"]["differs_from_meter_mark_s"] = round(cam_start - by_turns, 3)
            else:
                program_start = by_turns
                how = ("crank turns, with the crank position at which the power meter marks a turn "
                       f"({v['mark_deg_known']} deg, from {mark_from}): the cadence was too steady, or the turns too few, "
                       "for the turns alone to fix it")
            out["video_starts_at_program_s"] = round(program_start, 4)
            offset = program_start - delay
            db.ex("UPDATE record SET video_offset_s=%s WHERE id=%s", (round(offset, 4), rid))
        else:
            quality["warnings"].append("The video could not be placed on the pedal data with confidence "
                                       f"(scatter {v['scatter_deg']} deg, cadence too steady or too few turns, and the "
                                       "power meter's mark is not known); the video offset was left as it was.")
    elif res is not None:
        quality["notes"].append("No crank-turn times in the pedal data (columns crank_revolutions, crank_event_time): "
                                "the video offset is the one set in the manifest or the viewer.")
    out["method"] = how
    out["video_offset_s"] = round(float(offset), 4)

    # the other cameras, by sound
    cams = []
    for vf in vids[1:]:
        lag = None
        try:
            lag = sync.camera_lag(storage(main["rel_path"]), storage(vf["rel_path"]))
        except Exception:
            pass
        meta = {"lag_s": lag["lag_s"] if lag and lag["reliable"] else None}
        db.ex("UPDATE record_file SET meta = meta || %s WHERE id=%s", (json.dumps(meta), vf["id"]))
        vf["meta"] = {**(vf["meta"] or {}), **meta}
        cams.append({"video": vf["name"], "view": (vf["meta"] or {}).get("view"), **(lag or {"lag_s": None, "reliable": False})})
        if not (lag and lag["reliable"]):
            quality["warnings"].append(f"{vf['name']} could not be lined up with {main['name']} by sound; "
                                       "it is shown with the same offset.")
    if cams:
        out["cameras"] = {"reference": main["name"], "others": cams,
                          "lag_s_means": "seconds this camera started after the reference camera"}
    report(0.62, "Storing the crank angle")

    # 3. store, and lay the EMG over the turn
    if res is not None:
        t = res["t_s"] + offset
        us = db.pg_micros(start) + np.round(t * 1e6).astype(np.int64)
        n = len(t)
        with db.conn() as c, c.cursor() as cur:
            db.copy_binary(cur, "crank_sample",
                           [("time", "timestamptz"), ("record_id", "int4"), ("t_s", "float8"), ("right_deg", "float4"),
                            ("left_deg", "float4"), ("turn", "int4"), ("cadence_rpm", "float4")],
                           [us, np.full(n, rid), t, np.mod(res["right_deg"], 360.0), np.mod(res["left_deg"], 360.0),
                            np.floor(res["right_deg"] / 360.0).astype(np.int64), res["cadence_rpm"]])
        if feat is not None:
            have = db.q1("SELECT 1 AS x FROM record_result WHERE record_id=%s AND name='crank_profile'", (rid,))
            if not have:
                df = pd.DataFrame({"t_s": t, "angle_deg": np.mod(res["right_deg"], 360.0)})
                for col in ("torque_left", "torque_right", "torque_total"):
                    df[col] = np.nan
                prof = analysis.crank_profile(feat[0], feat[1], names, df)
                if prof:
                    prof["angle_from"] = "right crank, measured in the side video"
                    _save(rid, "crank_profile", prof)
            bursts = sync.bursts_by_angle(feat[0], feat[1], names, t, res["right_deg"], res["left_deg"])
            drift, used = sync.drift_deg(bursts)
            out["emg_against_crank"] = {
                "muscles": bursts, "drift_first_to_second_half_deg": drift, "muscles_in_drift": used,
                "reads_as": "centre_deg = where in the turn of its own leg's crank a muscle is most active; "
                            "sharpness near 0 = no link to the turn (EMG and crank out of step), above about 0.3 = clear"}
            sharp = [b["sharpness"] for b in bursts]
            if sharp and float(np.median(sharp)) < 0.15:
                quality["warnings"].append("The EMG bursts do not follow the crank angle from the video: the EMG and the "
                                           "video are probably out of step (wrong EMG sampling rate, or wrong offset).")
            elif drift is not None and abs(drift) > 25:
                quality["warnings"].append(f"The EMG bursts move by {drift} deg against the crank angle from the first to the "
                                           "second half of the recording: the EMG clock drifts against the video.")
    _save(rid, "sync", out)

    # 3b. body stability from the front view, against the crank angle
    front = next((vf for vf in vids[1:] if (vf["meta"] or {}).get("view") == "front"), None)
    if res is not None and front is not None:
        from . import stability
        lag = (front["meta"] or {}).get("lag_s")
        try:
            st = stability.analyse_front(storage(front["rel_path"]), res["t_s"], res["right_deg"], lag or 0.0,
                                         lambda f, m: report(0.42 + 0.2 * f, m))
            if st.get("_preview") is not None:
                _write_jpg(derived / "rider_front.jpg", st["_preview"])
            if st.get("failed"):
                _save(rid, "stability_failed", {"video": front["name"], "found": st["found"], "reason": st["failed"]})
                raise ValueError(st["failed"])
            keep = np.isfinite(st["right_deg"])
            tb = st["t_s"][keep] + offset + (lag or 0.0)
            cols = [("time", "timestamptz"), ("record_id", "int4"), ("t_s", "float8"), ("right_deg", "float4")]
            arrs = [db.pg_micros(start) + np.round(tb * 1e6).astype(np.int64), np.full(len(tb), rid), tb,
                    np.mod(st["right_deg"][keep], 360.0)]
            for key, col in (("head", "head_pct"), ("shoulders", "shoulders_pct"), ("hips", "hips_pct"),
                             ("trunk_lean", "trunk_lean_deg"), ("shoulder_tilt", "shoulder_tilt_deg"),
                             ("knee_right", "knee_right_pct"), ("knee_left", "knee_left_pct")):
                cols.append((col, "float4"))
                arrs.append(np.nan_to_num(st["series"][key][keep]))
            with db.conn() as c, c.cursor() as cur:
                db.copy_binary(cur, "body_sample", cols, arrs)
            pt = st["per_turn"]
            pt["t_s"] = [round(v + offset + (lag or 0.0), 3) for v in pt["t_s"]]
            _save(rid, "stability", {"video": front["name"], "lined_up_by_sound": lag is not None, "found": st["found"],
                                     "summary": st["summary"], "profile": st["profile"], "per_turn": pt})
            if st["found"]["left_right_swapped_by_model"]:
                quality["notes"].append("Front view: the pose model had left and right the wrong way round; "
                                        "they were set right from which knee rises with which pedal.")
        except Exception as e:
            quality["notes"].append(f"No body stability from {front['name']}: {e}")
    elif front is not None:
        quality["notes"].append(f"No body stability from {front['name']}: it needs the crank angle from a side view.")

    # 4. browser copies, details and the end of each video
    for i, vf in enumerate(vids):
        lo, hi = 0.65 + 0.35 * i / len(vids), 0.65 + 0.35 * (i + 1) / len(vids)
        meta = probe(storage(vf["rel_path"]))
        if meta is None:
            if i == 0:
                quality["notes"].append("ffprobe/ffmpeg not found: the videos are served as uploaded, "
                                        "without a duration check or a browser-friendly copy.")
            continue
        db.ex("UPDATE record_file SET meta = meta || %s WHERE id=%s", (json.dumps(meta), vf["id"]))
        lag = (vf["meta"] or {}).get("lag_s") or 0.0
        end = max(end, (meta.get("duration_s") or 0) + offset + lag)
        if needs_proxy(meta, vf):
            key = rec["record_key"]
            pname = "proxy.mp4" if i == 0 else f"proxy_{Path(vf['name']).stem}.mp4"
            out_rel = f"records/{key}/derived/{pname}"
            storage(out_rel).parent.mkdir(parents=True, exist_ok=True)
            old = db.q1("SELECT meta FROM record_file WHERE record_id=%s AND kind='proxy' AND name=%s", (rid, pname))
            if not (old and old["meta"].get("source_sha256") == vf["sha256"] and storage(out_rel).exists()):
                make_proxy(storage(vf["rel_path"]), storage(out_rel), meta,
                           lambda f: report(lo + (hi - lo) * f, f"Making a browser copy of {vf['name']} ({f:.0%})"))
                pm = probe(storage(out_rel)) or {}
                pm.update({"source_sha256": vf["sha256"], "source_id": vf["id"]})
                db.ex("""INSERT INTO record_file (record_id, kind, is_primary, name, rel_path, size_bytes, meta)
                         VALUES (%s,'proxy',%s,%s,%s,%s,%s)
                         ON CONFLICT (record_id, name) DO UPDATE SET size_bytes=EXCLUDED.size_bytes,
                             meta=EXCLUDED.meta, rel_path=EXCLUDED.rel_path, is_primary=EXCLUDED.is_primary""",
                      (rid, i == 0, pname, out_rel, storage(out_rel).stat().st_size, json.dumps(pm)))
                if i == 0:
                    quality["notes"].append("Browser-friendly H.264 copies of the videos were made for playback; "
                                            "the originals are kept for download.")
    return end


# --------------------------------------------------------------------------- video

def probe(path):
    exe = shutil.which("ffprobe")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "-v", "error", "-select_streams", "v:0", "-show_entries",
                              "stream=codec_name,width,height,avg_frame_rate,pix_fmt:format=duration,format_name",
                              "-of", "json", str(path)], capture_output=True, text=True, timeout=120)
        j = json.loads(out.stdout)
        s = j["streams"][0]
        num, den = (s.get("avg_frame_rate") or "0/1").split("/")
        return {"codec": s.get("codec_name"), "width": s.get("width"), "height": s.get("height"),
                "fps": round(float(num) / float(den), 3) if float(den) else None,
                "pix_fmt": s.get("pix_fmt"), "duration_s": round(float(j["format"]["duration"]), 3),
                "container": j["format"].get("format_name")}
    except Exception:
        return {}


def needs_proxy(meta, vf):
    if not shutil.which("ffmpeg") or not meta:
        return False
    ext = Path(vf["name"]).suffix.lower()
    return (meta.get("codec") != "h264" or ext not in (".mp4", ".m4v")
            or (meta.get("height") or 0) > config.PROXY_MAX_HEIGHT
            or (meta.get("fps") or 0) > 61
            or (meta.get("pix_fmt") or "yuv420p") != "yuv420p"
            or (vf["size_bytes"] or 0) > config.PROXY_MAX_MB * 1e6)


def make_proxy(src, dst, meta, on_progress):
    """H.264, at most 540 lines, a key frame every half second so dragging the
    progress bar lands quickly, index at the front of the file."""
    fps = min(meta.get("fps") or 30, 60) or 30
    cmd = [shutil.which("ffmpeg"), "-y", "-v", "error", "-progress", "pipe:1", "-i", str(src),
           "-vf", f"scale=-2:'min({config.PROXY_HEIGHT},ih)'", "-r", f"{fps:g}",
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-pix_fmt", "yuv420p",
           "-g", str(max(1, int(round(fps / 2)))), "-c:a", "aac", "-b:a", "96k",
           "-movflags", "+faststart", str(dst)]
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    total = meta.get("duration_s") or 0
    for line in p.stdout:
        if line.startswith("out_time_us=") and total:
            try:
                on_progress(min(1.0, int(line.split("=")[1]) / 1e6 / total))
            except ValueError:
                pass
    if p.wait() != 0:
        raise RuntimeError("ffmpeg failed: " + p.stderr.read()[-400:])
