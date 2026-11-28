"""
Headless end-to-end test: SimStage + SimTracker -> real UDP -> receiver -> controller.
Run from the PiezoControl folder:   python tests/test_simulation.py
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from piezo.stages import SimStage
from piezo.receiver import TrackerReceiver
from piezo.controller import Controller
from piezo.simtracker import SimTracker

PORT = 5099
axes = {"focus": 2, "x": 0, "y": 1}
stage = SimStage()
rx = TrackerReceiver("127.0.0.1", PORT)
rx.start()
sim = SimTracker(stage, axes, port=PORT, proc_s=0.05, true_focus_um=37.0)
sim.start()
logs = []
cfg = {"axis_focus": 2, "axis_x": 0, "axis_y": 1, "enable_focus": True, "enable_center": True,
       "range_um": {"focus": 100.0, "x": 200.0, "y": 200.0}, "lost_timeout_s": 1.5,
       "calib_um": 10.0, "max_xy_step_um": 50.0}
ctl = Controller(stage, rx, cfg, log=lambda s: (logs.append(s), print("  log:", s)))
ok = True
focus_errors = []


def check(name, cond):
    global ok
    ok &= bool(cond)
    print(("PASS " if cond else "FAIL ") + name)


# 1. calibration recovers the true pixel/um matrix
J = ctl.calibrate()
print("  J =", [[round(v, 2) for v in r] for r in J], " true =", sim.K)
check("calibration matrix", all(abs(J[i][j] - sim.K[i][j]) < 0.3 for i in range(2) for j in range(2)))

# 2. run: should centre object and find focus
ctl.start()
t0 = time.time()
while time.time() - t0 < 30 and ctl.state != "Focus locked":
    time.sleep(0.05)
cx, cy, _ = sim.snapshot()
z = stage.position_um(2)
print(f"  final centroid ({cx:.0f},{cy:.0f}) target ({sim.w/2:.0f},{sim.h/2:.0f}); focus {z:.2f} um (true 37)")
check("object centred within ~deadband", abs(cx - sim.w / 2) < 25 and abs(cy - sim.h / 2) < 25)
check("focus within 1.5 um", abs(z - 37.0) < 1.5)
focus_errors.append(z - 37.0)

# 3. losing the object stops control from moving
sim.lost = True
time.sleep(2.5)
before = [stage.position_um(i) for i in range(3)]
time.sleep(1.0)
after = [stage.position_um(i) for i in range(3)]
check("no motion while tracking lost", before == after and ctl.state == "Waiting for tracker")
sim.lost = False

# 4. safety limit: move true focus far away -> must not exceed +/-100 um
ctl.stop(); time.sleep(0.5)
sim.zf = stage.position_um(2) + 160.0   # beyond the +100 um limit
sim.focus_w = 80.0
ctl.cfg["enable_center"] = False
ctl.start()
time.sleep(8)
ctl.stop()
check("focus offset stays within limit", abs(ctl.offset["focus"]) <= 100.0 + 1e-6)
check("limit was reported", any("safety limit" in s for s in logs))

# 5. emergency stop
ctl.start(); time.sleep(0.3); ctl.estop()
check("estop state", ctl.state == "EMERGENCY STOP" and not ctl.running)

sim.stop(); rx.stop()
print("\nALL PASSED" if ok else "\nSOME TESTS FAILED")
sys.exit(0 if ok else 1)
