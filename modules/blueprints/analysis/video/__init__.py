"""Video analysis: YOLO pose BDC cycles, video-to-EMG alignment, per-cycle EMG.

- joint_angles: track the patient's hip/knee/ankle and find BDC-to-BDC cycles.
- cycle_emg:    align the clip to the EMG clock and analyse EMG per video cycle.
- routes:       playback / upload / analysis endpoints on the analysis blueprint.
- models/:      YOLO pose weights (git-ignored; auto-downloaded when missing).
"""
