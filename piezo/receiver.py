"""
Listens for SpacecraftTracker's UDP JSON messages and keeps the latest one.

Expected message (one per processed frame):
  {"frame": 1234, "t": 1732615000.12, "valid": true, "id": 1,
   "cx": 812.4, "cy": 640.1, "sharp": 153.2, "area": 18450, "w": 4096, "h": 3072}

Also accepts a list of objects: {"frame":..., "t":..., "objects":[{...}, {...}]}.
"""

import json
import socket
import threading
import time


class TrackerReceiver:
    def __init__(self, ip="127.0.0.1", port=5005):
        self.ip, self.port = ip, int(port)
        self.target_id = None          # None = accept any object
        self._latest = None            # (recv_time, msg)
        self._cond = threading.Condition()
        self._running = False
        self._sock = None
        self.count = 0
        self.bad = 0
        self.error = None

    # ------------------------------------------------------------------ #
    def start(self):
        if self._running:
            return
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((self.ip, self.port))
        except OSError as e:
            s.close()
            raise OSError(f"Cannot listen on {self.ip}:{self.port} ({e}). "
                          "Is another listener (e.g. listener.py) already running?")
        s.settimeout(0.2)
        self._sock = s
        self._running = True
        threading.Thread(target=self._loop, daemon=True, name="udp-rx").start()

    def stop(self):
        self._running = False
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    # ------------------------------------------------------------------ #
    def _pick(self, msg):
        """Reduce a raw message to one object dict with frame/t, or None."""
        objs = msg.get("objects")
        if objs is None:
            objs = [msg]
        base = {"frame": msg.get("frame"), "t": msg.get("t", time.time())}
        for o in objs:
            if self.target_id is not None and o.get("id") is not None and o.get("id") != self.target_id:
                continue
            d = dict(base)
            d.update(o)
            d.setdefault("valid", d.get("cx") is not None)
            return d
        d = dict(base)
        d["valid"] = False                 # wanted object not present this frame
        return d

    def _loop(self):
        while self._running:
            try:
                data, _ = self._sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                msg = self._pick(json.loads(data.decode("utf-8")))
            except Exception:
                self.bad += 1
                continue
            with self._cond:
                self.count += 1
                self._latest = (time.time(), msg)
                self._cond.notify_all()

    # ------------------------------------------------------------------ #
    def latest(self):
        with self._cond:
            return self._latest

    def wait_new(self, after_time, timeout):
        """Block until a message received after `after_time` arrives.
        Returns (recv_time, msg) or None on timeout."""
        end = time.time() + timeout
        with self._cond:
            while True:
                if self._latest and self._latest[0] > after_time:
                    return self._latest
                left = end - time.time()
                if left <= 0:
                    return None
                self._cond.wait(left)
