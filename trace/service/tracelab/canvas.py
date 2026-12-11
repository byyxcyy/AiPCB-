"""easyeda CLI 的薄封装（阶段 3 的执行层通道）。

职责只有三件：调命令、解析 JSON 信封、拒绝「看起来成功」。不做任何设计判断。

两条硬规则落在这里：

1. **回读必须确认读的是哪一页**。连接器在切页/切窗口时会返回上一页的快照，
   于是 ``sch read`` 看起来成功、内容却是别的页面。``read_page`` 校验
   ``context.documentUuid``，不一致就重试一次，仍不一致直接报错——
   不把别的页面当成自己的板子。
2. **工具不可用不等于通过**。找不到 easyeda、daemon 没起、返回码非 0、
   ``ok:false``，一律抛 :class:`CanvasUnavailable`，由 CLI 映射成退出码 3。
3. **路径解析只有一处**（:func:`resolve_easyeda`）：``EASYEDA_BIN`` → ``PATH`` →
   ``~/.local/bin`` → ``/usr/local/bin`` → ``~/bin``。``doctor`` 复用它，
   不再自己写一份；显式配置错了就报错，不静默回退到另一个二进制。

平台差异（v0.16 第 5 步：Windows 入口）交给 :mod:`tracelab.exe`：省略扩展名的
候选按 ``PATHEXT`` 展开（``easyeda`` → ``easyeda.cmd``），``.cmd`` / ``.bat``
经 ``cmd /c`` 调用——这两件在 POSIX 上是空操作，在 Windows 上不做就是"装了跑不起来"。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from .exe import argv as _argv, variants as _exe_variants

# 单条命令的上限；放置/连线是交互式操作，比纯读慢
DEFAULT_TIMEOUT = 120.0


class CanvasMissing(RuntimeError):
    """easyeda CLI 不存在（画布读写的前提）。

    ``configured`` 区分两种缺失：**没装**（去装）与**显式配置错了**
    （``EASYEDA_BIN`` 指向不可执行的文件）。后者是配置错误，不能当"未安装"放行。
    """

    def __init__(self, message: str, *, configured: bool = False):
        super().__init__(message)
        self.configured = configured


class CanvasUnavailable(RuntimeError):
    """daemon 连不上 / 命令失败 / 返回 ok:false。"""


class StaleRead(RuntimeError):
    """回读拿到的不是目标页面（连接器切换未完成）。"""


def _candidates() -> list[tuple[Path, str]]:
    """兜底查找位置。单独抽成函数，测试才能在不碰真实 home 的前提下验第四条。"""
    return [(Path.home() / ".local/bin/easyeda", "~/.local/bin"),
            (Path("/usr/local/bin/easyeda"), "/usr/local/bin"),
            (Path.home() / "bin/easyeda", "~/bin")]


def resolve_easyeda() -> tuple[str, str]:
    """找 easyeda CLI，返回 (路径, 来源)。

    顺序：``EASYEDA_BIN`` → ``PATH`` → ``~/.local/bin`` → ``/usr/local/bin`` → ``~/bin``。
    解析只在这里做一份（``cmd_doctor`` 复用它），来源一并返回——
    doctor 要回答「命中的是哪一级」，就不能只回一个路径。

    ``EASYEDA_BIN`` 显式给了却不可执行时**报错而不回退**：它是写入口，
    "跑了但用了另一个二进制"比"找不到"更难发现（与静默 1.0 同一类问题）。
    只补扩展名（``.../easyeda`` → ``.../easyeda.cmd``）不算"回退"：那是同一个
    程序名在 Windows 上的实际文件名，不换程序。
    """
    raw = os.environ.get("EASYEDA_BIN")
    if raw:
        p = Path(raw).expanduser()
        for cand in _exe_variants(p):
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand), "环境变量 EASYEDA_BIN"
        raise CanvasMissing(
            f"EASYEDA_BIN={raw} 不是可执行文件：显式配置错了不会静默回退"
            "（修正它，或 unset 让 PATH 决定）", configured=True)
    hit = shutil.which("easyeda")
    if hit:
        return hit, "PATH"
    for cand, source in _candidates():
        for variant in _exe_variants(cand):
            if variant.is_file() and os.access(variant, os.X_OK):
                return str(variant), source
    raise CanvasMissing(
        "未找到 easyeda CLI（画布读写需要）。安装 easyeda-agent 后重试；"
        "本命令不会在缺失时假装对账通过")


def binary() -> str:
    """easyeda CLI 路径（``run_easyeda`` 用）；来源信息见 :func:`resolve_easyeda`。"""
    return resolve_easyeda()[0]


def cli_version(exe: str, *, timeout: float = 10.0) -> str | None:
    """``easyeda --version`` 的首行（如 ``easyeda-agent v1.25.2``）；失败返回 None。"""
    try:
        proc = subprocess.run(_argv(exe, ["--version"]), capture_output=True, text=True,
                              timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    lines = (proc.stdout or proc.stderr).strip().splitlines()
    return lines[0].strip() if lines else None


def run_easyeda(args: list[str], *, timeout: float = DEFAULT_TIMEOUT) -> tuple[int, str, str]:
    """执行一条 easyeda 命令。单独抽出，便于测试注入假输出。

    命令行由 :func:`tracelab.exe.argv` 构造：Windows 上的 ``easyeda.cmd``
    必须经 ``cmd /c``（直接 CreateProcess 会 ``WinError 193``）。
    """
    exe = binary()
    try:
        proc = subprocess.run(_argv(exe, args), capture_output=True, text=True,
                              timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise CanvasUnavailable(f"easyeda {' '.join(args)} 超时（{timeout:g}s）") from exc
    return proc.returncode, proc.stdout, proc.stderr


def _envelope(args: list[str], *, timeout: float = DEFAULT_TIMEOUT) -> dict:
    """跑命令并返回 JSON 信封；非 0 退出或 ok:false 都抛错。"""
    code, out, err = run_easyeda(args, timeout=timeout)
    text = out.strip()
    if not text:
        raise CanvasUnavailable(
            f"easyeda {' '.join(args)} 无输出（exit={code}）：{err.strip()[:400]}")
    # 连接器在 degraded 时会把警告行打到 stdout，JSON 前面多一行；
    # 从第一个 { 开始解码，并允许后面跟人读的行（daemon health 就是这样）。
    start = text.find("{")
    if start < 0:
        raise CanvasUnavailable(
            f"easyeda {' '.join(args)} 输出不是 JSON：{text[:300]}")
    try:
        payload, _ = json.JSONDecoder().raw_decode(text[start:])
    except json.JSONDecodeError as exc:
        raise CanvasUnavailable(
            f"easyeda {' '.join(args)} 输出不是 JSON：{text[:300]}") from exc
    if code != 0 or not payload.get("ok", False):
        msg = ((payload.get("error") or {}).get("message")
               or f"exit={code} {err.strip()[:300]}")
        raise CanvasUnavailable(f"easyeda {' '.join(args)} 失败：{msg}")
    return payload


def _no_daemon(reason: str) -> dict:
    return {"ok": False, "windows": 0, "connector_version": None,
            "easyeda_version": None, "reason": reason}


def daemon_status() -> dict:
    """daemon 状态：``ok`` / ``windows`` / 版本 / ``reason``。

    只看"进程在"不够——没有窗口连接就落不了图。``daemon health`` 不是纯 JSON 信封
    （JSON 后面还跟人读的 ✓ 行），所以取第一段 JSON；窗口列表在不同版本里挂在
    ``found.windows`` 或 ``found.raw.windows`` 下。
    """
    try:
        code, out, _ = run_easyeda(["daemon", "health"], timeout=20)
    except CanvasMissing:
        raise
    except CanvasUnavailable as exc:
        return _no_daemon(str(exc))
    if code != 0:
        return _no_daemon(f"daemon health 退出码 {code}")
    start = out.find("{")
    if start < 0:
        return _no_daemon("daemon health 输出不是 JSON（daemon 未启动？）")
    try:
        payload, _ = json.JSONDecoder().raw_decode(out[start:])
    except json.JSONDecodeError:
        return _no_daemon("daemon health 输出不是 JSON（daemon 未启动？）")
    found = payload.get("found") or {}
    if not found:
        return _no_daemon("daemon 未找到（未启动或端口不在 60832–60841）")
    windows = found.get("windows") or (found.get("raw") or {}).get("windows") or []
    first = windows[0] if windows else {}
    return {"ok": bool(windows), "windows": len(windows),
            "connector_version": first.get("connectorVersion"),
            "easyeda_version": first.get("easyedaVersion"),
            "reason": None if windows else "daemon 在跑，但没有已连接的 EDA 窗口"}


def daemon_ok() -> bool:
    """daemon 在跑，且至少有一个已连接的 EDA 窗口。"""
    return daemon_status()["ok"]


def resolve_page(page: str) -> str:
    """页名或 uuid → uuid。落图/对账都要求显式页面，不接受「当前页」。"""
    if not page:
        raise CanvasUnavailable("未指定页面：落图必须写明 --page <页名|uuid>")
    payload = _envelope(["sch", "pages"], timeout=60)
    pages = (payload.get("result") or {}).get("pages") or []
    for p in pages:
        if page in (p.get("uuid"), p.get("name")):
            return p["uuid"]
    raise CanvasUnavailable(
        f"找不到原理图页 {page!r}（现有: "
        + "、".join(f"{p['name']}({p['uuid']})" for p in pages) + "）")


def used_designators() -> set[str]:
    """项目里已占用的位号（跨页）。用于落图前避让，避免位号被平台改名。

    不能只用 ``sch list --all-pages``：目标宿主上未打开的页只返回浅数据
    （实测 P1/POWER_LED 的器件被漏掉，于是 R1/C1/U1 被当成"空闲"，
    平台在保存时把它们改成 R5/C4/U2）。这里逐页 ``--page`` 读，宁可慢几秒。
    """
    payload = _envelope(["sch", "pages"], timeout=60)
    pages = (payload.get("result") or {}).get("pages") or []
    used: set[str] = set()
    for page in pages:
        data = _envelope(["sch", "list", "--page", page["uuid"]], timeout=90)
        for c in (data.get("result") or {}).get("components") or []:
            if c.get("componentType") == "part" and c.get("designator"):
                used.add(c["designator"])
    return used


def resolve_devices(lcsc: list[str]) -> dict[str, dict]:
    """LCSC → 器件库身份（libraryUuid + uuid + 库里的值写法）。"""
    want = [c for c in dict.fromkeys(lcsc) if c]
    if not want:
        return {}
    args = ["lib", "by-lcsc"]
    for c in want:
        args += ["--lcsc", c]
    payload = _envelope(args, timeout=60)
    res = payload.get("result") or {}
    out = {c["lcsc"]: c for c in res.get("components") or []}
    missing = [c for c in want if c not in out]
    if missing:
        raise CanvasUnavailable(
            "器件库解析失败：" + "、".join(missing) + "（库里找不到，不能落图）")
    return out


def read_page(page: str, *, attempts: int = 2) -> dict:
    """回读一页：components（含引脚网络）+ 文档校验。"""
    last_doc = None
    for _ in range(attempts):
        payload = _envelope(["sch", "read", "--no-check", "--doc", page], timeout=90)
        doc = (payload.get("context") or {}).get("documentUuid")
        last_doc = doc
        if doc == page:
            return payload
    raise StaleRead(
        f"回读到的不是目标页面：期望 {page}，实际 {last_doc}。"
        "连接器可能还在切换页面；本命令不会把别的页当成自己的板子")


def check(page: str) -> dict:
    """``sch check --json``：官方制造网表 + 几何规则的重算结果。

    电气类计数（悬空/几何-网表不一致/多网线/交叉/压脚）是硬判据；
    版式类（marker-overlap / titleblock）只报告，不冒充「电气正确」。
    """
    payload = _envelope(["sch", "check", "--json", "--doc", page], timeout=90)
    res = payload.get("result") or {}
    return {
        "passed": bool(res.get("passed")),
        "summary": res.get("summary") or {},
        "findings": res.get("findings") or [],
    }


def clear_page(page: str) -> dict:
    """清空一页（只用于"我们刚落完的那一页"的确定性重落，不碰别人的图）。

    destagger 在旧几何上曾出现过"回滚没恢复干净"（2026-12-11 实测），
    所以调用方要在版式整理后复核电气；坏了就清页 + 按同一份 playbook 重落——
    位号固定在 playbook 里，重落不会换名。
    """
    payload = _envelope(["sch", "clear", "--doc", page], timeout=120)
    return payload.get("result") or {}


def destagger(page: str, *, rounds: int = 6, max_attempts: int = 3,
              max_moves: int = 1, timeout: float = 420.0) -> dict:
    """落图后收拾版式：``sch destagger --apply``（v0.17 欠账批）。

    为什么由工具链做而不是让用户手跑：13 个标记挤在 7 脚符号旁，
    首轮落图必然有 marker-overlap；destagger 会换方向/桩长并逐轮用
    ``sch check`` 复验，电气项一恶化就整批回滚。它不动器件、不断网，
    只搬标记——所以放在 ``--apply`` 之后、回读对账之前。

    返回结构化结果（``overlapsBefore`` / ``overlapsAfter`` / ``converged`` /
    ``rolledBack`` / ``rounds``）。命令本身失败不是"落图失败"：
    调用方把错误写进报告，电气对账照常进行。
    """
    args = ["sch", "destagger", "--apply", "--json",
            "--max-rounds", str(rounds),
            "--max-attempts", str(max_attempts),
            "--max-moves", str(max_moves),
            "--doc", page]
    code, out, err = run_easyeda(args, timeout=timeout)
    text = out.strip()
    if not text:
        raise CanvasUnavailable(
            f"sch destagger 无输出（exit={code}）：{err.strip()[:300]}")
    start = text.find("{")
    if start < 0:
        raise CanvasUnavailable(f"sch destagger 输出不是 JSON：{text[:300]}")
    try:
        result, _ = json.JSONDecoder().raw_decode(text[start:])
    except json.JSONDecodeError as exc:
        raise CanvasUnavailable(f"sch destagger 输出不是 JSON：{text[:300]}") from exc
    if code != 0 and "overlapsAfter" not in result:
        raise CanvasUnavailable(
            f"sch destagger 失败（exit={code}）：{err.strip()[:300]}")
    return result


def connectivity(page: str) -> dict:
    """``sch connectivity --page``：与布局无关的连接 IR（官方读路径）。

    平台自带的 ``sch netlist --type spice`` 在本机实测返回 no file（连接器把
    ``schematic.export.netlist`` 标记为 degraded），所以 deck 生成改走这条：
    连接来自官方 connectivity，元件值来自器件的 Value 属性。
    """
    # 注意：connectivity 直接返回 IR 本體，不是 {ok,result} 信封（实测）。
    code, out, err = run_easyeda(["sch", "connectivity", "--page", page], timeout=90)
    text = out.strip()
    if not text:
        raise CanvasUnavailable(
            f"sch connectivity 无输出（exit={code}）：{err.strip()[:300]}")
    start = text.find("{")
    if start < 0:
        raise CanvasUnavailable(f"sch connectivity 输出不是 JSON：{text[:300]}")
    try:
        result, _ = json.JSONDecoder().raw_decode(text[start:])
    except json.JSONDecodeError as exc:
        raise CanvasUnavailable(f"sch connectivity 输出不是 JSON：{text[:300]}") from exc
    if code != 0:
        raise CanvasUnavailable(
            f"sch connectivity 失败（exit={code}）：{err.strip()[:300]}")
    if not result.get("components"):
        raise CanvasUnavailable(f"页面 {page} 的 connectivity 为空（读错页或还没放置器件）")
    return result


def spice_netlist_export() -> tuple[bool, str]:
    """探测 ``sch netlist --type spice`` 是否真的可用。

    返回 (可用, 原因)。不可用时**不是**异常——调用方据此走 connectivity 路径，
    并把"平台导出不可用"写进报告，而不是假装已接上。
    """
    try:
        payload = _envelope(["sch", "netlist", "--type", "spice"], timeout=90)
    except CanvasUnavailable as exc:
        return False, str(exc)
    art = payload.get("result") or {}
    if art.get("artifactPath"):
        return True, str(art["artifactPath"])
    return False, "导出返回 ok 但没有 artifactPath"


def components_with_values(page: str) -> dict[str, dict]:
    """拿每个器件的库值（Value）——``sch read`` 不含它。"""
    payload = _envelope(["call", "schematic.components.list", "--doc", page], timeout=90)
    comps = (payload.get("result") or {}).get("components") or []
    out: dict[str, dict] = {}
    for c in comps:
        if c.get("componentType") != "part":
            continue
        ref = c.get("designator")
        if not ref:
            continue
        out[ref] = {
            "lcsc": c.get("supplierId"),
            "mpn": c.get("manufacturerId"),
            "value": (c.get("otherProperty") or {}).get("Value"),
            "footprint": ((c.get("footprint") or {}).get("name")),
            "x": c.get("x"), "y": c.get("y"),
        }
    return out


def apply_playbook(path: str | Path, *, page: str | None = None,
                   yes: bool = True, timeout: float = 600.0) -> dict:
    args = ["sch", "apply", str(path), "--json"]
    if page:
        args += ["--doc", page]
    if yes:
        args += ["--yes"]
    payload = _envelope(args, timeout=timeout)
    return payload.get("result") or payload
