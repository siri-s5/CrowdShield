# INSTALL REQUIREMENTS (run once in terminal):
# python -m pip install ultralytics opencv-python numpy flask
# YOLOv8 model (yolov8n.pt) downloads automatically on first run

import cv2
import numpy as np
import time
import threading
import os
import math
import logging
import winsound
from collections import defaultdict, deque
from ultralytics import YOLO
from flask import Flask, Response, jsonify, send_file

# ─────────────────────────────────────────────────────────────
#  SETTINGS
# ─────────────────────────────────────────────────────────────
PEOPLE_WARNING = 3      # min people for YELLOW
PEOPLE_DANGER = 5      # min people for RED
MOTION_CALM = 2.0    # below this = always GREEN
MOTION_WARNING = 3.0    # above this + enough people = YELLOW
MOTION_PANIC = 6.0    # above this + enough people = RED
ACCELERATION_THRESHOLD = 2.0    # sudden spike threshold
ANGLE_STD_PANIC = 1.0    # directional chaos threshold
COMPRESSION_THRESHOLD = -20    # crowd getting closer (pixels)
STATE_CONFIRM_SECS = 2.0    # seconds to confirm any state change
MOTION_HISTORY_SIZE = 10
CAMERA_INDEX = 0
CAMERA_AREA_M2 = 20
TRAIL_LENGTH = 20
CONF_THRESHOLD = 0.4
GRID_ROWS = 10
GRID_COLS = 10

# ─────────────────────────────────────────────────────────────
#  COLORS (BGR)
# ─────────────────────────────────────────────────────────────
COLOR_CYAN = (255, 200, 0)
COLOR_GREEN = (60, 180, 0)
COLOR_ORANGE = (0, 165, 255)
COLOR_RED = (0, 0, 220)
COLOR_DARK_RED = (0, 0, 100)

# ─────────────────────────────────────────────────────────────
#  FLASK SETUP
# ─────────────────────────────────────────────────────────────
app = Flask(__name__)
logging.getLogger('werkzeug').setLevel(logging.ERROR)

state_lock = threading.Lock()
shared_state = {
    "frame_bytes":   None,
    "people_count":  0,
    "density":       0.0,
    "avg_motion":    0.0,
    "state":         "GREEN",
    "fps":           0.0,
    "timestamp":     "00:00:00",
    "alert_message": "SAFE - All Clear"
}


@app.route('/')
def index():
    path = os.path.join(os.path.dirname(
        os.path.abspath(__file__)), 'dashboard.html')
    if not os.path.exists(path):
        return f"<h2>dashboard.html not found.<br>Expected: {path}</h2>", 404
    return send_file(path)


@app.route('/status')
def status():
    try:
        with state_lock:
            return jsonify({
                "people_count":  int(shared_state["people_count"]),
                "density":       round(float(shared_state["density"]), 2),
                "avg_motion":    round(float(shared_state["avg_motion"]), 2),
                "state":         shared_state["state"],
                "fps":           round(float(shared_state["fps"]), 1),
                "timestamp":     shared_state["timestamp"],
                "alert_message": shared_state["alert_message"]
            })
    except Exception as e:
        return jsonify({"error": str(e), "state": "GREEN"}), 200


def _mjpeg():
    while True:
        try:
            with state_lock:
                fb = shared_state["frame_bytes"]
            if fb is None:
                time.sleep(0.05)
                continue
            yield (b'--frame\r\nContent-Type: image/jpeg\r\n\r\n' + fb + b'\r\n')
            time.sleep(0.033)
        except Exception:
            time.sleep(0.1)


@app.route('/video_feed')
def video_feed():
    return Response(_mjpeg(), mimetype='multipart/x-mixed-replace; boundary=frame')


# ─────────────────────────────────────────────────────────────
#  ALERT SOUNDS
#  YELLOW = 2 beeps
#  RED    = continuous beeping for 5 seconds
# ─────────────────────────────────────────────────────────────
alert_lock = threading.Lock()
alert_playing = False
last_alert_state = "GREEN"


def play_yellow_alert():
    """Two short beeps for WARNING."""
    global alert_playing
    with alert_lock:
        alert_playing = True
    try:
        winsound.Beep(1000, 300)   # beep 1 — 1000 Hz for 300ms
        time.sleep(0.15)
        winsound.Beep(1000, 300)   # beep 2
    except Exception:
        pass
    with alert_lock:
        alert_playing = False


def play_red_alert():
    """Continuous rapid beeping for 5 seconds for DANGER."""
    global alert_playing
    with alert_lock:
        alert_playing = True
    try:
        end_time = time.time() + 5.0
        while time.time() < end_time:
            winsound.Beep(1500, 200)   # high pitch urgent beep
            time.sleep(0.05)
    except Exception:
        pass
    with alert_lock:
        alert_playing = False


def trigger_alert(state):
    """Trigger the correct alert sound in a background thread."""
    global alert_playing, last_alert_state
    with alert_lock:
        already_playing = alert_playing

    # Only trigger if state changed or RED is ongoing
    if already_playing and state != "RED":
        return

    if state == "YELLOW" and last_alert_state != "YELLOW":
        t = threading.Thread(target=play_yellow_alert, daemon=True)
        t.start()
        last_alert_state = "YELLOW"

    elif state == "RED":
        # Always retrigger RED alert if not already playing
        if not already_playing:
            t = threading.Thread(target=play_red_alert, daemon=True)
            t.start()
        last_alert_state = "RED"

    elif state == "GREEN":
        last_alert_state = "GREEN"

# ─────────────────────────────────────────────────────────────
#  HELPERS
# ─────────────────────────────────────────────────────────────


def draw_rounded_rect(img, pt1, pt2, color, r=12):
    x1, y1 = pt1
    x2, y2 = pt2
    cv2.rectangle(img, (x1+r, y1), (x2-r, y2), color, -1)
    cv2.rectangle(img, (x1, y1+r), (x2, y2-r), color, -1)
    for cx, cy in [(x1+r, y1+r), (x2-r, y1+r), (x1+r, y2-r), (x2-r, y2-r)]:
        cv2.circle(img, (cx, cy), r, color, -1)


def trail_color(i, n):
    ratio = i / max(n-1, 1)
    return (int(ratio*200), int(100+ratio*130), int(200+ratio*55))

# ─────────────────────────────────────────────────────────────
#  STATE CONFIRMATION TIMER
# ─────────────────────────────────────────────────────────────


def update_state(current_state, pending_state, state_timer, raw, emergency):
    now = time.time()
    confirm_needed = 0.0 if emergency else STATE_CONFIRM_SECS

    if raw == current_state:
        return current_state, current_state, now
    else:
        if pending_state != raw:
            return current_state, raw, now
        else:
            elapsed = now - state_timer
            if elapsed >= confirm_needed:
                print(f"[STATE] {current_state} → {raw} "
                      f"({'INSTANT' if emergency else f'{elapsed:.1f}s'})")
                return raw, raw, now
            else:
                remaining = confirm_needed - elapsed
                print(f"[TIMER] Waiting to confirm {raw}... "
                      f"{remaining:.1f}s left")
                return current_state, pending_state, state_timer

# ─────────────────────────────────────────────────────────────
#  MAIN
# ─────────────────────────────────────────────────────────────


def main():
    print("[INFO] Loading YOLOv8 model...")
    try:
        import torch
        torch.serialization.add_safe_globals([__import__('ultralytics.nn.tasks', fromlist=['DetectionModel']).DetectionModel])
        model = YOLO("yolov8n.pt")
    except Exception as e:
        print(f"[WARN] Model load error: {type(e).__name__}")
        print("[INFO] Downloading fresh model weights...")
        model = YOLO("yolov8n.pt", verbose=False)
    print("[INFO] Model loaded.")

    print("[INFO] Opening webcam...")
    cap = cv2.VideoCapture(CAMERA_INDEX)
    if not cap.isOpened():
        print(f"[ERROR] Cannot open webcam {CAMERA_INDEX}. Try CAMERA_INDEX=1")
        return
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)

    dash = os.path.join(os.path.dirname(
        os.path.abspath(__file__)), 'dashboard.html')
    print(f"[INFO] dashboard.html found: {os.path.exists(dash)}")

    flask_t = threading.Thread(
        target=lambda: app.run(
            host="0.0.0.0", port=5000,
            debug=False, use_reloader=False, threaded=True),
        daemon=True)
    flask_t.start()
    time.sleep(2.0)
    print("[INFO] ✓ Dashboard ready at http://127.0.0.1:5000")
    print("[INFO] Open Chrome → http://127.0.0.1:5000")
    print("[INFO] Press Q in the video window to quit.\n")
    print("  GREEN  = Safe — normal crowd")
    print("  YELLOW = Warning — crowd getting dense (2 beeps)")
    print("  RED    = DANGER — stampede risk (5 second alarm)\n")

    track_history = defaultdict(lambda: deque(maxlen=TRAIL_LENGTH))
    motion_history = deque(maxlen=MOTION_HISTORY_SIZE)
    distance_history = deque(maxlen=10)
    prev_gray = None
    avg_motion = 0.0
    angle_std = 0.0
    acceleration = 0.0
    sudden_spike = False
    compression = False
    bidirectional = False
    last_grid = np.zeros((GRID_ROWS, GRID_COLS), dtype=int)

    current_state = "GREEN"
    pending_state = "GREEN"
    state_timer = time.time()
    frame_count = 0
    t0 = time.time()

    while True:
        ret, frame = cap.read()
        if not ret:
            time.sleep(0.1)
            continue
        frame_count += 1
        h, w = frame.shape[:2]

        # ── OPTICAL FLOW ─────────────────────────────────────
        small = cv2.resize(frame, (320, 240))
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        if prev_gray is not None:
            flow = cv2.calcOpticalFlowFarneback(
                prev_gray, gray, None, 0.5, 3, 8, 3, 5, 1.2, 0)
            mag, _ = cv2.cartToPolar(flow[..., 0], flow[..., 1])
            motion_history.append(float(np.mean(mag)))
            angle_std = float(np.std(np.arctan2(flow[..., 1], flow[..., 0])))
        prev_gray = gray

        if len(motion_history) >= 3:
            avg_motion = sum(list(motion_history)[-3:]) / 3.0
        elif motion_history:
            avg_motion = sum(motion_history) / len(motion_history)

        if len(motion_history) >= 10:
            ml = list(motion_history)
            acceleration = sum(ml[-5:])/5.0 - sum(ml[-10:-5])/5.0
            sudden_spike = acceleration > ACCELERATION_THRESHOLD
        else:
            acceleration = 0.0
            sudden_spike = False

        bidirectional = (avg_motion > 2.0) and (angle_std > ANGLE_STD_PANIC)

        # ── YOLO DETECTION ───────────────────────────────────
        results = model.track(
            frame, classes=[0], conf=CONF_THRESHOLD,
            persist=True, imgsz=480, verbose=False)

        people_count = 0
        boxes = []
        track_ids = []

        if results and results[0].boxes is not None and len(results[0].boxes):
            bd = results[0].boxes
            boxes = bd.xyxy.cpu().numpy().astype(int)
            people_count = len(boxes)
            track_ids = (bd.id.cpu().numpy().astype(int)
                         if bd.id is not None else [-1]*people_count)
            for box, tid in zip(boxes, track_ids):
                x1, y1, x2, y2 = box
                if tid != -1:
                    track_history[tid].append(((x1+x2)//2, (y1+y2)//2))

        # ── COMPRESSION ──────────────────────────────────────
        cen = [((x1+x2)//2, (y1+y2)//2) for x1, y1, x2, y2 in boxes]
        if len(cen) >= 2:
            ds = [math.dist(c1, c2)
                  for i, c1 in enumerate(cen)
                  for c2 in cen[i+1:]]
            distance_history.append(sum(ds)/len(ds))
        else:
            distance_history.append(999.0)

        compression = (
            len(distance_history) >= 6 and
            (distance_history[-1] - distance_history[-6]) < COMPRESSION_THRESHOLD)

        density = people_count / CAMERA_AREA_M2

        # ── RAW STATE DECISION ───────────────────────────────
        # KEY RULE: RED requires BOTH high density AND panic motion
        # Just people gathering (high density, calm motion) = YELLOW only
        # Stampede = high density + panic motion/conflict/compression

        if people_count == 0:
            raw = "GREEN"

        elif avg_motion < MOTION_CALM:
            # Everyone calm and still = GREEN no matter how many people
            raw = "GREEN"

        elif people_count == 1:
            raw = "YELLOW" if avg_motion >= MOTION_WARNING else "GREEN"

        elif people_count == 2:
            # 2 people — max YELLOW, never RED
            if avg_motion >= MOTION_WARNING:
                raw = "YELLOW"
            else:
                raw = "GREEN"

        elif people_count >= PEOPLE_DANGER:
            # 5+ people — check for actual stampede behaviour
            # RED needs BOTH density AND at least one panic signal
            panic_motion = avg_motion >= MOTION_PANIC
            panic_spike = sudden_spike and avg_motion >= MOTION_WARNING
            panic_conflict = bidirectional and avg_motion >= MOTION_WARNING
            panic_compress = compression and avg_motion > 4.0

            if panic_motion or panic_spike or panic_conflict or panic_compress:
                raw = "RED"
            elif avg_motion >= MOTION_WARNING:
                # People gathering and moving but not panicking = YELLOW
                raw = "YELLOW"
            else:
                raw = "GREEN"

        else:
            # 3-4 people
            panic_conflict = bidirectional and avg_motion >= MOTION_WARNING
            panic_spike = sudden_spike and avg_motion >= MOTION_WARNING

            if panic_conflict or panic_spike:
                raw = "YELLOW"
            elif avg_motion >= MOTION_WARNING:
                raw = "YELLOW"
            else:
                raw = "GREEN"

        # ── STATE CONFIRMATION TIMER ─────────────────────────
        emergency = (raw == "RED") and (bidirectional or compression)
        current_state, pending_state, state_timer = update_state(
            current_state, pending_state, state_timer, raw, emergency)

        # ── TRIGGER ALERT SOUNDS ─────────────────────────────
        trigger_alert(current_state)

        # ── GRID HEATMAP ─────────────────────────────────────
        if frame_count % 2 == 1:
            cw = w / GRID_COLS
            ch = h / GRID_ROWS
            g = np.zeros((GRID_ROWS, GRID_COLS), dtype=int)
            for x1, y1, x2, y2 in boxes:
                for r in range(max(0, int(y1//ch)), min(GRID_ROWS-1, int(y2//ch))+1):
                    for c in range(max(0, int(x1//cw)), min(GRID_COLS-1, int(x2//cw))+1):
                        g[r, c] += 1
            last_grid = g

        cw = w / GRID_COLS
        ch = h / GRID_ROWS
        ht = frame.copy()
        for r in range(GRID_ROWS):
            for c in range(GRID_COLS):
                n = last_grid[r, c]
                if n >= 3:
                    col = (0,   0, 150)
                elif n == 2:
                    col = (0, 100, 255)
                elif n == 1:
                    col = (0, 255, 255)
                else:
                    continue
                cv2.rectangle(ht,
                              (int(c*cw), int(r*ch)),
                              (int((c+1)*cw), int((r+1)*ch)),
                              col, -1)
        cv2.addWeighted(ht, 0.4, frame, 0.6, 0, frame)

        # ── BOXES + TRAILS ───────────────────────────────────
        for box, tid in zip(boxes, track_ids):
            x1, y1, x2, y2 = box
            cv2.rectangle(frame, (x1, y1), (x2, y2), COLOR_CYAN, 2)
            cv2.putText(frame, f"ID:{tid}", (x1, max(12, y1-6)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.42, COLOR_CYAN, 1, cv2.LINE_AA)
        for tid, pts in track_history.items():
            if tid not in track_ids:
                continue
            pl = list(pts)
            for i in range(1, len(pl)):
                cv2.line(frame, pl[i-1], pl[i],
                         trail_color(i, len(pl)),
                         1+int(2*(i/TRAIL_LENGTH)), cv2.LINE_AA)

        # ── STATUS PANEL ─────────────────────────────────────
        if current_state == "GREEN":
            ac = COLOR_GREEN
            st = "SAFE - Monitoring"
            am = "SAFE - All Clear"
        elif current_state == "YELLOW":
            ac = COLOR_ORANGE
            st = "WARNING - High Density"
            am = "WARNING - Crowd rising. Alert marshals."
        else:
            ac = COLOR_RED
            st = "DANGER - STAMPEDE RISK"
            am = "DANGER - STAMPEDE RISK. EVACUATE NOW."

        ov = frame.copy()
        draw_rounded_rect(ov, (15, 15), (295, 185), (20, 20, 20))
        cv2.rectangle(ov, (25, 15), (285, 50), ac, -1)
        cv2.addWeighted(ov, 0.85, frame, 0.15, 0, frame)
        cv2.putText(frame, st, (28, 38),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.48, (255, 255, 255), 2, cv2.LINE_AA)

        fps = frame_count / (time.time() - t0)
        for i, ln in enumerate([
            f"People  : {people_count}",
            f"Density : {density:.2f} p/m2",
            f"Motion  : {avg_motion:.2f}",
            f"FPS     : {fps:.1f}"
        ]):
            cv2.putText(frame, ln, (28, 70+i*26),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.43, (220, 220, 220), 1, cv2.LINE_AA)

        # show what triggered the alert
        reason = ""
        if current_state == "RED":
            if bidirectional:
                reason = "REASON: Bidirectional Conflict"
            elif compression:
                reason = "REASON: Crowd Compression"
            elif sudden_spike:
                reason = "REASON: Sudden Acceleration"
            else:
                reason = "REASON: Panic Motion Level"
        elif current_state == "YELLOW":
            reason = "REASON: High Density + Motion"

        if reason:
            cv2.putText(frame, reason, (28, 175),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.38, (255, 255, 100), 1, cv2.LINE_AA)

        # ── ALERT BANNER ─────────────────────────────────────
        if current_state in ("YELLOW", "RED"):
            bn = frame.copy()
            t = time.time()
            if current_state == "RED":
                bc = COLOR_RED if (t % 1.0) < 0.5 else COLOR_DARK_RED
            else:
                bc = COLOR_ORANGE
            cv2.rectangle(bn, (0, h-65), (w, h), bc, -1)
            cv2.addWeighted(bn, 0.75, frame, 0.25, 0, frame)
            sc = 0.72 if current_state == "RED" else 0.6
            tw = 2 if current_state == "RED" else 1
            tsz = cv2.getTextSize(am, cv2.FONT_HERSHEY_SIMPLEX, sc, tw)[0]
            cv2.putText(frame, am,
                        ((w-tsz[0])//2, h-18),
                        cv2.FONT_HERSHEY_SIMPLEX, sc, (255, 255, 255), tw, cv2.LINE_AA)

        cv2.putText(frame, f"FPS:{fps:.1f}", (w-90, 25),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.42, (150, 150, 150), 1, cv2.LINE_AA)

        cv2.imshow("Stampede Preventer — Q to quit", frame)

        # ── PUSH TO FLASK ────────────────────────────────────
        ok, buf = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
        if ok:
            with state_lock:
                shared_state.update({
                    "frame_bytes":   buf.tobytes(),
                    "people_count":  people_count,
                    "density":       float(density),
                    "avg_motion":    float(avg_motion),
                    "fps":           float(fps),
                    "state":         current_state,
                    "timestamp":     time.strftime('%H:%M:%S'),
                    "alert_message": am
                })

        print(f"people={people_count} motion={avg_motion:.2f} "
              f"angle_std={angle_std:.2f} spike={sudden_spike} "
              f"conflict={bidirectional} compress={compression} "
              f"raw={raw} current={current_state}")

        if cv2.waitKey(1) & 0xFF == ord('q'):
            break

    cap.release()
    cv2.destroyAllWindows()
    print("[INFO] System stopped.")


if __name__ == "__main__":
    main()
