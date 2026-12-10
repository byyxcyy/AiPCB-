"""easyeda CLI 的薄封装（阶段 3 的执行层通道）。

职责只有三件：调命令、解析 JSON 信封、拒绝「看起来成功」。不做任何设计判断。

两条硬规则落在这里：

1. **回读必须确认读的是哪一页**。连接器在切页/切窗口时会返回上一页的快照，
   于是 ``sch read`` 看起来成功、内容却是别的页面。``read_page`` 校验
   ``context.documentUuid``，不一致就重试一次，仍不一致直接报错——
   不把别的页面当成自己的板子。
2. **工具不可用不等于通过**。找不到 easyeda、daemon 没起、返回码非 0、
   ``ok:false``，一律抛 :class:`CanvasUnavailable`，由 CLI 映射成退出码 3。
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

# 单条命令的上限；放置/连线是交互式操作，比纯读慢
DEFAULT_TIMEOUT = 120.0


class CanvasMissing(RuntimeError):
    """easyeda CLI 不存在（画布读写的前提）。"""


class CanvasUnavailable(RuntimeError):
    """daemon 连不上 / 命令失败 / 返回 ok:false。"""


class StaleRead(RuntimeError):
    """回读拿到的不是目标页面（连接器切换未完成）。"""


def binary() -> str:
    """找 easyeda CLI：PATH 优先，其次 ~/.local/bin。"""
    hit = shutil.which("easyeda")
    if hit:
        return hit
    for cand in (Path.home() / ".local/bin/easyeda",
                 Path("/usr/local/bin/easyeda"),
                 Path.home() / "bin/easyeda"):
        if cand.exists():
            return str(cand)
    raise CanvasMissing(
        "未找到 easyeda CLI（画布读写需要）。安装 easyeda-agent 后重试；"
        "本命令不会在缺失时假装对账通过")


def run_easyeda(args: list[str], *, timeout: float = DEFAULT_TIMEOUT) -> tuple[int, str, str]:
    """执行一条 easyeda 命令。单独抽出，便于测试注入假输出。"""
    exe = binary()
    try:
        proc = subprocess.run([exe, *args], capture_output=True, text=True,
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


def daemon_ok() -> bool:
    """daemon 在跑，且至少有一个已连接的 EDA 窗口。

    ``daemon health`` 不是纯 JSON 信封（JSON 后面还跟人读的 ✓ 行），
    所以这里单独解析：取第一段 JSON，看 ``found.windows`` 是否非空。
    只看"进程在"不够——没有窗口连接就落不了图。
    """
    try:
        code, out, _ = run_easyeda(["daemon", "health"], timeout=20)
    except CanvasMissing:
        raise
    except CanvasUnavailable:
        return False
    if code != 0:
        return False
    start = out.find("{")
    if start < 0:
        return False
    try:
        payload, _ = json.JSONDecoder().raw_decode(out[start:])
    except json.JSONDecodeError:
        return False
    found = payload.get("found") or {}
    if not found:
        return False
    # 窗口列表在不同版本里挂在 found.windows 或 found.raw.windows 下
    windows = found.get("windows") or (found.get("raw") or {}).get("windows") or []
    return bool(windows)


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
