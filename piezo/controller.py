"""
Closed-loop control: tracker numbers in -> piezo moves out.

Cycle (runs in its own thread):
  1. wait for a FRESH measurement (frames captured after the last move finished)
  2. if centering is on and the object is off-centre  -> move X/Y, go to 1
  3. if autofocus is on and focus is not locked        -> one focus step, go to 1
  4. otherwise hold; restart focus search if sharpness drops a lot

Safety:
  - no valid tracker data for `lost_timeout_s`  -> stop all axes and wait
  - every axis limited to +/- `range_um` from where it was when Start was pressed
  - single X/Y move limited to `max_xy_step_um`
  - Emergency stop halts everything immediately
"""

import math
import threading
import time


DEFAULTS = {
    "axis_focus": None, "axis_x": None, "axis_y": None,
    "enable_focus": True, "enable_center": False,
    "range_um": {"focus": 100.0, "x": 100.0, "y": 100.0},
    # autofocus
    "focus_start_step_um": 10.0, "focus_min_step_um": 1.0, "refocus_drop": 0.6,
    "focus_fine_step_um": 2.5,     # spacing of the 5-point fine scan at the end
    # centering
    "J": None,                 # pixel shift per um: [[dpx/dX, dpx/dY], [dpy/dX, dpy/dY]]
    "gain": 0.6, "deadband_px": 15.0, "max_xy_step_um": 20.0,
    # measurement
    "settle_frames": 1, "avg_frames": 1, "lost_timeout_s": 6.0,
    "calib_um": 10.0,
}


class AutoFocus:
    """
    1. Coarse hill-climb: step while sharpness improves, reverse + halve when it drops.
    2. Fine scan: 5 evenly spaced positions around the coarse best, quadratic fit -> peak.
    3. Lock; restart the search if sharpness later drops below `refocus_drop` x best.
    """

    def __init__(self, start_step, min_step, refocus_drop, fine_step=None):
        self.start_step, self.min_step, self.drop = start_step, min_step, refocus_drop
        self.fine_step = fine_step or start_step / 4.0
        self.reset()

    def reset(self):
        self.step = self.start_step
        self.direction = 1
        self.last = None
        self.best = -1.0
        self.best_pos = 0.0
        self.locked = False
        self.samples = []                      # (pos, sharpness) seen in this search
        self.fine = None                       # remaining fine-scan targets, or None
        self.fine_samples = []
        self.fine_center = None

    def forget_last(self):
        """Call after X/Y moved: sharpness values before/after are not comparable."""
        self.last = None
        self.best = -1.0
        self.samples = []
        if self.fine is not None:              # redo the fine scan from the start
            self._start_fine(self.fine_center)

    def hit_limit(self):
        """The requested move was blocked by the safety limit: turn around, finer."""
        self.direction *= -1
        self.step /= 2.0

    def _start_fine(self, center):
        s = self.fine_step
        self.fine_center = center
        self.fine = [center + k * s for k in (-2, -1, 0, 1, 2)]
        self.fine_samples = []

    def next_move(self, sharp, pos):
        """Return the focus move (um) to make now, or 0.0 for none."""
        if self.locked:
            if sharp < self.best * self.drop:
                self.reset()                   # next cycle starts a new search
            return 0.0

        if self.fine is not None:              # ---- fine scan
            if self.fine_samples or len(self.fine) < 5:
                self.fine_samples.append((pos, sharp))
            if self.fine:
                return self.fine.pop(0) - pos
            best = max(self.fine_samples, key=lambda s: s[1])
            peak = quad_peak(self.fine_samples, best[0])
            self.best = best[1]
            self.locked = True
            self.fine = None
            return peak - pos

        self.samples.append((pos, sharp))      # ---- coarse hill-climb
        if sharp > self.best:
            self.best, self.best_pos = sharp, pos
        if self.last is not None and sharp < self.last:
            self.direction *= -1
            self.step /= 2.0
        if self.step < self.min_step:
            near = sorted(self.samples, key=lambda s: abs(s[0] - self.best_pos))[:5]
            self._start_fine(quad_peak(near, self.best_pos))
            return self.fine.pop(0) - pos
        self.last = sharp
        return self.direction * self.step


def quad_peak(points, fallback):
    """Least-squares parabola through (pos, value) points; returns its maximum,
    clamped to the sampled range. Falls back if the shape is not a peak."""
    xs = sorted({round(p, 6) for p, _ in points})
    if len(xs) < 3:
        return fallback
    x0 = fallback
    S = [[0.0] * 3 for _ in range(3)]
    r = [0.0] * 3
    for p, v in points:
        row = [1.0, p - x0, (p - x0) ** 2]
        for i in range(3):
            r[i] += row[i] * v
            for j in range(3):
                S[i][j] += row[i] * row[j]
    try:
        _, c1, c2 = _solve3(S, r)
    except ZeroDivisionError:
        return fallback
    if c2 >= 0:
        return fallback
    return max(xs[0], min(xs[-1], x0 - c1 / (2 * c2)))


def _solve3(A, b):
    """Gaussian elimination for a 3x3 system."""
    M = [A[i][:] + [b[i]] for i in range(3)]
    for c in range(3):
        p = max(range(c, 3), key=lambda i: abs(M[i][c]))
        if abs(M[p][c]) < 1e-12:
            raise ZeroDivisionError
        M[c], M[p] = M[p], M[c]
        for i in range(3):
            if i != c:
                f = M[i][c] / M[c][c]
                for j in range(c, 4):
                    M[i][j] -= f * M[c][j]
    return [M[i][3] / M[i][i] for i in range(3)]


class Controller:
    def __init__(self, stage, receiver, cfg, log=print):
        self.stage, self.rx, self.log = stage, receiver, log
        self.cfg = dict(DEFAULTS)
        self.cfg.update(cfg or {})
        self.offset = {}                       # axis name -> um moved since Start
        self.state = "Idle"
        self.last_meas = None
        self.running = False
        self._busy = threading.Lock()          # one motion job at a time
        self._thread = None
        self._last_used = 0.0                  # receive time of the newest message already used
        self._at_limit = set()
        self.focus = None

    # ------------------------------------------------------------------ #
    def _ch(self, axis):
        return self.cfg.get(f"axis_{axis}")

    def _move(self, axis, d_um):
        """Limited relative move. Returns the distance actually moved."""
        ch = self._ch(axis)
        if ch is None:
            return 0.0
        rng = float(self.cfg["range_um"].get(axis, 0.0))
        cur = self.offset.get(axis, 0.0)
        new = max(-rng, min(rng, cur + d_um))
        d = new - cur
        if abs(d) < 1e-6:
            if abs(d_um) > 1e-6 and axis not in self._at_limit:
                self._at_limit.add(axis)
                self.log(f"{axis}: reached safety limit ({cur:+.2f} um) - not going further")
            return 0.0
        self._at_limit.discard(axis)
        self.stage.move_rel_um(ch, d)
        self.offset[axis] = new
        return d

    def _measure(self, after):
        """
        Fresh averaged measurement, or None if tracking is lost.
        Uses only messages never used before. If the stage moved since the last
        measurement (`after` is newer), the first `settle_frames` are discarded,
        because those frames may have been captured before/during the move.
        """
        c = self.cfg
        moved = after > self._last_used
        need_skip = int(c["settle_frames"]) if moved else 0
        need_avg = max(1, int(c["avg_frames"]))
        vals = []
        t = max(after, self._last_used)
        deadline = time.time() + float(c["lost_timeout_s"])
        while self.running and len(vals) < need_avg:
            got = self.rx.wait_new(t, timeout=max(0.05, deadline - time.time()))
            if got is None:
                self._last_used = t
                return None
            t, msg = got
            if not msg.get("valid") or msg.get("cx") is None:
                if time.time() > deadline:
                    return None
                continue
            if msg.get("t_cap") is not None and msg["t_cap"] <= after:
                continue                       # captured before the move ended
            if moved and msg.get("t") is not None and msg["t"] <= after:
                continue                       # sent before the move ended (same-PC clock)
            if need_skip > 0:
                need_skip -= 1
                continue
            vals.append(msg)
            deadline = time.time() + float(c["lost_timeout_s"])
        self._last_used = t
        if not vals:
            return None
        m = dict(vals[-1])
        for k in ("cx", "cy", "sharp"):
            xs = [v.get(k) for v in vals if v.get(k) is not None]
            m[k] = sum(xs) / len(xs) if xs else None
        self.last_meas = m
        return m

    # ------------------------------------------------------------------ #
    def start(self):
        if self.running:
            return
        c = self.cfg
        self.focus = AutoFocus(c["focus_start_step_um"], c["focus_min_step_um"], c["refocus_drop"],
                               c.get("focus_fine_step_um"))
        self.offset = {"focus": 0.0, "x": 0.0, "y": 0.0}
        self._at_limit = set()
        self.running = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="control")
        self._thread.start()
        self.log("Control started (limits are measured from the current position).")

    def stop(self):
        self.running = False
        self.state = "Stopped"

    def estop(self):
        self.running = False
        try:
            self.stage.stop_all()
        finally:
            self.state = "EMERGENCY STOP"
            self.log("EMERGENCY STOP - all axes halted.")

    def _loop(self):
        c = self.cfg
        last_move_end = time.time()
        lost = False
        try:
            while self.running:
                m = self._measure(last_move_end)
                if not self.running:
                    break
                if m is None:
                    if not lost:
                        self.stage.stop_all()
                        self.log("Tracker data lost/invalid - axes stopped, waiting...")
                    lost = True
                    self.state = "Waiting for tracker"
                    last_move_end = time.time()
                    continue
                if lost:
                    self.log("Tracker data back.")
                    lost = False

                # ---- centering ------------------------------------------------
                if c["enable_center"] and c["J"] and self._ch("x") is not None and self._ch("y") is not None:
                    ex = m["cx"] - m.get("w", 0) / 2.0
                    ey = m["cy"] - m.get("h", 0) / 2.0
                    if math.hypot(ex, ey) > float(c["deadband_px"]):
                        dx, dy = self._solve(c["J"], -ex, -ey)
                        g, lim = float(c["gain"]), float(c["max_xy_step_um"])
                        dx = max(-lim, min(lim, dx * g))
                        dy = max(-lim, min(lim, dy * g))
                        self.state = f"Centering (error {ex:+.0f}, {ey:+.0f} px)"
                        with self._busy:
                            mx = self._move("x", dx)
                            my = self._move("y", dy)
                        if mx or my:
                            if self.focus:
                                self.focus.forget_last()
                            last_move_end = time.time()
                            continue

                # ---- autofocus -----------------------------------------------
                if c["enable_focus"] and self._ch("focus") is not None and m.get("sharp") is not None:
                    was_locked = self.focus.locked
                    d = self.focus.next_move(float(m["sharp"]), self.offset["focus"])
                    if self.focus.locked and not was_locked:
                        self.log(f"Focus locked at {self.offset['focus'] + d:+.2f} um "
                                 f"(sharpness {self.focus.best:.1f})")
                    if was_locked and not self.focus.locked:
                        self.log("Sharpness dropped - searching focus again.")
                    if abs(d) > 1e-6:
                        self.state = f"Focusing (step {self.focus.step:.2f} um)"
                        with self._busy:
                            moved = self._move("focus", d)
                        if moved:
                            last_move_end = time.time()
                        elif not self.focus.locked:
                            self.focus.hit_limit()
                            self.focus.last = None   # no new position -> don't compare
                        continue
                    self.state = "Focus locked" if self.focus.locked else "Focusing"
                else:
                    self.state = "Holding"
        except Exception as e:                    # stage error etc.
            self.running = False
            try:
                self.stage.stop_all()
            except Exception:
                pass
            self.state = "Error"
            self.log(f"ERROR: {e} - control stopped.")

    @staticmethod
    def _solve(J, ex, ey):
        a, b = J[0]
        cc, d = J[1]
        det = a * d - b * cc
        if abs(det) < 1e-12:
            return 0.0, 0.0
        return (d * ex - b * ey) / det, (-cc * ex + a * ey) / det

    # ------------------------------------------------------------------ #
    def calibrate(self):
        """Move X then Y by calib_um and measure the pixel shift. Run while NOT controlling."""
        if self.running:
            raise RuntimeError("Stop control before calibrating.")
        if self._ch("x") is None or self._ch("y") is None:
            raise RuntimeError("Assign X and Y channels first.")
        s = float(self.cfg["calib_um"])
        self.running = True                       # lets _measure run
        cols = []
        try:
            for axis in ("x", "y"):
                ch = self._ch(axis)
                m0 = self._measure(time.time())
                if m0 is None:
                    raise RuntimeError("No valid tracker data - is the object tracked?")
                self.stage.move_rel_um(ch, s)
                m1 = self._measure(time.time())
                self.stage.move_rel_um(ch, -s)
                if m1 is None:
                    raise RuntimeError("Lost tracking during calibration - try a smaller distance.")
                dpx, dpy = (m1["cx"] - m0["cx"]) / s, (m1["cy"] - m0["cy"]) / s
                self.log(f"Calib {axis.upper()}: {s} um -> ({dpx*s:+.1f}, {dpy*s:+.1f}) px")
                cols.append((dpx, dpy))
        finally:
            self.running = False
        J = [[cols[0][0], cols[1][0]], [cols[0][1], cols[1][1]]]
        if abs(J[0][0] * J[1][1] - J[0][1] * J[1][0]) < 1e-9:
            raise RuntimeError("Object barely moved - increase the calibration distance.")
        self.cfg["J"] = J
        return J
