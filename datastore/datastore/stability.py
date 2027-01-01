"""Body stability from the front-view video, laid over the crank angle from the side view.

What is measured (front view, 30 times a second)
    head, shoulders, hips   sideways position of the nose, the middle of the shoulders and the
                            middle of the hips
    trunk lean              angle of the line hips -> shoulders from the vertical
    shoulder tilt           angle of the shoulder line from the horizontal
    knees                   sideways position of each knee relative to the middle of the hips

Units and signs
    Sideways positions are in percent of the rider's shoulder width (a length that is in
    the picture, so no calibration is needed), each about its own average. Positive = towards
    the rider's right for head, shoulders and hips; positive = outwards for a knee. Angles in
    degrees; positive lean / tilt = towards the rider's right / right shoulder lower.

The camera
    A hand-held or stabilised camera moves the whole picture. That movement is measured on
    the still background beside the rider (phase correlation on four tiles, the middle value)
    and taken out, so what is left is the rider moving in the room.

How each signal is split
    with the pedal turn   the average over all turns at each crank angle (a curve over 0..360)
    slow                  its 5 s running average (the rider shifting position)
    scatter               what is left: how unlike one turn is to the next. This is the
                          stability measure: small = the body repeats the same small movement
                          every turn, large = it wobbles.

Which person
    With several people in view (helpers standing next to the rider) a person detector mixes
    them up, so the rider is found from the pedalling itself: the crank angle is known from
    the side view, and the only part of the front picture that changes in step with it is
    the rider (rider_zone). The body points are then looked for in crops around that zone,
    and the crop is kept in which the knees follow the crank best. If the body points still
    cannot be trusted (low confidence of the model, or a skeleton much smaller than the
    rider), no stability figures are given rather than wrong ones; the rider's place in the
    picture is reported and drawn either way."""
import subprocess

import cv2
import numpy as np

from . import crank, pose

BINS = 36
SIGNALS = [("head", "Head", "%"), ("shoulders", "Shoulders", "%"), ("hips", "Hips", "%"),
           ("trunk_lean", "Trunk lean", "deg"), ("shoulder_tilt", "Shoulder tilt", "deg"),
           ("knee_right", "Right knee", "%"), ("knee_left", "Left knee", "%")]


def _camera_tiles(w, h, zone):
    """Four tiles of background, left and right of the rider and of anyone standing next to the rider."""
    zw = zone["x1"] - zone["x0"]
    x0, x1 = int(max(0, zone["x0"] - 1.5 * zw)), int(min(w, zone["x1"] + 1.5 * zw))
    tiles = []
    for a, b in ((0, x0), (x1, w)):
        if b - a >= 64:
            tiles += [(a, b, 0, h // 2), (a, b, h // 2, h)]
    return [(a, b, c, d, cv2.createHanningWindow((b - a, d - c), cv2.CV_32F)) for a, b, c, d in tiles]


def rider_zone(path, w, h, t_side, right_deg, start_after_side_s, count=80):
    """Where the rider is in the front picture: the part that changes in step with the crank.

    About 80 frames spread over the time the crank is turning are fetched; each pixel's
    brightness is multiplied by a pointer turning with the crank angle and averaged. Whatever
    does not move with the pedals averages out; the rider's legs (and, if the body rocks, the
    trunk) stay. -> (frames [BGR], their crank angles, zone dict in picture pixels or None)"""
    exe = crank.ffmpeg_exe()
    speed = np.gradient(right_deg, t_side)
    turning = t_side[np.abs(speed) > 30]
    if len(turning) < 50:
        return [], np.array([]), None
    frames, th = [], []
    for t in np.linspace(turning[0] + 0.5, turning[-1] - 0.5, count) - start_after_side_s:
        if t < 0:
            continue
        r = subprocess.run([exe, "-v", "error", "-nostdin", "-ss", f"{t:.3f}", "-i", str(path), "-frames:v", "1",
                            "-vf", f"scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], capture_output=True)
        if len(r.stdout) == w * h * 3:
            frames.append(np.frombuffer(r.stdout, np.uint8).reshape(h, w, 3))
            th.append(float(np.interp(t + start_after_side_s, t_side, right_deg)))
    if len(frames) < 20:
        return frames, np.array(th), None
    g = np.array([cv2.resize(cv2.cvtColor(f, cv2.COLOR_BGR2GRAY), (w // 2, h // 2), interpolation=cv2.INTER_AREA)
                  for f in frames], np.float32)
    g -= g.mean(axis=0)
    amp = np.abs((g * np.exp(1j * np.radians(th))[:, None, None]).mean(axis=0))
    amp = cv2.GaussianBlur(amp.astype(np.float32), (0, 0), 3)
    wgt = np.where(amp > 0.35 * amp.max(), amp, 0) ** 2
    if wgt.sum() <= 0:
        return frames, np.array(th), None
    rows, cols = wgt.sum(axis=1), wgt.sum(axis=0)
    cr, cc = np.cumsum(rows) / rows.sum(), np.cumsum(cols) / cols.sum()
    zone = {"x0": int(np.searchsorted(cc, 0.05) * 2), "x1": int(np.searchsorted(cc, 0.95) * 2),
            "y0": int(np.searchsorted(cr, 0.05) * 2), "y1": int(np.searchsorted(cr, 0.95) * 2),
            "cx": float((cols * np.arange(len(cols))).sum() / cols.sum() * 2)}
    return frames, np.array(th), zone


def rider_crop(frames, th, zone, est):
    """The crop around the zone in which the body points follow the pedalling best.
    -> (Roi, share of knee movement explained by the crank, landmarks on the sample frames, confidences)"""
    height = max(zone["y1"] - zone["y0"], 40)
    best = None
    for fy in (0.35, 0.5, 0.65):
        for fh in (0.6, 0.8, 1.0, 1.3, 1.7):
            hip = (zone["cx"], zone["y0"] + fy * height)
            roi = pose.Roi(hip, (hip[0], hip[1] - fh * height))
            got = [est.landmarks(f, roi) for f in frames]
            lm = np.array([g[0] for g in got])
            share = _knee_score(lm, th)[0]
            if best is None or share > best[1]:
                best = (roi, share, lm, np.array([g[1] for g in got]))
    return best


def _draw(frame, zone, lm=None, label="rider"):
    im = frame.copy()
    if lm is not None:
        for a, b in ((11, 12), (11, 23), (12, 24), (23, 24), (23, 25), (24, 26), (25, 27), (26, 28), (0, 11), (0, 12)):
            cv2.line(im, tuple(int(v) for v in lm[a, :2]), tuple(int(v) for v in lm[b, :2]), (60, 60, 255), 2, cv2.LINE_AA)
    cv2.rectangle(im, (zone["x0"], zone["y0"]), (zone["x1"], zone["y1"]), (0, 220, 255), 2)
    cv2.putText(im, label, (zone["x0"], max(18, zone["y0"] - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 220, 255), 2, cv2.LINE_AA)
    return im


def _knee_score(lm, ang):
    """How much of the difference in knee height follows the crank angle (0..1), and whether
    the knee the model calls 'right' rises with the right pedal (+1) or the left (-1)."""
    d = lm[:, pose.R_KNEE, 1] - lm[:, pose.L_KNEE, 1]
    d = d - d.mean()
    a = np.radians(ang)
    basis = np.c_[np.cos(a), np.sin(a)]
    coef = np.linalg.lstsq(basis, d, rcond=None)[0]
    fit = basis @ coef
    share = float(1 - ((d - fit) ** 2).sum() / ((d ** 2).sum() + 1e-9))
    # the right knee is highest (smallest y) a little after its pedal passes the top
    top = float(np.degrees(np.arctan2(-coef[1], -coef[0])) % 360)      # crank angle at which the right knee is highest
    return share, top


def _split(v, ang, fps):
    """-> (curve over the turn [BINS], sd at each angle [BINS], slow part, scatter series)"""
    n5 = max(3, int(5 * fps) | 1)
    pad = np.pad(v, n5 // 2, mode="edge")
    slow = np.convolve(pad, np.ones(n5) / n5, mode="valid")
    fast = v - slow
    b = np.minimum((np.mod(ang, 360.0) // (360.0 / BINS)).astype(int), BINS - 1)
    curve = np.array([fast[b == i].mean() if (b == i).any() else np.nan for i in range(BINS)])
    sd = np.array([fast[b == i].std() if (b == i).sum() > 2 else np.nan for i in range(BINS)])
    return curve, sd, slow, fast - np.nan_to_num(curve)[b]


def analyse_front(path, t_side, right_deg, start_after_side_s, report=lambda f, m: None):
    """path: the front video. t_side, right_deg: the crank angle (unwrapped) against the side
    video's time. start_after_side_s: how long after the side video this one started.
    -> dict(t_s (front-video seconds), series {name: array}, profile, summary, per_turn, found)"""
    path = str(path)
    info = crank.video_info(path)
    w = min(crank.ANALYSIS_WIDTH, info["width"])
    w -= w % 2
    h = int(round(info["height"] * w / info["width"] / 2)) * 2
    step = max(1, int(round(info["fps"] / crank.POSE_FPS)))
    fps = info["fps"] / step
    est = pose.PoseEstimator()
    sample, th, zone = rider_zone(path, w, h, t_side, right_deg, start_after_side_s)
    if zone is None:
        raise ValueError("Nothing in the front video moves in step with the crank angle from the side video "
                         "(either the rider is not in view, or the two videos do not overlap).")
    k = info["width"] / w
    roi, share0, lm0, conf0 = rider_crop(sample, th, zone, est)
    # can the body points be trusted? the model must be sure, and the skeleton as tall as the moving zone
    med = lambda i: float(np.median(lm0[:, i, 1]))
    tall = (med(pose.L_ANKLE) + med(pose.R_ANKLE)) / 2 - med(pose.NOSE)
    conf = float(np.median(conf0))
    found = {"rider_area_px": {"x": round(zone["x0"] * k), "y": round(zone["y0"] * k),
                               "width": round((zone["x1"] - zone["x0"]) * k), "height": round((zone["y1"] - zone["y0"]) * k)},
             "found_by": "what moves in step with the crank angle", "pose_confidence": round(conf, 2),
             "knees_follow_crank": round(float(share0), 2)}
    mid = len(sample) // 2
    if conf < 0.8 or tall < 0.75 * (zone["y1"] - zone["y0"]) or share0 < 0.2:
        why = ("the pose model is not sure of the body points (confidence %.2f)" % conf if conf < 0.8 else
               "the body points cover only part of the rider" if share0 >= 0.2 else "the knees found do not follow the crank")
        return {"failed": "The rider was found in the front view, but the body points could not be placed reliably: "
                          + why + ". This happens when other people stand close to the rider or the head is covered.",
                "found": found, "_preview": _draw(sample[mid], zone)}
    tiles = _camera_tiles(w, h, zone)
    people = [roi]
    lms = [[] for _ in people]
    cam, ref = [], None
    total = max(1, (info["frames"] or 1) // step)
    for i, f in enumerate(crank.frames(path, f"select='not(mod(n\\,{step}))',scale={w}:{h}", w, h, "bgr24")):
        g = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY).astype(np.float32)
        if ref is None:
            ref = g.copy()
        sh = [cv2.phaseCorrelate(ref[c:d, a:b], g[c:d, a:b], win)[0] for a, b, c, d, win in tiles]
        cam.append(np.median(np.array(sh), axis=0) if sh else (0.0, 0.0))
        for j, r in enumerate(people):
            lms[j].append(est.landmarks(f, r)[0])
        if i % 100 == 0:
            report(0.1 + 0.8 * i / total, "Following the body in the front view")
    n = len(cam)
    if n < 10 * fps:
        raise ValueError("The front video is too short to analyse.")
    cam = np.array(cam) * k
    t = np.arange(n) / fps
    ang_all = np.interp(t + start_after_side_s, t_side, right_deg, left=np.nan, right=np.nan)
    ok = np.isfinite(ang_all)
    ok &= np.r_[False, np.abs(np.diff(np.nan_to_num(ang_all))) * fps > 30]       # only while the crank is turning
    if ok.sum() < 10 * fps:
        raise ValueError("The front video and the crank angle from the side video hardly overlap.")

    scores = []
    for j in range(len(people)):
        lms[j] = np.array(lms[j])
        lms[j][:, :, :2] *= k
        scores.append(_knee_score(lms[j][ok], ang_all[ok]))
    rider = int(np.argmax([s[0] for s in scores]))
    share, top = scores[rider]
    if share < 0.2:
        raise ValueError("Nobody in the front video moves the knees in step with the crank angle from the side "
                         "video (either the rider is not in view, or the two videos are not lined up).")
    lm = lms[rider]
    swapped = 90 < top < 270            # the knee called 'right' rises with the left pedal: left and right were mixed up
    R = dict(sh=pose.R_SHOULDER, hip=pose.R_HIP, knee=pose.R_KNEE)
    L = dict(sh=pose.L_SHOULDER, hip=pose.L_HIP, knee=pose.L_KNEE)
    if swapped:
        R, L = L, R

    x = lambda i: lm[:, i, 0] - cam[:, 0]
    y = lambda i: lm[:, i, 1] - cam[:, 1]
    sh_x, sh_y = (x(R["sh"]) + x(L["sh"])) / 2, (y(R["sh"]) + y(L["sh"])) / 2
    hip_x, hip_y = (x(R["hip"]) + x(L["hip"])) / 2, (y(R["hip"]) + y(L["hip"])) / 2
    width = float(np.median(np.hypot(x(R["sh"]) - x(L["sh"]), y(R["sh"]) - y(L["sh"]))))
    pc = 100.0 / width
    # the rider's right is on the left of the picture: turn the sign so that + = rider's right
    raw = {
        "head": -(x(pose.NOSE)) * pc,
        "shoulders": -sh_x * pc,
        "hips": -hip_x * pc,
        "trunk_lean": -np.degrees(np.arctan2(sh_x - hip_x, hip_y - sh_y)),
        "shoulder_tilt": np.degrees(np.arctan2(y(R["sh"]) - y(L["sh"]), np.abs(x(L["sh"]) - x(R["sh"])))),
        "knee_right": -(x(R["knee"]) - hip_x) * pc,          # + = outwards
        "knee_left": (x(L["knee"]) - hip_x) * pc,
    }
    left_deg = ang_all + 180.0
    series, profile, summary = {}, {}, []
    for key, label, unit in SIGNALS:
        v = raw[key] - np.nanmean(raw[key][ok])
        series[key] = v
        ang = left_deg if key == "knee_left" else ang_all
        curve, sd, slow, scat = _split(v[ok], ang[ok], fps)
        r1 = lambda a: [None if not np.isfinite(q) else round(float(q), 3) for q in a]
        profile[key] = {"mean": r1(curve), "sd": r1(sd)}
        summary.append({"key": key, "name": label, "unit": unit,
                        "crank": "left" if key == "knee_left" else "right",
                        "with_turn_range": round(float(np.nanmax(curve) - np.nanmin(curve)), 2),
                        "scatter_sd": round(float(scat.std()), 2),
                        "slow_sd": round(float(slow.std()), 2),
                        "total_sd": round(float(v[ok].std()), 2)})

    # turn by turn: how far the body moved sideways within each turn of the right crank
    turn = np.floor(ang_all / 360.0)
    per_turn = {"t_s": [], "cadence_rpm": [], "head": [], "shoulders": [], "hips": [], "trunk_lean": []}
    for u in np.unique(turn[ok]):
        m = ok & (turn == u)
        if m.sum() < 0.3 * fps:
            continue
        dur = t[m][-1] - t[m][0]
        per_turn["t_s"].append(round(float(t[m].mean()), 3))
        per_turn["cadence_rpm"].append(round(60.0 / dur, 1) if dur > 0 else None)
        for key in ("head", "shoulders", "hips", "trunk_lean"):
            per_turn[key].append(round(float(np.ptp(series[key][m])), 2))
    report(1.0, "Following the body in the front view")
    return {
        "t_s": t, "moving": ok, "right_deg": ang_all, "series": series, "fps": fps,
        "profile": {"bin_deg": 360.0 / BINS, "angles": [round((i + 0.5) * 360.0 / BINS, 1) for i in range(BINS)], **profile},
        "summary": summary, "per_turn": per_turn,
        "_preview": _draw(sample[mid], zone, lm0[mid]),
        "found": {**found, "knees_follow_crank": round(share, 2),
                  "right_knee_highest_at_deg": round(top, 1), "left_right_swapped_by_model": bool(swapped),
                  "shoulder_width_px": round(width, 1), "frames": int(n), "frames_per_second": round(fps, 2),
                  "camera_moved_px": {"sideways_sd": round(float(cam[:, 0].std()), 1), "up_down_sd": round(float(cam[:, 1].std()), 1),
                                      "background_tiles": len(tiles)},
                  "turns": int(len(per_turn["t_s"]))},
    }
