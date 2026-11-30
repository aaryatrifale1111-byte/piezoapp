"""
Stage back-ends. All share one interface, all distances in micrometres (um):

    connect()                 -> None (raises on failure)
    channels()                -> list of dicts {index, sensor (bool)}
    has_sensor(ch)            -> bool
    position_um(ch)           -> float or None (None if axis has no sensor)
    move_rel_um(ch, d_um)     -> moves and waits until finished
    stop(ch) / stop_all()
    close()

Axes WITH a sensor move closed-loop (exact um).
Axes WITHOUT a sensor move open-loop in steps; um are converted using the
per-axis "um_per_step" setting (an estimate - calibration absorbs the error).

The SmarAct DLLs are loaded with ctypes, so no SmarAct Python package is needed.
NOTE: a 64-bit Python/EXE needs the 64-bit DLL (usually in a "lib64" folder).
"""
import re
import socket
import ctypes
import glob
import os
import threading
import time


class StageError(Exception):
    pass


# --------------------------------------------------------------------------- #
#  Simulation
# --------------------------------------------------------------------------- #
class SimStage:
    name = "Simulation"

    def __init__(self, n_channels=3, move_time_s=0.05):
        self.n = n_channels
        self.pos = [0.0] * n_channels
        self.move_time = move_time_s
        self.lock = threading.Lock()

    def connect(self):
        pass

    def channels(self):
        return [{"index": i, "sensor": True} for i in range(self.n)]

    def has_sensor(self, ch):
        return True

    def position_um(self, ch):
        with self.lock:
            return self.pos[ch]

    def move_rel_um(self, ch, d_um):
        time.sleep(self.move_time)
        with self.lock:
            self.pos[ch] += d_um

    def stop(self, ch):
        pass

    def stop_all(self):
        pass

    def close(self):
        pass


# --------------------------------------------------------------------------- #
#  DLL helpers
# --------------------------------------------------------------------------- #
SEARCH_ROOTS = [
    r"C:\SmarAct",
    r"C:\Program Files\SmarAct",
    r"C:\Program Files (x86)\SmarAct",
    r"C:\Program Files\SmarAct GmbH",
    r"C:\Program Files (x86)\SmarAct GmbH",
]


def find_dll(pattern):
    """Search the usual SmarAct install folders. Prefers 64-bit copies."""
    hits = []
    env = os.environ.get("MCS2_SDK") or os.environ.get("MCS_SDK")
    roots = ([env] if env else []) + SEARCH_ROOTS
    for root in roots:
        if root and os.path.isdir(root):
            hits += glob.glob(os.path.join(root, "**", pattern), recursive=True)
    hits.sort(key=lambda p: ("64" not in p, len(p)))
    return hits


def _load(path):
    try:
        if os.name == "nt":
            os.add_dll_directory(os.path.dirname(path))
        return ctypes.CDLL(path)
    except OSError as e:
        if "193" in str(e):
            raise StageError(
                f"{os.path.basename(path)} is 32-bit but this app is 64-bit. "
                "Look for the copy in a 'lib64' / 'x64' folder of the SmarAct install.")
        raise StageError(f"Could not load {path}: {e}")


# --------------------------------------------------------------------------- #
#  First-generation MCS  (MCSControl.dll - used with "MCS Configuration Tool")
#  Linear positions are in nanometres.
# --------------------------------------------------------------------------- #
class MCSStage:
    name = "SmarAct MCS"
    DLL_PATTERN = "MCSControl*.dll"

    SA_OK = 0
    STOPPED, STEPPING, SCANNING, HOLDING, TARGET = 0, 1, 2, 3, 4
    NO_SENSOR = 0

    def __init__(self, dll_path="", locator="", um_per_step=None,
                 step_amplitude=4095, step_frequency=1000, hold_ms=0):
        self.dll_path = dll_path
        self.locator = locator
        self.um_per_step = um_per_step or {}
        self.amp = int(step_amplitude)
        self.freq = int(step_frequency)
        self.hold = int(hold_ms)
        self.lib = None
        self.sys = ctypes.c_uint(0)
        self._ch = []
        self.lock = threading.RLock()

    def _chk(self, res, what):
        if res != self.SA_OK:
            raise StageError(f"{what} failed (MCS error code {res})")

    def connect(self):
        path = self.dll_path or (find_dll(self.DLL_PATTERN) or [None])[0]
        if not path:
            raise StageError("MCSControl.dll not found - set the DLL path in Settings.")
        self.lib = lib = _load(path)
        u, c_uint, c_int = ctypes.byref, ctypes.c_uint, ctypes.c_int

        locator = self.locator
        if not locator:
            buf = ctypes.create_string_buffer(4096)
            size = c_uint(4096)
            self._chk(lib.SA_FindSystems(b"", buf, u(size)), "SA_FindSystems")
            found = [s for s in buf.value.decode(errors="ignore").replace("\r", "").split("\n") if s.strip()]
            if not found:
                raise StageError("No MCS controller found. Is it on/plugged in, and is the "
                                 "MCS Configuration Tool CLOSED?")
            locator = found[0].strip()
        self.locator = locator
        self._chk(lib.SA_OpenSystem(u(self.sys), locator.encode(), b"sync"), f"SA_OpenSystem({locator})")
        try:
            lib.SA_SetSensorEnabled_S(self.sys, c_uint(1))
        except Exception:
            pass

        n = c_uint(0)
        self._chk(lib.SA_GetNumberOfChannels(self.sys, u(n)), "SA_GetNumberOfChannels")
        self._ch = []
        for i in range(n.value):
            t = c_uint(0)
            ok = lib.SA_GetSensorType_S(self.sys, c_uint(i), u(t)) == self.SA_OK
            self._ch.append({"index": i, "sensor": ok and t.value != self.NO_SENSOR})

    def channels(self):
        return list(self._ch)

    def has_sensor(self, ch):
        return self._ch[ch]["sensor"]

    def position_um(self, ch):
        if not self.has_sensor(ch):
            return None
        p = ctypes.c_int(0)
        with self.lock:
            self._chk(self.lib.SA_GetPosition_S(self.sys, ctypes.c_uint(ch), ctypes.byref(p)),
                      "SA_GetPosition_S")
        return p.value / 1000.0          # nm -> um

    def move_rel_um(self, ch, d_um):
        c_uint, c_int = ctypes.c_uint, ctypes.c_int
        with self.lock:
            if self.has_sensor(ch):
                self._chk(self.lib.SA_GotoPositionRelative_S(
                    self.sys, c_uint(ch), c_int(int(round(d_um * 1000))), c_uint(self.hold)),
                    "SA_GotoPositionRelative_S")
            else:
                ups = float(self.um_per_step.get(ch, 0.05))
                steps = int(round(d_um / ups))
                if steps == 0:
                    return
                self._chk(self.lib.SA_StepMove_S(
                    self.sys, c_uint(ch), c_int(steps), c_uint(self.amp), c_uint(self.freq)),
                    "SA_StepMove_S")
        self._wait(ch)

    def _wait(self, ch, timeout=10.0):
        st = ctypes.c_uint(0)
        t0 = time.time()
        while time.time() - t0 < timeout:
            with self.lock:
                self.lib.SA_GetStatus_S(self.sys, ctypes.c_uint(ch), ctypes.byref(st))
            if st.value in (self.STOPPED, self.HOLDING):
                return
            time.sleep(0.005)
        self.stop(ch)
        raise StageError(f"Channel {ch} did not finish moving within {timeout}s - stopped.")

    def stop(self, ch):
        if self.lib:
            with self.lock:
                self.lib.SA_Stop_S(self.sys, ctypes.c_uint(ch))

    def stop_all(self):
        for c in self._ch:
            try:
                self.stop(c["index"])
            except Exception:
                pass

    def close(self):
        if self.lib:
            self.stop_all()
            self.lib.SA_CloseSystem(self.sys)
            self.lib = None


# --------------------------------------------------------------------------- #
#  MCS2  (SmarActCTL.dll).  Linear positions are in picometres.
#  Written from the published SDK API; untested on real hardware.
# --------------------------------------------------------------------------- #
class MCS2Stage:
    name = "SmarAct MCS2"
    DLL_PATTERN = "SmarActCTL*.dll"

    PKEY_NUMBER_OF_CHANNELS = 0x020F0017
    PKEY_CHANNEL_STATE = 0x0305000F
    PKEY_POSITION = 0x0305001D
    PKEY_MOVE_MODE = 0x03050087
    MODE_CL_RELATIVE = 1
    MODE_STEP = 4
    ST_MOVING_MASK = 0x0001 | 0x0004 | 0x0008
    ST_SENSOR_PRESENT = 0x0020

    def __init__(self, dll_path="", locator="", um_per_step=None, **_):
        self.dll_path = dll_path
        self.locator = locator
        self.um_per_step = um_per_step or {}
        self.lib = None
        self.h = ctypes.c_uint32(0)
        self._ch = []
        self.lock = threading.RLock()

    def _chk(self, res, what):
        if res != 0:
            raise StageError(f"{what} failed (MCS2 error 0x{res:04X})")

    def _get_i32(self, idx, key):
        v = ctypes.c_int32(0)
        self._chk(self.lib.SA_CTL_GetProperty_i32(self.h, ctypes.c_int8(idx), ctypes.c_uint32(key),
                                                  ctypes.byref(v), None), f"GetProperty 0x{key:08X}")
        return v.value

    def _set_i32(self, idx, key, val):
        self._chk(self.lib.SA_CTL_SetProperty_i32(self.h, ctypes.c_int8(idx), ctypes.c_uint32(key),
                                                  ctypes.c_int32(val)), f"SetProperty 0x{key:08X}")

    def connect(self):
        path = self.dll_path or (find_dll(self.DLL_PATTERN) or [None])[0]
        if not path:
            raise StageError("SmarActCTL.dll not found - set the DLL path in Settings.")
        self.lib = lib = _load(path)
        locator = self.locator
        if not locator:
            buf = ctypes.create_string_buffer(4096)
            size = ctypes.c_size_t(4096)
            self._chk(lib.SA_CTL_FindDevices(b"", buf, ctypes.byref(size)), "SA_CTL_FindDevices")
            found = [s for s in buf.value.decode(errors="ignore").split("\n") if s.strip()]
            if not found:
                raise StageError("No MCS2 controller found (close the SmarAct tool first).")
            locator = found[0].strip()
        self.locator = locator
        self._chk(lib.SA_CTL_Open(ctypes.byref(self.h), locator.encode(), b""), f"SA_CTL_Open({locator})")
        n = self._get_i32(0, self.PKEY_NUMBER_OF_CHANNELS)
        self._ch = []
        for i in range(n):
            st = self._get_i32(i, self.PKEY_CHANNEL_STATE)
            self._ch.append({"index": i, "sensor": bool(st & self.ST_SENSOR_PRESENT)})

    def channels(self):
        return list(self._ch)

    def has_sensor(self, ch):
        return self._ch[ch]["sensor"]

    def position_um(self, ch):
        if not self.has_sensor(ch):
            return None
        v = ctypes.c_int64(0)
        with self.lock:
            self._chk(self.lib.SA_CTL_GetProperty_i64(self.h, ctypes.c_int8(ch),
                      ctypes.c_uint32(self.PKEY_POSITION), ctypes.byref(v), None), "Get position")
        return v.value / 1e6             # pm -> um

    def move_rel_um(self, ch, d_um):
        with self.lock:
            if self.has_sensor(ch):
                self._set_i32(ch, self.PKEY_MOVE_MODE, self.MODE_CL_RELATIVE)
                val = int(round(d_um * 1e6))
            else:
                self._set_i32(ch, self.PKEY_MOVE_MODE, self.MODE_STEP)
                val = int(round(d_um / float(self.um_per_step.get(ch, 0.05))))
                if val == 0:
                    return
            self._chk(self.lib.SA_CTL_Move(self.h, ctypes.c_int8(ch), ctypes.c_int64(val),
                                           ctypes.c_uint32(0)), "SA_CTL_Move")
        self._wait(ch)

    def _wait(self, ch, timeout=10.0):
        t0 = time.time()
        while time.time() - t0 < timeout:
            with self.lock:
                st = self._get_i32(ch, self.PKEY_CHANNEL_STATE)
            if not (st & self.ST_MOVING_MASK):
                return
            time.sleep(0.005)
        self.stop(ch)
        raise StageError(f"Channel {ch} did not finish moving within {timeout}s - stopped.")

    def stop(self, ch):
        if self.lib:
            with self.lock:
                self.lib.SA_CTL_Stop(self.h, ctypes.c_int8(ch), ctypes.c_uint32(0))

    def stop_all(self):
        for c in self._ch:
            try:
                self.stop(c["index"])
            except Exception:
                pass

    def close(self):
        if self.lib:
            self.stop_all()
            self.lib.SA_CTL_Close(self.h)
            self.lib = None

# --------------------------------------------------------------------------- #
#  MCS over the ASCII interface (serial or TCP) - no DLL needed.
#  !! Command strings are from memory of the MCS ASCII reference. Check each
#  !! one in SmarAct's ASCII Terminal and edit CMD / REPLY to match your manual.
# --------------------------------------------------------------------------- #
CMD = {
    "status":   ":GS{ch}",                        # expects reply :S<ch>,<status>
    "position": ":GP{ch}",                        # expects reply :P<ch>,<nm>
    "move_rel": ":MPR{ch},{nm},{hold}",           # closed-loop relative move (nm)
    "step":     ":MST{ch},{steps},{amp},{freq}",  # open-loop step move
    "stop":     ":S{ch}",
}
REPLY = {
    "status":   r":S{ch},(-?\d+)",
    "position": r":P{ch},(-?\d+)",
}


class _TcpLink:
    def __init__(self, host, port):
        self.s = socket.create_connection((host, port), timeout=3)
        self.buf = b""

    def send(self, text):
        self.s.sendall(text.encode() + b"\n")

    def readline(self, timeout=2.0):
        self.s.settimeout(timeout)
        try:
            while b"\n" not in self.buf:
                chunk = self.s.recv(256)
                if not chunk:
                    raise StageError("Connection closed by the controller")
                self.buf += chunk
        except socket.timeout:
            raise StageError("No reply from the controller")
        line, self.buf = self.buf.split(b"\n", 1)
        return line.decode(errors="ignore").strip()

    def close(self):
        self.s.close()


class _SerialLink:
    def __init__(self, port, baud):
        try:
            import serial
        except ImportError:
            raise StageError("pyserial is not installed (pip install pyserial)")
        self.s = serial.Serial(port, baud, timeout=2)

    def send(self, text):
        self.s.write(text.encode() + b"\n")

    def readline(self, timeout=2.0):
        self.s.timeout = timeout
        line = self.s.readline().decode(errors="ignore").strip()
        if not line:
            raise StageError("No reply from the controller")
        return line

    def close(self):
        self.s.close()


class MCSAsciiStage:
    name = "SmarAct MCS (ASCII)"
    STOPPED, HOLDING = 0, 3

    def __init__(self, locator="", um_per_step=None, step_amplitude=4095,
                 step_frequency=1000, hold_ms=0, max_channels=8):
        self.locator = locator
        self.um_per_step = um_per_step or {}
        self.amp, self.freq, self.hold = int(step_amplitude), int(step_frequency), int(hold_ms)
        self.max_channels = max_channels
        self.link = None
        self._ch = []
        self.lock = threading.RLock()

    def _open(self):
        loc = self.locator.strip()
        try:
            if ":" in loc and not loc.upper().startswith("COM"):
                host, port = loc.rsplit(":", 1)
                return _TcpLink(host, int(port))
            if loc:
                port, _, baud = loc.partition(",")
                return _SerialLink(port.strip(), int(baud or 115200))
        except (OSError, ValueError) as e:
            raise StageError(f"Cannot open '{loc}': {e}")
        raise StageError("Type the connection in the Locator box: COM3,115200 or 192.168.1.10:PORT")

    def _ask(self, key, **kw):
        with self.lock:
            self.link.send(CMD[key].format(**kw))
            return self.link.readline()

    def _int(self, key, ch):
        line = self._ask(key, ch=ch)
        m = re.match(REPLY[key].format(ch=ch), line)
        if not m:
            raise StageError(f"Unexpected reply to '{key}': {line!r}")
        return int(m.group(1))

    def connect(self):
        self.link = self._open()
        self._ch = []
        for i in range(self.max_channels):
            try:
                self._int("status", i)
            except StageError:
                break
            try:
                self._int("position", i)
                sensor = True
            except StageError:
                sensor = False
            self._ch.append({"index": i, "sensor": sensor})
        if not self._ch:
            self.close()
            raise StageError("Controller did not answer the status command - "
                             "check the connection and the CMD table.")

    def channels(self):
        return list(self._ch)

    def has_sensor(self, ch):
        return self._ch[ch]["sensor"]

    def position_um(self, ch):
        if not self.has_sensor(ch):
            return None
        return self._int("position", ch) / 1000.0     # nm -> um

    def move_rel_um(self, ch, d_um):
        if self.has_sensor(ch):
            self._ask("move_rel", ch=ch, nm=int(round(d_um * 1000)), hold=self.hold)
        else:
            steps = int(round(d_um / float(self.um_per_step.get(ch, 0.05))))
            if steps == 0:
                return
            self._ask("step", ch=ch, steps=steps, amp=self.amp, freq=self.freq)
        self._wait(ch)

    def _wait(self, ch, timeout=10.0):
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self._int("status", ch) in (self.STOPPED, self.HOLDING):
                return
            time.sleep(0.01)
        self.stop(ch)
        raise StageError(f"Channel {ch} did not finish moving within {timeout}s - stopped.")

    def stop(self, ch):
        if self.link:
            self._ask("stop", ch=ch)

    def stop_all(self):
        for c in self._ch:
            try:
                self.stop(c["index"])
            except Exception:
                pass

    def close(self):
        if self.link:
            self.stop_all()
            self.link.close()
            self.link = None
BACKENDS = {"Simulation": SimStage, "SmarAct MCS": MCSStage,
            "SmarAct MCS2": MCS2Stage, "SmarAct MCS (ASCII)": MCSAsciiStage}
