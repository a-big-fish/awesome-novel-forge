"""在生成前为每本新书建立可自定义的工作目录。

只允许在一个已存在的绝对父目录下创建一个自己拥有的直接子文件夹；不递归建父目录，
不接管非空文件夹，不跟随符号链接，避免把已有内容误当新书工作区。
"""

from __future__ import annotations

import re
import subprocess
import sys
import os
from pathlib import Path

from .errors import ValidationError

_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"{p}{i}" for p in ("COM", "LPT") for i in range(1, 10)}


def validate_folder_name(name: str) -> str:
    value = (name or "").strip()
    if not value or len(value) > 80:
        raise ValidationError("新书文件夹名不能为空且最多 80 个字符")
    if value in {".", ".."} or value.endswith((" ", ".")):
        raise ValidationError("新书文件夹名不能是 .、.. 或以空格/句点结尾")
    if re.search(r'[<>:"/\\|?*\x00-\x1f]', value):
        raise ValidationError('新书文件夹名不能包含 < > : " / \\ | ? * 或控制字符')
    if value.split(".")[0].upper() in _WINDOWS_RESERVED:
        raise ValidationError("新书文件夹名不能使用 Windows 保留设备名")
    return value


def create_workspace(parent_directory: str, folder_name: str) -> dict[str, object]:
    parent_raw = (parent_directory or "").strip()
    if not parent_raw or not Path(parent_raw).expanduser().is_absolute():
        raise ValidationError("请填写已存在父目录的绝对路径")
    parent = Path(parent_raw).expanduser().resolve()
    if not parent.is_dir():
        raise ValidationError("存放位置的父目录必须已存在且是文件夹")
    folder = validate_folder_name(folder_name)
    candidate = parent / folder
    if candidate.is_symlink():
        raise ValidationError("工作目录不能是符号链接")
    created = False
    if not candidate.exists():
        try:
            candidate.mkdir()
            created = True
        except OSError as exc:
            raise ValidationError(f"无法创建工作目录：{exc.strerror or exc}") from exc
    elif not candidate.is_dir():
        raise ValidationError("同名位置已存在但不是文件夹")
    elif any(candidate.iterdir()):
        raise ValidationError("目标文件夹已存在且非空；请换一个新文件夹名，避免混入已有内容")
    resolved = candidate.resolve()
    if resolved.parent != parent:
        raise ValidationError("工作目录未落在所选父目录中，已拒绝")
    return {
        "parent_directory": str(parent),
        "folder_name": folder,
        "directory": str(resolved),
        "created": created,
    }


def pick_local_directory(initial_directory: str = "") -> dict[str, object]:
    """在本机桌面弹出系统文件夹选择框；必须由用户在对话框中确认。"""
    code = (
        "import sys,tkinter as tk\n"
        "from tkinter import filedialog\n"
        "root=tk.Tk(); root.withdraw(); root.attributes('-topmost', True); root.update()\n"
        "initial=sys.argv[1] if len(sys.argv)>1 else ''\n"
        "path=filedialog.askdirectory(initialdir=initial or None, mustexist=True, title='选择书本存放位置（父目录）', parent=root)\n"
        "root.destroy(); print(path or '')\n"
    )
    try:
        kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        result = subprocess.run([sys.executable, "-c", code, initial_directory], capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=300, **kwargs)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValidationError("无法打开本地文件夹选择器；请直接粘贴绝对路径") from exc
    if result.returncode != 0:
        raise ValidationError("本地文件夹选择器未正常打开或已取消；请直接粘贴绝对路径")
    path = result.stdout.strip().splitlines()[-1] if result.stdout.strip() else ""
    if not path:
        return {"cancelled": True, "directory": None}
    resolved = Path(path).expanduser().resolve()
    if not resolved.is_dir():
        raise ValidationError("选择的不是有效文件夹")
    return {"cancelled": False, "directory": str(resolved)}
