"""
Piezo Control - moves SmarAct piezo stages using live data from SpacecraftTracker.

    python PiezoControl.py          (or the built PiezoControl.exe)

Only the Python standard library is used (tkinter, socket, ctypes, json).
"""

import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from piezo import __version__
from piezo import settings as S
from piezo.controller import Controller
from piezo.receiver import TrackerReceiver
from piezo.simtracker import SimTracker
from piezo.stages import BACKENDS, MCS2Stage, MCSAsciiStage, MCSStage, SimStage

AXES = ("focus", "x", "y")
AXIS_LABEL = {"focus": "Focus (Z)", "x": "X", "y": "Y"}
NONE = "—"


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = S.load()
        self.stage = None
        self.rx = None
        self.sim = None
        self.ctl = None
        self.busy = False                    # a jog / calibration / connect job is running
        self.q = queue.Queue()               # log lines from worker threads
        self.logfile = os.path.join(S.app_dir(), "piezo_log.txt")

        root.title(f"Piezo Control {__version__} - SmarAct + SpacecraftTracker")
        root.geometry("900x780")
        root.minsize(820, 700)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.bind("<Escape>", lambda e: self.estop())

        self._build()
        self._load_into_widgets()
        self.start_listener()
        self.log(f"Settings file: {S.path()}")
        self.root.after(200, self._tick)

    # ================================================================== UI
    def _build(self):
        pad = {"padx": 6, "pady": 3}
        top = ttk.Frame(self.root)
        top.pack(fill="both", expand=True, padx=8, pady=6)

        # ---- 1. Controller --------------------------------------------
        f1 = ttk.LabelFrame(top, text="1. Controller")
        f1.pack(fill="x", **pad)
        ttk.Label(f1, text="Type:").grid(row=0, column=0, sticky="w", **pad)
        self.v_backend = tk.StringVar()
        cb = ttk.Combobox(f1, textvariable=self.v_backend, values=list(BACKENDS), state="readonly", width=16)
        cb.grid(row=0, column=1, sticky="w", **pad)
        cb.bind("<<ComboboxSelected>>", lambda e: self._backend_changed())
        ttk.Label(f1, text="DLL (blank = auto-find):").grid(row=0, column=2, sticky="e", **pad)
        self.v_dll = tk.StringVar()
        self.e_dll = ttk.Entry(f1, textvariable=self.v_dll, width=38)
        self.e_dll.grid(row=0, column=3, sticky="we", **pad)
        self.b_dll = ttk.Button(f1, text="Browse…", command=self.browse_dll)
        self.b_dll.grid(row=0, column=4, **pad)
        ttk.Label(f1, text="Locator (blank = first found):").grid(row=1, column=0, columnspan=2, sticky="w", **pad)
        self.v_loc = tk.StringVar()
        self.e_loc = ttk.Entry(f1, textvariable=self.v_loc, width=30)
        self.e_loc.grid(row=1, column=2, sticky="w", **pad)
        self.b_connect = ttk.Button(f1, text="Connect", command=self.connect)
        self.b_connect.grid(row=1, column=3, sticky="e", **pad)
        self.b_disconnect = ttk.Button(f1, text="Disconnect", command=self.disconnect, state="disabled")
        self.b_disconnect.grid(row=1, column=4, **pad)
        self.l_conn = ttk.Label(f1, text="Not connected", foreground="gray")
        self.l_conn.grid(row=2, column=0, columnspan=5, sticky="w", **pad)
        f1.columnconfigure(3, weight=1)

        # ---- 2. Axes ---------------------------------------------------
        f2 = ttk.LabelFrame(top, text="2. Axes  (pick which channel is which; use Jog to check direction)")
        f2.pack(fill="x", **pad)
        hdr = ["Axis", "Channel", "Safe range ± (µm)", "Position (µm)", "Jog"]
        for i, h in enumerate(hdr):
            ttk.Label(f2, text=h, font=("Segoe UI", 9, "bold")).grid(row=0, column=i, sticky="w", **pad)
        self.v_ch, self.v_range, self.l_pos = {}, {}, {}
        self.jog_buttons = []
        for r, a in enumerate(AXES, start=1):
            ttk.Label(f2, text=AXIS_LABEL[a]).grid(row=r, column=0, sticky="w", **pad)
            self.v_ch[a] = tk.StringVar(value=NONE)
            c = ttk.Combobox(f2, textvariable=self.v_ch[a], values=[NONE], state="readonly", width=12)
            c.grid(row=r, column=1, sticky="w", **pad)
            setattr(self, f"cb_ch_{a}", c)
            self.v_range[a] = tk.StringVar()
            ttk.Entry(f2, textvariable=self.v_range[a], width=8).grid(row=r, column=2, sticky="w", **pad)
            self.l_pos[a] = ttk.Label(f2, text="-", width=14)
            self.l_pos[a].grid(row=r, column=3, sticky="w", **pad)
            jf = ttk.Frame(f2)
            jf.grid(row=r, column=4, sticky="w", **pad)
            b1 = ttk.Button(jf, text="◀ −", width=5, command=lambda a=a: self.jog(a, -1))
            b2 = ttk.Button(jf, text="+ ▶", width=5, command=lambda a=a: self.jog(a, +1))
            b1.pack(side="left")
            b2.pack(side="left", padx=4)
            self.jog_buttons += [b1, b2]
        ttk.Label(f2, text="Jog step (µm):").grid(row=4, column=3, sticky="e", **pad)
        self.v_jog = tk.StringVar()
        ttk.Entry(f2, textvariable=self.v_jog, width=8).grid(row=4, column=4, sticky="w", **pad)
        self.l_channels = ttk.Label(f2, text="Channels: (connect first)", foreground="gray")
        self.l_channels.grid(row=4, column=0, columnspan=3, sticky="w", **pad)

        # ---- 3. Tracker link -------------------------------------------
        f3 = ttk.LabelFrame(top, text="3. Tracker link  (SpacecraftTracker → this app)")
        f3.pack(fill="x", **pad)
        ttk.Label(f3, text="Listen IP:").grid(row=0, column=0, **pad)
        self.v_ip = tk.StringVar()
        ttk.Entry(f3, textvariable=self.v_ip, width=13).grid(row=0, column=1, **pad)
        ttk.Label(f3, text="Port:").grid(row=0, column=2, **pad)
        self.v_port = tk.StringVar()
        ttk.Entry(f3, textvariable=self.v_port, width=7).grid(row=0, column=3, **pad)
        ttk.Label(f3, text="Follow object ID (blank = any):").grid(row=0, column=4, **pad)
        self.v_tid = tk.StringVar()
        ttk.Entry(f3, textvariable=self.v_tid, width=6).grid(row=0, column=5, **pad)
        ttk.Button(f3, text="Apply / Restart listener", command=self.start_listener).grid(row=0, column=6, **pad)
        self.v_sim = tk.BooleanVar()
        self.c_sim = ttk.Checkbutton(f3, text="Simulated tracker (testing without camera)",
                                     variable=self.v_sim, command=self._sim_toggled)
        self.c_sim.grid(row=1, column=0, columnspan=4, sticky="w", **pad)
        self.l_rx = ttk.Label(f3, text="Listener: stopped", foreground="gray")
        self.l_rx.grid(row=2, column=0, columnspan=7, sticky="w", **pad)

        # ---- 4. Control ------------------------------------------------
        f4 = ttk.LabelFrame(top, text="4. Control")
        f4.pack(fill="x", **pad)
        self.v_focus = tk.BooleanVar()
        self.v_center = tk.BooleanVar()
        ttk.Checkbutton(f4, text="Autofocus (Z, using sharpness)", variable=self.v_focus).grid(
            row=0, column=0, sticky="w", **pad)
        ttk.Checkbutton(f4, text="Keep object centred (X/Y, needs calibration)", variable=self.v_center).grid(
            row=0, column=1, columnspan=2, sticky="w", **pad)
        self.b_cal = ttk.Button(f4, text="Calibrate X/Y", command=self.calibrate)
        self.b_cal.grid(row=1, column=0, sticky="w", **pad)
        self.l_cal = ttk.Label(f4, text="Not calibrated", foreground="gray")
        self.l_cal.grid(row=1, column=1, columnspan=2, sticky="w", **pad)
        ttk.Button(f4, text="Advanced settings…", command=self.advanced).grid(row=1, column=3, sticky="e", **pad)

        bf = ttk.Frame(f4)
        bf.grid(row=2, column=0, columnspan=4, sticky="we", **pad)
        self.b_start = ttk.Button(bf, text="▶  START", command=self.start, width=14)
        self.b_start.pack(side="left", padx=4)
        self.b_stop = ttk.Button(bf, text="■  Stop", command=self.stop, width=10)
        self.b_stop.pack(side="left", padx=4)
        self.b_estop = tk.Button(bf, text="EMERGENCY STOP  (Esc)", command=self.estop, bg="#c62828",
                                 fg="white", activebackground="#8e0000", font=("Segoe UI", 11, "bold"))
        self.b_estop.pack(side="right", padx=4, ipadx=10, ipady=4)
        self.l_state = ttk.Label(f4, text="State: Idle", font=("Segoe UI", 11, "bold"))
        self.l_state.grid(row=3, column=0, columnspan=4, sticky="w", **pad)
        f4.columnconfigure(2, weight=1)

        # ---- log -----------------------------------------------------------
        f5 = ttk.LabelFrame(top, text="Log")
        f5.pack(fill="both", expand=True, **pad)
        self.t_log = tk.Text(f5, height=10, state="disabled", wrap="word", font=("Consolas", 9))
        sb = ttk.Scrollbar(f5, command=self.t_log.yview)
        self.t_log.configure(yscrollcommand=sb.set)
        self.t_log.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

    # ============================================================ settings
    def _load_into_widgets(self):
        c = self.cfg
        cc = c["control"]
        self.v_backend.set(c["backend"])
        self.v_dll.set(c["dll_path"])
        self.v_loc.set(c["locator"])
        self.v_ip.set(c["listen_ip"])
        self.v_port.set(str(c["listen_port"]))
        self.v_tid.set(str(c["target_id"]))
        self.v_sim.set(bool(c["sim_tracker"]))
        self.v_jog.set(str(c["jog_um"]))
        self.v_focus.set(bool(cc["enable_focus"]))
        self.v_center.set(bool(cc["enable_center"]))
        for a in AXES:
            self.v_range[a].set(str(cc["range_um"].get(a, 100.0)))
            ch = cc.get(f"axis_{a}")
            self.v_ch[a].set(NONE if ch is None else f"Ch {ch}")
        self._show_cal()
        self._backend_changed()

    def _num(self, var, name, lo=None):
        try:
            v = float(var.get())
        except ValueError:
            raise ValueError(f"'{name}' must be a number")
        if lo is not None and v < lo:
            raise ValueError(f"'{name}' must be ≥ {lo}")
        return v

    def _collect(self):
        """Widgets -> self.cfg. Raises ValueError with a readable message."""
        c = self.cfg
        cc = c["control"]
        c["backend"] = self.v_backend.get()
        c["dll_path"] = self.v_dll.get().strip()
        c["locator"] = self.v_loc.get().strip()
        c["listen_ip"] = self.v_ip.get().strip() or "127.0.0.1"
        c["listen_port"] = int(self._num(self.v_port, "Port", 1))
        c["target_id"] = self.v_tid.get().strip()
        c["sim_tracker"] = bool(self.v_sim.get())
        c["jog_um"] = self._num(self.v_jog, "Jog step", 0)
        cc["enable_focus"] = bool(self.v_focus.get())
        cc["enable_center"] = bool(self.v_center.get())
        for a in AXES:
            cc["range_um"][a] = self._num(self.v_range[a], f"{AXIS_LABEL[a]} range", 0)
            v = self.v_ch[a].get()
            cc[f"axis_{a}"] = None if v == NONE else int(v.split()[1])
        used = [cc[f"axis_{a}"] for a in AXES if cc[f"axis_{a}"] is not None]
        if len(used) != len(set(used)):
            raise ValueError("The same channel is assigned to two axes.")
        S.save(c)

    def _show_cal(self):
        J = self.cfg["control"].get("J")
        if J:
            self.l_cal.config(text="Calibrated: 1 µm X → ({:+.2f}, {:+.2f}) px,  1 µm Y → ({:+.2f}, {:+.2f}) px"
                              .format(J[0][0], J[1][0], J[0][1], J[1][1]), foreground="green")
        else:
            self.l_cal.config(text="Not calibrated (needed for centring)", foreground="gray")

    def _backend_changed(self):
        sim = self.v_backend.get() == "Simulation"
        st = "disabled" if sim else "normal"
        for w in (self.e_dll, self.b_dll, self.e_loc):
            w.config(state=st)
        self.c_sim.config(state="normal" if sim else "disabled")
        if not sim:
            self.v_sim.set(False)

    def browse_dll(self):
        p = filedialog.askopenfilename(title="Select SmarAct DLL (MCSControl.dll or SmarActCTL.dll)",
                                       filetypes=[("DLL", "*.dll"), ("All files", "*.*")])
        if p:
            self.v_dll.set(p)

    # ================================================================ log
    def log(self, msg):
        self.q.put(f"{time.strftime('%H:%M:%S')}  {msg}")

    def _flush_log(self):
        lines = []
        while True:
            try:
                lines.append(self.q.get_nowait())
            except queue.Empty:
                break
        if not lines:
            return
        self.t_log.config(state="normal")
        for ln in lines:
            self.t_log.insert("end", ln + "\n")
        self.t_log.see("end")
        n = int(self.t_log.index("end-1c").split(".")[0])
        if n > 2000:
            self.t_log.delete("1.0", f"{n - 2000}.0")
        self.t_log.config(state="disabled")
        try:
            with open(self.logfile, "a", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
        except OSError:
            pass

    def _bg(self, fn, done=None):
        """Run fn in a worker thread; done(result_or_exception) runs on the UI thread."""
        def run():
            try:
                r = fn()
            except Exception as e:  # noqa
                r = e
            if done:
                self.root.after(0, lambda: done(r))
        threading.Thread(target=run, daemon=True).start()

    # ========================================================== listener
    def start_listener(self):
        try:
            self._collect()
        except ValueError as e:
            messagebox.showerror("Settings", str(e))
            return
        if self.rx:
            self.rx.stop()
            time.sleep(0.25)
        c = self.cfg
        self.rx = TrackerReceiver(c["listen_ip"], c["listen_port"])
        tid = c["target_id"]
        self.rx.target_id = int(tid) if tid.isdigit() else (tid or None)
        try:
            self.rx.start()
            self.log(f"Listening for tracker data on {c['listen_ip']}:{c['listen_port']}"
                     + (f", following ID {tid}" if tid else ""))
        except OSError as e:
            self.rx = None
            self.log(f"Listener error: {e}")
            messagebox.showerror("Listener", str(e))
        if self.ctl:
            self.ctl.rx = self.rx
        if self.sim:
            self.sim.addr = (c["listen_ip"], c["listen_port"])

    # ========================================================== connect
    def connect(self):
        try:
            self._collect()
        except ValueError as e:
            messagebox.showerror("Settings", str(e))
            return
        c = self.cfg
        b = c["backend"]
        ups = {int(k): float(v) for k, v in c.get("um_per_step", {}).items()}
        if b == "Simulation":
            st = SimStage()
        elif b == "SmarAct MCS":
            st = MCSStage(c["dll_path"], c["locator"], ups, c["step_amplitude"], c["step_frequency"], c["hold_ms"])
        elif b == "SmarAct MCS (ASCII)":
            st = MCSAsciiStage(c["locator"], ups, c["step_amplitude"], c["step_frequency"], c["hold_ms"])
        else:
            st = MCS2Stage(c["dll_path"], c["locator"], ups)
        self.b_connect.config(state="disabled")
        self.l_conn.config(text="Connecting…", foreground="black")
        self.log(f"Connecting to {b}…")

        def done(r):
            if isinstance(r, Exception):
                self.b_connect.config(state="normal")
                self.l_conn.config(text=f"Connection failed: {r}", foreground="red")
                self.log(f"Connection failed: {r}")
                return
            self.stage = st
            chans = st.channels()
            vals = [NONE] + [f"Ch {ch['index']}" for ch in chans]
            for a in AXES:
                getattr(self, f"cb_ch_{a}").config(values=vals)
                if self.v_ch[a].get() not in vals:
                    self.v_ch[a].set(NONE)
            desc = ", ".join(f"Ch{ch['index']}: {'sensor (closed-loop)' if ch['sensor'] else 'NO sensor (open-loop steps)'}"
                             for ch in chans)
            self.l_channels.config(text=f"Found {len(chans)} channels", foreground="black")
            loc = getattr(st, "locator", "")
            self.l_conn.config(text=f"Connected: {b} {loc}".strip(), foreground="green")
            self.log(f"Connected to {b} {loc}".rstrip() + f". {desc}")
            if any(not ch["sensor"] for ch in chans):
                self.log("Note: open-loop channels move in steps; µm are estimates "
                         "(Advanced → µm per step). Positions cannot be read for them.")
            self.b_disconnect.config(state="normal")
            self._sim_toggled()

        self._bg(st.connect, done)

    def disconnect(self):
        self.stop()
        self._stop_sim()
        if self.stage:
            try:
                self.stage.close()
            except Exception as e:
                self.log(f"Close error: {e}")
        self.stage = None
        self.b_connect.config(state="normal")
        self.b_disconnect.config(state="disabled")
        self.l_conn.config(text="Not connected", foreground="gray")
        self.log("Disconnected.")

    # ========================================================== sim tracker
    def _axes_map(self):
        cc = self.cfg["control"]
        return {a: cc.get(f"axis_{a}") for a in AXES}

    def _sim_toggled(self):
        self._stop_sim()
        if self.v_sim.get() and isinstance(self.stage, SimStage):
            try:
                self._collect()
            except ValueError as e:
                messagebox.showerror("Settings", str(e))
                return
            c = self.cfg
            self.sim = SimTracker(self.stage, self._axes_map(), c["listen_ip"], c["listen_port"], proc_s=0.4)
            self.sim.start()
            self.log("Simulated tracker running (object off-centre, best focus at +37 µm).")

    def _stop_sim(self):
        if self.sim:
            self.sim.stop()
            self.sim = None

    # ========================================================== actions
    def _ready(self, need_axes=()):
        if not self.stage:
            messagebox.showwarning("Not connected", "Connect to the controller first.")
            return False
        if self.busy or (self.ctl and self.ctl.running):
            messagebox.showwarning("Busy", "Stop control / wait for the current action first.")
            return False
        try:
            self._collect()
        except ValueError as e:
            messagebox.showerror("Settings", str(e))
            return False
        for a in need_axes:
            if self.cfg["control"].get(f"axis_{a}") is None:
                messagebox.showwarning("Axes", f"Assign a channel to {AXIS_LABEL[a]} first.")
                return False
        return True

    def jog(self, axis, sign):
        if not self._ready([axis]):
            return
        ch = self.cfg["control"][f"axis_{axis}"]
        d = sign * float(self.cfg["jog_um"])
        self.busy = True
        if self.sim:
            self.sim.axes = self._axes_map()

        def done(r):
            self.busy = False
            if isinstance(r, Exception):
                self.log(f"Jog error: {r}")
            else:
                self.log(f"Jog {AXIS_LABEL[axis]} (Ch {ch}) {d:+.2f} µm")
        self._bg(lambda: self.stage.move_rel_um(ch, d), done)

    def _make_controller(self):
        cc = dict(self.cfg["control"])
        self.ctl = Controller(self.stage, self.rx, cc, log=self.log)
        if self.sim:
            self.sim.axes = self._axes_map()
        return self.ctl

    def calibrate(self):
        if not self._ready(["x", "y"]):
            return
        if not self.rx:
            messagebox.showwarning("Tracker", "The tracker listener is not running.")
            return
        cu = self.cfg["control"]["calib_um"]
        if not messagebox.askokcancel("Calibrate X/Y",
                                      f"The stage will move X by +{cu} µm and back, then Y by +{cu} µm and back.\n\n"
                                      "Make sure the object is tracked and near the image centre. Continue?"):
            return
        ctl = self._make_controller()
        self.busy = True
        self.b_cal.config(state="disabled")
        self.log("Calibrating X/Y…")

        def done(r):
            self.busy = False
            self.b_cal.config(state="normal")
            if isinstance(r, Exception):
                self.log(f"Calibration failed: {r}")
                messagebox.showerror("Calibration", str(r))
                return
            self.cfg["control"]["J"] = r
            S.save(self.cfg)
            self._show_cal()
            self.log("Calibration saved.")
        self._bg(ctl.calibrate, done)

    def start(self):
        if not self._ready():
            return
        cc = self.cfg["control"]
        if not self.rx:
            messagebox.showwarning("Tracker", "The tracker listener is not running.")
            return
        if not cc["enable_focus"] and not cc["enable_center"]:
            messagebox.showwarning("Nothing to do", "Tick Autofocus and/or Keep object centred.")
            return
        if cc["enable_focus"] and cc["axis_focus"] is None:
            messagebox.showwarning("Axes", "Assign a channel to Focus (Z) or untick Autofocus.")
            return
        if cc["enable_center"] and (cc["axis_x"] is None or cc["axis_y"] is None or not cc["J"]):
            messagebox.showwarning("Centring", "Centring needs X and Y channels and a calibration.")
            return
        self._make_controller().start()

    def stop(self):
        if self.ctl and self.ctl.running:
            self.ctl.stop()
            self.log("Control stopped.")

    def estop(self):
        if self.ctl:
            self.ctl.running = False
        if self.stage:
            try:
                self.stage.stop_all()
            except Exception as e:
                self.log(f"Stop error: {e}")
        if self.ctl:
            self.ctl.state = "EMERGENCY STOP"
        self.log("EMERGENCY STOP pressed - all axes halted.")
        self.l_state.config(text="State: EMERGENCY STOP", foreground="red")

    # ========================================================== advanced
    def advanced(self):
        cc = self.cfg["control"]
        c = self.cfg
        fields = [
            ("Autofocus", None, None),
            ("First focus step (µm)", "control", "focus_start_step_um"),
            ("Smallest focus step (µm)", "control", "focus_min_step_um"),
            ("Fine-scan spacing (µm)", "control", "focus_fine_step_um"),
            ("Re-focus if sharpness falls below (× best)", "control", "refocus_drop"),
            ("Centring", None, None),
            ("Gain (0–1, lower = gentler)", "control", "gain"),
            ("Dead-band (px, ignore smaller errors)", "control", "deadband_px"),
            ("Max X/Y move per step (µm)", "control", "max_xy_step_um"),
            ("Calibration move (µm)", "control", "calib_um"),
            ("Measurement", None, None),
            ("Frames to skip after each move", "control", "settle_frames"),
            ("Frames to average per measurement", "control", "avg_frames"),
            ("Stop if no valid data for (s)", "control", "lost_timeout_s"),
            ("Open-loop / hardware (MCS)", None, None),
            ("Step amplitude (0–4095)", "app", "step_amplitude"),
            ("Step frequency (Hz)", "app", "step_frequency"),
            ("Hold time after move (ms, 0 = none)", "app", "hold_ms"),
        ]
        w = tk.Toplevel(self.root)
        w.title("Advanced settings")
        w.transient(self.root)
        w.grab_set()
        vars_ = {}
        r = 0
        for label, where, key in fields:
            if where is None:
                ttk.Label(w, text=label, font=("Segoe UI", 9, "bold")).grid(row=r, column=0, sticky="w",
                                                                            padx=8, pady=(10, 2))
            else:
                src = cc if where == "control" else c
                ttk.Label(w, text=label).grid(row=r, column=0, sticky="w", padx=16, pady=2)
                v = tk.StringVar(value=str(src.get(key)))
                ttk.Entry(w, textvariable=v, width=10).grid(row=r, column=1, padx=8, pady=2)
                vars_[(where, key)] = v
            r += 1
        ttk.Label(w, text="µm per step for open-loop channels (e.g. 0:0.05, 2:0.08)").grid(
            row=r, column=0, sticky="w", padx=16, pady=2)
        v_ups = tk.StringVar(value=", ".join(f"{k}:{v}" for k, v in c.get("um_per_step", {}).items()))
        ttk.Entry(w, textvariable=v_ups, width=20).grid(row=r, column=1, padx=8, pady=2)
        r += 1
        v_reset = tk.BooleanVar(value=False)
        ttk.Checkbutton(w, text="Clear X/Y calibration", variable=v_reset).grid(row=r, column=0, sticky="w",
                                                                                padx=16, pady=6)
        r += 1

        def save():
            try:
                for (where, key), v in vars_.items():
                    src = cc if where == "control" else c
                    val = float(v.get())
                    if val < 0:
                        raise ValueError(f"{key} cannot be negative")
                    src[key] = int(val) if key in ("settle_frames", "avg_frames", "step_amplitude",
                                                   "step_frequency", "hold_ms") else val
                ups = {}
                for part in v_ups.get().split(","):
                    if part.strip():
                        k, val = part.split(":")
                        ups[str(int(k))] = float(val)
                c["um_per_step"] = ups
                if v_reset.get():
                    cc["J"] = None
            except ValueError as e:
                messagebox.showerror("Advanced settings", f"Invalid value: {e}", parent=w)
                return
            S.save(c)
            self._show_cal()
            self.log("Advanced settings saved (they apply on next Connect / Start).")
            w.destroy()
        bf = ttk.Frame(w)
        bf.grid(row=r, column=0, columnspan=2, pady=10)
        ttk.Button(bf, text="Save", command=save).pack(side="left", padx=6)
        ttk.Button(bf, text="Cancel", command=w.destroy).pack(side="left", padx=6)

    # ============================================================ timer
    def _tick(self):
        try:
            self._flush_log()
            running = bool(self.ctl and self.ctl.running)
            # state
            if self.ctl and (running or self.ctl.state not in ("Idle",)):
                st = self.ctl.state
                col = "red" if "STOP" in st or "Error" in st else ("orange" if "Waiting" in st else "green")
                self.l_state.config(text=f"State: {st}", foreground=col if running or col == "red" else "gray")
            # listener
            if self.rx:
                lt = self.rx.latest()
                if lt:
                    age = time.time() - lt[0]
                    m = lt[1]
                    if m.get("valid"):
                        vals = f"cx {m.get('cx', 0):.0f}, cy {m.get('cy', 0):.0f}, sharpness {m.get('sharp') or 0:.1f}"
                    else:
                        vals = "object NOT tracked"
                    col = "green" if age < 3 and m.get("valid") else ("orange" if age < 3 else "red")
                    self.l_rx.config(text=f"Listener: {self.rx.count} msgs, last {age:.1f}s ago, "
                                          f"frame {m.get('frame')}, ID {m.get('id', '-')}: {vals}", foreground=col)
                else:
                    self.l_rx.config(text=f"Listener: waiting for data on port {self.rx.port}… "
                                          "(is 'Send tracking data' ticked in SpacecraftTracker?)", foreground="orange")
            # positions
            if self.stage:
                for a in AXES:
                    v = self.v_ch[a].get()
                    if v == NONE:
                        self.l_pos[a].config(text="-")
                        continue
                    try:
                        p = self.stage.position_um(int(v.split()[1]))
                        self.l_pos[a].config(text="no sensor" if p is None else f"{p:+.3f}")
                    except Exception:
                        self.l_pos[a].config(text="?")
            # buttons
            idle = bool(self.stage) and not running and not self.busy
            for b in self.jog_buttons:
                b.config(state="normal" if idle else "disabled")
            self.b_start.config(state="normal" if idle else "disabled")
            self.b_cal.config(state="normal" if idle else "disabled")
        finally:
            self.root.after(250, self._tick)

    def on_close(self):
        try:
            self._collect()
        except ValueError:
            pass
        self.estop() if (self.ctl and self.ctl.running) else None
        self._stop_sim()
        if self.rx:
            self.rx.stop()
        if self.stage:
            try:
                self.stage.close()
            except Exception:
                pass
        self._flush_log()
        self.root.destroy()


def main():
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista" if sys.platform == "win32" else "clam")
    except tk.TclError:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()