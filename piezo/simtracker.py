"""
Simulated SpacecraftTracker for testing at home without camera or stage.

It "looks at" a SimStage and sends the same UDP JSON messages the real tracker
sends. Each frame is captured, then 'processed' for `proc_s` seconds (like the
slow CPU SAM2 step), then sent - so the piezo app sees realistic latency.
"""

import json
import math
import random
import socket
import threading
import time


class SimTracker:
    def __init__(self, stage, axes, ip="127.0.0.1", port=5005, proc_s=0.3,
                 w=1280, h=960, start_px=(900.0, 300.0), true_focus_um=37.0,
                 px_per_um=((4.0, 0.6), (-0.5, 4.2)), noise=0.03, focus_width_um=15.0):
        self.stage, self.axes = stage, axes          # axes: {"focus": ch, "x": ch, "y": ch}
        self.addr = (ip, int(port))
        self.proc_s = proc_s
        self.w, self.h = w, h
        self.start_px = start_px
        self.zf = true_focus_um
        self.K = px_per_um                            # true pixel shift per um of stage X/Y
        self.noise = noise
        self.focus_w = focus_width_um
        self.running = False
        self.frame = 0
        self.lost = False                             # set True to simulate losing the object

    def _pos(self, axis):
        ch = self.axes.get(axis)
        return self.stage.position_um(ch) if ch is not None else 0.0

    def snapshot(self):
        x, y, z = self._pos("x"), self._pos("y"), self._pos("focus")
        cx = self.start_px[0] + self.K[0][0] * x + self.K[0][1] * y
        cy = self.start_px[1] + self.K[1][0] * x + self.K[1][1] * y
        sharp = 5 + 200 * math.exp(-((z - self.zf) / self.focus_w) ** 2)
        sharp *= 1 + random.uniform(-self.noise, self.noise)
        return cx, cy, sharp

    def start(self):
        self.running = True
        threading.Thread(target=self._loop, daemon=True, name="sim-tracker").start()

    def stop(self):
        self.running = False

    def _loop(self):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        while self.running:
            cx, cy, sharp = self.snapshot()          # "capture"
            time.sleep(self.proc_s)                  # "YOLO + SAM2"
            self.frame += 1
            inside = 0 <= cx < self.w and 0 <= cy < self.h and not self.lost
            msg = {"frame": self.frame, "t": time.time(), "valid": inside, "id": 1,
                   "cx": cx if inside else None, "cy": cy if inside else None,
                   "sharp": sharp if inside else None, "area": 5000 if inside else None,
                   "w": self.w, "h": self.h}
            try:
                s.sendto(json.dumps(msg).encode(), self.addr)
            except OSError:
                pass
        s.close()
