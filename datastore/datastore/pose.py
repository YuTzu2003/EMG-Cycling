"""Body pose from video frames with the BlazePose models (the ones MediaPipe uses),
run by OpenCV: MediaPipe and PyTorch are not needed.

The two ONNX files in models/ come from the OpenCV Zoo
(github.com/opencv/opencv_zoo: person_detection_mediapipe, pose_estimation_mediapipe;
Apache-2.0), and the pre- and post-processing here follows its mp_persondet.py and
mp_pose.py.

A rider on a fixed bike stays in one place, so the person is located once (from a
few frames spread over the video) and the same crop is used for every frame. That
is faster and steadier than detecting the person again in each frame."""
from pathlib import Path

import cv2
import numpy as np

MODELS = Path(__file__).resolve().parent.parent / "models"
DET_FILE = "person_detection_mediapipe_2023mar.onnx"
POSE_FILE = "pose_estimation_mediapipe_2023mar.onnx"

# index of the landmarks used here (33 BlazePose landmarks; "left" = the person's left)
NOSE, L_SHOULDER, R_SHOULDER, L_HIP, R_HIP = 0, 11, 12, 23, 24
L_KNEE, R_KNEE, L_ANKLE, R_ANKLE, L_HEEL, R_HEEL, L_TOE, R_TOE = 25, 26, 27, 28, 29, 30, 31, 32


def models_present():
    return (MODELS / DET_FILE).exists() and (MODELS / POSE_FILE).exists()


def _anchors():
    """SSD anchor centres of the 224 x 224 person detector (2254 of them)."""
    out = []
    for stride, per_cell in ((8, 2), (16, 2), (32, 6)):
        n = 224 // stride
        for y in range(n):
            for x in range(n):
                out += [((x + 0.5) / n, (y + 0.5) / n)] * per_cell
    return np.array(out, dtype=np.float64)


class PersonDetector:
    def __init__(self, score_threshold=0.5):
        self.net = cv2.dnn.readNet(str(MODELS / DET_FILE))
        self.size = 224
        self.thr = score_threshold
        self.anchors = _anchors()

    def detect(self, bgr):
        """-> rows [x1, y1, x2, y2, hip_x, hip_y, full_x, full_y, sh_x, sh_y, up_x, up_y, score], best first."""
        h, w = bgr.shape[:2]
        scale = max(h, w)
        ratio = self.size / scale
        rh, rw = int(h * ratio), int(w * ratio)
        img = cv2.resize(bgr, (rw, rh))
        top, left = (self.size - rh) // 2, (self.size - rw) // 2
        img = cv2.copyMakeBorder(img, top, self.size - rh - top, left, self.size - rw - left, cv2.BORDER_CONSTANT)
        blob = cv2.dnn.blobFromImage(img, 1 / 127.5, (self.size, self.size), (127.5, 127.5, 127.5), swapRB=True)
        self.net.setInput(blob)
        outs = self.net.forward(self.net.getUnconnectedOutLayersNames())
        boxes = next(o for o in outs if o.shape[-1] == 12)[0]
        score = next(o for o in outs if o.shape[-1] == 1)[0, :, 0].astype(np.float64)
        score = 1 / (1 + np.exp(-np.clip(score, -100, 100)))
        keep = np.where(score >= self.thr)[0]
        if not len(keep):
            return np.empty((0, 13))
        pad = np.array([left, top]) / ratio
        a = self.anchors[keep]
        d = boxes[keep] / self.size
        cxy, wh = d[:, :2] + a, d[:, 2:4]
        xyxy = np.c_[cxy - wh / 2, cxy + wh / 2] * scale - np.r_[pad, pad]
        pts = (d[:, 4:].reshape(-1, 4, 2) + a[:, None, :]) * scale - pad
        rows = np.c_[xyxy, pts.reshape(-1, 8), score[keep]]
        idx = cv2.dnn.NMSBoxes([[float(r[0]), float(r[1]), float(r[2] - r[0]), float(r[3] - r[1])] for r in rows],
                               [float(s) for s in rows[:, -1]], self.thr, 0.3)
        rows = rows[np.array(idx).reshape(-1)]
        return rows[np.argsort(-rows[:, -1])]


class Roi:
    """A square crop around the person, turned so that the body is upright in it."""

    def __init__(self, hip, full):
        self.hip = np.asarray(hip, dtype=np.float64)
        self.half = float(np.linalg.norm(np.asarray(full, dtype=np.float64) - self.hip))
        dx, dy = np.asarray(full, dtype=np.float64) - self.hip
        rad = np.pi / 2 - np.arctan2(-dy, dx)
        self.angle = float(np.degrees(rad - 2 * np.pi * np.floor((rad + np.pi) / (2 * np.pi))))

    @classmethod
    def from_guides(cls, centre, size_point, enlarge=1.25):
        """The crop the model itself asks for next, from its two guide points."""
        centre = np.asarray(centre, dtype=np.float64)
        return cls(centre, centre + (np.asarray(size_point, dtype=np.float64) - centre) * enlarge)

    def matrix(self, out_size):
        """image -> crop (out_size x out_size)"""
        s = out_size / (2 * self.half)
        m = cv2.getRotationMatrix2D((float(self.hip[0]), float(self.hip[1])), self.angle, s)
        m[:, 2] += out_size / 2 - self.hip
        return m


class PoseEstimator:
    def __init__(self):
        self.net = cv2.dnn.readNet(str(MODELS / POSE_FILE))
        self.size = 256

    def landmarks(self, bgr, roi, with_guides=False):
        """-> (33 x 4 array [x, y, visibility, presence] in image pixels, confidence)
        with_guides: also return the model's two guide points (body centre, body size point),
        from which a better-fitting crop for the same person can be made (Roi.from_guides)."""
        m = roi.matrix(self.size)
        crop = cv2.warpAffine(bgr, m, (self.size, self.size), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
        blob = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB).astype(np.float32)[None] / 255.0
        self.net.setInput(blob)
        outs = self.net.forward(self.net.getUnconnectedOutLayersNames())
        lm = next(o for o in outs if o.ndim == 2 and o.shape[1] == 195)[0].reshape(-1, 5).astype(np.float64)
        conf = float(next(o for o in outs if o.ndim == 2 and o.shape[1] == 1)[0, 0])
        inv = cv2.invertAffineTransform(m)
        xy = lm[:, :2] @ inv[:, :2].T + inv[:, 2]
        vis = 1 / (1 + np.exp(-lm[:, 3:5]))
        if with_guides:
            return np.c_[xy, vis][:33], conf, xy[33:35]
        return np.c_[xy, vis][:33], conf


def find_people(frames, detector=None, most=4):
    """Every person who stays in one place over the sample frames, as crops (Roi).

    Detections are grouped by where the hips are; a group needs to be seen in at least a
    third of the frames (someone walking through does not count). Most often seen first.
    Which of them is the rider is decided later, from who is pedalling."""
    detector = detector or PersonDetector()
    groups = []                                             # each: {"hips": [...], "fulls": [...]}
    for f in frames:
        for row in detector.detect(f)[:6]:
            hip, full = row[4:6], row[6:8]
            size = np.linalg.norm(full - hip)
            for g in groups:
                if np.linalg.norm(np.median(g["hips"], axis=0) - hip) < 0.6 * max(size, g["size"]):
                    g["hips"].append(hip)
                    g["fulls"].append(full)
                    break
            else:
                groups.append({"hips": [hip], "fulls": [full], "size": size})
    need = max(1, len(frames) // 3)
    groups = sorted((g for g in groups if len(g["hips"]) >= need), key=lambda g: -len(g["hips"]))[:most]
    out = []
    for g in groups:
        hip, full = np.median(g["hips"], axis=0), np.median(g["fulls"], axis=0)
        out.append(Roi(hip, hip + (full - hip) * 1.1))
    return out
