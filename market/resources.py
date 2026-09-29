"""平台雷达的本机资源快照与四开门槛。"""
import ctypes
import pathlib
import shutil
import sys
import time
from ctypes import wintypes

GIB = 1024 ** 3


class MEMORYSTATUSEX(ctypes.Structure):
    _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def _memory():
    if sys.platform != "win32":
        raise RuntimeError("资源检查目前仅支持 Windows")
    data = MEMORYSTATUSEX()
    data.dwLength = ctypes.sizeof(data)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(data)):
        raise OSError("无法读取系统内存")
    return data


def _cpu_times():
    idle, kernel, user = wintypes.FILETIME(), wintypes.FILETIME(), wintypes.FILETIME()
    if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)):
        raise OSError("无法读取 CPU 使用率")
    def value(item):
        return (item.dwHighDateTime << 32) | item.dwLowDateTime
    return value(idle), value(kernel), value(user)


def snapshot(work_dir, cpu_sample_seconds=1):
    work_dir = pathlib.Path(work_dir)
    while not work_dir.exists():
        work_dir = work_dir.parent
    before = _cpu_times()
    time.sleep(cpu_sample_seconds)
    after = _cpu_times()
    idle = after[0] - before[0]
    total = after[1] + after[2] - before[1] - before[2]
    memory = _memory()
    return {
        "available_gb": round(memory.ullAvailPhys / GIB, 2),
        "commit_headroom_gb": round(memory.ullAvailPageFile / GIB, 2),
        "cpu_percent": round(100 * (1 - idle / total), 1) if total > 0 else None,
        "disk_free_gb": round(shutil.disk_usage(work_dir).free / GIB, 2),
        "total_gb": round(memory.ullTotalPhys / GIB, 2),
        "sampled_at": time.time(),
    }


def assess(data, workers=4, mode="headed", runtime=False):
    """返回拒绝原因；运行期采用更低的紧急停止门槛。"""
    if workers != 4:
        return []
    reasons = []
    if runtime:
        if data["available_gb"] < 2:
            reasons.append(f"可用内存 {data['available_gb']:.2f} GB，低于运行安全线 2 GB")
        if data["commit_headroom_gb"] < 2:
            reasons.append(f"内存提交余量 {data['commit_headroom_gb']:.2f} GB，低于运行安全线 2 GB")
        if data["cpu_percent"] is not None and data["cpu_percent"] > 95:
            reasons.append(f"CPU 占用 {data['cpu_percent']:.1f}%，超过运行安全线 95%")
    else:
        memory_min = 6 if mode == "headed" else 4
        if data["available_gb"] < memory_min:
            reasons.append(f"可用内存 {data['available_gb']:.2f} GB，四开至少需要 {memory_min} GB")
        if data["commit_headroom_gb"] < 4:
            reasons.append(f"内存提交余量 {data['commit_headroom_gb']:.2f} GB，四开至少需要 4 GB")
        if data["cpu_percent"] is None or data["cpu_percent"] > 60:
            reasons.append("CPU 采样失败或占用超过四开上限 60%")
        if data["disk_free_gb"] < 5:
            reasons.append(f"工作盘剩余 {data['disk_free_gb']:.2f} GB，至少需要 5 GB")
    return reasons
