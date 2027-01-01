"""Crank and pedal angle from a side-view video of a rider on a fixed bike.

What it measures
    The chainring and the crank arm turn as one rigid body about the bottom bracket.
    Their turn is measured directly: a ring-shaped strip around the crank centre is
    unrolled into (radius, angle) coordinates, and each frame's strip is matched to a
    template of the turning parts by shifting it along the angle axis. Feet and legs
    are not rigid, so they are only used to find where to look and which way is forward.

Steps
    1. Pose on every 4th frame at 960 px width: where the rider's feet are, which way
       the rider faces, the size of the leg. The same pass collects, for every pixel,
       how much it changes over the video.
    2. Crank centre: everything that turns about the bottom bracket leaves a pattern
       of concentric rings in that change image. The centre is the point about which
       the image is most alike in all directions.
    3. Relative angle of every frame (all frames, full resolution): template matching
       in polar coordinates as described above, first frame by frame, then twice
       against the template built from all frames, the last time ignoring pixels that
       something (a shoe, a leg) covers.
    4. Where the pedal is: the shoe rides on the pedal and stays roughly level. Shifting
       every frame by minus the pedal's position makes the shoe stand still, and only the
       right pedal direction and crank length give a sharp average. That fixes the zero
       of the angle and the crank length in pixels.

Angle convention
    0 deg = pedal straight above the crank centre, increasing in the direction of
    forward pedalling: clockwise when the bike is seen from its right side. The crank
    on the far side is the near one + 180 deg."""
import shutil
import subprocess
from pathlib import Path

import cv2
import numpy as np

from . import pose

ANALYSIS_WIDTH = 960          # pass 1 runs at this width
POSE_FPS = 30.0               # about this many pose frames a second
NA = 720                      # angle bins of the unrolled ring (0.5 deg)
K = 60                        # angular harmonics used for matching


# --------------------------------------------------------------------------- video access

def ffmpeg_exe():
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def video_info(path):
    """-> dict(width, height, fps, frames, duration_s). Uses OpenCV, so no ffprobe is needed."""
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise ValueError(f"The video {Path(path).name} cannot be opened.")
    w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps, n = float(cap.get(cv2.CAP_PROP_FPS)), int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    cap.release()
    if not (w and h and fps > 0):
        raise ValueError(f"The video {Path(path).name} has no readable picture.")
    return {"width": w, "height": h, "fps": fps, "frames": n, "duration_s": n / fps if n else None}


def frames(path, vf, w, h, pix="gray", start_s=None, count=None):
    """Decode with ffmpeg and yield frames as arrays: every frame of the file, in order,
    none repeated or dropped (the time of frame i is i / fps). start_s / count: only a
    stretch of the video (used for trying things out on a few seconds)."""
    exe = ffmpeg_exe()
    if not exe:
        raise RuntimeError("ffmpeg was not found. Install it (winget install Gyan.FFmpeg) or "
                           "pip install imageio-ffmpeg, then process the record again.")
    ch = 1 if pix == "gray" else 3
    size = w * h * ch
    for sync in (["-fps_mode", "passthrough"], ["-vsync", "0"]):      # new and old name of the same option
        cmd = [exe, "-v", "error", "-nostdin", *(["-ss", f"{start_s:.3f}"] if start_s else []), "-i", str(path),
               "-an", "-sn", "-vf", vf, *sync, *(["-frames:v", str(int(count))] if count else []),
               "-f", "rawvideo", "-pix_fmt", pix, "-"]
        p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=size * 4)
        got = 0
        try:
            while True:
                raw = p.stdout.read(size)
                if len(raw) < size:
                    break
                got += 1
                yield np.frombuffer(raw, np.uint8).reshape((h, w) if ch == 1 else (h, w, 3))
        finally:
            p.stdout.close()
            err = p.stderr.read().decode("utf-8", "replace")
            p.stderr.close()
            p.wait()
        if got:
            return
        if "fps_mode" not in err and "Unrecognized option" not in err:
            raise RuntimeError("ffmpeg could not read the video: " + err.strip()[-300:])


# --------------------------------------------------------------------------- small tools

def unroll_maps(cx, cy, radii, na=NA):
    """Sampling maps for an image -> (radius, angle) strip. Angle 0 = up, increasing clockwise on screen."""
    a = np.arange(na) * 2 * np.pi / na
    mx = (cx + radii[:, None] * np.sin(a)[None]).astype(np.float32)
    my = (cy - radii[:, None] * np.cos(a)[None]).astype(np.float32)
    return mx, my


def circle_fit(x, y):
    a = np.c_[2 * x, 2 * y, np.ones(len(x))]
    c = np.linalg.lstsq(a, x ** 2 + y ** 2, rcond=None)[0]
    return float(c[0]), float(c[1]), float(np.sqrt(max(c[2] + c[0] ** 2 + c[1] ** 2, 0)))


# --------------------------------------------------------------------------- pass 1: where to look

def sample_frames(path, info, w, h, count=9):
    """A few frames spread over the video (jumping to each, so this is quick)."""
    exe = ffmpeg_exe()
    out = []
    dur = info["duration_s"] or 0
    for j in range(count):
        t = dur * (j + 0.5) / count
        r = subprocess.run([exe, "-v", "error", "-nostdin", "-ss", f"{t:.2f}", "-i", str(path), "-frames:v", "1",
                            "-vf", f"scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], capture_output=True)
        if len(r.stdout) == w * h * 3:
            out.append(np.frombuffer(r.stdout, np.uint8).reshape(h, w, 3))
    return out


def pedalling_score(lm):
    """How steadily a person's ankles go round, 0..1, from pose landmarks [frames, 33, 4].
    For each ankle: fit a circle to its path, take the angle about the centre, and look at
    how alike the steps from frame to frame are. Someone pedalling steps round steadily
    (near 1); someone standing or walking gives steps in all directions (near 0).
    -> (score, the ankle index that scored best)"""
    best = (0.0, pose.R_ANKLE)
    hip = np.median((lm[:, pose.L_HIP, :2] + lm[:, pose.R_HIP, :2]) / 2, axis=0)
    for ankle, knee in ((pose.R_ANKLE, pose.R_KNEE), (pose.L_ANKLE, pose.L_KNEE)):
        x, y = lm[:, ankle, 0], lm[:, ankle, 1]
        cx, cy, r = circle_fit(x, y)
        leg = float(np.median(np.linalg.norm(lm[:, knee, :2] - hip, axis=1))) + 1e-6
        if not (0.1 * leg < r < 1.5 * leg):                 # the circle must be of a size a crank could have
            continue
        ang = np.arctan2(x - cx, -(y - cy))
        step = np.exp(1j * np.diff(ang))
        moving = np.abs(np.angle(step)) > np.radians(2)     # leave out the time the feet are still
        if moving.sum() < 0.3 * len(step):
            continue
        score = float(np.abs(step[moving].mean()))
        if score > best[0]:
            best = (score, ankle)
    return best


def locate(path, info, report=lambda f, m: None):
    """Pose on a thinned, reduced copy of the video, for every person who stays in view;
    the rider is the one whose ankles go round.
    -> dict(scale, step, landmarks [n, 33, 4] of the rider in full-resolution pixels,
            change image, people found, ...)"""
    if not pose.models_present():
        raise RuntimeError("The pose model files are missing from the models folder "
                           f"({pose.DET_FILE}, {pose.POSE_FILE}).")
    w = min(ANALYSIS_WIDTH, info["width"])
    w -= w % 2
    h = int(round(info["height"] * w / info["width"] / 2)) * 2
    step = max(1, int(round(info["fps"] / POSE_FPS)))
    people = pose.find_people(sample_frames(path, info, w, h))
    if not people:
        raise ValueError("No person was found in the video.")
    vf = f"select='not(mod(n\\,{step}))',scale={w}:{h}"
    est = pose.PoseEstimator()
    lms = [[] for _ in people]
    s1 = np.zeros((h, w), np.float64)
    s2 = np.zeros((h, w), np.float64)
    total = max(1, (info["frames"] or 1) // step)
    n = 0
    for i, f in enumerate(frames(path, vf, w, h, "bgr24")):
        g = cv2.cvtColor(f, cv2.COLOR_BGR2GRAY).astype(np.float32)
        s1 += g
        s2 += g * g
        n += 1
        for j, roi in enumerate(people):
            lms[j].append(est.landmarks(f, roi)[0])
        if i % 100 == 0:
            report(i / total, "Finding the rider")
    if n < 30:
        raise ValueError("The video is too short to analyse (fewer than 30 usable frames).")
    k = info["width"] / w
    scores = []
    for j in range(len(people)):
        lms[j] = np.array(lms[j])
        lms[j][:, :, :2] *= k
        scores.append(pedalling_score(lms[j]))
    rider = int(np.argmax([sc[0] for sc in scores]))
    if scores[rider][0] < 0.6:
        raise ValueError("Nobody in the video seems to be pedalling (no ankle goes round steadily).")
    change = np.sqrt(np.maximum(s2 / n - (s1 / n) ** 2, 0)).astype(np.float32)
    seen = [{"hip_px": [round(float(v * k)) for v in p.hip], "size_px": round(p.half * k),
             "pedalling_score": round(sc[0], 2), "rider": j == rider}
            for j, (p, sc) in enumerate(zip(people, scores))]
    return {"scale": k, "step": step, "landmarks": lms[rider], "change": change, "mean": (s1 / n).astype(np.float32),
            "people": seen, "pedal_ankle": scores[rider][1], "rider_size_px": float(people[rider].half * k)}


def geometry(loc):
    """From the pose: which way the rider faces, which leg is nearer the camera,
    leg size, and a first guess of the crank centre (all in full-resolution pixels)."""
    lm = loc["landmarks"]
    med = lambda i: np.median(lm[:, i, :2], axis=0)
    hip = (med(pose.L_HIP) + med(pose.R_HIP)) / 2
    shoulder = (med(pose.L_SHOULDER) + med(pose.R_SHOULDER)) / 2
    nose = med(pose.NOSE)
    # Which way the rider faces, from the legs alone: toes point forward and the knees are ahead of
    # the hips. (Head and shoulders are not used: with a helper standing close behind the rider the
    # model can put them on the helper.)   +1: the rider looks to the right of the picture
    toes = sum(float(med(t)[0] - med(h)[0]) for t, h in ((pose.L_TOE, pose.L_HEEL), (pose.R_TOE, pose.R_HEEL)))
    knees = sum(float(med(kn)[0] - hip[0]) for kn in (pose.L_KNEE, pose.R_KNEE))
    facing = 1 if toes + 0.5 * knees > 0 else -1
    # the leg nearer the camera is the one the model sees better
    vis_r = float(np.mean(lm[:, [pose.R_KNEE, pose.R_ANKLE, pose.R_HEEL, pose.R_TOE], 2]))
    vis_l = float(np.mean(lm[:, [pose.L_KNEE, pose.L_ANKLE, pose.L_HEEL, pose.L_TOE], 2]))
    near = "right" if loc.get("pedal_ankle", pose.R_ANKLE if vis_r >= vis_l else pose.L_ANKLE) == pose.R_ANKLE else "left"
    hi, kn, an = (pose.R_HIP, pose.R_KNEE, pose.R_ANKLE) if near == "right" else (pose.L_HIP, pose.L_KNEE, pose.L_ANKLE)
    thigh = float(np.median(np.linalg.norm(lm[:, hi, :2] - lm[:, kn, :2], axis=1)))
    feet = np.median(lm[:, [pose.L_ANKLE, pose.R_ANKLE, pose.L_HEEL, pose.R_HEEL, pose.L_TOE, pose.R_TOE], :2].reshape(-1, 2), axis=0)
    return {"facing": facing, "near_leg": near, "near_ankle": an, "thigh_px": thigh,
            "feet": feet, "hip": hip, "vis_right": vis_r, "vis_left": vis_l}


def repeat_period(x, fps, longest_s=4.5):
    """After how many frames a clip looks like itself again: the time of one turn of the crank
    (legs, shoes and chainring all repeat with it). x: [frames, ...]. -> frames (float) or None"""
    n = len(x)
    flat = x.reshape(n, -1).astype(np.float32)
    flat = flat - flat.mean(axis=0, keepdims=True)
    spec = np.fft.rfft(flat, 2 * n, axis=0)
    ac = np.fft.irfft((np.abs(spec) ** 2).sum(axis=1))[:n]
    ac = ac / (n - np.arange(n)) / (ac[0] / n + 1e-9)
    lo, hi = max(2, int(0.3 * fps)), int(min(longest_s * fps, 0.55 * n))
    peaks = [j for j in range(lo, hi) if ac[j] >= ac[j - 1] and ac[j] >= ac[j + 1] and ac[j] > 0.3]
    if not peaks:
        return None
    best = max(ac[j] for j in peaks)
    j = min(j for j in peaks if ac[j] >= 0.85 * best)        # one turn, not two or three
    den = ac[j - 1] - 2 * ac[j] + ac[j + 1]
    return float(j + (0.5 * (ac[j - 1] - ac[j + 1]) / den if den < 0 else 0.0))


def turning(f, period, m=720):
    """How much of what is seen in a ring goes round with the crank, one turn in `period` frames.
    f: angular Fourier coefficients [frames, radii, harmonics]. Frames a part of a turn apart are
    compared, turned by that part of a turn; several parts are tried and the worst one counts,
    so only something that goes all the way round scores. -> (share 0..1, +1 clockwise / -1)"""
    kmax = f.shape[2]
    total = (np.abs(f) ** 2).sum() * 2 + 1e-9
    worst = np.full(2, np.inf)
    buf = np.zeros(m // 2 + 1, np.complex64)
    for part in (0.2, 0.35, 0.5, 0.65, 0.8):
        g = max(1, int(round(part * period)))
        if g >= len(f) - 2:
            continue
        buf[1:kmax + 1] = (f[g:] * np.conj(f[:-g])).sum(axis=(0, 1))
        c = np.fft.irfft(buf, m) * m / total * len(f) / (len(f) - g)
        for i, sign in enumerate((1, -1)):
            j = int(round(sign * g / period * m))
            worst[i] = min(worst[i], float(c[np.arange(j - 16, j + 17) % m].max()))
    if not np.isfinite(worst).all():
        return 0.0, 1
    return float(worst.max()), (1 if worst[0] >= worst[1] else -1)


def find_centre(path, info, loc, geo):
    """The crank centre (full-resolution pixels), looked for around the rider's feet.

    Ten seconds from the middle of the video are reduced to the picture each pixel shows most
    of the time (the median). Legs and shoes pass and drop out of it; the turning chainring
    blurs into clean rings around the axle. The centre is the point about which that picture
    looks most like rings: alike all the way round, different from one radius to the next.
    Something round that stands still (a hub, part of the trainer) is told apart by checking
    that what is seen around the point really goes round with the pedalling.

    Sizes come from the size of the rider in the picture, not from single body points: with
    helpers standing against the rider the body points can sit on the wrong person."""
    size = float(loc.get("rider_size_px") or 3.6 * geo["thigh_px"])
    r_guess = 0.15 * size                                   # a crank is about this long for a rider of this size
    fx, fy = (float(v) for v in geo["feet"])
    reach = 0.4 * size                                      # the pose's feet can be well off
    pad = int(0.85 * r_guess + 8)
    x0, y0 = max(0, int(fx - reach - pad)), max(0, int(fy - reach - pad))
    x1, y1 = min(info["width"], int(fx + reach + pad)), min(info["height"], int(fy + reach + pad))
    w, h = (x1 - x0) // 2 * 2, (y1 - y0) // 2 * 2
    fps = info["fps"]
    n = int(10 * fps)
    mid = max(0.0, (info["duration_s"] or 0) / 2 - 5)
    clip = np.array(list(frames(path, f"crop={w}:{h}:{x0}:{y0}", w, h, "gray", start_s=mid, count=n)))
    out = {"cx": fx, "cy": fy, "r_guess_px": r_guess, "disc_px": None, "ringness": None, "turning": None, "tried": 0}
    if len(clip) < 60:
        return out
    usual = cv2.GaussianBlur(np.median(clip[::max(1, len(clip) // 120)], axis=0).astype(np.float32), (0, 0), 1.0)

    def ringness(cx, cy, radii, na=120):
        mx, my = unroll_maps(cx - x0, cy - y0, radii, na)
        p = cv2.remap(usual, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        across, along = p.mean(axis=1).var(), p.var(axis=1).mean()
        return float(across / (across + along + 1e-6))

    found = []
    for scale in (0.7, 1.0, 1.4):                          # the rider's size is only a rough guide to the ring's
        radii = np.arange(max(4.0, 0.1 * scale * r_guess), 0.65 * scale * r_guess, 1.0)
        edge = radii[-1] + 2
        for y in np.arange(max(y0 + edge, fy - reach), min(y0 + h - edge, fy + reach), 2.0):
            for x in np.arange(max(x0 + edge, fx - reach), min(x0 + w - edge, fx + reach), 2.0):
                found.append((ringness(x, y, radii), float(x), float(y), scale))
    found.sort(reverse=True)
    cands = []
    for c in found:
        if all(np.hypot(c[1] - k[1], c[2] - k[2]) > 12 for k in cands):
            cands.append(c)
        if len(cands) >= 6:
            break
    if not cands:
        return out

    # does it turn there? (needs steady pedalling in these ten seconds; if there is none, the best rings are taken)
    lo = np.array([cv2.resize(f, (w // 4, h // 4), interpolation=cv2.INTER_AREA) for f in clip])
    period = repeat_period(lo, fps)
    step = max(1, int(round(fps * 0.05)))
    moving = clip[::step].astype(np.float32)
    moving -= moving.mean(axis=0, keepdims=True)

    def turns(cx, cy, scale):
        radii = np.arange(max(4.0, 0.1 * scale * r_guess), 0.65 * scale * r_guess, 2.0)
        mx, my = unroll_maps(cx - x0, cy - y0, radii, 180)
        strips = np.array([cv2.remap(f, mx, my, cv2.INTER_LINEAR) for f in moving])
        f = np.fft.rfft(strips, axis=2)[:, :, 1:31] * np.sqrt(radii)[None, :, None]
        return turning(f, period / step)[0]

    best, share = cands[0], None
    if period:
        share = turns(*cands[0][1:])
        if share <= 0.005:                                 # the best rings stand still: is there a ring that turns?
            for c in cands[1:]:
                if c[0] >= 0.6 * cands[0][0]:
                    v = turns(*c[1:])
                    if v > 0.03:
                        best, share = c, v
                        break
    score, bx, by, scale = best
    radii = np.arange(max(4.0, 0.1 * scale * r_guess), 0.65 * scale * r_guess, 1.0)
    for stp in (1.0, 0.5):                                 # to half a pixel
        for dx in (-stp, 0, stp):
            for dy in (-stp, 0, stp):
                v = ringness(bx + dx, by + dy, radii, 360)
                if v > score:
                    score, bx, by = v, bx + dx, by + dy
    disc = disc_radius(loc, info, bx, by)
    if disc:                                               # a crank is about 1.7 chainring radii long
        out.update(r_guess_px=1.7 * disc, disc_px=round(disc, 1))
    out.update(cx=bx, cy=by, ringness=round(score, 3), turning=None if share is None else round(share, 3),
               tried=len(cands), period_s=None if not period else round(period / fps, 3))
    return out


def disc_radius(loc, info, cx, cy):
    """Radius (full-resolution px) of the disc that turns about the crank centre: chainring and guard.
    In the picture averaged over the whole video everything inside it is blurred into rings, alike
    all the way round; outside it the frame, floor and wheels are not. The radius is where that
    changes most sharply. -> px, or None when no such edge is found"""
    k = loc["scale"]
    img = cv2.GaussianBlur(loc["mean"], (0, 0), 1.0)
    radii = np.arange(2.0, min(0.16 * info["height"], cx, cy, info["width"] - cx, info["height"] - cy) / k)
    if len(radii) < 24:
        return None
    mx, my = unroll_maps(cx / k, cy / k, radii, 180)
    uneven = cv2.remap(img, mx, my, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE).std(axis=1)
    inner, outer = max(3, int(8 / k)), max(6, int(16 / k))
    best = (2.0, None)
    for i in range(int(12 / k), len(radii) - outer):
        ratio = (uneven[i:i + outer].mean() + 0.5) / (uneven[i - inner:i].mean() + 0.5)
        if ratio > best[0]:
            best = (ratio, float(radii[i] * k))
    return best[1]


# --------------------------------------------------------------------------- pass 2: the angle of every frame

class _Peak:
    """Best shift of a frame against the template, read from their angular cross-correlation."""

    def __init__(self, m=2880):
        self.m = m                                        # 0.125 deg grid
        self.buf = np.zeros(m // 2 + 1, np.complex64)

    def find(self, f, t, centre_deg, win_deg):
        self.buf[1:K + 1] = (f * np.conj(t)).sum(axis=0)
        c = np.fft.irfft(self.buf, self.m)
        m = self.m
        j0, w = int(round(centre_deg / 360 * m)), int(win_deg / 360 * m)
        js = j0 + np.arange(-w, w + 1)
        j = js[int(np.argmax(c[js % m]))]
        y0, y1, y2 = c[(j - 1) % m], c[j % m], c[(j + 1) % m]
        den = y0 - 2 * y1 + y2
        off = float(np.clip(0.5 * (y0 - y2) / den, -0.5, 0.5)) if den < 0 else 0.0
        return (j + off) * 360 / m, float(y1)


def _spectrum(strips, weight):
    """Angular Fourier coefficients 1..K of every strip, each radius weighted by its area."""
    out = np.empty((len(strips), strips.shape[1], K), np.complex64)
    for a in range(0, len(strips), 512):
        out[a:a + 512] = np.fft.rfft(strips[a:a + 512].astype(np.float32), axis=2)[:, :, 1:K + 1]
    out *= weight[None, :, None]
    return out


def _template(f, th, k):
    return (f * np.exp(1j * k[None, None, :] * np.radians(th)[:, None, None])).mean(axis=0)


def turn_rate(strips, fps, window_s=6.0, hop_s=1.0):
    """How fast the crank turns, in deg per frame (no sign), for every frame where the picture
    repeats steadily; NaN elsewhere (starting, stopping, very slow or uneven pedalling).
    Read from how long the ring strips take to look like themselves again."""
    n = len(strips)
    rate = np.full(n, np.nan)
    win, hop = int(window_s * fps), max(1, int(hop_s * fps))
    if n < win:
        return rate
    nr, na = strips.shape[1:]
    low = strips[:, : nr // 2 * 2, : na // 8 * 8].reshape(n, nr // 2, 2, na // 8, 8).mean(axis=(2, 4))
    starts = list(range(0, n - win + 1, hop))
    periods = np.array([repeat_period(low[a:a + win], fps, 0.55 * window_s) or np.nan for a in starts])
    for j, a in enumerate(starts):
        near = periods[max(0, j - 2):j + 3]
        near = near[np.isfinite(near)]
        if np.isfinite(periods[j]) and len(near) >= 3 and abs(periods[j] - np.median(near)) < 0.15 * np.median(near):
            c = a + win // 2
            lo = 0 if j == 0 else c - hop // 2
            hi = n if j == len(starts) - 1 else c + hop - hop // 2
            rate[lo:hi] = 360.0 / periods[j]
    return rate


def relative_angle(strips, radii, fps, report=lambda f, m: None):
    """strips: uint8 [frames, radii, angle bins]. -> (angle of every frame in deg, relative to an
    arbitrary zero, unwrapped, increasing clockwise on screen; match quality 0..1)

    Where the pedalling is steady, the speed is known beforehand from how the picture repeats
    (turn_rate), and each frame is only looked for near where that speed puts it. That keeps
    the angle from stalling when a leg or shoe covers the chainring. The rest of the video
    (starting, stopping) is followed outwards from the steady part against its finished template."""
    n = len(strips)
    k = np.arange(1, K + 1)
    f = _spectrum(strips, np.sqrt(radii / radii.mean()).astype(np.float32))
    f -= f.mean(axis=0, keepdims=True)                     # what does not turn (frame, floor) drops out
    power = np.sqrt((np.abs(f) ** 2).sum(axis=(1, 2)))
    pk = _Peak()
    say = lambda x: report(x, "Measuring the crank angle")
    th = np.zeros(n)
    q = np.zeros(n)

    def follow(order, t, grow, rate, start_w=0.0):
        """Go through the frames in `order` (neighbours), each against template t."""
        w, prev = start_w, th[order[0] - (1 if order[1] > order[0] else -1)]
        sign = 1 if order[1] > order[0] else -1
        for i in order:
            r = rate[i] if rate is not None else np.nan
            if np.isfinite(r):
                th[i], _ = pk.find(f[i], t, prev + sign * r, max(2.5, 0.45 * abs(r)))
            else:
                th[i], _ = pk.find(f[i], t, prev + w, 12)
            w = float(np.clip(0.7 * w + 0.3 * (th[i] - prev), -8, 8))
            prev = th[i]
            if grow:
                t += f[i] * np.exp(1j * k * np.radians(th[i]))[None]

    def against_all(win, lo=0, hi=n, t=None):
        t = _template(f[lo:hi], th[lo:hi], k) if t is None else t
        tn = np.sqrt((np.abs(t) ** 2).sum())
        for i in range(lo, hi):
            th[i], c = pk.find(f[i], t, th[i], win)
            q[i] = c * pk.m / (power[i] * tn * 2 + 1e-9)
        return t

    speed = turn_rate(strips, fps)
    steady = np.isfinite(speed)
    lo = hi = 0
    if steady.any():                                       # the longest steady stretch
        edges = np.flatnonzero(np.diff(np.r_[0, steady.astype(np.int8), 0]))
        runs = edges.reshape(-1, 2)
        lo, hi = (int(v) for v in runs[np.argmax(runs[:, 1] - runs[:, 0])])
    if hi - lo < 4 * fps:                                  # none to speak of: follow freely from the middle
        i0 = n // 2
        t = f[i0].copy()
        follow(range(i0 + 1, n), t, True, None)
        say(0.15)
        follow(range(i0 - 1, -1, -1), t, True, None)
        say(0.3)
    else:
        i0 = (lo + hi) // 2
        a, b = max(lo, i0 - int(3 * fps)), min(hi, i0 + int(3 * fps))
        period = 360.0 / float(np.nanmedian(speed[a:b]))
        sign = turning(f[a:b:2, :, :30], period / 2)[1]    # which way round
        rate = sign * speed
        t = f[i0].copy()
        follow(range(i0 + 1, hi), t, True, rate)
        follow(range(i0 - 1, lo - 1, -1), t, True, rate)
        say(0.15)
        t = against_all(15, lo, hi)
        t = _template(f[lo:hi], th[lo:hi], k)
        if hi < n:                                         # outwards, against the finished template
            follow(range(hi, n), t, False, rate, start_w=float(rate[hi - 1]))
        if lo > 0:
            follow(range(lo - 1, -1, -1), t, False, rate, start_w=-float(rate[lo]))
        say(0.3)
    against_all(15)
    say(0.5)
    against_all(10)
    say(0.7)
    against_all(6)
    say(1.0)
    return th, q


def refine_robust(strips, th, report=lambda f, m: None, win_deg=3.0):
    """Match again in the picture domain, giving little weight to pixels that do not
    fit the template (a shoe or a leg passing in front of the chainring).
    Returns the refined angles and the template strip (turning parts only)."""
    n, nr, na = strips.shape
    bin_deg = 360.0 / na
    mean = np.zeros((nr, na), np.float64)
    for a in range(0, n, 512):
        mean += strips[a:a + 512].sum(axis=0)
    mean = (mean / n).astype(np.float32)
    shift = np.round(th / bin_deg).astype(np.int64)
    sub = np.arange(0, n, max(1, n // 3000))
    tmpl = np.zeros((nr, na), np.float32)
    for i in sub:                                           # median-like template: mean of turned-back frames
        tmpl += np.roll(strips[i].astype(np.float32) - mean, -shift[i], axis=1)
    tmpl /= len(sub)
    w = int(round(win_deg / bin_deg))
    offs = np.arange(-w, w + 1)
    rolled = {}
    out = th.copy()
    for i in range(n):
        d = strips[i].astype(np.float32) - mean
        s0 = int(shift[i])
        r0 = np.roll(tmpl, s0, axis=1)
        e = d - r0
        sigma = 1.4826 * np.median(np.abs(e)) + 1e-3
        wt = 1.0 / (1.0 + (e / (2.5 * sigma)) ** 2)
        cost = np.array([np.sum(wt * (d - np.roll(tmpl, s0 + j, axis=1)) ** 2) for j in offs])
        j = int(np.argmin(cost))
        if 0 < j < len(offs) - 1:
            y0, y1, y2 = cost[j - 1], cost[j], cost[j + 1]
            den = y0 - 2 * y1 + y2
            frac = float(np.clip(0.5 * (y0 - y2) / den, -0.5, 0.5)) if den > 0 else 0.0
        else:
            frac = 0.0
        out[i] = (s0 + offs[j] + frac) * bin_deg
        if i % 1000 == 0:
            report(0.8 + 0.15 * i / n, "Measuring the crank angle")
    return out, tmpl


# --------------------------------------------------------------------------- the pedal on the template

def pedal_on_template(small, small_idx, th, centre_small, scale, r_guess, hint_deg):
    """Where the pedal is, as an angle added to the relative angle `th`, and the crank length.

    The shoe rides on the pedal and keeps roughly level, so if every frame is shifted by
    minus the pedal's position the shoe stands still and its average is sharp; with a wrong
    direction or length it smears. The sharpest average wins. The search is made on the
    whole circle; where two places are nearly as sharp, the one on the side where the pose puts
    the near foot (hint_deg) is taken.
    small: uint8 [m, s, s] reduced crops (scale = full-res px per small px) of frames small_idx.
    -> (dict(angle_deg, radius_px, sharpness, sharpness_ratio), the shoe-steady average)"""
    s = small.shape[1]
    cx, cy = centre_small
    sel = np.arange(len(small_idx) // 8, len(small_idx) - len(small_idx) // 16, max(1, len(small_idx) // 700))
    fr = small[sel].astype(np.float32)
    ang = np.radians(th[np.asarray(small_idx)[sel]])
    yy, xx = np.mgrid[:s, :s]
    win = (np.hypot(xx - cx, yy - cy) < 0.7 * r_guess / scale).astype(np.float32)

    def steady(radius, phi):
        acc = np.zeros((s, s), np.float32)
        for f, a in zip(fr, ang):
            dx, dy = -radius / scale * np.sin(a + phi), radius / scale * np.cos(a + phi)
            acc += cv2.warpAffine(f, np.float32([[1, 0, dx], [0, 1, dy]]), (s, s), flags=cv2.INTER_LINEAR,
                                  borderMode=cv2.BORDER_REPLICATE)
        return acc / len(fr)

    def sharp(radius, phi):
        m = steady(radius, phi)
        gx, gy = cv2.Sobel(m, cv2.CV_32F, 1, 0), cv2.Sobel(m, cv2.CV_32F, 0, 1)
        return float(((gx ** 2 + gy ** 2) * win).sum() / win.sum())

    # all the way round: the pose is only trusted to choose between two nearly equal places
    # (with helpers standing against the rider it can point at the wrong leg, or the wrong person)
    grid = {(r, p): sharp(r, np.radians(hint_deg + p))
            for r in np.arange(0.6 * r_guess, 1.3 * r_guess, 4.0) for p in np.arange(-180.0, 180.0, 5.0)}
    (r0, p0), v0 = max(grid.items(), key=lambda kv: kv[1])
    near = {kp: v for kp, v in grid.items() if abs(kp[1]) <= 60}
    (r1, p1), v1 = max(near.items(), key=lambda kv: kv[1])
    if v1 >= 0.8 * v0:
        r0, p0, v0 = r1, p1, v1
    best = (v0, r0, p0)
    for r in np.arange(r0 - 3, r0 + 3.1, 1.0):
        for p in np.arange(p0 - 2.5, p0 + 2.6, 0.5):
            v = sharp(r, np.radians(hint_deg + p))
            if v > best[0]:
                best = (v, r, p)
    v, r, p = best
    return {"angle_deg": float((hint_deg + p) % 360), "radius_px": float(r), "sharpness": round(v, 1),
            "sharpness_ratio": round(v / float(np.median(list(grid.values()))), 2),
            "away_from_pose_deg": round(float(p), 1)}, steady(r, np.radians(hint_deg + p))


def _side_picture(path, info, loc, cen, x0, y0, side, pedal, near, fps):
    """A frame from the middle of the video with the rider, the area read, the crank centre,
    the pedal circle and the pedal at that moment drawn in."""
    try:
        w = min(ANALYSIS_WIDTH, info["width"])
        h = int(round(info["height"] * w / info["width"] / 2)) * 2
        i = len(near) // 2
        fr = subprocess.run([ffmpeg_exe(), "-v", "error", "-nostdin", "-ss", f"{i / fps:.3f}", "-i", str(path), "-frames:v", "1",
                             "-vf", f"scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"], capture_output=True).stdout
        if len(fr) != w * h * 3:
            return None
        im = np.frombuffer(fr, np.uint8).reshape(h, w, 3).copy()
        k = w / info["width"]
        lm = loc["landmarks"]
        box = lm[:, [NOSE_I, *LEG_I], :2].reshape(-1, 2)
        bx0, by0 = np.percentile(box, 2, axis=0) * k
        bx1, by1 = np.percentile(box, 98, axis=0) * k
        cv2.rectangle(im, (int(bx0), int(by0)), (int(bx1), int(by1)), (0, 220, 255), 2)
        cv2.putText(im, "rider", (int(bx0), max(18, int(by0) - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 220, 255), 2, cv2.LINE_AA)
        cv2.rectangle(im, (int(x0 * k), int(y0 * k)), (int((x0 + side) * k), int((y0 + side) * k)), (80, 255, 80), 1)
        c = (int(cen["cx"] * k), int(cen["cy"] * k))
        cv2.drawMarker(im, c, (60, 60, 255), cv2.MARKER_CROSS, 14, 2)
        if pedal.get("radius_px"):
            r = pedal["radius_px"] * k
            cv2.circle(im, c, int(round(r)), (60, 60, 255), 1, cv2.LINE_AA)
            a = np.radians(near[i]) * (1 if loc.get("_facing", 1) == 1 else -1)
            cv2.circle(im, (int(c[0] + r * np.sin(a)), int(c[1] - r * np.cos(a))), 5, (60, 60, 255), -1, cv2.LINE_AA)
        return im
    except Exception:
        return None


NOSE_I = pose.NOSE
LEG_I = (pose.L_HIP, pose.R_HIP, pose.L_KNEE, pose.R_KNEE, pose.L_ANKLE, pose.R_ANKLE, pose.L_TOE, pose.R_TOE)


# --------------------------------------------------------------------------- everything together

def analyse_side(path, report=lambda f, m: None, robust=True):
    """-> dict with t_s (video seconds), right_deg / left_deg (unwrapped, 0 = top, forward = increasing),
    cadence_rpm, and what was found on the way (centre, crank length, quality)."""
    path = str(path)
    if not ffmpeg_exe():
        raise RuntimeError("ffmpeg was not found. Install it (winget install Gyan.FFmpeg) or "
                           "pip install imageio-ffmpeg, then process the record again.")
    info = video_info(path)
    loc = locate(path, info, lambda f, m: report(0.25 * f, m))
    geo = geometry(loc)
    loc["_facing"] = geo["facing"]
    cen = find_centre(path, info, loc, geo)
    r_guess = cen["r_guess_px"]                            # about the crank's length
    r0, r1 = max(4.0, 0.10 * r_guess), (0.97 * cen["disc_px"] if cen["disc_px"] else 0.65 * r_guess)
    radii = r0 + np.arange(int(r1 - r0)) + 0.5

    # crop around the crank at full resolution; keep a reduced copy of every 4th frame for step 4
    half = int(min(1.75 * r_guess + 8, cen["cx"], cen["cy"], info["width"] - cen["cx"], info["height"] - cen["cy"]))
    half -= half % 2
    x0, y0 = int(round(cen["cx"])) - half, int(round(cen["cy"])) - half
    side = 2 * half
    ccx, ccy = cen["cx"] - x0, cen["cy"] - y0
    mx, my = unroll_maps(ccx, ccy, radii)
    n_est = info["frames"] or 0
    strips, small, small_idx = [], [], []
    red = 2 if side > 260 else 1
    for i, f in enumerate(frames(path, f"crop={side}:{side}:{x0}:{y0}", side, side, "gray")):
        strips.append(cv2.remap(f, mx, my, cv2.INTER_LINEAR))
        if i % 4 == 0:
            small.append(cv2.resize(f, (side // red, side // red), interpolation=cv2.INTER_AREA) if red > 1 else f.copy())
            small_idx.append(i)
        if i % 500 == 0:
            report(0.25 + 0.35 * (i / n_est if n_est else 0.5), "Reading the crank area")
    strips = np.array(strips)
    n = len(strips)
    fps = info["fps"]
    sub = lambda f, m: report(0.6 + 0.35 * f, m)
    th, q = relative_angle(strips, radii, fps, lambda f, m: sub(0.8 * f, m))
    if robust:
        th, _ = refine_robust(strips, th, sub)

    # which way it turns on screen, and where the pedal is on the template
    t = np.arange(n) / fps
    turn = 1 if th[-1] >= th[0] else -1                    # +1 = clockwise on screen
    lm = loc["landmarks"]
    tp = np.arange(len(lm)) * loc["step"] / fps
    ank = lm[:, geo["near_ankle"], :2]
    acx, acy, _ = circle_fit(ank[:, 0], ank[:, 1])
    ank_ang = np.degrees(np.arctan2(ank[:, 0] - acx, -(ank[:, 1] - acy)))
    rel = np.exp(1j * np.radians(ank_ang - np.interp(tp, t, th)))
    hint = float(np.degrees(np.angle(rel.mean())) % 360)
    pedal, still = pedal_on_template(np.array(small), small_idx, th, (ccx / red, ccy / red), red, r_guess, hint)
    if pedal["sharpness_ratio"] < 1.8:                     # the shoe never comes out sharp: fall back on the pose alone
        pedal = {"angle_deg": hint, "radius_px": None, "from": "pose only (less exact)"}
    screen = th + pedal["angle_deg"]                       # near pedal: 0 = up, clockwise on screen
    # forward pedalling must count upwards: seen from the bike's right side it is clockwise
    # Which way the bike points is read from the way the crank turns: pedalling is taken to be
    # forward (a trainer gives no resistance backwards), and seen from the bike's right side
    # forward is clockwise. The pose is only compared with that: with helpers in the picture
    # its body points can sit on the wrong person.
    facing = turn
    pose_agrees = bool(geo["facing"] == facing)
    loc["_facing"] = facing
    near_side = "right" if facing == 1 else "left"         # the side of the bike the camera looks at
    near = screen if facing == 1 else -screen
    near = near - 360.0 * np.floor(near[0] / 360.0)        # start within 0..360, stay unwrapped
    far = near + 180.0
    right, left = (near, far) if near_side == "right" else (far, near)
    win = max(5, int(round(fps * 0.1)) | 1)
    smooth = np.convolve(np.pad(near, win // 2, mode="edge"), np.ones(win) / win, mode="valid")   # 0.1 s running mean
    cadence = np.gradient(smooth, 1 / fps) / 6.0           # deg/s -> rpm
    forward = float(np.mean(np.diff(near) > 0))
    return {
        "t_s": t, "right_deg": right, "left_deg": left, "cadence_rpm": cadence, "quality": q, "fps": fps,
        "found": {
            "video": {k: info[k] for k in ("width", "height", "fps", "frames")},
            "people_in_view": loc["people"],
            "crank_centre_px": [round(cen["cx"], 1), round(cen["cy"], 1)],
            "crank_centre_chosen_from": cen["tried"], "crank_centre_ringness": cen["ringness"],
            "crank_centre_turning_share": cen["turning"], "chainring_radius_px": cen["disc_px"],
            "area_read_px": {"x": x0, "y": y0, "width": side, "height": side},
            "crank_length_px": None if pedal.get("radius_px") is None else round(pedal["radius_px"], 1),
            "rider_faces": "right of the picture" if facing == 1 else "left of the picture",
            "direction_from": "the way the crank turns (forward pedalling assumed)", "pose_agrees_on_direction": pose_agrees,
            "camera_sees": near_side + " side of the bike",
            "pose_near_leg": geo["near_leg"],
            "turns_on_screen": "clockwise" if turn == 1 else "anticlockwise",
            "pedalling": "forward" if (near[-1] > near[0]) else "backward",
            "share_of_frames_moving_forward": round(forward, 3),
            "ring_used_px": [round(float(r0), 1), round(float(r1), 1)],
            "match_quality_median": round(float(np.median(q)), 3),
            "pedal_on_template": {k: v for k, v in pedal.items()},
            "pose_hint_deg": round(hint, 1),
            "revolutions": round(float((near[-1] - near[0]) / 360.0), 2),
        },
        "_shoe_steady": still, "_preview": _side_picture(path, info, loc, cen, x0, y0, side, pedal, near, fps),
    }
