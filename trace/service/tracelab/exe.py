"""可执行文件的平台差异：PATHEXT 展开 + ``.cmd`` / ``.bat`` 包装。

为什么单独成一个模块：Windows 上有两件 POSIX 上不存在的事，写进各自的
调用点迟早会变成"只有一处记得改"。

1. **省略扩展名的路径要按 PATHEXT 展开**。``easyeda`` 在 Windows 上通常是
   ``easyeda.cmd`` / ``easyeda.exe``，而 ``Path.is_file()`` 不做 PATHEXT 展开——
   于是"装了却报未安装"。
2. **``.cmd`` / ``.bat`` 不能直接交给 CreateProcess**（会 ``WinError 193``），
   必须经 ``cmd /c`` 包一层——于是"找到了却跑不起来"。

两条都吃 ``windows`` 参数而不是直接读 ``os.name``：本机没有 Windows，
测试要在 Linux 上验 Windows 分支（12 §2 第 5 步：没有机器只做审阅级验收）。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Sequence

# cmd.exe 的默认 PATHEXT；环境变量缺失时用它，不猜别的扩展名
DEFAULT_PATHEXT = ".COM;.EXE;.BAT;.CMD"

# 必须经 cmd.exe 解释的扩展名（CreateProcess 不能直接执行批处理）
BATCH_SUFFIXES = (".cmd", ".bat")


def _is_windows(windows: bool | None) -> bool:
    return os.name == "nt" if windows is None else windows


def variants(path: str | Path, *, pathext: str | None = None,
             windows: bool | None = None) -> list[Path]:
    """候选路径的扩展名展开。

    有扩展名、或不在 Windows 上时原样返回 ``[path]``——POSIX 不按 PATHEXT
    补扩展名，补了反而会去找 ``easyeda.exe`` 这种不存在的名字。

    返回顺序是"先原样、再按 PATHEXT 的声明顺序"：显式写了扩展名的调用方
    行为不变，只有省略扩展名时才会多试几个。
    """
    p = Path(path)
    if p.suffix or not _is_windows(windows):
        return [p]
    if pathext is None:
        pathext = os.environ.get("PATHEXT") or DEFAULT_PATHEXT
    out = [p]
    for raw in pathext.split(";"):
        raw = raw.strip()
        if not raw:
            continue
        ext = raw if raw.startswith(".") else "." + raw
        cand = p.with_name(p.name + ext)
        if cand not in out:
            out.append(cand)
    return out


def argv(exe: str | Path, args: Sequence[str],
         *, windows: bool | None = None) -> list[str]:
    """交给 :func:`subprocess.run` 的命令行。

    Windows 上的 ``.cmd`` / ``.bat`` 前面插入 ``cmd /c``；``.exe`` 与 POSIX
    的可执行文件保持原样（多套一层 shell 会让引号与退出码都变味）。
    """
    rest = [str(a) for a in args]
    if _is_windows(windows) and Path(exe).suffix.lower() in BATCH_SUFFIXES:
        return ["cmd", "/c", str(exe), *rest]
    return [str(exe), *rest]
