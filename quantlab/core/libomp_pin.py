"""macOS 上把 LightGBM 的 libomp 收到 torch 自带的那一份。

LightGBM wheel 的 rpath 指向 Homebrew / MacPorts 的 libomp，torch 在自己的 lib
目录里再带一份。两份 OpenMP 进同一进程，会在 LoadModelFromString 里 SIGSEGV。
KMP_DUPLICATE_LIB_OK 只是不 abort，挡不住第二次初始化。

改的是 site-packages 里的 dylib，所以一次改完，之后同一个 venv 里的进程都生效。
重装 LightGBM 会把 rpath 装回去，下次启动再改一次。
"""

from __future__ import annotations

import os
import subprocess
import sys
from typing import List, Sequence, Tuple

STALE_LIBOMP_RPATHS = (
    "/opt/homebrew/opt/libomp/lib",
    "/opt/local/lib/libomp",
)


def rpaths_from_otool(text: str) -> List[str]:
    paths: List[str] = []
    pending = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("cmd LC_RPATH"):
            pending = True
            continue
        if not pending:
            continue
        if line.startswith("path "):
            body = line[len("path ") :]
            path = body.rsplit(" (offset", 1)[0].strip()
            if path:
                paths.append(path)
            pending = False
        elif line.startswith("cmd "):
            pending = False
    return paths


def plan_libomp_rpath(rpaths: Sequence[str], torch_lib: str) -> Tuple[bool, List[str]]:
    """返回 (是否要加上 torch 的 lib 目录, 要删掉的旧 rpath)。没有旧路径则什么都不做。"""
    stale = [path for path in rpaths if path in STALE_LIBOMP_RPATHS]
    if not stale:
        return False, []
    return torch_lib not in rpaths, stale


def pin_lightgbm_libomp(root: str) -> None:
    if sys.platform != "darwin":
        return
    venv_lib = os.path.join(root, ".venv", "lib")
    if not os.path.isdir(venv_lib):
        return
    for name in sorted(os.listdir(venv_lib)):
        if not name.startswith("python"):
            continue
        base = os.path.join(venv_lib, name, "site-packages")
        dylib = os.path.join(base, "lightgbm", "lib", "lib_lightgbm.dylib")
        torch_lib = os.path.join(base, "torch", "lib")
        if os.path.isfile(dylib) and os.path.isfile(os.path.join(torch_lib, "libomp.dylib")):
            _retarget(dylib, torch_lib)


def _retarget(dylib: str, torch_lib: str) -> None:
    try:
        info = subprocess.check_output(["otool", "-l", dylib], text=True, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError):
        return
    add, delete = plan_libomp_rpath(rpaths_from_otool(info), torch_lib)
    if not add and not delete:
        return
    try:
        if add:
            subprocess.check_call(["install_name_tool", "-add_rpath", torch_lib, dylib])
        for path in delete:
            subprocess.check_call(["install_name_tool", "-delete_rpath", path, dylib])
        subprocess.check_call(["codesign", "--force", "--sign", "-", dylib])
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"libomp 没能收成一份，LightGBM 仍可能把进程打挂: {exc}", file=sys.stderr)
        return
    print(f"LightGBM libomp → {torch_lib}", file=sys.stderr)
