"""Ephemeral isolated webcam gesture worker (`opencv-python-headless`, 320x240, <=10 FPS, <=180s).

Zero `torch`, zero `mediapipe`, zero disk/network/LLM frame persistence.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any

import numpy as np

MAX_DURATION_S = 180.0
MIN_FPS = 1.0
MAX_FPS = 10.0
FRAME_WIDTH = 320
FRAME_HEIGHT = 240


def classify_motion_delta(
    prev_gray: np.ndarray[Any, Any],
    curr_gray: np.ndarray[Any, Any],
    *,
    stop_area_ratio: float = 0.28,
    scroll_flow_threshold: float = 2.0,
) -> tuple[str, str] | None:
    """Classify pure optical-flow/frame-diff motion into OPEN_PALM (stop) or PINCH (scroll)."""
    if prev_gray.shape != curr_gray.shape or prev_gray.size == 0:
        return None
    diff = np.abs(curr_gray.astype(np.int16) - prev_gray.astype(np.int16))
    active_mask = diff > 25
    active_ratio = float(np.count_nonzero(active_mask)) / float(diff.size)
    if active_ratio >= stop_area_ratio:
        return ("OPEN_PALM", "stop")

    # Vertical centroid shift heuristic across active pixels for lightweight scroll detection
    if active_ratio >= 0.03:
        ys_curr, _ = np.where(curr_gray > np.mean(curr_gray) + 18.0)
        ys_prev, _ = np.where(prev_gray > np.mean(prev_gray) + 18.0)
        if ys_curr.size > 20 and ys_prev.size > 20:
            dy = float(np.mean(ys_curr)) - float(np.mean(ys_prev))
            if dy <= -scroll_flow_threshold:
                return ("PINCH", "scroll_up")
            if dy >= scroll_flow_threshold:
                return ("PINCH", "scroll_down")
    return None


def run_gesture_loop(
    *,
    camera_index: int = 0,
    fps: float = 9.0,
    max_duration_s: float = MAX_DURATION_S,
) -> int:
    """Capture 320x240 frames at <=10 FPS and emit JSON gesture events until shutoff."""
    try:
        import cv2
    except ImportError:
        sys.stderr.write("[GESTURE_DEPENDENCY_MISSING] opencv-python-headless is not installed.\n")
        return 2

    capped_fps = min(MAX_FPS, max(MIN_FPS, float(fps)))
    frame_interval = 1.0 / capped_fps
    capped_duration = min(MAX_DURATION_S, max(0.1, float(max_duration_s)))

    backend = (
        getattr(cv2, "CAP_DSHOW", 0)
        if sys.platform == "win32"
        else getattr(cv2, "CAP_ANY", 0)
    )
    cap = cv2.VideoCapture(camera_index, backend)
    if not cap.isOpened():
        cap.release()
        sys.stderr.write(f"[GESTURE_CAMERA_UNAVAILABLE] Unable to open camera {camera_index}.\n")
        return 3

    prev_gray: np.ndarray[Any, Any] | None = None
    curr_gray: np.ndarray[Any, Any] | None = None
    frame: np.ndarray[Any, Any] | None = None
    deadline = time.monotonic() + capped_duration

    try:
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, float(FRAME_WIDTH))
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, float(FRAME_HEIGHT))
        cap.set(cv2.CAP_PROP_FPS, capped_fps)

        while time.monotonic() < deadline:
            t0 = time.monotonic()
            ok, frame = cap.read()
            if not ok or frame is None:
                break
            small = cv2.resize(frame, (FRAME_WIDTH, FRAME_HEIGHT))
            curr_gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
            if prev_gray is not None:
                detected = classify_motion_delta(prev_gray, curr_gray)
                if detected is not None:
                    gesture, direction = detected
                    payload = {"gesture": gesture, "direction": direction, "ts": time.time()}
                    sys.stdout.write(json.dumps(payload) + "\n")
                    sys.stdout.flush()
                prev_gray.fill(0)
            prev_gray = curr_gray
            curr_gray = None
            small.fill(0)
            frame.fill(0)

            elapsed = time.monotonic() - t0
            sleep_for = frame_interval - elapsed
            if sleep_for > 0.0:
                time.sleep(min(sleep_for, max(0.0, deadline - time.monotonic())))
    finally:
        if prev_gray is not None:
            prev_gray.fill(0)
        if curr_gray is not None:
            curr_gray.fill(0)
        if frame is not None:
            frame.fill(0)
        cap.release()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ephemeral Sushi webcam gesture worker.")
    parser.add_argument("--camera-index", type=int, default=0)
    parser.add_argument("--fps", type=float, default=9.0)
    parser.add_argument("--max-duration-s", type=float, default=MAX_DURATION_S)
    args = parser.parse_args(argv)
    return run_gesture_loop(
        camera_index=args.camera_index,
        fps=args.fps,
        max_duration_s=args.max_duration_s,
    )


if __name__ == "__main__":
    raise SystemExit(main())
