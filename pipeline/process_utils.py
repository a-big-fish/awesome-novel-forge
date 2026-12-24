"""跨模块子进程辅助：只做身份明确的进程树终止，不按进程名批量清理。"""

from __future__ import annotations

import os
import subprocess
from typing import Any


def terminate_process_tree(process: Any, *, timeout: float = 8.0) -> None:
    """终止指定 Popen 及其子进程；只用于本程序自己启动且已核对身份的进程。

    平台发布器的实时浏览器任务有更严格的 checkpoint/unknown 规则，不使用本函数。
    """

    if process is None or process.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            pass
    if process.poll() is None:
        try:
            process.kill()
        except OSError:
            pass
