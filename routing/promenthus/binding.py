"""ctypes binding to the promenthus-core C library."""

import ctypes
import os
import sys
from pathlib import Path

_LIB_NAMES = {
    "win32": "promenthus-core.dll",
    "darwin": "libpromenthus-core.dylib",
    "linux": "libpromenthus-core.so",
}

MAX_NAME = 128
MAX_POINTS = 4096

REPO_ROOT = Path(__file__).resolve().parents[2]


def _candidate_dirs():
    build = REPO_ROOT / "build"
    return [
        build / "Release",
        build / "Debug",
        build,
        build / "bin",
        REPO_ROOT / "core" / "build",
    ]


class CoreError(RuntimeError):
    pass


class Point(ctypes.Structure):
    _fields_ = [("value", ctypes.c_double), ("ts", ctypes.c_longlong)]


class SampleIn(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_char_p),
        ("value", ctypes.c_double),
        ("ts", ctypes.c_longlong),
    ]


class ProcessInfo(ctypes.Structure):
    _fields_ = [
        ("name", ctypes.c_char * 64),
        ("pid", ctypes.c_uint),
        ("cpu_percent", ctypes.c_double),
        ("mem_bytes", ctypes.c_ulonglong),
    ]


class HostStats(ctypes.Structure):
    _fields_ = [
        ("cpu_percent", ctypes.c_double),
        ("mem_total_bytes", ctypes.c_ulonglong),
        ("mem_used_bytes", ctypes.c_ulonglong),
        ("mem_percent", ctypes.c_double),
        ("disk_read_bps", ctypes.c_double),
        ("disk_write_bps", ctypes.c_double),
        ("disk_read_iops", ctypes.c_double),
        ("disk_write_iops", ctypes.c_double),
        ("disk_total_bytes", ctypes.c_ulonglong),
        ("disk_used_bytes", ctypes.c_ulonglong),
        ("disk_percent", ctypes.c_double),
        ("sampled_at", ctypes.c_longlong),
    ]


class Core:
    def __init__(self, lib):
        self._lib = lib
        self._lib.promenthus_version.restype = ctypes.c_char_p
        self._lib.promenthus_ingest_sample.argtypes = [
            ctypes.c_char_p,
            ctypes.c_double,
            ctypes.c_longlong,
        ]
        self._lib.promenthus_ingest_sample.restype = ctypes.c_int
        self._lib.promenthus_ingest_batch.argtypes = [
            ctypes.POINTER(SampleIn),
            ctypes.c_int,
        ]
        self._lib.promenthus_ingest_batch.restype = ctypes.c_int
        self._lib.promenthus_query_last.argtypes = [
            ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_double),
            ctypes.POINTER(ctypes.c_longlong),
        ]
        self._lib.promenthus_query_last.restype = ctypes.c_int
        self._lib.promenthus_query_range.argtypes = [
            ctypes.c_char_p,
            ctypes.POINTER(Point),
            ctypes.c_int,
        ]
        self._lib.promenthus_query_range.restype = ctypes.c_int
        self._lib.promenthus_series_count.restype = ctypes.c_int
        self._lib.promenthus_series_name.argtypes = [
            ctypes.c_int,
            ctypes.c_char_p,
            ctypes.c_int,
        ]
        self._lib.promenthus_series_name.restype = ctypes.c_int
        self._lib.promenthus_host_stats.argtypes = [ctypes.POINTER(HostStats)]
        self._lib.promenthus_host_stats.restype = ctypes.c_int
        self._lib.promenthus_top_processes.argtypes = [
            ctypes.POINTER(ProcessInfo),
            ctypes.c_int,
            ctypes.c_int,
        ]
        self._lib.promenthus_top_processes.restype = ctypes.c_int

    def version(self):
        return self._lib.promenthus_version().decode("utf-8")

    def ingest_sample(self, name, value, ts):
        rc = self._lib.promenthus_ingest_sample(
            name.encode("utf-8"), float(value), int(ts)
        )
        if rc != 0:
            raise CoreError(f"ingest_sample failed with code {rc}")

    def ingest_batch(self, samples):
        items = list(samples)
        if not items:
            return 0
        arr = (SampleIn * len(items))()
        names = []
        for i, (name, value, ts) in enumerate(items):
            encoded = name.encode("utf-8")
            names.append(encoded)
            arr[i].name = encoded
            arr[i].value = float(value)
            arr[i].ts = int(ts)
        rc = self._lib.promenthus_ingest_batch(arr, len(items))
        if rc != 0:
            raise CoreError(f"ingest_batch failed with code {rc}")
        return len(items)

    def query_last(self, name):
        value = ctypes.c_double()
        ts = ctypes.c_longlong()
        rc = self._lib.promenthus_query_last(
            name.encode("utf-8"), ctypes.byref(value), ctypes.byref(ts)
        )
        if rc != 0:
            return None
        return {"value": value.value, "ts": ts.value}

    def query_range(self, name, limit=MAX_POINTS):
        limit = max(1, min(int(limit), MAX_POINTS))
        buf = (Point * limit)()
        n = self._lib.promenthus_query_range(name.encode("utf-8"), buf, limit)
        if n < 0:
            return None
        merged = {}
        for i in range(n):
            merged[buf[i].ts] = buf[i].value
        return [{"value": merged[ts], "ts": ts} for ts in sorted(merged)]

    def series_count(self):
        return self._lib.promenthus_series_count()

    def series(self):
        names = []
        buf = ctypes.create_string_buffer(MAX_NAME)
        for i in range(self.series_count()):
            if self._lib.promenthus_series_name(i, buf, MAX_NAME) == 0:
                names.append(buf.value.decode("utf-8"))
        return names

    def host_stats(self):
        stats = HostStats()
        rc = self._lib.promenthus_host_stats(ctypes.byref(stats))
        if rc != 0:
            return None
        return {name: getattr(stats, name) for name, _ in HostStats._fields_}

    def top_processes(self, max_count=10, sort_by_memory=False):
        max_count = max(1, min(int(max_count), 64))
        buf = (ProcessInfo * max_count)()
        n = self._lib.promenthus_top_processes(buf, max_count, 1 if sort_by_memory else 0)
        if n < 0:
            return None
        return [
            {
                "name": buf[i].name.decode("utf-8", "replace"),
                "pid": int(buf[i].pid),
                "cpu_percent": buf[i].cpu_percent,
                "mem_bytes": int(buf[i].mem_bytes),
            }
            for i in range(n)
        ]


def load_core(path=None):
    if path is None:
        path = os.environ.get("PROMENTHUS_CORE_PATH")
    if path:
        return Core(ctypes.CDLL(str(path)))
    lib_name = _LIB_NAMES.get(sys.platform)
    if lib_name is None:
        raise CoreError(f"unsupported platform: {sys.platform}")
    for d in _candidate_dirs():
        candidate = d / lib_name
        if candidate.exists():
            return Core(ctypes.CDLL(str(candidate)))
    searched = "\n".join(str(d / lib_name) for d in _candidate_dirs())
    raise CoreError(f"{lib_name} not found. Build the C core first. Searched:\n{searched}")
