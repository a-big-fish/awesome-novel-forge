"""平台雷达任务的低开销资源采样 hook。"""
import ctypes
import datetime
import json
import os
import pathlib
import threading
import time
from ctypes import wintypes

from market.resources import snapshot

MIB = 1024 ** 2
SAMPLE_INTERVAL_SECONDS = 10


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_void_p),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]


class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t)]


def process_tree_usage(root_pid):
    """统计服务进程和它启动的 Chrome、Node、Codex 子孙进程。"""
    if os.name != "nt":
        return {"count": 1, "working_set_mb": None, "private_mb": None}
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESS_MEMORY_COUNTERS_EX), wintypes.DWORD]
    handle = kernel.CreateToolhelp32Snapshot(0x00000002, 0)
    if handle == wintypes.HANDLE(-1).value:
        raise OSError("无法枚举进程")
    parents = {}
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(entry)
        if kernel.Process32FirstW(handle, ctypes.byref(entry)):
            while True:
                parents[entry.th32ProcessID] = entry.th32ParentProcessID
                if not kernel.Process32NextW(handle, ctypes.byref(entry)):
                    break
    finally:
        kernel.CloseHandle(handle)
    descendants = {root_pid}
    for _ in range(len(parents)):
        found = {pid for pid, parent in parents.items() if parent in descendants}
        if found <= descendants:
            break
        descendants.update(found)
    working = private = 0
    measured = 0
    for pid in descendants:
        process = kernel.OpenProcess(0x0410, False, pid)
        if not process:
            continue
        try:
            counters = PROCESS_MEMORY_COUNTERS_EX()
            counters.cb = ctypes.sizeof(counters)
            if psapi.GetProcessMemoryInfo(process, ctypes.byref(counters), counters.cb):
                measured += 1
                working += counters.WorkingSetSize
                private += counters.PrivateUsage
        finally:
            kernel.CloseHandle(process)
    return {"count": len(descendants), "measured_count": measured,
            "working_set_mb": round(working / MIB, 1), "private_mb": round(private / MIB, 1)}


class ResourceRecorder:
    def __init__(self, run_dir, work_dir, job_id, rank_workers, collector_mode,
                 interval=SAMPLE_INTERVAL_SECONDS, sample_func=snapshot,
                 process_func=process_tree_usage):
        self.run_dir = pathlib.Path(run_dir)
        self.work_dir = pathlib.Path(work_dir)
        self.job_id = job_id
        self.rank_workers = rank_workers
        self.collector_mode = collector_mode
        self.interval = interval
        self.sample_func = sample_func
        self.process_func = process_func
        self.samples_path = self.run_dir / "resource-samples.jsonl"
        self.summary_path = self.run_dir / "resource-summary.json"
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.phase = "collect"
        self.phase_seconds = {}
        self.board_states = {}
        self.samples = []
        self.errors = []
        self.started = time.monotonic()
        self.phase_started = self.started
        self.thread = None
        self.stream = None

    def start(self):
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.stream = self.samples_path.open("w", encoding="utf-8")
        self.thread = threading.Thread(target=self._run, daemon=True,
                                       name=f"platform-telemetry-{self.job_id}")
        self.thread.start()

    def _write(self, payload):
        with self.lock:
            if self.stream is None or self.stream.closed:
                return
            self.stream.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self.stream.flush()

    def event(self, *, phase=None, board=None, progress=None):
        if self.stop_event.is_set():
            return
        if phase:
            if phase != self.phase:
                self.phase_seconds[self.phase] = self.phase_seconds.get(self.phase, 0) + time.monotonic() - self.phase_started
                self.phase_started = time.monotonic()
            self.phase = phase
            self._write({"kind": "phase", "at": datetime.datetime.now().astimezone().isoformat(),
                         "phase": phase})
        if board and isinstance(progress, dict):
            status = progress.get("status")
            if status and self.board_states.get(board) != status:
                self.board_states[board] = status
                self._write({"kind": "board", "at": datetime.datetime.now().astimezone().isoformat(),
                             "board": board, "status": status})

    def _sample(self):
        data = self.sample_func(self.work_dir)
        process = self.process_func(os.getpid())
        row = {"kind": "sample", "at": datetime.datetime.now().astimezone().isoformat(),
               "elapsed_seconds": round(time.monotonic() - self.started, 1),
               "phase": self.phase, "boards": dict(self.board_states),
               "system": data, "process_tree": process}
        self.samples.append(row)
        self._write(row)

    def _run(self):
        next_sample = time.monotonic()
        while not self.stop_event.is_set():
            try:
                self._sample()
            except Exception as exc:
                self.errors.append(str(exc))
            next_sample += self.interval
            if self.stop_event.wait(max(0, next_sample - time.monotonic())):
                break

    def stop(self, status):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=3)
        if self.stream:
            with self.lock:
                self.stream.close()
        self.phase_seconds[self.phase] = self.phase_seconds.get(self.phase, 0) + time.monotonic() - self.phase_started
        values = lambda key: [row["system"][key] for row in self.samples
                              if row["system"].get(key) is not None]
        processes = [row["process_tree"] for row in self.samples]
        cpu_values = values("cpu_percent")
        private_values = [p["private_mb"] for p in processes if p["private_mb"] is not None]
        baseline_private = processes[0]["private_mb"] if processes else None
        peak_private = max(private_values, default=None)
        summary = {
            "job_id": self.job_id, "rank_workers": self.rank_workers,
            "collector_mode": self.collector_mode, "status": status,
            "duration_seconds": round(time.monotonic() - self.started, 1),
            "sample_interval_seconds": self.interval, "sample_count": len(self.samples),
            "min_available_gb": min(values("available_gb"), default=None),
            "min_commit_headroom_gb": min(values("commit_headroom_gb"), default=None),
            "peak_cpu_percent": max(cpu_values, default=None),
            "average_cpu_percent": round(sum(cpu_values) / len(cpu_values), 1) if cpu_values else None,
            "peak_process_count": max((p["count"] for p in processes), default=None),
            "peak_process_private_mb": peak_private,
            "baseline_process_private_mb": baseline_private,
            "peak_process_extra_mb": round(max(0, peak_private - baseline_private), 1)
                                     if peak_private is not None and baseline_private is not None else None,
            "phase_seconds": {key: round(value, 1) for key, value in self.phase_seconds.items()},
            "errors": self.errors[-5:],
        }
        self.summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return summary
