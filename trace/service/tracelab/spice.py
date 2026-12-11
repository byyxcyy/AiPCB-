"""ngspice 子进程通路：定位二进制、批处理运行、解析 ASCII rawfile。

三条约定（与项目其它部分一致）：

1. **只走批处理**（``ngspice -b``），不依赖 X11/显示，可在服务器/CI 里跑；
2. **rawfile 用 ASCII**（deck 里 ``set filetype=ascii``），不解析二进制格式，
   也不依赖版本相关的文本表格排版；
3. **失败必须报错**：找不到 ngspice、返回码非 0、输出里出现 ``Error``、
   或 rawfile 缺失，都抛异常并带 stderr 摘要——绝不返回空曲线冒充"一致"。

ngspice 的获取：优先环境变量 ``TRACE_NGSPICE`` / ``NGSPICE``，
其次 PATH，最后是本仓库自带的 ``.tools/ngspice/usr/bin/ngspice``
（由 ``tools/fetch_ngspice.sh`` 解包 deb 得到，不需要 root）。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from .exe import argv as _argv, variants as _exe_variants


class SpiceError(RuntimeError):
    """ngspice 运行失败（deck 错误、超时、输出不可解析）。"""


class SpiceMissing(SpiceError):
    """未找到 ngspice 可执行文件。"""


def repo_root() -> Path:
    """仓库根目录（service/tracelab/spice.py → trace/）。"""
    return Path(__file__).resolve().parents[2]


def bundled_binary() -> Path:
    return repo_root() / ".tools" / "ngspice" / "usr" / "bin" / "ngspice"


def find_ngspice() -> tuple[Path, str] | None:
    """返回 (路径, 来源)；找不到返回 None。来源用于报告与 doctor。

    省略扩展名的候选按 ``PATHEXT`` 展开（Windows 上是 ``ngspice.exe``）；
    POSIX 上原样检查，行为与改造前一致。
    """
    for env in ("TRACE_NGSPICE", "EDA_DESIGN_NGSPICE", "NGSPICE"):
        raw = os.environ.get(env)
        if raw:
            for cand in _exe_variants(Path(raw).expanduser()):
                if cand.is_file() and os.access(cand, os.X_OK):
                    return cand, f"环境变量 {env}"
    found = shutil.which("ngspice")
    if found:
        return Path(found), "PATH"
    for cand in _exe_variants(bundled_binary()):
        if cand.is_file() and os.access(cand, os.X_OK):
            return cand, "仓库自带 .tools（tools/fetch_ngspice.sh 解包）"
    return None


def version_of(binary: Path) -> str:
    """解析 ``ngspice-47`` 这类版本串；失败返回 'unknown'。"""
    try:
        proc = subprocess.run(_argv(binary, ["--version"]), capture_output=True,
                              text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    m = re.search(r"ngspice-(\d+(?:\.\d+)?)", proc.stdout + proc.stderr)
    return f"ngspice-{m.group(1)}" if m else "unknown"


@dataclass
class RunResult:
    returncode: int
    stdout: str
    stderr: str
    seconds: float
    deck_path: Path

    def summary(self) -> str:
        text = (self.stdout + "\n" + self.stderr).strip()
        return text[-1500:]


def run_deck(deck: str, workdir: Path, name: str = "deck.cir",
             timeout: float = 60.0) -> RunResult:
    """把 deck 写到 ``workdir/name`` 并用 ngspice 批处理运行。

    ``HOME`` 指向 workdir，避免读到用户 ``~/.spiceinit`` 导致结果不可复现。
    """
    hit = find_ngspice()
    if hit is None:
        raise SpiceMissing(
            "未找到 ngspice。三种办法：\n"
            "  1) 运行 tools/fetch_ngspice.sh（解包 deb 到 .tools/，不需要 root）\n"
            "  2) 安装系统包：sudo apt install ngspice\n"
            "  3) 设置 TRACE_NGSPICE=/path/to/ngspice")
    binary, _ = hit

    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    deck_path = workdir / name
    deck_path.write_text(deck, encoding="utf-8")

    env = os.environ.copy()
    env["HOME"] = str(workdir)          # 隔离 ~/.spiceinit
    env.pop("SPICE_LIB_DIR", None)
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            _argv(binary, ["-b", deck_path.name]),
            cwd=str(workdir), capture_output=True, text=True,
            timeout=timeout, env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise SpiceError(f"ngspice 超时（>{timeout:g}s）：{deck_path}") from exc
    except OSError as exc:
        raise SpiceError(f"ngspice 无法执行：{binary}: {exc}") from exc
    dt = time.monotonic() - t0

    out = proc.stdout or ""
    err = proc.stderr or ""
    if proc.returncode != 0:
        raise SpiceError(
            f"ngspice 返回码 {proc.returncode}：{deck_path}\n{_tail(out + err)}")
    if re.search(r"(?m)^\s*(Error|Fatal)\b", out + err):
        raise SpiceError(f"ngspice 报错：{deck_path}\n{_tail(out + err)}")
    return RunResult(proc.returncode, out, err, dt, deck_path)


def _tail(text: str, n: int = 1200) -> str:
    text = text.strip()
    return text[-n:] if len(text) > n else text


# --------------------------------------------------------------------------
# ASCII rawfile
# --------------------------------------------------------------------------

@dataclass
class RawPlot:
    """一个 ngspice 分析结果（ASCII rawfile）。"""

    plotname: str
    flags: list[str]
    names: list[str]                 # 变量名，按 rawfile 顺序
    data: dict[str, list] = field(default_factory=dict)   # 名 → 列（float 或 complex）

    @property
    def is_complex(self) -> bool:
        return "complex" in self.flags

    def get(self, name: str) -> list:
        """大小写不敏感取列（ngspice 的 i(Vin) 可能写成 i(vin)）。"""
        if name in self.data:
            return self.data[name]
        low = name.lower()
        for key, col in self.data.items():
            if key.lower() == low:
                return col
        raise KeyError(f"{self.plotname} 中没有变量 {name!r}；有: {', '.join(self.names)}")

    @property
    def scale_name(self) -> str:
        return self.names[0]

    @property
    def scale(self) -> list:
        return self.data[self.names[0]]

    def real(self, name: str) -> list[float]:
        """取实部列（AC 的 frequency/时间轴也带 complex 标记）。"""
        return [float(v.real) if isinstance(v, complex) else float(v)
                for v in self.get(name)]


def _parse_value(token: str, complex_: bool):
    if complex_:
        re_, im = token.split(",")
        return complex(float(re_), float(im))
    return float(token)


def parse_raw(text: str) -> RawPlot:
    """解析 ngspice ASCII rawfile。

    格式::

        Title: ...
        Plotname: AC Analysis
        Flags: complex
        No. Variables: 2
        No. Points: 41
        Variables:
        \t0\tfrequency\tfrequency grid=3
        \t1\tv(out)\tvoltage
        Values:
         0\t1.0e+01,0.0
        \t9.95e-01,-9.96e-03

        1\t...
    """
    lines = text.splitlines()
    header: dict[str, str] = {}
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("Variables:"):
            i += 1
            break
        if ":" in line:
            k, v = line.split(":", 1)
            header[k.strip()] = v.strip()
        i += 1
    else:
        raise SpiceError("rawfile 缺 Variables 段（不是 ASCII raw？）")

    names: list[str] = []
    while i < len(lines) and not lines[i].startswith("Values:"):
        parts = lines[i].split()
        if len(parts) >= 2:
            names.append(parts[1])
        i += 1
    if i >= len(lines):
        raise SpiceError("rawfile 缺 Values 段")
    if not names:
        raise SpiceError("rawfile 变量表为空")

    complex_ = "complex" in header.get("Flags", "").split()
    nvars = int(header.get("No. Variables", len(names)))
    if nvars != len(names):
        # 变量表按行解析，数量对不上说明格式变了；宁可直接失败
        raise SpiceError(f"rawfile 变量数不一致：header={nvars}, 解析={len(names)}")

    rows = [ln for ln in lines[i + 1:] if ln.strip()]
    if len(rows) % nvars:
        raise SpiceError(f"rawfile 数值行数 {len(rows)} 不是变量数 {nvars} 的整数倍")

    data: dict[str, list] = {n: [] for n in names}
    for start in range(0, len(rows), nvars):
        chunk = rows[start:start + nvars]
        for k, line in enumerate(chunk):
            token = line.split()[-1]          # 首行是 " 0<tab>值"，其余只有值
            data[names[k]].append(_parse_value(token, complex_))

    return RawPlot(plotname=header.get("Plotname", ""),
                   flags=header.get("Flags", "").split(),
                   names=names, data=data)


def parse_raw_file(path: Path) -> RawPlot:
    return parse_raw(Path(path).read_text(encoding="utf-8", errors="replace"))
