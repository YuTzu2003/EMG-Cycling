"""手機 App 用的唯讀分析結果與分析控制 API。

App 以 /auth/login 用網站帳號密碼取得自己的登入憑證（與收集端裝置金鑰分開），之後以 Bearer 憑證驗證，並重用網站既有的分析與快取函式，
不重新計算或改變單位。圖表資料會先降採樣，減少手機流量。
"""
from __future__ import annotations

import threading
import time

from flask import g, jsonify, request

from modules.common import duration_label, finite
from modules.services import auth, mobile_auth, normalized_sessions, video_jobs, video_store
from modules.services.patients import get_patient

from .endpoints import api_bp

MAX_POINTS = 400        # 每條曲線最多傳給手機的點數
ANALYSIS_KIND = "videos"


def _thin(points: list, limit: int = MAX_POINTS) -> list:
    if not points or len(points) <= limit:
        return points or []
    step = len(points) / limit
    picked = [points[int(index * step)] for index in range(limit)]
    if picked[-1] is not points[-1]:
        picked[-1] = points[-1]
    return picked


def _series(items: list[dict]) -> list[dict]:
    return [{"name": item["name"], "data": _thin(item["data"])} for item in items or []]


def _session_row(row: dict) -> dict:
    baseline = normalized_sessions.is_baseline_test(row.get("test_item"), row.get("baseline_count") or 0)
    items = [label for key, label in (("emg_count", "肌電"), ("pedal_count", "踏板"),
                                      ("trainer_count", "訓練器")) if row.get(key)]
    return {
        "session_id": row["session_id"],
        "patient_code": row["patient_id"],
        "patient_name": row["name"],
        "started_at": row["started_at"],
        "status": row["status"],
        "duration_seconds": row["duration_seconds"],
        "duration_label": duration_label(row["duration_seconds"], "—"),
        "test_item": row.get("test_item") or "",
        "is_baseline": baseline,
        "data_kinds": items,
        "has_video": any(video_store.has_video(row["session_id"], slot) for slot in video_store.SLOTS),
    }


def _job_payload(job: dict | None) -> dict | None:
    if not job:
        return None
    return {key: job.get(key) for key in ("id", "kind", "state", "stage", "progress", "error")}


def _cycle_count(session_id: str, slot: str) -> int:
    """影片偵測到的踩踏圈數；週期存在週期報告裡，不在影片分析結果中。"""
    report = video_store.load_slot_cycle_report(session_id, slot) or {}
    return len((report.get("video") or {}).get("cycles") or [])


def _analysis_state(session_id: str) -> dict:
    """影片分析目前狀態：可否送出、進行中的作業、上次結果是否存在。"""
    videos = video_store.present(session_id)
    has_video = any(item.get("state") == "ready" for item in videos.values())
    latest = video_store.latest_video_analysis(session_id)
    job = video_jobs.active_job(session_id)
    return {
        "videos": [{"slot": slot, "label": item.get("label"), "state": item.get("state"),
                    "name": item.get("name"), "message": item.get("message")} for slot, item in videos.items()],
        "has_video": has_video,
        "analyzed": latest is not None,
        "analyzed_at": (latest[1].get("saved_at") if latest else None),
        "cycle_count": _cycle_count(session_id, latest[0]) if latest else 0,
        "can_start": has_video and job is None,
        "active_job": _job_payload(job),
    }


_LOGIN_WINDOW_S = 300      # 同一帳號＋來源連續輸錯 5 次，鎖 5 分鐘
_LOGIN_MAX_FAILURES = 5
_login_failures: dict[tuple[str, str], list[float]] = {}
_login_lock = threading.Lock()


def _recent_failures(key: tuple[str, str], now: float) -> list[float]:
    times = [t for t in _login_failures.get(key, []) if now - t < _LOGIN_WINDOW_S]
    if times:
        _login_failures[key] = times
    else:
        _login_failures.pop(key, None)
    return times


@api_bp.post("/auth/login")
def app_login():
    """App 用帳號密碼登入，取得只屬於這台裝置的登入憑證。

    與收集端的裝置金鑰分開：登入不會產生、更換或交出 app_user.api_token，
    登出（/auth/logout）也只作廢這一把。body: {"username", "password", "device_name"(選填)}。
    """
    body = request.get_json(silent=True) or {}
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    key = (username.lower(), request.remote_addr or "")
    now = time.time()
    with _login_lock:
        if len(_recent_failures(key, now)) >= _LOGIN_MAX_FAILURES:
            return jsonify({"ok": False, "error": "密碼錯誤次數過多，請 5 分鐘後再試。"}), 429
    user = auth.authenticate(username, password)
    if not user:
        with _login_lock:
            _login_failures.setdefault(key, []).append(now)
        auth.audit("login_failed", target=username[:64] or None, detail="mobile app", actor="unknown")
        return jsonify({"ok": False, "error": "帳號或密碼不正確。"}), 401
    with _login_lock:
        _login_failures.pop(key, None)
    device_name = str(body.get("device_name") or "").strip() or None
    token = mobile_auth.issue(user["user_id"], device_name)
    auth.audit("login", target=user["username"], detail=f"mobile app; device={device_name or '-'}",
               actor=user["username"])
    response = jsonify({"ok": True, "token": token, "user": user["username"],
                        "display_name": user["display_name"], "role": user["role"],
                        "expires_in_days": mobile_auth.session_days()})
    response.headers["Cache-Control"] = "no-store"
    return response


@api_bp.post("/auth/logout")
@mobile_auth.login_required
def app_logout():
    """作廢目前這把 App 登入憑證；收集端裝置金鑰與其他手機不受影響。"""
    mobile_auth.revoke(mobile_auth.bearer())
    auth.audit("logout", target=g.api_actor["username"], detail="mobile app", actor=g.api_actor["username"])
    return jsonify({"ok": True})


@api_bp.get("/me")
@mobile_auth.login_required
def me():
    return jsonify({"ok": True, "user": g.api_actor.get("username"), "device": g.api_actor.get("label")})


@api_bp.get("/sessions")
@mobile_auth.login_required
def sessions():
    """測試紀錄列表；可用 patient_code、kind=formal|baseline 篩選，limit 預設 100。"""
    patient_code = (request.args.get("patient_code") or "").strip() or None
    if patient_code and get_patient(patient_code) is None:
        return jsonify({"ok": False, "error": f"找不到病人 {patient_code}。"}), 404
    kind = request.args.get("kind", "")
    limit = max(1, min(request.args.get("limit", 100, type=int) or 100, 500))
    rows = [_session_row(row) for row in normalized_sessions.list_sessions(patient_code)]
    if kind == "formal":
        rows = [row for row in rows if not row["is_baseline"]]
    elif kind == "baseline":
        rows = [row for row in rows if row["is_baseline"]]
    return jsonify({"ok": True, "sessions": rows[:limit], "count": len(rows)})


@api_bp.get("/patients/<patient_code>")
@mobile_auth.login_required
def patient_detail(patient_code: str):
    patient = get_patient(patient_code)
    if patient is None:
        return jsonify({"ok": False, "error": f"找不到病人 {patient_code}。"}), 404
    return jsonify({"ok": True, "patient": {
        "patient_code": patient["patient_id"], "name": patient.get("name"), "gender": patient.get("gender"),
        "notes": patient.get("notes"), "height_cm": finite(patient.get("height_cm")),
        "weight_kg": finite(patient.get("weight_kg"))}})


@api_bp.get("/sessions/<session_id>")
@mobile_auth.login_required
def session_summary(session_id: str):
    """單次測試的分析結果：踏板摘要與曲線、各肌肉 RMS、肌電包絡線、基準比較與影片分析狀態。"""
    # 延後匯入，避免與網站分析藍圖循環匯入；直接沿用網站頁面使用的快取與計算。
    from modules.blueprints.analysis import views
    from modules.services import analysis_cache

    found = views._get_session(session_id)
    if found is None:
        return jsonify({"ok": False, "error": "找不到這筆測試。"}), 404
    record, document = found
    baseline_test = normalized_sessions.is_baseline_test(record["test_item"], len(document["baselines"]))
    result = views._get_analysis(session_id)
    ftp_w = request.args.get("ftp_w", 200, type=int)
    if not 1 <= ftp_w <= 600:
        ftp_w = 200
    pedal_summary, performance = views._pedal_analysis(document, ftp_w, session_id)
    pedal = views._pedal_charts(pedal_summary, performance)
    charts = analysis_cache.chart_data(
        session_id, "emg-overview", views._cache_signature(
            "emg-overview-v1", document["emg"], document["channels"], result["emg"], baseline_test,
            views.MAPPING_FILE.stat().st_mtime_ns),
        lambda: dict(zip(("bars", "envelopes"), ([], []) if baseline_test else views._emg_ride_charts(document, result))))
    names, baseline_info = views._channel_overview(document, result)
    yellow, red = views.deviation_limits(next(iter(document["baselines"].values()), None))

    muscles = []
    for slot in sorted(set(names) | set(baseline_info), key=lambda value: int(value)):
        stats = result["emg"].get(slot, {}).get("rms_mv", {})
        info = baseline_info.get(slot, {})
        muscles.append({"slot": int(slot), "name": names.get(slot) or f"S{int(slot):02d}",
                        "mean_rms_mv": stats.get("mean"), "p95_rms_mv": stats.get("p95"),
                        "max_rms_mv": stats.get("max"),
                        "baseline_rms_mv": info.get("applied") or (document["baselines"].get(slot) or {}).get("rms_mv"),
                        "deviation_pct": info.get("percent"), "level": info.get("level")})

    baseline_only = not document["emg"] and document["baselines"]
    duration = record["duration_seconds"] if baseline_only else result.get("duration_s")
    performance_metrics = None
    if performance:
        performance_metrics = {key: performance.get(key) for key in (
            "normalized_power_w", "intensity_factor", "training_stress_score", "ftp_w") if key in performance}

    return jsonify({
        "ok": True,
        "session": {
            "session_id": record["session_id"], "patient_code": record["patient_id"],
            "patient_name": record.get("patient_name") or "",
            "started_at": record.get("started_at"), "test_item": record.get("test_item") or "",
            "is_baseline": baseline_test, "duration_seconds": duration,
            "duration_label": duration_label(duration, "—"),
        },
        "pedal": {
            "average_power_w": pedal["average_power_w"], "maximum_power_w": pedal["maximum_power_w"],
            "average_cadence_rpm": pedal["average_cadence_rpm"], "maximum_cadence_rpm": pedal["maximum_cadence_rpm"],
            "average_left_balance_percent": (pedal_summary or {}).get("average_left_balance_percent"),
            "average_right_balance_percent": (pedal_summary or {}).get("average_right_balance_percent"),
            "performance": performance_metrics,
            "power_series": _series(pedal["pedal_power_series"]),
            "cadence_series": _series(pedal["pedal_cadence_series"]),
            "balance_series": _series(pedal["pedal_balance_series"]),
        } if document["pedal"] else None,
        "emg": {
            "muscles": muscles,
            "envelopes": [{"slot": int(item["slot"]), "label": item["label"], "data": _thin(item["data"])}
                          for item in charts["envelopes"]],
            "deviation_limits_pct": {"yellow": yellow, "red": red},
            "unit": "mV",
        },
        "analysis": _analysis_state(session_id),
        "web_url": f"/analysis/sessions/{session_id}",
    })


@api_bp.get("/sessions/<session_id>/analysis")
@mobile_auth.login_required
def analysis_status(session_id: str):
    if not normalized_sessions.exists(session_id):
        return jsonify({"ok": False, "error": "找不到這筆測試。"}), 404
    return jsonify({"ok": True, **_analysis_state(session_id)})


@api_bp.post("/sessions/<session_id>/analysis")
@mobile_auth.login_required
def start_analysis(session_id: str):
    """從手機送出影片分析（骨架、踩踏週期、逐圈 EMG、肌群報告）。body: {"mode": "pose"|"restore"}。"""
    if not normalized_sessions.exists(session_id):
        return jsonify({"ok": False, "error": "找不到這筆測試。"}), 404
    if not any(video_store.has_video(session_id, slot) for slot in video_store.SLOTS):
        return jsonify({"ok": False, "error": "這筆測試還沒有上傳影片，無法分析。"}), 409
    body = request.get_json(silent=True) or {}
    mode = "restore" if body.get("mode") == "restore" else "pose"
    try:
        job = video_jobs.enqueue(session_id, ANALYSIS_KIND, (mode,))
    except video_jobs.BusyError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 409
    except video_jobs.QueueFullError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 429
    except video_jobs.QueueUnavailableError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 503
    auth.audit("mobile_analysis_start", target=session_id, detail=f"mode={mode}")
    return jsonify({"ok": True, "job": _job_payload({**job, "kind": ANALYSIS_KIND})}), 202


@api_bp.get("/sessions/<session_id>/analysis/jobs/<job_id>")
@mobile_auth.login_required
def job_status(session_id: str, job_id: str):
    job = video_jobs.status(session_id, ANALYSIS_KIND, job_id)
    if job is None:
        return jsonify({"ok": False, "error": "找不到這次作業，伺服器可能已重新啟動。"}), 404
    response = jsonify({"ok": True, "job": _job_payload({**job, "kind": ANALYSIS_KIND})})
    response.headers["Cache-Control"] = "no-store"
    return response
