"""The web application.  Start it with:  python web.py   (and  python worker.py  in a second window)"""
import csv
import hashlib
import io
import json
import shutil
import tempfile
import time
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote
from zoneinfo import ZoneInfo

import numpy as np
from flask import Flask, Response, abort, jsonify, render_template, request, send_file, stream_with_context

import config
from datastore import auth, db, jobs, naming, pipeline

app = Flask(__name__)
app.json.sort_keys = False
auth.init(app)          # accounts, sign-in, and who may do what (datastore/auth.py)
TZ = ZoneInfo(config.TIMEZONE)


@app.template_filter("dt")
def _dt(v):
    return v.astimezone(TZ).strftime("%Y-%m-%d %H:%M:%S") if v else ""


@app.template_filter("size")
def _size(n):
    if n is None:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


@app.template_filter("dur")
def _dur(s):
    if s is None:
        return ""
    return f"{int(s // 60)}:{s % 60:04.1f}"


def get_record(key):
    rec = db.q1("SELECT * FROM record WHERE record_key=%s", (key,))
    if not rec:
        abort(404)
    return rec


def results(rid):
    return {r["name"]: r["data"] for r in db.q("SELECT name, data FROM record_result WHERE record_id=%s", (rid,))}


def files_of(rid):
    return db.q("SELECT * FROM record_file WHERE record_id=%s ORDER BY kind='proxy', kind, name", (rid,))


def videos_of(rid):
    """The videos of a record, the main one first, each with the file a browser should
    play (its H.264 copy when there is one) and its start after the main video."""
    fl = files_of(rid)
    proxies = [f for f in fl if f["kind"] == "proxy"]
    out = []
    for v in sorted((f for f in fl if f["kind"] == "video"), key=lambda f: (not f["is_primary"], f["id"])):
        px = next((p for p in proxies if (p["meta"] or {}).get("source_id") == v["id"]
                   or (p["meta"] or {}).get("source_sha256") == v["sha256"]), None)
        if px is None and v["is_primary"]:
            px = next((p for p in proxies if p["name"] == "proxy.mp4"), None)
        m = v["meta"] or {}
        out.append({"id": v["id"], "name": v["name"], "view": m.get("view"), "play": px or v, "is_proxy": px is not None,
                    "lag_s": 0.0 if v["is_primary"] else (m.get("lag_s") or 0.0),
                    "fps": ((px or v)["meta"] or {}).get("fps") or m.get("fps"),
                    "duration_s": ((px or v)["meta"] or {}).get("duration_s") or m.get("duration_s")})
    return out


# =========================================================================== pages

def service_status():
    st = {"postgres": None, "timescaledb": None, "redis": jobs.redis_ok(), "worker": jobs.worker_alive(),
          "ffmpeg": bool(shutil.which("ffmpeg")), "storage": str(config.STORAGE_DIR)}
    try:
        st["postgres"] = db.q1("SHOW server_version")["server_version"].split(" ")[0]
        st["timescaledb"] = db.q1("SELECT extversion FROM pg_extension WHERE extname='timescaledb'")["extversion"]
    except Exception as e:
        st["error"] = str(e)
    return st


@app.get("/")
def home():
    st = service_status()
    counts = recent = recent_jobs = None
    if st["postgres"]:
        counts = db.q1("""SELECT (SELECT count(*) FROM record) AS records, (SELECT count(*) FROM subject) AS subjects,
                          (SELECT count(*) FROM record_file WHERE kind<>'proxy') AS files,
                          (SELECT coalesce(sum(size_bytes),0) FROM record_file) AS bytes,
                          (SELECT coalesce(sum(duration_s),0) FROM record) AS seconds""")
        counts["emg_rows"] = db.q1("SELECT approximate_row_count('emg_sample') AS n")["n"]
        recent = db.q("SELECT * FROM record_overview ORDER BY recorded_at DESC LIMIT 6")
        recent_jobs = db.q("SELECT * FROM job ORDER BY created_at DESC LIMIT 5")
    return render_template("home.html", st=st, counts=counts, recent=recent, jobs=recent_jobs)


@app.get("/upload")
def upload_page():
    return render_template("upload.html", subjects=db.q("SELECT subject_id FROM subject ORDER BY 1"))


@app.get("/jobs")
def jobs_page():
    return render_template("jobs.html", jobs=db.q(
        """SELECT j.*, u.filename, r.record_key FROM job j LEFT JOIN upload u ON u.id=j.upload_id
           LEFT JOIN record r ON r.id=j.record_id ORDER BY j.created_at DESC LIMIT 100"""))


@app.get("/records")
def records_page():
    a = request.args
    where, params = ["true"], []
    if a.get("subject"):
        where.append("subject_id = %s"); params.append(a["subject"])
    if a.get("from"):
        where.append("recorded_at >= %s::date"); params.append(a["from"])
    if a.get("to"):
        where.append("recorded_at < %s::date + 1"); params.append(a["to"])
    if a.get("status"):
        where.append("status = %s"); params.append(a["status"])
    for k in ("video", "emg", "resistance"):
        if a.get("has_" + k):
            where.append(f"has_{k}")
    if a.get("q"):
        where.append("(record_key ILIKE %s OR record_id IN (SELECT id FROM record WHERE notes ILIKE %s) "
                     "OR record_id IN (SELECT record_id FROM record_file WHERE name ILIKE %s))")
        params += [f"%{a['q']}%"] * 3
    rows = db.q(f"SELECT * FROM record_overview WHERE {' AND '.join(where)} ORDER BY recorded_at DESC LIMIT 500", params)
    subjects = db.q("SELECT s.subject_id, count(r.id) AS n FROM subject s LEFT JOIN record r USING (subject_id) "
                    "GROUP BY 1 ORDER BY 1")
    return render_template("records.html", rows=rows, subjects=subjects, a=a)


@app.get("/records/<key>")
def record_page(key):
    rec = get_record(key)
    derived = config.STORAGE_DIR / "records" / rec["record_key"] / "derived"
    pictures = [n for n in ("rider_side.jpg", "rider_front.jpg") if (derived / n).exists()]
    return render_template("record.html", rec=rec, tab="overview", files=files_of(rec["id"]), res=results(rec["id"]),
                           pictures=pictures,
                           channels=db.q("SELECT * FROM emg_channel WHERE record_id=%s ORDER BY channel", (rec["id"],)),
                           jobs=db.q("SELECT * FROM job WHERE record_id=%s OR upload_id=%s ORDER BY created_at DESC LIMIT 5",
                                     (rec["id"], rec["upload_id"])))


@app.get("/records/<key>/viewer")
def viewer_page(key):
    return render_template("viewer.html", rec=get_record(key), tab="viewer")


@app.get("/records/<key>/analysis")
def analysis_page(key):
    rec = get_record(key)
    return render_template("analysis.html", rec=rec, tab="analysis", res=results(rec["id"]))


@app.get("/records/<key>/report")
def report_page(key):
    """The muscle report of a record (datastore/report.py): each muscle through the pedal cycle against
    normal values, phase scores, muscle status, side-view body stability."""
    rec = get_record(key)
    res = results(rec["id"])
    rep = res.get("muscle_report")
    others = db.q("""SELECT r.record_key, r.recorded_at, x.data FROM record r JOIN record_result x ON x.record_id=r.id AND x.name='muscle_report'
                     WHERE r.subject_id=%s AND r.id<>%s ORDER BY r.recorded_at""", (rec["subject_id"], rec["id"]))
    return render_template("report.html", rec=rec, tab="analysis", rep=rep, others=others)


@app.post("/api/records/<key>/report")
def api_report(key):
    """Queue the muscle report of a record (worker job kind 'report')."""
    rec = get_record(key)
    if not db.q1("SELECT 1 AS x FROM crank_sample WHERE record_id=%s LIMIT 1", (rec["id"],)):
        return jsonify(error="No crank angle for this record yet: it needs a side-view video processed by the worker."), 400
    return jsonify(job_id=jobs.enqueue("report", record_id=rec["id"]))


@app.get("/media/<key>/report/<name>")
def media_report(key, name):
    """Figures and the PDF of the muscle report."""
    rec = get_record(key)
    if name not in ("polar.png", "stability.png", "report.pdf", "report.json"):
        abort(404)
    path = config.STORAGE_DIR / "records" / rec["record_key"] / "derived" / "report" / name
    if not path.exists():
        abort(404)
    return send_file(path, max_age=0, as_attachment=name.endswith(".pdf"),
                     download_name=f"{rec['record_key']}_muscle_report.pdf" if name.endswith(".pdf") else None)


@app.get("/records/<key>/downloads")
def downloads_page(key):
    rec = get_record(key)
    return render_template("downloads.html", rec=rec, tab="downloads", files=files_of(rec["id"]), res=results(rec["id"]))


# =========================================================================== compare

CMP_COLORS = ["#2a78d6", "#d6682a", "#2a9d6f", "#8a4fd0", "#c2453c", "#6b7a12", "#1c8fa5", "#a8558a"]
RES_LABELS = [("power_w_mean", "Power, mean", "W"), ("power_w_max", "Power, highest", "W"),
              ("cadence_rpm_mean", "Cadence (resistance file), mean", "rpm"), ("cadence_rpm_max", "Cadence (resistance file), highest", "rpm"),
              ("work_kj", "Work", "kJ"), ("resistance_mean", "Resistance level, mean", ""),
              ("torque_total_mean", "Torque, mean", "N·m"), ("torque_total_max", "Torque, highest", "N·m"),
              ("left_share_pct", "Left share of torque", "%")]


def _num(v, digits=3):
    if v is None:
        return None
    v = float(v)
    return round(v, digits) if abs(v) < 1000 else round(v, 1)


def compare_data(keys):
    """Every measure of the chosen records side by side; differences against the first."""
    recs, res = [], []
    for k in keys[:len(CMP_COLORS)]:
        r = db.q1("SELECT * FROM record WHERE record_key=%s", (k,))
        if r:
            recs.append(r)
            res.append(results(r["id"]))
    if len(recs) < 2:
        return None

    def row(name, unit, values, angle=False, digits=3):
        vals = [_num(v, digits) for v in values]
        diffs = [None]
        for v in vals[1:]:
            if v is None or vals[0] is None:
                diffs.append(None)
                continue
            d = v - vals[0]
            if angle:                                   # the shorter way round the circle
                d = (d + 180.0) % 360.0 - 180.0
            pct = None if angle or abs(vals[0]) < 1e-9 else 100.0 * d / abs(vals[0])
            diffs.append({"value": round(d, digits), "text": f"{d:+.{digits}f}", "pct": pct})
        return {"name": name, "unit": unit, "values": vals, "diffs": diffs}

    def some(rows):
        return [m for m in rows if any(v is not None for v in m["values"])]

    groups = []
    # --- the recording
    crank = [db.q1("""SELECT avg(cadence_rpm) FILTER (WHERE cadence_rpm > 5) AS cad, max(turn) - min(turn) AS turns
                      FROM crank_sample WHERE record_id=%s""", (r["id"],)) for r in recs]
    rows = [row("Length", "s", [r["duration_s"] for r in recs], digits=2),
            row("Crank turns (video)", "", [c["turns"] for c in crank]),
            row("Cadence while pedalling (video)", "rpm", [c["cad"] for c in crank], digits=2)]
    for key, name, unit in RES_LABELS:
        rows.append(row(name, unit, [(x.get("resistance_summary") or {}).get(key) for x in res]))
    groups.append({"title": "Recording, cadence and power", "rows": some(rows)})

    # --- EMG, by channel name
    def by_name(result, field=None, inner=None):
        out = []
        for x in res:
            d = x.get(result) or []
            if inner:
                d = (d.get(inner) or {}).get("muscles", []) if isinstance(d, dict) else []
            out.append({m["name"]: m for m in d})
        return out
    summ = by_name("emg_summary")
    names = []
    for d in summ:
        names += [n for n in d if n not in names]
    for field, title, unit, digits, note in (
            ("mean_rms_mv", "EMG amplitude: mean RMS", "mV", 4, None),
            ("peak_rms_mv", "EMG amplitude: peak RMS", "mV", 4, None),
            ("active_share", "EMG: share of the time the muscle is active", "0..1", 3, None),
            ("mdf_hz", "EMG: median frequency while active", "Hz", 1, None),
            ("mdf_slope_hz_per_min", "EMG: change of the median frequency over the record", "Hz/min", 2,
             "A falling median frequency is a sign of muscle fatigue.")):
        rows = some([row(n, unit, [(d.get(n) or {}).get(field) for d in summ], digits=digits) for n in names])
        if rows:
            groups.append({"title": title, "rows": rows, "note": note})
    burst = by_name("sync", inner="emg_against_crank")
    rows = some([row(n, "°", [(d.get(n) or {}).get("centre_deg") for d in burst], angle=True, digits=1) for n in names])
    if rows:
        groups.append({"title": "Where in the pedal turn each muscle is most active", "rows": rows,
                       "note": "Crank angle of the centre of activity, each muscle against the crank of its own leg "
                               "(0° = pedal at the top, 90° = pointing forward). Differences are taken the shorter way round."})
    rows = some([row(n, "0..1", [(d.get(n) or {}).get("sharpness") for d in burst], digits=2) for n in names])
    if rows:
        groups.append({"title": "How sharply each muscle's activity is tied to the pedal turn", "rows": rows,
                       "note": "Near 0: no link to the turn. Above about 0.3: a clear burst at one place in the turn."})

    # --- body stability
    stab = [{m["key"]: m for m in (x.get("stability") or {}).get("summary", [])} for x in res]
    parts = []
    for d in stab:
        parts += [(k, m["name"], m["unit"]) for k, m in d.items() if k not in [p[0] for p in parts]]
    unit_text = lambda u: "% shoulder width" if u == "%" else "°"
    for field, title, note in (
            ("scatter_sd", "Body stability: scatter from turn to turn (SD)", "Front view. Smaller is steadier."),
            ("with_turn_range", "Body movement that repeats with the pedal turn (range)", None),
            ("slow_sd", "Body: slow shift of position (SD)", None)):
        rows = some([row(name, unit_text(u), [(d.get(k) or {}).get(field) for d in stab], digits=2) for k, name, u in parts])
        if rows:
            groups.append({"title": title, "rows": rows, "note": note})

    # --- curves through the pedal cycle
    emg_curves = body_curves = None
    prof = [x.get("crank_profile") for x in res]
    if sum(1 for p in prof if p) >= 2:
        angles = next(p for p in prof if p)["angles"]
        recs_c, cn = [], []
        for i, p in enumerate(prof):
            if p and p["angles"] == angles:
                recs_c.append({"i": i, **{c["name"]: c["rms_mv"] for c in p["channels"]}})
                cn += [c["name"] for c in p["channels"] if c["name"] not in cn]
        emg_curves = {"angles": angles, "names": cn, "records": recs_c}
    sp = [(x.get("stability") or {}).get("profile") for x in res]
    if sum(1 for p in sp if p) >= 2:
        angles = next(p for p in sp if p)["angles"]
        body_curves = {"angles": angles, "parts": [{"key": k, "name": n, "unit": u} for k, n, u in parts],
                       "records": [{"i": i, **{k: p[k]["mean"] for k, _, _ in parts if k in p}} for i, p in enumerate(sp) if p]}
    letters = [chr(65 + i) for i in range(len(recs))]
    q = "&".join("k=" + r["record_key"] for r in recs)
    links = ["&".join("k=" + x["record_key"] for x in [r] + [y for y in recs if y is not r]) for r in recs]
    return {"records": recs, "letters": letters, "colors": CMP_COLORS[:len(recs)], "groups": groups, "query": q,
            "baseline_links": links, "emg_curves": emg_curves, "body_curves": body_curves}


def _compare_keys():
    keys = request.args.getlist("k")
    if request.args.get("keys"):
        keys += [k for k in request.args["keys"].split(",") if k]
    seen = []
    for k in keys:
        if k not in seen:
            seen.append(k)
    return seen


@app.get("/compare")
def compare_page():
    keys = _compare_keys()
    cmp = None if request.args.get("pick") else compare_data(keys)
    rows = None if cmp else db.q("SELECT * FROM record_overview ORDER BY recorded_at DESC LIMIT 300")
    return render_template("compare.html", cmp=cmp, rows=rows, picked=keys)


@app.get("/compare.csv")
def compare_csv():
    cmp = compare_data(_compare_keys())
    if not cmp:
        abort(404)
    buf = io.StringIO()
    w = csv.writer(buf)
    head = ["group", "measure", "unit"]
    for i, r in enumerate(cmp["records"]):
        head.append(f"{cmp['letters'][i]} {r['record_key']}")
        if i:
            head += [f"{cmp['letters'][i]} - A", f"{cmp['letters'][i]} - A (%)"]
    w.writerow(head)
    for g in cmp["groups"]:
        for m in g["rows"]:
            line = [g["title"], m["name"], m["unit"]]
            for i, v in enumerate(m["values"]):
                line.append("" if v is None else v)
                if i:
                    d = m["diffs"][i]
                    line += ["" if not d else d["value"], "" if not d or d["pct"] is None else round(d["pct"], 1)]
            w.writerow(line)
    return Response("\ufeff" + buf.getvalue(), mimetype="text/csv", headers={
        "Content-Disposition": 'attachment; filename="compare_' + "_".join(r["record_key"] for r in cmp["records"])[:150] + '.csv"'})


@app.get("/sql")
def sql_page():
    return render_template("sql.html")


# =========================================================================== upload + jobs

@app.post("/api/upload")
def api_upload():
    """The browser sends the ZIP as the raw request body, so even a multi-GB file
    is written straight to disk in pieces and never held in memory."""
    name = Path(unquote(request.headers.get("X-Filename", "upload.zip"))).name
    if not name.lower().endswith(".zip"):
        return jsonify(error="Please upload a .zip file."), 400
    tmp = config.STORAGE_DIR / "tmp" / f"{time.time_ns()}.part"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    h, size = hashlib.sha256(), 0
    with open(tmp, "wb") as f:
        while chunk := request.stream.read(4 << 20):
            f.write(chunk); h.update(chunk); size += len(chunk)
    if not zipfile.is_zipfile(tmp):
        tmp.unlink()
        return jsonify(error="That file is not a valid ZIP archive."), 400
    a = request.args
    up = db.q1("""INSERT INTO upload (filename, size_bytes, sha256, form_datetime, form_subject, notes)
                  VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""",
               (name, size, h.hexdigest(), a.get("datetime") or None, a.get("subject") or None, a.get("notes") or None))
    rel = f"uploads/{up['id']:06d}_{''.join(c if c.isalnum() or c in '._-' else '_' for c in name)}"
    (config.STORAGE_DIR / "uploads").mkdir(parents=True, exist_ok=True)
    shutil.move(tmp, config.STORAGE_DIR / rel)
    db.ex("UPDATE upload SET stored_path=%s WHERE id=%s", (rel, up["id"]))
    try:
        jid = jobs.enqueue("ingest", upload_id=up["id"])
    except Exception as e:
        return jsonify(error=f"The file is stored, but the job could not be queued (is Redis running?): {e}"), 503
    return jsonify(job_id=jid, upload_id=up["id"], worker=jobs.worker_alive())


def job_json(j):
    live = jobs.live(j["id"]) if j["status"] == "running" else {}
    return {"id": j["id"], "kind": j["kind"], "status": j["status"],
            "progress": float(live.get("progress", j["progress"])), "message": live.get("message", j["message"]),
            "error": j["error"], "records": (j["params"] or {}).get("records", []),
            "created_at": _dt(j["created_at"]), "finished_at": _dt(j["finished_at"]),
            "worker": jobs.worker_alive()}


@app.get("/api/jobs/<jid>")
def api_job(jid):
    j = db.q1("SELECT * FROM job WHERE id=%s", (jid,))
    return jsonify(job_json(j)) if j else (jsonify(error="no such job"), 404)


@app.get("/api/status")
def api_status():
    return jsonify(service_status())


# =========================================================================== record actions

@app.post("/api/records/<key>/reprocess")
def api_reprocess(key):
    rec = get_record(key)
    body = request.get_json(silent=True) or {}
    if "emg_fs" in body:
        fs = body["emg_fs"]
        fs = float(fs) if fs not in (None, "", 0) else None
        if fs is not None and not (50 <= fs <= 50000):
            return jsonify(error="Sampling rate must be between 50 and 50000 Hz."), 400
        db.ex("UPDATE record SET emg_fs_override=%s WHERE id=%s", (fs, rec["id"]))
    db.ex("UPDATE record SET status='processing' WHERE id=%s", (rec["id"],))
    return jsonify(job_id=jobs.enqueue("process", record_id=rec["id"]))


@app.post("/api/records/<key>/notes")
def api_notes(key):
    rec = get_record(key)
    db.ex("UPDATE record SET notes=%s WHERE id=%s", ((request.get_json() or {}).get("notes"), rec["id"]))
    return jsonify(ok=True)


@app.post("/api/records/<key>/offsets")
def api_offsets(key):
    rec = get_record(key)
    b = request.get_json() or {}
    v = float(b.get("video_offset_s", rec["video_offset_s"]))
    r = float(b.get("res_offset_s", rec["res_offset_s"]))
    db.ex("UPDATE record SET video_offset_s=%s, res_offset_s=%s WHERE id=%s", (v, r, rec["id"]))
    dv = v - rec["video_offset_s"]
    if abs(dv) > 1e-9:                                   # the crank angle was measured in the video: it moves with it
        for tbl in ("crank_sample", "body_sample"):
            db.ex(f"""UPDATE {tbl} SET t_s = t_s + %s, "time" = "time" + make_interval(secs => %s) WHERE record_id=%s""",
                  (dv, dv, rec["id"]))
    if abs(r - rec["res_offset_s"]) > 1e-9 or abs(dv) > 1e-9:
        pipeline.refresh_crank_profile(rec["id"])       # the EMG-by-crank-angle result depends on it
    jobs.cache_clear(rec["id"])
    return jsonify(ok=True, video_offset_s=v, res_offset_s=r)


@app.delete("/api/records/<key>")
def api_delete(key):
    rec = get_record(key)
    pipeline._decompress(rec["recorded_at"])
    with db.conn() as c:
        for t in ("emg_sample", "emg_feature", "resistance_sample", "crank_sample", "body_sample"):
            c.execute(f"DELETE FROM {t} WHERE record_id=%s", (rec["id"],))
        c.execute("DELETE FROM record WHERE id=%s", (rec["id"],))
    pipeline._compress(rec["recorded_at"])
    shutil.rmtree(config.STORAGE_DIR / "records" / rec["record_key"], ignore_errors=True)
    jobs.cache_clear(rec["id"])
    return jsonify(ok=True)


# =========================================================================== data for the viewer

@app.get("/api/records/<key>/meta")
def api_meta(key):
    rec = get_record(key)
    vids = videos_of(rec["id"])
    label = lambda v: (v["view"].capitalize() + " view" if v["view"] else v["name"])
    return jsonify(
        videos=[{"id": v["id"], "label": label(v), "url": f"/media/{key}/video?id={v['id']}", "name": v["play"]["name"],
                 "is_proxy": v["is_proxy"], "lag_s": v["lag_s"], "fps": v["fps"], "duration_s": v["duration_s"]} for v in vids],
        has_crank=bool(db.q1("SELECT 1 AS x FROM crank_sample WHERE record_id=%s LIMIT 1", (rec["id"],))),
        key=rec["record_key"], subject=rec["subject_id"], recorded_at=_dt(rec["recorded_at"]),
        status=rec["status"], duration_s=rec["duration_s"], emg_fs=rec["emg_fs"],
        video_offset_s=rec["video_offset_s"], res_offset_s=rec["res_offset_s"],
        channels=db.q("SELECT channel, name FROM emg_channel WHERE record_id=%s ORDER BY channel", (rec["id"],)),
        has_resistance=bool(db.q1("SELECT 1 AS x FROM resistance_sample WHERE record_id=%s LIMIT 1", (rec["id"],))),
        video=None if not vids else {
            "url": f"/media/{key}/video?id={vids[0]['id']}", "name": vids[0]["play"]["name"], "is_proxy": vids[0]["is_proxy"],
            "fps": vids[0]["fps"], "duration_s": vids[0]["duration_s"]})


@app.get("/media/<key>/video")
def media_video(key):
    rec = get_record(key)
    vids = videos_of(rec["id"])
    want = request.args.get("id", type=int)
    v = next((x for x in vids if x["id"] == want), None) if want else (vids[0] if vids else None)
    if not v:
        abort(404)
    f = v["play"]
    # conditional=True answers HTTP Range requests: that is what lets the browser jump anywhere in the video
    return send_file(config.STORAGE_DIR / f["rel_path"], conditional=True, max_age=3600)


@app.get("/media/<key>/picture/<name>")
def media_picture(key, name):
    """Pictures made during processing: the rider as found in each view."""
    rec = get_record(key)
    if name not in ("rider_side.jpg", "rider_front.jpg"):
        abort(404)
    path = config.STORAGE_DIR / "records" / rec["record_key"] / "derived" / name
    if not path.exists():
        abort(404)
    return send_file(path, max_age=0)


@app.get("/api/records/<key>/envelope")
def api_envelope(key):
    """EMG RMS of every channel over the whole record, on an even grid (TimescaleDB time_bucket)."""
    rec = get_record(key)
    maxpts = min(int(request.args.get("max", 12000)), 40000)
    ck = f"{rec['id']}:env:{maxpts}"
    if (hit := jobs.cache_get(ck)) is not None:
        return jsonify(hit)
    span = db.q1("SELECT min(t_s) a, max(t_s) b, count(*) n FROM emg_feature WHERE record_id=%s AND channel=0", (rec["id"],))
    if not span["n"]:
        return jsonify(dt=None, channels=[])
    w = max(config.FEATURE_STEP_S, (span["b"] - span["a"]) / maxpts)
    w = round(w / config.FEATURE_STEP_S) * config.FEATURE_STEP_S
    rows = db.q("""SELECT channel, round(extract(epoch FROM time_bucket(make_interval(secs => %s), "time", origin => %s) - %s) / %s)::int AS i,
                          avg(rms)::real AS rms
                   FROM emg_feature WHERE record_id=%s GROUP BY 1, 2 ORDER BY 1, 2""",
                (w, rec["recorded_at"], rec["recorded_at"], w, rec["id"]))
    n = max(r["i"] for r in rows) + 1
    chans = {}
    for r in rows:
        chans.setdefault(r["channel"], [None] * n)[r["i"]] = round(r["rms"], 5)
    out = {"t0": w / 2 if w > config.FEATURE_STEP_S else config.FEATURE_WINDOW_S / 2, "dt": w, "n": n,
           "channels": [{"channel": c, "rms": v} for c, v in sorted(chans.items())]}
    jobs.cache_set(ck, out)
    return jsonify(out)


@app.get("/api/records/<key>/raw")
def api_raw(key):
    """Raw EMG for the visible window. Few samples: sent as they are. Many: the
    minimum and maximum of each time bucket, which draws the same picture."""
    rec = get_record(key)
    t0, t1 = float(request.args["t0"]), float(request.args["t1"])
    px = min(int(request.args.get("px", 1200)), 6000)
    chans = [int(c) for c in request.args.get("channels", "").split(",") if c != ""]
    fs = rec["emg_fs"] or config.DEFAULT_EMG_FS
    t0, t1 = max(0.0, t0), min(t1, rec["duration_s"] or t1)
    if t1 <= t0 or not chans:
        return jsonify(mode="raw", t0=t0, dt=1 / fs, channels={})
    start = rec["recorded_at"]
    from datetime import timedelta
    a, b = start + timedelta(seconds=t0), start + timedelta(seconds=t1)
    out = {}
    if (t1 - t0) * fs <= 3 * px:
        rows = db.q("""SELECT channel, t_s, mv FROM emg_sample
                       WHERE record_id=%s AND channel = ANY(%s) AND "time" >= %s AND "time" < %s ORDER BY 1, 2""",
                    (rec["id"], chans, a, b))
        first = {}
        for r in rows:
            first.setdefault(r["channel"], r["t_s"])
            out.setdefault(r["channel"], []).append(round(r["mv"], 5))
        return jsonify(mode="raw", t0=min(first.values()) if first else t0, dt=1 / fs, channels=out)
    w = (t1 - t0) / px
    ck = f"{rec['id']}:raw:{t0:.3f}:{t1:.3f}:{px}:{','.join(map(str, chans))}" if t1 - t0 > 30 else None
    if ck and (hit := jobs.cache_get(ck)) is not None:     # long spans are the slow ones: keep them in Redis
        return jsonify(hit)
    rows = db.q("""SELECT channel, floor(extract(epoch FROM "time" - %s) / %s)::int AS i, min(mv) lo, max(mv) hi
                   FROM emg_sample WHERE record_id=%s AND channel = ANY(%s) AND "time" >= %s AND "time" < %s
                   GROUP BY 1, 2 ORDER BY 1, 2""", (a, w, rec["id"], chans, a, b))
    for r in rows:
        d = out.setdefault(r["channel"], {"lo": [None] * px, "hi": [None] * px})
        if 0 <= r["i"] < px:
            d["lo"][r["i"]] = round(r["lo"], 5); d["hi"][r["i"]] = round(r["hi"], 5)
    res = {"mode": "minmax", "t0": t0, "dt": w, "channels": out}
    if ck:
        jobs.cache_set(ck, res)
    return jsonify(res)


@app.get("/api/records/<key>/resistance")
def api_resistance(key):
    rec = get_record(key)
    maxpts = min(int(request.args.get("max", 20000)), 60000)
    ck = f"{rec['id']}:res:{maxpts}"
    if (hit := jobs.cache_get(ck)) is not None:
        return jsonify(hit)
    span = db.q1("SELECT min(t_s) a, max(t_s) b, count(*) n FROM resistance_sample WHERE record_id=%s", (rec["id"],))
    cols = ["angle_deg", "torque_left", "torque_right", "torque_total", "cadence_rpm", "power_w", "resistance"]
    if not span["n"]:
        return jsonify(t=[], cols={})
    if span["n"] <= maxpts:
        rows = db.q(f"SELECT t_s, {', '.join(cols)} FROM resistance_sample WHERE record_id=%s ORDER BY t_s", (rec["id"],))
    else:       # thin out with time_bucket; the crank angle wraps, so take the first value, not the mean
        w = (span["b"] - span["a"]) / maxpts
        rows = db.q(f"""SELECT min(t_s) AS t_s, first(angle_deg, "time") AS angle_deg,
                        {', '.join(f'avg({c})::real AS {c}' for c in cols[1:])}
                        FROM resistance_sample WHERE record_id=%s
                        GROUP BY time_bucket(make_interval(secs => %s), "time") ORDER BY 1""", (rec["id"], w))
    r3 = lambda v: None if v is None else round(v, 3)
    out = {"t": [round(r["t_s"], 4) for r in rows],
           "cols": {c: [r3(r[c]) for r in rows] for c in cols if any(r[c] is not None for r in rows)}}
    jobs.cache_set(ck, out)
    return jsonify(out)


@app.get("/api/records/<key>/crank")
def api_crank(key):
    """Crank angle from the side video, thinned to at most `max` points (the first value of
    each time bucket: an angle wraps, so it is not averaged)."""
    rec = get_record(key)
    maxpts = min(int(request.args.get("max", 30000)), 80000)
    ck = f"{rec['id']}:crank:{maxpts}"
    if (hit := jobs.cache_get(ck)) is not None:
        return jsonify(hit)
    span = db.q1("SELECT min(t_s) a, max(t_s) b, count(*) n FROM crank_sample WHERE record_id=%s", (rec["id"],))
    if not span["n"]:
        return jsonify(t=[], cols={})
    if span["n"] <= maxpts:
        rows = db.q("SELECT t_s, right_deg, left_deg, cadence_rpm FROM crank_sample WHERE record_id=%s ORDER BY t_s", (rec["id"],))
    else:
        w = (span["b"] - span["a"]) / maxpts
        rows = db.q("""SELECT min(t_s) AS t_s, first(right_deg, "time") AS right_deg, first(left_deg, "time") AS left_deg,
                              avg(cadence_rpm)::real AS cadence_rpm
                       FROM crank_sample WHERE record_id=%s
                       GROUP BY time_bucket(make_interval(secs => %s), "time") ORDER BY 1""", (rec["id"], w))
    out = {"t": [round(r["t_s"], 4) for r in rows],
           "cols": {c: [None if r[c] is None else round(r[c], 2) for r in rows] for c in ("right_deg", "left_deg", "cadence_rpm")}}
    jobs.cache_set(ck, out)
    return jsonify(out)


@app.get("/api/records/<key>/trend")
def api_trend(key):
    """RMS and median frequency per channel in 2-second buckets (for the analysis page)."""
    rec = get_record(key)
    w = float(request.args.get("bucket", 2))
    ck = f"{rec['id']}:trend:{w}"
    if (hit := jobs.cache_get(ck)) is not None:
        return jsonify(hit)
    thr = {s["channel"]: s["threshold_mv"] for s in (results(rec["id"]).get("emg_summary") or [])}
    rows = db.q("""SELECT channel, extract(epoch FROM time_bucket(make_interval(secs => %s), "time", origin => %s) - %s)::real AS t,
                          avg(rms)::real AS rms, array_agg(rms) AS r, array_agg(mdf) AS m
                   FROM emg_feature WHERE record_id=%s GROUP BY 1, 2 ORDER BY 1, 2""",
                (w, rec["recorded_at"], rec["recorded_at"], rec["id"]))
    out = {}
    for r in rows:
        d = out.setdefault(r["channel"], {"t": [], "rms": [], "mdf": []})
        act = [m for x, m in zip(r["r"], r["m"]) if x > thr.get(r["channel"], 0) and m]
        d["t"].append(round(r["t"] + w / 2, 2)); d["rms"].append(round(r["rms"], 5))
        d["mdf"].append(round(sum(act) / len(act), 1) if act else None)     # only while the muscle is active
    jobs.cache_set(ck, out)
    return jsonify(out)


def segment_stats(rec, t0, t1):
    from datetime import timedelta
    a, b = rec["recorded_at"] + timedelta(seconds=t0), rec["recorded_at"] + timedelta(seconds=t1)
    emg = db.q("""SELECT f.channel, c.name, count(*) AS windows, avg(rms)::real AS mean_rms_mv, max(rms)::real AS peak_rms_mv,
                         avg(mav)::real AS mean_mav_mv, avg(nullif(mdf,0))::real AS mean_mdf_hz, avg(nullif(mnf,0))::real AS mean_mnf_hz
                  FROM emg_feature f JOIN emg_channel c ON c.record_id=f.record_id AND c.channel=f.channel
                  WHERE f.record_id=%s AND f."time" >= %s AND f."time" < %s GROUP BY 1, 2 ORDER BY 1""", (rec["id"], a, b))
    o = rec["res_offset_s"]
    res = db.q1("""SELECT count(*) AS rows, avg(torque_left)::real AS torque_left_mean, avg(torque_right)::real AS torque_right_mean,
                          avg(torque_total)::real AS torque_total_mean, max(torque_total)::real AS torque_total_max,
                          avg(cadence_rpm)::real AS cadence_rpm_mean, avg(power_w)::real AS power_w_mean,
                          max(power_w)::real AS power_w_max, avg(resistance)::real AS resistance_mean
                   FROM resistance_sample WHERE record_id=%s AND t_s + %s >= %s AND t_s + %s < %s""",
                (rec["id"], o, t0, o, t1))
    return {"t0": t0, "t1": t1, "emg": emg, "resistance": res}


@app.get("/api/records/<key>/segment")
def api_segment(key):
    rec = get_record(key)
    return jsonify(segment_stats(rec, float(request.args.get("t0", 0)), float(request.args.get("t1", rec["duration_s"] or 0))))


# =========================================================================== downloads

def copy_csv(sql):
    """Stream a query result as CSV straight out of PostgreSQL (COPY ... TO STDOUT)."""
    def gen():
        with db.conn() as c, c.cursor() as cur:
            with cur.copy(f"COPY ({sql}) TO STDOUT WITH (FORMAT CSV, HEADER)") as cp:
                for block in cp:
                    yield bytes(block)
    return gen


def emg_wide_csv(rec):
    """Raw EMG as one row per sample, one column per channel."""
    rid, fs = int(rec["id"]), rec["emg_fs"] or config.DEFAULT_EMG_FS
    names = [r["name"] for r in db.q("SELECT name FROM emg_channel WHERE record_id=%s ORDER BY channel", (rid,))]
    nch = len(names)

    def gen():
        buf = io.StringIO(); csv.writer(buf).writerow(["t_s"] + [f"{n} [mV]" for n in names]); yield buf.getvalue()
        if not nch:
            return
        from datetime import timedelta
        block, t = 20.0, 0.0
        end = db.q1("SELECT max(t_s) m FROM emg_sample WHERE record_id=%s AND channel=0", (rid,))["m"] or 0
        while t <= end:
            a, b = rec["recorded_at"] + timedelta(seconds=t), rec["recorded_at"] + timedelta(seconds=t + block)
            with db.conn() as c:
                rows = c.execute("""SELECT t_s, mv FROM emg_sample WHERE record_id=%s AND "time" >= %s AND "time" < %s
                                    ORDER BY t_s, channel""", (rid, a, b)).fetchall()
            if rows and len(rows) % nch == 0:
                mv = np.array([r["mv"] for r in rows], dtype=np.float32).reshape(-1, nch)
                ts = np.array([r["t_s"] for r in rows[::nch]])
                out = io.StringIO()
                np.savetxt(out, np.column_stack([ts, mv]), delimiter=",", fmt=["%.5f"] + ["%.6g"] * nch)
                yield out.getvalue()
            t += block
    return gen


def result_files(rec):
    """name -> generator of the downloadable analysis results of a record."""
    rid = int(rec["id"])
    res = results(rid)
    out = {}
    if rec["emg_channels"]:
        out["emg_features.csv"] = copy_csv(
            f"""SELECT f.t_s, f.channel, c.name, f.rms AS rms_mv, f.mav AS mav_mv, f.mdf AS median_freq_hz, f.mnf AS mean_freq_hz
                FROM emg_feature f JOIN emg_channel c ON c.record_id=f.record_id AND c.channel=f.channel
                WHERE f.record_id={rid} ORDER BY f.t_s, f.channel""")
    if db.q1("SELECT 1 AS x FROM resistance_sample WHERE record_id=%s LIMIT 1", (rid,)):
        out["resistance_processed.csv"] = copy_csv(
            f"""SELECT t_s AS t_file_s, t_s + {float(rec['res_offset_s'])} AS t_sync_s, angle_deg, torque_left, torque_right,
                       torque_total, cadence_rpm, power_w, resistance, extra
                FROM resistance_sample WHERE record_id={rid} ORDER BY t_s""")

    if db.q1("SELECT 1 AS x FROM crank_sample WHERE record_id=%s LIMIT 1", (rid,)):
        out["crank_angle.csv"] = copy_csv(
            f"""SELECT t_s, right_deg AS right_crank_deg, left_deg AS left_crank_deg, turn, cadence_rpm
                FROM crank_sample WHERE record_id={rid} ORDER BY t_s""")

    if db.q1("SELECT 1 AS x FROM body_sample WHERE record_id=%s LIMIT 1", (rid,)):
        out["body_front_view.csv"] = copy_csv(
            f"""SELECT t_s, right_deg AS right_crank_deg, head_pct, shoulders_pct, hips_pct, trunk_lean_deg,
                       shoulder_tilt_deg, knee_right_pct, knee_left_pct
                FROM body_sample WHERE record_id={rid} ORDER BY t_s""")

    def table(rows):
        def gen():
            buf = io.StringIO()
            if rows:
                w = csv.DictWriter(buf, fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)
            yield buf.getvalue()
        return gen
    if res.get("emg_summary"):
        q = {x["name"]: x for x in (res.get("quality", {}).get("emg", {}).get("per_channel") or [])}
        rows = []
        for s in res["emg_summary"]:
            qq = q.get(s["name"], {})
            rows.append({**s, "noise_mv": qq.get("noise_mv"), "snr_db": qq.get("snr_db"),
                         "mains_share": qq.get("mains_share"), "flags": "; ".join(qq.get("flags", []))})
        out["emg_summary.csv"] = table(rows)
    if res.get("resistance_summary"):
        out["resistance_summary.csv"] = table([res["resistance_summary"]])
    if res.get("stability"):
        sb = res["stability"]
        out["body_stability_summary.csv"] = table([{k: v for k, v in s.items() if k != "key"} for s in sb["summary"]])
        rows = []
        for i, ang in enumerate(sb["profile"]["angles"]):
            row = {"crank_angle_deg": ang}
            for s in sb["summary"]:
                row[f"{s['name']} mean ({s['unit']})"] = sb["profile"][s["key"]]["mean"][i]
                row[f"{s['name']} sd"] = sb["profile"][s["key"]]["sd"][i]
            rows.append(row)
        out["body_by_crank_angle.csv"] = table(rows)
        pt = sb["per_turn"]
        out["body_per_turn.csv"] = table([{k: pt[k][i] for k in pt} for i in range(len(pt["t_s"]))])
    if res.get("crank_profile"):
        p = res["crank_profile"]
        rows = []
        for i, ang in enumerate(p["angles"]):
            row = {"crank_angle_deg": ang}
            for k in ("torque_left", "torque_right", "torque_total"):
                if k in p:
                    row[k] = p[k][i]
            for ch in p["channels"]:
                row[f"{ch['name']} rms_mv"] = ch["rms_mv"][i]
            rows.append(row)
        out["emg_by_crank_angle.csv"] = table(rows)
    rep_dir = config.STORAGE_DIR / "records" / rec["record_key"] / "derived" / "report"
    for nm, dl in (("report.pdf", "muscle_report.pdf"), ("report.json", "muscle_report.json"),
                   ("polar.png", "muscle_report_polar.png"), ("stability.png", "muscle_report_stability.png")):
        p = rep_dir / nm
        if p.exists():
            out[dl] = (lambda p=p: (lambda: iter([p.read_bytes()])))()
    if res.get("muscle_report"):
        rows = []
        for m in res["muscle_report"]["muscles"]:
            row = {"muscle": m["label"], "baseline_uV": m["baseline_uV"], "noisy": m["noisy"], "peak_uV": m["peak_uV"], "peak_mult": m["peak_mult"],
                   "centre_deg": m["centre_deg"], "norm_centre_deg": m.get("norm_centre_deg"), "shift_deg": m.get("shift_deg"),
                   "S_amp": m.get("S_amp"), "S_timing": m.get("S_timing"), "shape_r": m.get("shape_r"), "modulation": m["modulation"]}
            for p_ in m.get("phases", []):
                row[f"{p_['key']}_S_dist"] = p_["S_dist"]; row[f"{p_['key']}_S_int"] = p_["S_int"]
            for a, v, f_ in zip(res["muscle_report"]["angles"], m["sector_pct"], m.get("factor_pct") or [None] * 8):
                row[f"pct_{a}"] = v; row[f"factor_{a}"] = f_
            rows.append(row)
        out["muscle_report_scores.csv"] = table(rows)
    report = {"record_key": rec["record_key"], "subject_id": rec["subject_id"], "recorded_at": rec["recorded_at"].isoformat(),
              "duration_s": rec["duration_s"], "emg_fs": rec["emg_fs"], "video_offset_s": rec["video_offset_s"],
              "res_offset_s": rec["res_offset_s"], "notes": rec["notes"],
              "files": [{"name": f["name"], "kind": f["kind"], "size_bytes": f["size_bytes"], "sha256": f["sha256"]}
                        for f in files_of(rid)], "results": res}
    out["report.json"] = lambda: iter([json.dumps(report, indent=2, ensure_ascii=False)])
    return out


def attach(gen, name, mime="text/csv"):
    return Response(stream_with_context(gen()), mimetype=mime,
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/download/<key>/file/<int:fid>")
def dl_file(key, fid):
    rec = get_record(key)
    f = db.q1("SELECT * FROM record_file WHERE id=%s AND record_id=%s", (fid, rec["id"]))
    if not f:
        abort(404)
    return send_file(config.STORAGE_DIR / f["rel_path"], as_attachment=True, download_name=f["name"])


def send_zip(build, name):
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".zip", dir=config.STORAGE_DIR / "tmp")
    tmp.close()
    with zipfile.ZipFile(tmp.name, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
        build(z)

    def gen():
        try:
            with open(tmp.name, "rb") as f:
                while chunk := f.read(1 << 20):
                    yield chunk
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    return Response(gen(), mimetype="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{name}"', "Content-Length": str(Path(tmp.name).stat().st_size)})


def add_results(z, rec, prefix=""):
    for name, gen in result_files(rec).items():
        info = zipfile.ZipInfo(prefix + name, date_time=time.localtime()[:6])
        info.compress_type = zipfile.ZIP_DEFLATED
        with z.open(info, "w") as dst:
            for block in gen():
                dst.write(block if isinstance(block, bytes) else block.encode("utf-8"))


@app.get("/download/<key>/raw.zip")
def dl_raw_zip(key):
    rec = get_record(key)
    def build(z):
        for f in files_of(rec["id"]):
            if f["kind"] != "proxy":
                # videos are already compressed: store them as they are
                z.write(config.STORAGE_DIR / f["rel_path"], f["name"],
                        zipfile.ZIP_STORED if f["kind"] == "video" else zipfile.ZIP_DEFLATED)
    return send_zip(build, f"{key}_raw.zip")


@app.get("/download/<key>/results.zip")
def dl_results_zip(key):
    rec = get_record(key)
    return send_zip(lambda z: add_results(z, rec), f"{key}_results.zip")


@app.get("/download/<key>/all.zip")
def dl_all_zip(key):
    rec = get_record(key)
    def build(z):
        for f in files_of(rec["id"]):
            if f["kind"] != "proxy":
                z.write(config.STORAGE_DIR / f["rel_path"], "raw/" + f["name"],
                        zipfile.ZIP_STORED if f["kind"] == "video" else zipfile.ZIP_DEFLATED)
        add_results(z, rec, "results/")
    return send_zip(build, f"{key}_all.zip")


@app.get("/download/<key>/emg_raw_mv.csv")
def dl_emg_raw(key):
    rec = get_record(key)
    return attach(emg_wide_csv(rec), f"{key}_emg_raw_mv.csv")


@app.get("/download/<key>/segment.csv")
def dl_segment(key):
    rec = get_record(key)
    s = segment_stats(rec, float(request.args.get("t0", 0)), float(request.args.get("t1", rec["duration_s"] or 0)))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["record", key, "from_s", s["t0"], "to_s", s["t1"]])
    if s["emg"]:
        w.writerow(list(s["emg"][0].keys()))
        w.writerows([list(r.values()) for r in s["emg"]])
    w.writerow([])
    if s["resistance"]:
        w.writerow(list(s["resistance"].keys())); w.writerow(list(s["resistance"].values()))
    return Response(buf.getvalue(), mimetype="text/csv", headers={
        "Content-Disposition": f'attachment; filename="{key}_segment_{s["t0"]:g}-{s["t1"]:g}s.csv"'})


@app.get("/download/<key>/result/<name>")
def dl_result(key, name):
    rec = get_record(key)
    files = result_files(rec)
    if name not in files:
        abort(404)
    mime = {"json": "application/json", "pdf": "application/pdf", "png": "image/png"}.get(name.rsplit(".", 1)[-1], "text/csv")
    return attach(files[name], f"{key}_{name}", mime)


# =========================================================================== SQL page

@app.post("/api/sql")
def api_sql():
    """Runs as the read-only role, inside a read-only transaction, with a time limit."""
    sql = ((request.get_json() or {}).get("sql") or "").strip().rstrip(";")
    if not sql:
        return jsonify(error="Type a query first."), 400
    t = time.time()
    try:
        with db.ro_connect() as c:
            c.execute(f"SET statement_timeout = {int(config.SQL_TIMEOUT_MS)}")
            c.execute("SET TRANSACTION READ ONLY")
            cur = c.execute(sql)
            if cur.description is None:
                return jsonify(columns=[], rows=[], ms=round((time.time() - t) * 1000))
            cols = [d.name for d in cur.description]
            rows = cur.fetchmany(config.SQL_MAX_ROWS + 1)
            c.rollback()
    except Exception as e:
        return jsonify(error=str(e).strip()), 400
    more = len(rows) > config.SQL_MAX_ROWS
    cell = lambda v: v if isinstance(v, (int, float, str, bool, type(None), list, dict)) else str(v)
    return jsonify(columns=cols, rows=[[cell(r[c]) for c in cols] for r in rows[:config.SQL_MAX_ROWS]],
                   truncated=more, ms=round((time.time() - t) * 1000))


@app.errorhandler(404)
def not_found(e):
    if request.path.startswith("/api/"):
        return jsonify(error="not found"), 404
    return render_template("base.html", missing=True), 404


if __name__ == "__main__":
    from waitress import serve
    print(f"EMG DataStore on http://{config.HOST}:{config.PORT}   (Ctrl+C to stop)")
    serve(app, host=config.HOST, port=config.PORT, threads=8, max_request_body_size=64 * 1024 ** 3,
          channel_timeout=3600)
