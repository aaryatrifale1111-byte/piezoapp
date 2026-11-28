"""Settings saved as piezo_settings.json next to the EXE (or the script)."""

import copy
import json
import os
import sys

from .controller import DEFAULTS as CONTROL_DEFAULTS

APP_DEFAULTS = {
    "backend": "Simulation",
    "dll_path": "",
    "locator": "",                      # blank = first controller found
    "listen_ip": "127.0.0.1",
    "listen_port": 5005,
    "target_id": "",                    # blank = any object
    "um_per_step": {},                  # open-loop axes only: {"0": 0.05, ...}
    "step_amplitude": 4095,
    "step_frequency": 1000,
    "hold_ms": 0,
    "jog_um": 5.0,
    "sim_tracker": True,
    "control": copy.deepcopy(CONTROL_DEFAULTS),
}


def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def path():
    return os.path.join(app_dir(), "piezo_settings.json")


def _merge(base, new):
    for k, v in new.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict) and k not in ("um_per_step",):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def load():
    s = copy.deepcopy(APP_DEFAULTS)
    try:
        with open(path(), "r", encoding="utf-8") as f:
            _merge(s, json.load(f))
    except (OSError, ValueError):
        pass
    return s


def save(s):
    try:
        with open(path(), "w", encoding="utf-8") as f:
            json.dump(s, f, indent=2)
        return True
    except OSError:
        return False
