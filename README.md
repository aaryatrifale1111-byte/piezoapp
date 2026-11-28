# PiezoControl

Moves SmarAct piezo stages automatically using live data from SpacecraftTracker:

- **Autofocus (Z):** climbs towards maximum sharpness, then does a 5-point fine scan and fits the peak.
- **Centring (X/Y):** keeps the tracked object at the image centre (after a one-click calibration).

Uses only the Python standard library, so the EXE needs nothing installed on the work PC.

## Build the EXE (home laptop)
1. Install Python 3.10+ (64-bit) from python.org, ticking **Add to PATH**.
2. Double-click **`build_exe.bat`**. It runs the self-test, installs PyInstaller and builds:
   - `dist\PiezoControl.exe` (the app)
   - `dist\listener.exe` (checks that SpacecraftTracker is sending data)
3. Zip the two EXEs and take them to the work PC as usual.

## Test at home (no stage, no camera)
Run `PiezoControl.exe` and leave Type set to **Simulation**. Then:
1. Click **Connect**.
2. Set Focus = Ch 2, X = Ch 0, Y = Ch 1.
3. Tick **Simulated tracker**.
4. Click **Calibrate X/Y**.
5. Tick Autofocus and Centring, then click **START**.

It should centre the object and lock focus near +37 µm.

## First time at work
1. **Close the MCS Configuration Tool.** Only one program can control the controller at a time.
2. Check the tracker link:
   - Run `listener.exe`.
   - In SpacecraftTracker, tick *Send tracking data to piezo app* and start tracking.
   - JSON lines should scroll in the listener window. Close the listener when done.
3. Open PiezoControl and set Type = **SmarAct MCS** (or MCS2 if the box says MCS2).
4. Click **Connect**. Leave the DLL path blank and it searches `C:\SmarAct` and `Program Files\SmarAct`. If it isn't found, use **Browse…** to pick `MCSControl.dll`.
   - If you get a "32-bit DLL" error, choose the copy in a `lib64` / `x64` folder.
5. The log lists each channel and whether it has a position sensor.
6. Assign channels and check directions:
   - Set **Jog step** to something small, e.g. 2 µm.
   - Jog each channel with **◀ −** / **+ ▶** and watch the camera to see which one moves focus, X and Y.
   - Assign Focus / X / Y accordingly.
7. Set **Safe range ±** for each axis. The app never moves an axis further than this from where it was when you pressed START.
8. Click **Calibrate X/Y** with the object tracked near the centre. This is only needed for centring.
9. Tick what you want, then click **START**. **EMERGENCY STOP** (or the Esc key) halts everything.

## Safety behaviour
- If the tracker stops sending, sends `valid: false`, or the object is lost, all axes stop and the app waits.
- Every move is limited to the safe range, and X/Y moves are limited per step.
- After each move, the frames captured during the move are ignored, so decisions use fresh images only.

## Tuning (Advanced settings…)
| Problem | Change |
|---|---|
| Focus search too slow | Raise *First focus step* |
| Focus hunts / unstable | Raise *Frames to average*; raise *Smallest focus step* |
| Focus not precise enough | Lower *Fine-scan spacing* (but keep it larger than the noise) |
| Centring overshoots | Lower *Gain* |
| Centring jitters | Raise *Dead-band (px)* |
| Stops too often on slow PC | Raise *Stop if no valid data for (s)* |
| Open-loop channel moves wrong distance | Set *µm per step* for that channel, then recalibrate |

Settings are saved in `piezo_settings.json` and the log in `piezo_log.txt`, both next to the EXE.

## Files
- `PiezoControl.py`: the window
- `piezo/stages.py`: SmarAct MCS / MCS2 drivers (via ctypes) and the simulator
- `piezo/receiver.py`: UDP listener for SpacecraftTracker messages
- `piezo/controller.py`: autofocus, centring, calibration and safety
- `piezo/simtracker.py`: fake tracker for home testing
- `tests/test_simulation.py`: end-to-end self-test

Note: the MCS2 driver was written from SmarAct's published API and hasn't been tried on real hardware.
