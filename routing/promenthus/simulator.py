"""Bounded demo load simulator (CPU burner subprocesses and temporary disk I/O bursts)."""

import os
import subprocess
import sys
import tempfile
import time


def spawn_cpu_burner(seconds):
    code = f"import time\nend = time.time() + {seconds}\nwhile time.time() < end:\n    pass"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(
        [sys.executable, "-c", code],
        creationflags=flags,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def reap(app, kind, procs):
    try:
        for p in procs:
            p.wait()
    finally:
        with app.sim_lock:
            app.sim_active[kind] = False


def io_burner(app, seconds, intensity):
    path = os.path.join(tempfile.gettempdir(), f"promenthus-sim-{os.getpid()}.bin")
    chunk = os.urandom(int(1024 * 1024 * max(0.1, intensity)))
    end = time.time() + seconds
    try:
        while time.time() < end:
            with open(path, "wb") as f:
                f.write(chunk)
                f.flush()
                os.fsync(f.fileno())
            with open(path, "rb") as f:
                f.read()
    except OSError:
        pass
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
        with app.sim_lock:
            app.sim_active["io"] = False
