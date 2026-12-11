"""trace 命令行：求解 / 仿真 / 体检 / 起服务。

设计约束：CLI 只做 I/O 与编排，所有数值来自 service 里的求解器；
缺参数就报错，不猜默认值。
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

from . import (__version__, canvas, design, netlist, playbook, reconcile,
               report, simulate, spice, units, xcheck)
from .chips import ChipError, ChipTable, LdoTable
from .params import DATA_ROOT, ParamError, ParamTable, parse_tolerance
from .topologies import REGISTRY, get as get_topology
from .units import UnitError, parse


def _tol(text: str) -> float:
    """容差既接受 0.01 也接受 1%。"""
    t = text.strip()
    if t.endswith("%"):
        return float(t[:-1]) / 100.0
    v = parse(t)
    return v / 100.0 if v > 1 else v


def _rl(text: str | None) -> float:
    if text in (None, "", "inf", "INF"):
        return math.inf
    return parse(text)


def _dump(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _topology_meta(topo: str) -> dict:
    path = DATA_ROOT / "topologies" / f"{topo}.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _bind_part(table: ParamTable, lcsc: str, kind: str, role: str) -> tuple[float, dict]:
    """把 LCSC 编号换成真实值：类型必须对，值必须能解析。"""
    rec = table.require(lcsc)
    if rec.kind != kind:
        raise ParamError(f"{lcsc} 是 {rec.kind}，不能当 {kind} 用")
    try:
        value = rec.numeric_value()
    except ParamError as exc:
        raise ParamError(f"{lcsc} 无法参与求解：{exc}") from exc
    return value, rec.provenance(role)


def _resolve_tol(explicit: str | None, rec, default: float, label: str
                 ) -> tuple[float, dict]:
    """容差优先用显式值，其次参数表，最后才是默认值——并在报告里写明来源。"""
    out: dict
    if explicit is not None:
        val = _tol(explicit)
        if rec is not None and rec.tolerance_frac is not None:
            conflict = abs(val - rec.tolerance_frac) > 1e-9
            source = (f"CLI 显式 {val*100:.4g}%（覆盖参数表 {rec.lcsc} {rec.tolerance}）"
                      if conflict else
                      f"CLI 显式 {val*100:.4g}%（与参数表 {rec.lcsc} 一致）")
            out = {"display": _fmt_pct(val), "source": source,
                   "note": f"{label} 容差被 CLI 覆盖，参数表值未生效" if conflict else None}
        else:
            out = {"display": _fmt_pct(val),
                   "source": f"CLI 显式 {val*100:.4g}%（未绑定器件）", "note": None}
    elif rec is not None:
        val = rec.tolerance_frac
        if val is None:
            raise ParamError(
                f"{rec.lcsc}（{rec.mpn}）容差未知，不参与容差分析；"
                f"若确知请显式传 --tol-{label.lower()} 并说明来源")
        out = {"display": _fmt_pct(val),
               "source": f"参数表 {rec.lcsc}（{rec.tolerance}）", "note": None}
    else:
        val = default
        out = {"display": _fmt_pct(val),
               "source": "默认值（未绑定器件，非参数表）",
               "note": f"{label} 容差未追溯到具体料"}
    # 分布跟着器件走：容差是"限值"，分布是另一个假设（ADR-018）
    if rec is not None:
        dist = rec.distribution
        if dist:
            out["dist"] = ("normal（规格限 = "
                           f"{dist.get('sigmas_at_limit', 3):g}σ，截断）"
                           if dist["kind"] == "normal" else "uniform")
            out["dist_source"] = dist["source"]
    return val, out


def _resolve_dist(choice: str | None, rec) -> dict | None:
    """MC 分布：CLI 覆盖优先；否则用参数表声明；都没有 = uniform（默认口径）。"""
    if choice == "uniform":
        return {"kind": "uniform", "source": "CLI 显式指定 uniform"}
    if choice == "normal":
        return {"kind": "normal", "sigmas_at_limit": 3.0, "truncate": True,
                "source": "CLI 显式指定：规格限按 3σ、截断"}
    return rec.distribution if rec is not None else None


def _fmt_pct(v: float) -> str:
    return f"±{v*100:.4g}%"


def _fmt_vdo(v: float | None) -> str:
    return "不可评估" if v is None else f"{v:.4g}V"


def _stability_label(status: str) -> str:
    return {"pass": "✅ 落在手册 ESR 窗口内",
            "fail": "❌ 超出手册 ESR 窗口",
            "not_evaluated": "— 不可评估（缺窗口或缺 ESR 数据）"}.get(status, status)


def _disp_width(text: str) -> int:
    """终端列宽：CJK 全角算 2 列。"""
    import unicodedata
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def _doctor_check(cid: str, label: str, status: str, display: str, **raw) -> dict:
    """一条体检结果。人类输出读 ``display``，JSON 读 ``raw``——同一处生成，不双写。"""
    return {"id": cid, "label": label, "status": status, "display": display, "raw": raw}


def _probe_easyeda() -> dict:
    try:
        path, source = canvas.resolve_easyeda()
    except canvas.CanvasMissing as exc:
        return {"path": None, "source": None, "version": None,
                "reason": str(exc), "configured": bool(exc.configured)}
    return {"path": path, "source": source,
            "version": canvas.cli_version(path), "reason": None,
            "configured": False}


def _probe_daemon() -> dict:
    try:
        return canvas.daemon_status()
    except canvas.CanvasMissing as exc:
        return {"ok": False, "windows": 0, "connector_version": None,
                "easyeda_version": None, "reason": str(exc)}


def _probe_ngspice() -> dict | None:
    hit = spice.find_ngspice()
    if not hit:
        return None
    binary, source = hit
    return {"path": str(binary), "version": spice.version_of(binary), "source": source}


def doctor_checks(*, python=None, params=None, chips=None, ldos=None,
                  easyeda=None, daemon=None, ngspice=None) -> list[dict]:
    """体检项，顺序即输出顺序。

    关键字参数只为测试注入（假参数表 / 假探测结果）；默认走真实探测。
    每条都是 ``{id, label, status, display, raw}``：
    ``display`` 是**唯一**的人类可读串，``raw`` 是给 JSON 与门禁用的数值。
    """
    checks: list[dict] = []
    py = python if python is not None else {
        "version": sys.version.split()[0], "executable": sys.executable}
    checks.append(_doctor_check("python", "python", "ok", py["version"],
                                version=py["version"],
                                executable=py["executable"]))
    checks.append(_doctor_check("trace", "trace", "ok", __version__, version=__version__))
    for rel in ("topologies/rc_lpf.json", "topologies/divider.json",
                "topologies/sallen_key.json", "topologies/ldo_stability.json",
                "params/params.json", "chips/opamps.json", "chips/ldos.json"):
        p = DATA_ROOT / rel
        checks.append(_doctor_check(f"file:{rel}", rel,
                                    "ok" if p.exists() else "fail",
                                    "present" if p.exists() else "MISSING",
                                    path=str(p), present=p.exists()))
    try:
        table = params if params is not None else ParamTable()
        st = table.stats()
        checks.append(_doctor_check(
            "params-coverage", "params 容差覆盖",
            "ok" if st["known_pct"] >= 0.80 else "fail",
            f"{st['known']}/{st['count']} = {100*st['known_pct']:.0f}%（目标 ≥80%）",
            stats=st))
        au = table.audit()
        checks.append(_doctor_check(
            "params-traceability", "params 溯源",
            "ok" if not au["hard"] else "fail",
            f"来源+日期 {st['with_source']}/{st['count']}，"
            f"手册页码 {st['with_datasheet_pages']}/{st['count']}",
            hard=au["hard"], warn_count=len(au.get("warn") or [])))
        checks.append(_doctor_check(
            "params-dc-bias", "params 偏压曲线",
            "ok" if st["with_dc_bias"] >= st["capacitors"] else "warn",
            f"{st['with_dc_bias']}/{st['capacitors']} 只电容有曲线",
            with_dc_bias=st["with_dc_bias"], capacitors=st["capacitors"]))
        checks.append(_doctor_check(
            "params-esr", "params ESR 曲线",
            "ok" if st["with_esr"] >= st["capacitors"] else "warn",
            f"{st['with_esr']}/{st['capacitors']} 只电容有 ESR 曲线",
            with_esr=st["with_esr"], capacitors=st["capacitors"]))
        checks.append(_doctor_check(
            "params-distribution", "params 容差分布",
            "ok" if st["with_distribution"] >= st["tolerance_applicable"] else "warn",
            f"{st['with_distribution']}/{st['count']} 条声明分布"
            "（其余 MC 用均匀）",
            with_distribution=st["with_distribution"], count=st["count"]))
    except ParamError as exc:
        first = str(exc).splitlines()[0]
        checks.append(_doctor_check("params", "params", "fail", first, error=first))
    try:
        chip_table = chips if chips is not None else ChipTable()
        checks.append(_doctor_check(
            "chips", "chips 芯片库",
            "ok" if chip_table.records else "warn",
            f"{len(chip_table.records)} 条（库身份 + 引脚映射 + 库规格）",
            count=len(chip_table.records)))
    except ChipError as exc:
        first = str(exc).splitlines()[0]
        checks.append(_doctor_check("chips", "chips 芯片库", "fail", first, error=first))
    try:
        ldo_table = ldos if ldos is not None else LdoTable()
        stable = sum(1 for c in ldo_table.list() if c.esr_window)
        checks.append(_doctor_check(
            "ldos", "ldos LDO 芯片库",
            "ok" if ldo_table.records else "warn",
            f"{len(ldo_table.records)} 条（{stable} 条有 ESR 窗口）",
            count=len(ldo_table.records), with_esr_window=stable))
    except ChipError as exc:
        first = str(exc).splitlines()[0]
        checks.append(_doctor_check("ldos", "ldos LDO 芯片库", "fail", first, error=first))

    ee = easyeda if easyeda is not None else _probe_easyeda()
    configured = bool(ee.get("configured"))
    checks.append(_doctor_check(
        "easyeda", "easyeda CLI",
        "fail" if configured else ("ok" if ee.get("path") else "warn"),
        ("EASYEDA_BIN 指向的路径不可执行（修正或 unset；详 --json 的 reason）"
         if configured else ee.get("path") or "未安装（画布读写需要）"),
        path=ee.get("path"), source=ee.get("source"),
        version=ee.get("version"), reason=ee.get("reason"),
        configured=configured))
    if ee.get("path"):
        dm = daemon if daemon is not None else _probe_daemon()
        connected = bool(dm.get("ok"))
        checks.append(_doctor_check(
            "daemon", "画布连接",
            "ok" if connected else "warn",
            "daemon 就绪（可落图/对账）" if connected
            else "daemon 未连接（落图需要；只做计算/仿真可忽略）",
            ok=connected, windows=dm.get("windows", 0),
            connector_version=dm.get("connector_version"),
            easyeda_version=dm.get("easyeda_version"),
            reason=dm.get("reason")))

    ng = ngspice if ngspice is not None else _probe_ngspice()
    if ng:
        checks.append(_doctor_check(
            "ngspice", "ngspice", "ok",
            f"{ng['version']}  {ng['path']}（{ng['source']}）", **ng))
    else:
        checks.append(_doctor_check(
            "ngspice", "ngspice", "warn",
            "未找到（阶段 2 对拍需要；可运行 tools/fetch_ngspice.sh）",
            path=None, version=None, source=None, reason="未找到 ngspice"))
    return checks


def render_doctor_text(checks: list[dict]) -> str:
    """人类可读输出：逐字沿用 v0.15 的格式（列宽按 CJK 全角 2 列算）。"""
    fmt_width = max(_disp_width(c["label"]) for c in checks)
    lines = []
    for c in checks:
        mark = {"ok": "✓", "warn": "⚠", "fail": "✗"}[c["status"]]
        pad = " " * (fmt_width - _disp_width(c["label"]))
        lines.append(f"{mark} {c['label']}{pad}  {c['display']}")
    return "\n".join(lines)


def doctor_report(checks: list[dict]) -> dict:
    """把同一份 checks 渲染成 JSON。``ok`` 与退出码同义：没有 ``fail`` 才是 0。"""
    by = {c["id"]: c for c in checks}

    def raw(cid: str) -> dict:
        return by.get(cid, {}).get("raw") or {}

    def failed(*prefixes: str) -> bool:
        return any(c["status"] == "fail" and c["id"].startswith(prefixes) for c in checks)

    files = {c["label"]: bool(c["raw"].get("present"))
             for c in checks if c["id"].startswith("file:")}
    cov = raw("params-coverage")
    if "stats" in cov:
        st = cov["stats"]
        params = {
            "ok": not failed("params"),
            "path": st["path"], "schema_version": st["schema_version"],
            "count": st["count"], "known": st["known"], "known_pct": st["known_pct"],
            "tolerance_applicable": st["tolerance_applicable"],
            "applicable_known": st["applicable_known"],
            "applicable_known_pct": st["applicable_known_pct"],
            "with_source": st["with_source"],
            "with_datasheet_pages": st["with_datasheet_pages"],
            "with_dc_bias": st["with_dc_bias"], "with_esr": st["with_esr"],
            "with_distribution": st["with_distribution"],
            "capacitors": st["capacitors"], "by_kind": st["by_kind"],
            "audit": {"ok": not failed("params-traceability"),
                      "hard": raw("params-traceability").get("hard") or [],
                      "warn_count": raw("params-traceability").get("warn_count", 0)},
        }
    else:
        params = {"ok": False, "error": raw("params").get("error")}

    chips_raw, ldos_raw = raw("chips"), raw("ldos")
    chips = ({"opamps": chips_raw.get("count")} if "count" in chips_raw
             else {"opamps": None, "error": chips_raw.get("error")})
    ldos = ({"count": ldos_raw.get("count"),
             "with_esr_window": ldos_raw.get("with_esr_window")}
            if "count" in ldos_raw
            else {"count": None, "with_esr_window": None,
                  "error": ldos_raw.get("error")})

    ee_raw, dm_raw = raw("easyeda"), raw("daemon")
    daemon_sec = None
    if "daemon" in by:
        daemon_sec = {"ok": bool(dm_raw.get("ok")),
                      "windows": dm_raw.get("windows", 0),
                      "connector_version": dm_raw.get("connector_version"),
                      "easyeda_version": dm_raw.get("easyeda_version"),
                      "reason": dm_raw.get("reason")}
    elif not ee_raw.get("path"):
        daemon_sec = {"ok": False, "windows": 0, "connector_version": None,
                      "easyeda_version": None,
                      "reason": "没有 easyeda CLI，画布连接无从谈起"}
    easyeda_sec = {"path": ee_raw.get("path"), "source": ee_raw.get("source"),
                   "version": ee_raw.get("version"),
                   "configured": bool(ee_raw.get("configured")),
                   "daemon": daemon_sec,
                   "reason": ee_raw.get("reason")}

    ng_raw = raw("ngspice")
    ngspice_sec = {"path": ng_raw.get("path"), "version": ng_raw.get("version"),
                   "source": ng_raw.get("source"),
                   "reason": None if ng_raw.get("path") else "未找到 ngspice"}

    return {
        "schema": "trace.doctor/1",
        "ok": not any(c["status"] == "fail" for c in checks),
        "version": __version__,
        "python": {"version": raw("python").get("version"),
                   "executable": raw("python").get("executable")},
        "capabilities": {
            "compute": not failed("file:", "params", "chips", "ldos"),
            "simulate": bool(ng_raw.get("path")),
            "canvas": bool(ee_raw.get("path") and (dm_raw or {}).get("ok")),
        },
        "data": {"root": str(DATA_ROOT), "files": files},
        "params": params,
        "chips": chips,
        "ldos": ldos,
        "easyeda": easyeda_sec,
        "ngspice": ngspice_sec,
        "checks": [{k: c[k] for k in ("id", "label", "status", "display")}
                   for c in checks],
    }


def cmd_doctor(args: argparse.Namespace) -> int:
    checks = doctor_checks()
    report = doctor_report(checks)
    if getattr(args, "json", False):
        _dump(report)
    else:
        print(render_doctor_text(checks))
    return 0 if report["ok"] else 1


def _tempco_ppm(rec) -> float | None:
    """从参数表取温漂（ppm/℃）；specs 优先，其次解析 conditions.tempco。"""
    val = (rec.specs or {}).get("tempco_ppm")
    if val is not None:
        return abs(float(val))
    import re
    text = str((rec.conditions or {}).get("tempco") or "")
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*ppm", text, re.I)
    return abs(float(m.group(1))) if m else None


def _resolve_bias(args: argparse.Namespace, parts: list[dict]) -> dict | None:
    """偏压工作点 → 确定性乘子；只做可行性判定，不改数值。

    ``--bias-v`` 必须和 ``--c-part`` 一起用：没有料号就查不到曲线，
    缺曲线/超范围/温度不符时直接报错，不退化成 1.0（ADR-002/ADR-017）。
    """
    bias_v = getattr(args, "bias_v", None)
    if bias_v is None:
        return None
    if args.topo != "rc_lpf":
        raise ParamError("--bias-v 只对含电容的拓扑（rc_lpf）有意义")
    c_part = next((p for p in parts if p["role"] == "C"), None)
    if c_part is None:
        raise ParamError("--bias-v 需要 --c-part：没有料号就查不到偏压曲线")
    table = ParamTable()
    rec = table.require(c_part["lcsc"])
    ass = rec.dc_bias_assessment(float(bias_v), getattr(args, "temp", None))
    if ass["factor"] is None:
        raise ParamError(
            f"{rec.lcsc} 在偏压 {float(bias_v):g}V 下不可评估：{ass['status']}。"
            "不给工作点就按未评估处理；不允许默认 1.0")
    return {"voltage_v": float(bias_v), "factor": float(ass["factor"]),
            "rec": rec, "assessment": ass, "c_nominal": None, "fc_nominal": None}


def _apply_operating_point(args: argparse.Namespace, result: dict,
                           parts: list[dict], bias: dict | None = None) -> dict:
    """把偏压/温度的来源、条件与未建模项写进结果（数值已由求解器用 C_eff 算过）。

    - 偏压乘子由调用方在求解前乘到 ``c_fixed`` 上，这样 R 是**按有效容值**选的；
      这里只负责记录：标称 C、有效 C、曲线来源、工作点与警告。
    - ``--temp`` 只把电阻温漂当额外不确定度（±ppm 没有方向，不改名义值）；
      电容 TCC 没有数据，明确不建模。
    """
    topo = args.topo
    temp = getattr(args, "temp", None)
    if topo != "rc_lpf":
        if bias is not None:
            raise ParamError("--bias-v 只对含电容的拓扑（rc_lpf）有意义")
        if temp is not None:
            note = ("分压比由电阻比值决定；同种电阻同向漂移，一阶上温度不进结果"
                    if topo == "divider" else
                    "SK 的 fc 由 RC 乘积决定、Q 由 C1/C2 比值决定；"
                    "温度只作为电阻的额外不确定度，本版未进 MC；电容 TCC 未建模")
            result["operating_point"] = {"temperature_c": temp, "note": note}
        return result
    if bias is None and temp is None:
        return result

    table = ParamTable()
    r_part = next((p for p in parts if p["role"] == "R"), None)
    op: dict = {}
    if temp is not None:
        if r_part is None:
            raise ParamError("--temp 需要 --r-part：没有绑定电阻就取不到 tempco")
        rec_r = table.require(r_part["lcsc"])
        ppm = _tempco_ppm(rec_r)
        if ppm is None:
            raise ParamError(f"{rec_r.lcsc} 缺 tempco，不能做温度修正（unknown ≠ 0）")
        extra = ppm * 1e-6 * abs(temp - 25.0)
        result["temperature_c"] = temp
        result["tempco_ppm_per_c"] = ppm
        result["tempco_extra_frac"] = extra
        op.update({"temperature_c": temp, "tempco_ppm_per_c": ppm,
                   "temperature_extra_fraction": extra,
                   "temperature_note": ("温度只作为电阻的额外不确定度"
                                        "（±ppm 无方向），不改名义值；"
                                        "电容 TCC 无数据，未建模")})
        if bias is None and any(p["role"] == "C" for p in parts):
            result.setdefault("warnings", []).append(
                "已给 --temp，但电容温度特性（TCC）未建模：C 仍用标称值")

    if bias is not None:
        C_nom = bias.get("c_nominal")
        if C_nom is None:
            raise ParamError("内部错误：偏压乘子没有作用到容值上")
        rec_c = bias["rec"]
        ass = bias["assessment"]
        C_eff = float(result["C"])
        fc_nom = bias.get("fc_nominal")
        result["C_nominal"] = float(C_nom)
        result["C_nominal_human"] = units.fmt(float(C_nom), "F")
        result["C_eff_human"] = units.fmt(C_eff, "F")
        result["C_human"] = result["C_nominal_human"]   # 对外显示标称（BOM/画布）
        result.setdefault("warnings", []).append(
            f"偏压 {bias['voltage_v']:g}V：C {result['C_nominal_human']} → "
            f"{result['C_eff_human']}（保持率 {bias['factor']:.3f}）"
            + (f"，fc {fc_nom:.4g} → {result['fc_actual_hz']:.4g} Hz"
               if fc_nom else ""))
        op["bias"] = {
            "voltage_v": bias["voltage_v"],
            "factor": bias["factor"],
            "c_nominal_f": float(C_nom),
            "c_effective_f": C_eff,
            "lcsc": rec_c.lcsc,
            "mpn": rec_c.mpn,
            "curve_conditions": ass["curve_conditions"],
            "curve_temperature_c": ass["curve_temperature_c"],
            "temperature_c": None if temp is None else float(temp),
            "source_url": ass["source_url"],
            "curve_sha256": ass["curve_sha256"],
            "interpolation": ass["interpolation"],
            "status": ass["status"],
            "note": ("确定性乘子（查表工作点）；曲线是厂商典型值，"
                     "不含批次分布；本版未建 TCC×偏压耦合"),
        }
    result["operating_point"] = op
    return result


def _opamp_from_args(args: argparse.Namespace):
    """--opamp-part → 芯片库条目（含引脚映射与库身份）。"""
    lcsc = getattr(args, "opamp_part", None)
    if not lcsc:
        return None
    return ChipTable().require(lcsc)


def _solve_from_args(args: argparse.Namespace) -> tuple[dict, list[dict]]:
    mod = get_topology(args.topo)
    parts: list[dict] = []
    r_fixed = c_fixed = None
    r1_fixed = r2_fixed = None
    r_part = getattr(args, "r_part", None)
    c_part = getattr(args, "c_part", None)
    r1_part = getattr(args, "r1_part", None)
    r2_part = getattr(args, "r2_part", None)
    opamp_flags = {k: getattr(args, k, None)
                   for k in ("opamp_gbw", "opamp_sr", "opamp_iout_ma")}
    if any(v is not None for v in opamp_flags.values()) and args.topo != "sallen_key":
        raise ParamError("--opamp-* 只对 sallen_key 有意义：别的拓扑的 requirements 为空")
    if getattr(args, "opamp_part", None) and args.topo != "sallen_key":
        raise ParamError("--opamp-part 只对 sallen_key 有意义：别的拓扑没有运放")
    if args.topo != "sallen_key" and (
            getattr(args, "c1_part", None) or getattr(args, "c2_part", None)):
        raise ParamError("--c1-part/--c2-part 只对 sallen_key 有意义")
    # CIN/CBYP 是 LDO 落图用的两颗（只落图、不进判据）；别的拓扑没有输入/旁路角色
    cin_part = getattr(args, "cin_part", None)
    cbyp_part = getattr(args, "cbyp_part", None)
    if args.topo != "ldo_stability" and (cin_part or cbyp_part):
        raise ParamError("--cin-part/--cbyp-part 只对 ldo_stability 有意义"
                         "（输入滤波/旁路电容是 LDO 落图的角色）")
    # 偏压乘子必须在求解**前**乘到容值上：否则 R 是按标称 C 选的，
    # 偏压一乘 fc 就跑掉（例如 10µF 在 5V 只剩 2.83µF，R 会小 3.5 倍）。
    bias = None

    if args.topo == "rc_lpf":
        if r1_part or r2_part:
            raise ParamError("--r1-part/--r2-part 用于 divider；rc_lpf 请用 --r-part/--c-part")
        table = ParamTable() if (r_part or c_part) else None
        if r_part:
            r_fixed, prov = _bind_part(table, r_part, "resistor", "R")
            parts.append(prov)
        if c_part:
            c_fixed, prov = _bind_part(table, c_part, "capacitor", "C")
            parts.append(prov)
        bias = _resolve_bias(args, parts)
        if c_fixed is not None and bias is not None:
            bias["c_nominal"] = float(c_fixed)
            c_fixed = c_fixed * bias["factor"]
        res = mod.solve(
            fc=parse(args.fc), rs=parse(args.rs), rl=_rl(args.rl),
            c_range=(parse(args.c_min), parse(args.c_max)),
            r_range=(parse(args.r_min), parse(args.r_max)),
            c_series=args.c_series, r_series=args.r_series,
            r_fixed=r_fixed, c_fixed=c_fixed,
        )
        result = res.to_dict()
    elif args.topo == "divider":
        if r_part or c_part:
            raise ParamError("分压请用 --r1-part/--r2-part；--r-part/--c-part 属于 rc_lpf")
        table = ParamTable() if (r1_part or r2_part) else None
        if r1_part:
            r1_fixed, prov = _bind_part(table, r1_part, "resistor", "R1")
            parts.append(prov)
        if r2_part:
            r2_fixed, prov = _bind_part(table, r2_part, "resistor", "R2")
            parts.append(prov)
        bias = _resolve_bias(args, parts)
        res = mod.solve(
            vin=parse(args.vin), vout=parse(args.vout),
            r_total=parse(args.r_total) if args.r_total else None,
            i_ma=parse(args.i_ma) if args.i_ma else None,
            rl=_rl(args.rl), r_series=args.r_series,
            r1_fixed=r1_fixed, r2_fixed=r2_fixed,
        )
        result = res.to_dict()
    elif args.topo == "sallen_key":
        if getattr(args, "bias_v", None) is not None:
            raise ParamError("--bias-v 只支持单电容 rc_lpf：SK 有两颗电容、"
                             "偏压工作点要逐颗给，本版未接入（unknown ≠ 1.0）")
        if r_part or c_part:
            raise ParamError(
                "sallen_key 请用 --r1-part/--r2-part/--c1-part/--c2-part 逐颗绑定；"
                "--r-part/--c-part 属 rc_lpf（四元件才唯一确定 fc 与 Q）")
        if not getattr(args, "q", None):
            raise ParamError("--topo sallen_key 需要 --q（品质因数，如 0.707）："
                             "不猜默认值，Q 决定通带平坦度与过冲")
        # 绑定真实料：四颗必须齐全，值原样使用（ADR-010）。
        # 只绑一部分时，剩下的由反解产生，"哪颗是选的、哪颗是算的"就分不清了。
        sk_parts = {role: getattr(args, f"{role.lower()}_part", None)
                    for role in ("R1", "R2", "C1", "C2")}
        bound = {role: lcsc for role, lcsc in sk_parts.items() if lcsc}
        if bound and len(bound) != 4:
            missing = [r for r in sk_parts if not sk_parts[r]]
            raise ParamError(
                "sallen_key 绑定真实料必须四颗齐全（缺 "
                + "、".join(f"--{r.lower()}-part" for r in missing)
                + "）：四颗共同决定 fc 与 Q，只绑一部分时剩下的由反解产生，"
                  "会把假设藏进结果")
        sk_fixed: dict[str, float | None] = {r: None for r in sk_parts}
        if bound:
            table = ParamTable()
            for role in ("R1", "R2", "C1", "C2"):
                kind = "resistor" if role.startswith("R") else "capacitor"
                value, prov = _bind_part(table, sk_parts[role], kind, role)
                sk_fixed[role] = value
                parts.append(prov)
        res = mod.solve(
            fc=parse(args.fc), q=parse(args.q), rs=parse(args.rs), rl=_rl(args.rl),
            vout_pk=parse(args.vout_pk) if getattr(args, "vout_pk", None) else None,
            c_range=(parse(args.c_min), parse(args.c_max)),
            r_range=(parse(args.r_min), parse(args.r_max)),
            c_series=args.c_series, r_series=args.r_series,
            r1_fixed=sk_fixed["R1"], r2_fixed=sk_fixed["R2"],
            c1_fixed=sk_fixed["C1"], c2_fixed=sk_fixed["C2"],
        )
        result = res.to_dict()
        chip = _opamp_from_args(args)
        if chip is not None or any(v is not None for v in opamp_flags.values()):
            if chip is not None:
                result["opamp_part"] = chip.provenance()
            if result.get("feasibility") != "infeasible":
                explicit = any(v is not None for v in opamp_flags.values())
                result["opamp"] = mod.check_opamp(
                    result,
                    gbw_hz=(parse(opamp_flags["opamp_gbw"])
                            if opamp_flags["opamp_gbw"] else
                            (None if explicit or chip is None
                             else chip.specs["gbw_hz"])),
                    sr_v_per_us=(opamp_flags["opamp_sr"] if explicit or chip is None
                                 else chip.specs["sr_v_per_s"] / 1e6),
                    iout_a=(opamp_flags["opamp_iout_ma"] * 1e-3
                            if opamp_flags["opamp_iout_ma"] is not None else
                            (None if explicit or chip is None
                             else chip.specs["iout_a"])))
                result["opamp"]["source"] = (
                    f"CLI --opamp-*（覆盖芯片库 {chip.lcsc}）" if explicit and chip
                    else (f"芯片库 {chip.lcsc} {chip.mpn}"
                          "（GBW/SR/Iout 取自库记录）") if chip
                    else "CLI --opamp-*（未绑定芯片库）")
    elif args.topo == "ldo_stability":
        if (r_part or c_part or r1_part or r2_part
                or any(v is not None for v in opamp_flags.values())):
            raise ParamError(
                "ldo_stability 用 --part（LDO 芯片库）与 --cout-part（输出电容）；"
                "--r-part/--c-part/--r1-part/--r2-part/--opamp-* 不适用")
        if getattr(args, "bias_v", None) is not None:
            raise ParamError("--bias-v 不适用于 ldo_stability：输出电容的偏压由 "
                             "Vout 决定，工具会自动乘偏压降容")
        if getattr(args, "temp", None) is not None:
            raise ParamError("ldo_stability 用 --ta 给环境温度（结温由 Pd·θJA 算出），"
                             "--temp 是 rc_lpf 的电阻温漂选项")
        if not args.part:
            raise ParamError("--topo ldo_stability 需要 --part（LDO 的 LCSC 料号）："
                             "压差/热阻/ESR 窗口都来自芯片库，不能猜")
        for label in ("vin", "iout", "ta"):
            if getattr(args, label, None) in (None, ""):
                raise ParamError(f"--topo ldo_stability 需要 --{label}")
        from . import ldo as ldo_mod
        freq = parse(args.esr_freq) if getattr(args, "esr_freq", None) else \
            ldo_mod.DEFAULT_ESR_FREQ_HZ
        result, parts = ldo_mod.analyze(
            part=args.part, vin=parse(args.vin), iout=parse(args.iout),
            ta=parse(args.ta), cout_part=args.cout_part,
            cin_part=cin_part, cbyp_part=cbyp_part,
            esr_freq_hz=freq,
            esr_freq_explicit=bool(getattr(args, "esr_freq", None)))
        return result, parts
    else:
        raise KeyError(args.topo)

    if bias is not None and bias.get("c_nominal") is not None:
        rl_val = math.inf if result.get("rl_ohm") is None else float(result["rl_ohm"])
        bias["fc_nominal"] = mod.fc_of(result["R"], bias["c_nominal"],
                                       float(result["rs_ohm"]), rl_val)
    return _apply_operating_point(args, result, parts, bias), parts


def _print_requirements(result: dict) -> None:
    """requirements 是拓扑的输出，不是附注：能算的给数，算不了的写清缺什么。"""
    reqs = result.get("requirements") or []
    if not reqs:
        return
    print("  运放规格要求（requirements）：")
    for r in reqs:
        if r.get("status") == "not_applicable":
            print(f"    - {r['name']}: 不适用（{r.get('reason') or '无此要求'}）")
            continue
        if r.get("status") != "computed":
            print(f"    - {r['name']}: 未评估（{r.get('reason') or '缺条件'}）")
            continue
        if "value_hz" in r and r["value_hz"] is not None:
            val = units.fmt(r["value_hz"], "Hz")
        elif "value_v_per_s" in r and r["value_v_per_s"] is not None:
            val = f"{r['value_v_per_s'] / 1e6:.4g} V/µs"
        elif "value_a" in r and r["value_a"] is not None:
            val = f"{r['value_a'] * 1e3:.4g} mA"
        else:
            val = "—"
        cond = f"（{r['condition']}）" if r.get("condition") else ""
        print(f"    - {r['name']} {r['expr']} ≥ {val}{cond}")
    op = result.get("opamp")
    if not op:
        return
    print("  candidate opamp:")
    for row in op["rows"]:
        mark = ("–" if row.get("applicable") is False
                else {True: "✓", False: "✗", None: "?"}[row["pass"]])

        def _f(v) -> str:
            if v is None:
                return "—"
            if row["name"] == "GBW":
                return units.fmt(v, "Hz")
            if row["name"] == "SR":
                return f"{v / 1e6:.4g} V/µs"
            if row["name"] == "Iout":
                return f"{v * 1e3:.4g} mA"
            return f"{v:.4g}"
        print(f"    {mark} {row['name']}: 实测 {_f(row['actual'])} / 要求 {_f(row['required'])}"
              + (f"  {row['note']}" if row.get("note") else ""))
    print(f"  规格匹配结论: {op['verdict']}（{op['note']}）")
    if op.get("source"):
        print(f"  规格来源: {op['source']}")


def cmd_solve(args: argparse.Namespace) -> int:
    result, parts = _solve_from_args(args)
    if args.json:
        _dump({"result": result, "parts": parts} if parts else result)
        return 0 if result.get("feasibility") != "infeasible" else 2

    if result.get("feasibility") == "infeasible":
        print("✗ 判定不通过" if args.topo == "ldo_stability" else "✗ 无解")
        for e in result.get("errors", []):
            print("  " + e)
        return 2

    print(f"拓扑: {result['topology']}")
    for p in parts:
        if p.get("kind") in ("opamp", "ldo"):
            print(f"  绑定 {p['role']} = {p['lcsc']} {p['mpn']}"
                  f"（{p.get('package') or '—'}，芯片）")
        else:
            print(f"  绑定 {p['role']} = {p['lcsc']} {p['mpn']}"
                  f"（{p.get('value') or '—'}，"
                  f"{p.get('tolerance') or '容差未知'}）")
    if args.topo == "rc_lpf":
        if result.get("C_nominal") is not None:
            print(f"  R = {result['R_human']}   C = {result['C_nominal_human']}（标称）"
                  f" → {result['C_eff_human']}（偏压后）")
        else:
            print(f"  R = {result['R_human']}   C = {result['C_human']}")
        print(f"  fc: 目标 {result['fc_target_hz']:.6g} Hz → 实际 {result['fc_actual_hz']:.6g} Hz"
              f" ({result['fc_error_pct']:+.2f}%)")
        print(f"  直流增益: {result['dc_gain']:.4f} ({result['dc_gain_db']:+.2f} dB)")
        s = result["sensitivity"]
        print(f"  灵敏度: dln(fc)/dln(R)={s['dln_fc_dln_R']:+.3f}  "
              f"dln(fc)/dln(C)={s['dln_fc_dln_C']:+.3f}")
    elif args.topo == "sallen_key":
        refs = (f"R1 = R2 = {result['R1_human']}"
                if abs(result["R1"] - result["R2"]) <= 1e-9 * abs(result["R1"])
                else f"R1 = {result['R1_human']}   R2 = {result['R2_human']}")
        print(f"  {refs}   C1 = {result['C1_human']}   C2 = {result['C2_human']}")
        print(f"  fc: 目标 {result['fc_target_hz']:.6g} Hz → 实际 {result['fc_actual_hz']:.6g} Hz"
              f" ({result['fc_error_pct']:+.2f}%)；f0={result['f0_hz']:.6g} Hz")
        print(f"  Q : 目标 {result['q_target']:.4g} → 实际 {result['q_actual']:.4g}"
              f" ({result['q_error_pct']:+.2f}%)；ζ={result['zeta']:.4g}")
        print(f"  直流增益: {result['dc_gain']:.4f}（理想跟随器；Rl 只进输出电流要求）")
        s = result["sensitivity"]
        print(f"  灵敏度: dln(fc)/dln(R)={s['dln_fc_dln_R']:+.3f}  "
              f"dln(fc)/dln(C1)={s['dln_fc_dln_C1']:+.3f}  "
              f"dln(Q)/dln(C1)={s['dln_q_dln_C1']:+.3f}")
        _print_requirements(result)
    elif args.topo == "ldo_stability":
        print(f"  LDO: {result['part']['mpn']}（{result['part']['lcsc']}，"
              f"{result['part']['package']}）  {result['vout_v']:g}V / "
              f"{result['part']['iout_max_a']:g}A")
        print(f"  工作点: Vin={result['vin_v']:g}V  Iout={result['iout_a']:g}A  "
              f"Ta={result['ta_c']:g}℃")
        print(f"  压差: Vin−Vout={result['headroom_v']:.4g}V，手册上限 "
              f"{_fmt_vdo(result['dropout_v'])}"
              + (f"（余量 {result['dropout_margin_pct']:+.1f}%）"
                 if result.get("dropout_margin_pct") is not None else ""))
        print(f"  功耗/结温: Pd={result['pd_w']:.4g}W，Tj={result['tj_c']:.1f}℃ / "
              f"{result['tj_max_c']:g}℃（余量 {result['tj_margin_c']:.1f}℃）")
        if result.get("cout_uf") is not None:
            print(f"  输出电容: {result['cout_uf']:.4g}µF"
                  + (f"（含偏压降容 {result['cout_eff_uf']:.4g}µF）"
                     if result.get("cout_eff_uf") is not None else ""))
        else:
            print("  输出电容: 未绑定（--cout-part）")
        if result.get("esr_ohm") is not None:
            win = result.get("esr_window_ohm")
            print(f"  ESR: {result['esr_ohm']*1e3:.4g}mΩ @ "
                  f"{result['esr_freq_hz']/1e3:.4g}kHz"
                  + (f"（窗口 {win[0]*1e3:g}–{win[1]*1e3:g}mΩ，"
                     f"余量 {result['esr_margin_pct']:+.1f}%）" if win else
                     "（手册未给窗口）"))
        print(f"  稳定性: {_stability_label(result['stability'])}")
        for a in result.get("assumptions") or []:
            print(f"  假设: {a}")
    else:
        print(f"  R1 = {result['R1_human']}   R2 = {result['R2_human']}")
        print(f"  Vout: 目标 {result['vout_target']:.4g} V → 实际 {result['vout_actual']:.4f} V"
              f" ({result['vout_error_pct']:+.2f}%)")
        print(f"  分压电流 {result['i_divider_ma']:.4g} mA，功耗 {result['p_divider_mw']:.4g} mW")

    for w in result.get("warnings", []):
        print(f"  ⚠ {w}")
    if args.report:
        extras = {"topology_meta": _topology_meta(args.topo)}
        if parts:
            extras["params"] = parts
        r = report.design_report(result, extras)
        jp, mp = report.write(r, args.out or "out", args.report)
        print(f"  报告: {jp}  {mp}")
    return 0


def cmd_simulate(args: argparse.Namespace) -> int:
    result, parts = _solve_from_args(args)
    if result.get("feasibility") == "infeasible":
        print("✗ 无解，无法仿真")
        for e in result.get("errors", []):
            print("  " + e)
        return 2
    if args.topo not in ("rc_lpf", "sallen_key"):
        print("simulate 目前支持 rc_lpf / sallen_key（分压是 DC 问题，用 xcheck；"
              "LDO 是工作点判定，用 solve）")
        return 2

    rl = float("inf") if result["rl_ohm"] is None else result["rl_ohm"]
    table = ParamTable()
    if args.topo == "rc_lpf":
        r_rec = next((p for p in parts if p["role"] == "R"), None)
        c_rec = next((p for p in parts if p["role"] == "C"), None)
        rec_r = table.get(r_rec["lcsc"]) if r_rec else None
        rec_c = table.get(c_rec["lcsc"]) if c_rec else None
        tol_r, tol_r_src = _resolve_tol(args.tol_r, rec_r, 0.01, "R")
        tol_c, tol_c_src = _resolve_tol(args.tol_c, rec_c, 0.10, "C")
        dist_r = _resolve_dist(getattr(args, "dist", None), rec_r)
        dist_c = _resolve_dist(getattr(args, "dist", None), rec_c)
        if dist_r is not None:
            tol_r_src = dict(tol_r_src, **{
                "dist": tol_r_src.get("dist") or dist_r["kind"],
                "dist_source": dist_r.get("source")})
        if dist_c is not None:
            tol_c_src = dict(tol_c_src, **{
                "dist": tol_c_src.get("dist") or dist_c["kind"],
                "dist_source": dist_c.get("source")})
        tolerances = {"R": tol_r_src, "C": tol_c_src}
    else:
        # SK 四颗料各自有容差与分布：绑定真实料后不能再用一个 ±1%/±10% 顶四颗
        role_tol: dict[str, float] = {}
        role_dist: dict[str, dict | None] = {}
        tolerances: dict[str, dict] = {}
        for role in ("R1", "R2", "C1", "C2"):
            hit = next((p for p in parts if p["role"] == role), None)
            rec = table.get(hit["lcsc"]) if hit else None
            default = 0.01 if role.startswith("R") else 0.10
            explicit = args.tol_r if role.startswith("R") else args.tol_c
            value, src = _resolve_tol(explicit, rec, default, role)
            dist = _resolve_dist(getattr(args, "dist", None), rec)
            if dist is not None:
                src = dict(src, **{"dist": src.get("dist") or dist["kind"],
                                   "dist_source": dist.get("source")})
            role_tol[role] = value
            role_dist[role] = dist
            tolerances[role] = src

    if args.topo == "rc_lpf":
        # 偏压乘子作用在 C0 上；MC 的中心是 C0×factor，而不是已经乘过的 C
        C_base = float(result.get("C_nominal", result["C"]))
        bias = (result.get("operating_point") or {}).get("bias") or {}
        shift_c = float(bias.get("factor", 1.0))
        extra_r = float(result.get("tempco_extra_frac") or 0.0)
        sweep = simulate.ac_sweep(result["R"], result["C"], result["rs_ohm"], rl,
                                  fmin=parse(args.fmin), fmax=parse(args.fmax),
                                  points=args.points, tol_r=tol_r, tol_c=tol_c)
        mc = simulate.monte_carlo(result["R"], C_base, result["rs_ohm"], rl,
                                  tol_r=tol_r, tol_c=tol_c, n=args.mc,
                                  dist_r=dist_r, dist_c=dist_c,
                                  shift_c=shift_c, extra_r=extra_r)
        title = (f"RC LPF   R={result['R_human']}   C={result['C_human']}"
                 f"   fc={sweep.fc_nominal:.4g} Hz")
    else:
        bias = {}
        sweep = simulate.ac_sweep_sk(
            result["R1"], result["R2"], result["C1"], result["C2"],
            result["rs_ohm"], rl,
            fmin=parse(args.fmin), fmax=parse(args.fmax),
            points=args.points, tol=role_tol)
        mc = simulate.monte_carlo_sk(
            result["R1"], result["R2"], result["C1"], result["C2"],
            result["rs_ohm"], rl, n=args.mc,
            tol=role_tol, dists=role_dist)
        title = (f"Sallen-Key LPF   R1={result['R1_human']} R2={result['R2_human']}"
                 f"   C1={result['C1_human']} C2={result['C2_human']}"
                 f"   fc={sweep.fc_nominal:.4g} Hz  Q={result['q_actual']:.3g}")

    outdir = Path(args.out or "out")
    outdir.mkdir(parents=True, exist_ok=True)
    stem = args.report or args.topo
    csv_path = outdir / f"{stem}_ac.csv"
    with csv_path.open("w", encoding="utf-8") as fh:
        fh.write("f_hz,mag_db,band_min_db,band_max_db,phase_deg\n")
        for i, f in enumerate(sweep.f):
            fh.write(f"{f:.6g},{sweep.mag_db[i]:.4f},{sweep.band_min_db[i]:.4f},"
                     f"{sweep.band_max_db[i]:.4f},{sweep.phase_deg[i]:.4f}\n")

    png = None
    if not args.no_png:
        png = simulate.plot_png(
            sweep, str(outdir / f"{stem}_ac.png"), title=title, mc=mc)

    payload = {
        "solve": result,
        "sweep": sweep.to_dict(),
        "monte_carlo": mc,
        "params": parts,
        "tolerances": tolerances,
        "operating_point": result.get("operating_point"),
        "artifacts": {"csv": str(csv_path), "png": png},
    }
    if args.report:
        extras = {"sweep_points": len(sweep.f), "monte_carlo": mc,
                  "topology_meta": _topology_meta(args.topo),
                  "params": parts,
                  "operating_point": result.get("operating_point"),
                  "tolerances": tolerances}
        r = report.design_report(result, extras)
        jp, mp = report.write(r, str(outdir), args.report)
        payload["artifacts"].update({"report_json": jp, "report_md": mp})

    if args.json:
        _dump(payload)
        return 0

    if args.topo == "rc_lpf":
        print(f"拓扑: {result['topology']}  R={result['R_human']} C={result['C_human']}")
    else:
        print(f"拓扑: {result['topology']}  R1={result['R1_human']} R2={result['R2_human']}"
              f"  C1={result['C1_human']} C2={result['C2_human']}")
    for p in parts:
        print(f"  绑定 {p['role']} = {p['lcsc']} {p['mpn']}（{p["value"]}，{p["tolerance"] or "容差未知"}）")
    for name, src in tolerances.items():
        print(f"  容差 {name} {src['display']} ← {src['source']}")
    if bias:
        print(f"  偏压 {bias['voltage_v']:g}V: C {result.get('C_nominal_human', '?')} → "
              f"{result.get('C_eff_human', '?')}（保持率 {bias['factor']:.3f}，"
              f"{bias['curve_conditions'] or '条件未知'}）")
    print(f"fc = {sweep.fc_nominal:.6g} Hz（{'按有效 C' if bias else '名义'}）")
    print(f"Monte Carlo n={mc['n']}: fc p5={mc['fc_p05_hz']:.4g}  p50={mc['fc_p50_hz']:.4g}"
          f"  p95={mc['fc_p95_hz']:.4g} Hz（离散度 {mc['spread_pct']:.1f}%）")
    if "q_p05" in mc:
        print(f"  Q: p5={mc['q_p05']:.4g}  p50={mc['q_p50']:.4g}  p95={mc['q_p95']:.4g}"
              f"（离散度 {mc['q_spread_pct']:.1f}%）")
    print(f"  分布: {mc['note']}")
    print(f"CSV: {csv_path}")
    if png:
        print(f"PNG: {png}")
    if args.topo == "sallen_key":
        _print_requirements(result)
    return 0


def _xcheck_csv(payload: dict, workdir: Path) -> dict:
    """曲线落 CSV（报告只放判据与摘要，原始点放这里）。"""
    art: dict[str, str] = {}
    ac = payload.get("ac")
    if ac:
        p = workdir / "ac.csv"
        with p.open("w", encoding="utf-8") as fh:
            fh.write("f_hz,analytic_db,spice_db,diff_db\n")
            for i, f in enumerate(ac["f_hz"]):
                fh.write(f"{f:.6g},{ac['analytic_db'][i]:.6f},"
                         f"{ac['spice_db'][i]:.6f},"
                         f"{ac['analytic_db'][i] - ac['spice_db'][i]:+.6g}\n")
        art["ac_csv"] = str(p)
    tran = payload.get("tran")
    if tran:
        p = workdir / "tran.csv"
        with p.open("w", encoding="utf-8") as fh:
            fh.write("t_s,analytic_v,spice_v\n")
            for i, t in enumerate(tran["t_s"]):
                fh.write(f"{t:.9g},{tran['analytic_v'][i]:.6g},{tran['spice_v'][i]:.6g}\n")
        art["tran_csv"] = str(p)
    return art


def _xcheck_report_payload(payload: dict) -> dict:
    """去掉与报告重复的大数组（曲线已在 CSV 里）。"""
    out = {k: v for k, v in payload.items() if k not in ("ac", "tran")}
    if payload.get("ac"):
        out["ac"] = {k: v for k, v in payload["ac"].items()
                     if k not in ("f_hz", "analytic_db", "spice_db")}
    if payload.get("tran"):
        out["tran"] = {k: v for k, v in payload["tran"].items()
                       if k not in ("t_s", "analytic_v", "spice_v")}
    return out


def _print_xcheck(payload: dict) -> None:
    e = payload["engine"]
    print(f"引擎: {e['version']}  {e['path']}（{e['source']}）")
    print(f"网表: {payload['deck']['path']}")
    if payload.get("deck", {}).get("origin") == "canvas":
        cd = payload.get("canvas_deck") or {}
        page = cd.get("page") or {}
        print(f"  来源: 画布 connectivity（页面 {page.get('label', '?')}）"
              f"，与模型 deck 结构同构 ✓")
    print(f"  元件值读回核对: {'一致' if not payload['deck']['assertions'] else payload['deck']['assertions']}")
    if payload.get("ac"):
        ac = payload["ac"]
        print(f"AC 对拍: {ac['n_points']} 点，{ac['fmin_hz']:.4g}–{ac['fmax_hz']:.4g} Hz，"
              f"通带点 {ac['passband_points']}")
        print(f"  |H| 最大相对偏差 {ac['mag_rel_max_pct']:.4g}% @ {ac['mag_rel_at_hz']:.4g} Hz")
        print(f"  全扫频最大 dB 偏差 {ac['mag_db_err_max']:.4g} dB @ {ac['mag_db_err_at_hz']:.4g} Hz")
        print(f"  相位最大偏差 {ac['phase_err_max_deg']:.4g}° @ {ac['phase_err_at_hz']:.4g} Hz")
        if ac["fc_analytic_hz"] and ac["fc_spice_hz"]:
            print(f"  fc: 解析 {ac['fc_analytic_hz']:.6g} Hz / SPICE {ac['fc_spice_hz']:.6g} Hz"
                  f"（Δ {ac['fc_delta_pct']:+.4g}%）")
        else:
            print("  fc: 扫频范围内没有 −3 dB 穿越点（无法比较）")
    if payload.get("op") and payload["topology"] != "divider":
        op = payload["op"]
        print(f"  直流增益: 解析 {op['dc_gain_analytic']:.6f} / SPICE {op['dc_gain_spice']:.6f}"
              f"（Δ {op['dc_delta_pct']:+.4g}%）")
    if payload.get("tran"):
        tr = payload["tran"]
        print(f"瞬态对拍: 阶跃 0→1 V，{tr['n_points']} 点，tstop={tr['tstop_s']:.4g} s")
        if tr["rise_analytic_s"] and tr["rise_spice_s"]:
            print(f"  上升时间 10–90%: 解析 {tr['rise_analytic_s']*1e6:.4g} µs /"
                  f" SPICE {tr['rise_spice_s']*1e6:.4g} µs（Δ {tr['rise_delta_pct']:+.4g}%）")
        print(f"  过冲: 解析 {tr['overshoot_analytic_pct']:.4g}% / SPICE {tr['overshoot_spice_pct']:.4g}%"
              + (f"（振铃 {tr['ringing_hz']:.4g} Hz，ζ={tr['zeta']:.3g}）" if tr.get("ringing_hz") else ""))
        print(f"  波形最大偏差 {tr['wave_err_max_pct']:.4g}% of 终值 {tr['final_v']:.4g} V")
        if tr["inrush_analytic_a"] is not None:
            print(f"  峰值浪涌电流: 解析 {tr['inrush_analytic_a']*1e3:.4g} mA /"
                  f" SPICE {tr['inrush_spice_a']*1e3:.4g} mA（Δ {tr['inrush_delta_pct']:+.4g}%）")
    if payload["topology"] == "divider":
        op = payload["op"]
        print(f"工作点: SPICE Vout={op['v_out']:.6g} V，解析 {op['vout_analytic']:.6g} V"
              f"（Δ {op['vout_delta_pct']:+.6g}%）")
        print(f"        源电流 {op['i_source_a']*1e3:.4g} mA（含负载；解析分压支路"
              f" {op['i_source_analytic_a']*1e3:.4g} mA）")
    bad = [c for c in payload["criteria"] if not c["pass"]]
    if bad:
        print("判据:")
        for c in payload["criteria"]:
            mark = "✓" if c["pass"] else "✗"
            val = "—" if c["value"] is None else f"{c['value']:.4g}"
            print(f"  {mark} {c['name']:14} {val}  （限 {c['limit']}）"
                  + (f"  {c['note']}" if c.get("note") else ""))
    print(f"结论: {payload['verdict']}（{len(payload['criteria'])} 条判据，"
          f"{len(bad)} 条未通过）")


def cmd_xcheck(args: argparse.Namespace) -> int:
    result, parts = _solve_from_args(args)
    if result.get("feasibility") == "infeasible":
        print("✗ 无解，无法对拍")
        for e in result.get("errors", []):
            print("  " + e)
        return 2

    if args.topo == "ldo_stability":
        print("✗ ldo_stability 没有 AC/瞬态网表可对拍：它是工作点判定"
              "（压差/结温/ESR 窗口），结论由 solve 给出", file=sys.stderr)
        return 2

    outdir = Path(args.out or "out")
    stem = args.report or f"xcheck_{args.topo}"
    workdir = outdir / "spice" / stem
    rl = math.inf if result.get("rl_ohm") is None else result["rl_ohm"]
    # 阈值单位是“百分比”：--tol-pct 5 表示 5%
    tol = args.tol_pct
    canvas_info = None
    try:
        if getattr(args, "from_canvas", False):
            if args.topo not in ("rc_lpf", "divider"):
                print(f"✗ --from-canvas 暂不支持 {args.topo}："
                      "画布 deck 只映射 rc_lpf/divider", file=sys.stderr)
                return 2
            if not args.page:
                print("✗ --from-canvas 需要 --page（要读哪一页的画布）", file=sys.stderr)
                return 2
            if parse(args.esl) > 0:
                print("✗ --from-canvas 的网表来自画布，里面没有 ESL；"
                      "振铃演示请用模型网表", file=sys.stderr)
                return 2
            canvas_info = _build_canvas_deck(args, result, parts)
            if canvas_info["verdict"] != "match":
                print("✗ 画布 deck 与模型 deck 不等价，拒绝用它做对拍：")
                for row in canvas_info["criteria"]:
                    if not row["pass"]:
                        print(f"  ✗ {row['name']}: {row['value']} "
                              + (row.get("note") or ""))
                return 2
            deck = canvas_info.pop("_deck")
            payload = xcheck.run_canvas(
                deck, topology=args.topo,
                R=result.get("R"), C=result.get("C"),
                rs=result.get("rs_ohm"), rl=rl,
                vin=result.get("vin"), vout_analytic=result.get("vout_actual"),
                r1=result.get("R1"), r2=result.get("R2"),
                do_tran=not args.no_tran, esl=0.0,
                tol_pct=tol, workdir=workdir)
            _strip_deck_texts(canvas_info)
            payload["canvas_deck"] = canvas_info
        elif args.topo == "rc_lpf":
            payload = xcheck.run_rc_lpf(
                result["R"], result["C"], result["rs_ohm"], rl,
                fmin=parse(args.fmin), fmax=parse(args.fmax), ppd=args.ppd,
                esl=parse(args.esl), do_tran=not args.no_tran,
                workdir=workdir, tol_pct=tol)
        elif args.topo == "sallen_key":
            if parse(args.esl) > 0:
                print("✗ sallen_key 的解析模型没有 ESL 附加项："
                      "振铃来自二阶极点本身（Q>1/√2）", file=sys.stderr)
                return 2
            payload = xcheck.run_sallen_key(
                result["R1"], result["R2"], result["C1"], result["C2"],
                result["rs_ohm"], rl,
                fmin=parse(args.fmin), fmax=parse(args.fmax), ppd=args.ppd,
                do_tran=not args.no_tran, workdir=workdir, tol_pct=tol)
        else:
            payload = xcheck.run_divider(
                result["vin"], result["R1"], result["R2"], rl,
                result["vout_actual"], workdir=workdir, tol_pct=tol)
    except spice.SpiceMissing as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 3
    except spice.SpiceError as exc:
        print(f"✗ SPICE 对拍失败: {exc}", file=sys.stderr)
        return 3
    except netlist.ConnectivityError as exc:
        print(f"✗ 画布网表不可用: {exc}", file=sys.stderr)
        return 2

    art = _xcheck_csv(payload, workdir)
    if payload.get("ac") and not args.no_png:
        ac = payload["ac"]
        if args.topo == "sallen_key":
            label = (f"R1=R2={result.get('R1_human', '')}  C1={result.get('C1_human', '')}"
                     f"  C2={result.get('C2_human', '')}  Q={result.get('q_actual', 0):.3g}")
        else:
            label = (f"R={result.get('R_human', '')}  C={result.get('C_human', '')}")
        art["png"] = simulate.plot_compare_png(
            ac["f_hz"], ac["analytic_db"], ac["spice_db"],
            str(workdir / "compare.png"),
            title=f"{args.topo}  analytic vs ngspice   {label}",
            fc_a=ac["fc_analytic_hz"], fc_s=ac["fc_spice_hz"])
    payload["artifacts"] = art
    if args.report:
        extras = {"spice": _xcheck_report_payload(payload),
                  "topology_meta": _topology_meta(args.topo)}
        if parts:
            extras["params"] = parts
        r = report.design_report(result, extras)
        jp, mp = report.write(r, str(outdir), args.report)
        payload["artifacts"].update({"report_json": jp, "report_md": mp})

    if args.json:
        _dump(payload)
        return 0 if payload["verdict"] == "match" else 2

    for w in result.get("warnings", []):
        print(f"  ⚠ {w}")
    _print_xcheck(payload)
    for name, path in art.items():
        print(f"  {name}: {path}")
    return 0 if payload["verdict"] == "match" else 2



# ---------------------------------------------------------------------------
# 阶段 3：落图与对账
# ---------------------------------------------------------------------------

_REF_PREFIX = {"R": "R", "C": "C", "R1": "R", "R2": "R", "C1": "C", "C2": "C",
               "CIN": "C", "COUT": "C", "CBYP": "C", "U": "U"}


def _alloc_refs(roles: list[str], used: set[str]) -> tuple[dict[str, str], list[str]]:
    """按项目内已用位号分配新位号（避免平台自动改名，保证设计=画布）。

    同一个前缀（如分压的 R1/R2）连续找空位；不跨前缀抢号。
    """
    refs: dict[str, str] = {}
    notes: list[str] = []
    next_i: dict[str, int] = {}
    for role in roles:
        prefix = _REF_PREFIX.get(role, role[:1])
        i = next_i.get(prefix, 1)
        start = i
        while f"{prefix}{i}" in used:
            i += 1
        ref = f"{prefix}{i}"
        used.add(ref)
        next_i[prefix] = i + 1
        refs[role] = ref
        if i != start:
            notes.append(f"位号避让：{role} 用 {ref}（{prefix}{start} 起的前 {i-start} 个位号已被占用）")
    return refs, notes


def _part_meta(parts: list[dict]) -> dict[str, dict]:
    """参数表记录 + 器件库身份（sch place 需要 libraryUuid + uuid）。"""
    lcscs = [p["lcsc"] for p in parts if p.get("lcsc")]
    devices = canvas.resolve_devices(lcscs)
    out: dict[str, dict] = {}
    for p in parts:
        dev = devices[p["lcsc"]]
        out[p["role"]] = {
            "lcsc": p["lcsc"],
            "mpn": p["mpn"],
            # 用参数表里的写法（手册/库记录同源）：画布若与它不一致，是**发现**，
            # 不是自动对齐——落图对账不能自我实现。
            "value": p["value"],
            "libraryUuid": dev["libraryUuid"],
            "uuid": dev["uuid"],
        }
    return out


def _build_design(topo: str, result: dict, parts: list[dict]) -> design.Design:
    bound = {p["role"] for p in parts}
    used = canvas.used_designators()
    if topo == "rc_lpf":
        if not {"R", "C"} <= bound:
            raise design.DesignError(
                "落图要求同时绑定 R 与 C：--r-part <LCSC> --c-part <LCSC>。"
                "没有料号 = 画布上没有可放置的符号，不能用相似器件顶替")
        refs, notes = _alloc_refs(["R", "C"], used)
        return design.rc_lpf_design(result, refs=refs, part_meta=_part_meta(parts),
                                    notes=notes)
    if topo == "divider":
        if not {"R1", "R2"} <= bound:
            raise design.DesignError(
                "分压落图要求同时绑定 R1 与 R2：--r1-part <LCSC> --r2-part <LCSC>。"
                "只绑一颗时另一颗是反解出来的，画布上仍然缺一个真实料号")
        refs, notes = _alloc_refs(["R1", "R2"], used)
        return design.divider_design(result, refs=refs, part_meta=_part_meta(parts),
                                     notes=notes)
    if topo == "sallen_key":
        need = {"R1", "R2", "C1", "C2"}
        if not need <= bound:
            raise design.DesignError(
                "Sallen-Key 落图要求四颗无源件 + 运放都绑定："
                "--r1-part/--r2-part/--c1-part/--c2-part/--opamp-part。"
                "缺任何一颗都意味着画布上有一个反解出来的值，那不是可采购的设计")
        opamp = result.get("opamp_part")
        if not opamp:
            raise design.DesignError(
                "Sallen-Key 落图需要 --opamp-part <LCSC>："
                "运放没有料号就没有符号与引脚映射，不能拿通用符号顶替")
        # 库身份是引脚映射的前提：器件库换了版本，symbol 可能换脚，
        # 而芯片库里的映射是"当时回读过的"。不一致就停，不按旧映射硬接。
        dev = canvas.resolve_devices([opamp["lcsc"]])[opamp["lcsc"]]
        if (dev.get("uuid") != opamp.get("uuid")
                or dev.get("libraryUuid") != opamp.get("libraryUuid")):
            raise design.DesignError(
                f"芯片库 {opamp['lcsc']} 的库身份与当前器件库不一致"
                f"（库 {opamp.get('libraryUuid')}/{opamp.get('uuid')} vs "
                f"当前 {dev.get('libraryUuid')}/{dev.get('uuid')}）："
                "symbol 可能已换脚，先重新核对引脚映射再落图")
        refs, notes = _alloc_refs(["R1", "R2", "C1", "C2", "U"], used)
        return design.sallen_key_design(
            result, refs=refs, part_meta=_part_meta(parts),
            opamp=opamp, notes=notes)
    if topo == "ldo_stability":
        if not result.get("cin_part"):
            raise design.DesignError(
                "LDO 落图要求输入电容 --cin-part <LCSC>：稳定性判据只看输出端，"
                "但一张没有输入滤波的 LDO 图就是 10 §4 记的失败模式——"
                "判据的输入 ≠ 设计的输入（v0.15 §10 拍板 1）")
        if result.get("cout_uf") is None:
            raise design.DesignError(
                "LDO 落图要求输出电容 --cout-part <LCSC>：没有它就没有稳定性判定的对象")
        chip = result.get("part") or {}
        # 库身份是引脚归属的前提：器件库换了版本，symbol 可能换脚，
        # 而芯片库里的映射是"当时导出过的"。不一致就停（与 SK 同一条，ADR-026）。
        dev = canvas.resolve_devices([chip["lcsc"]])[chip["lcsc"]]
        if (dev.get("uuid") != chip.get("uuid")
                or dev.get("libraryUuid") != chip.get("libraryUuid")):
            raise design.DesignError(
                f"芯片库 {chip['lcsc']} 的库身份与当前器件库不一致"
                f"（库 {chip.get('libraryUuid')}/{chip.get('uuid')} vs "
                f"当前 {dev.get('libraryUuid')}/{dev.get('uuid')}）："
                "symbol 可能已换脚，先重跑 tools/symbol_pins.py 核对再落图")
        roles = ["U", "CIN", "COUT"]
        if result.get("cbyp_part"):
            roles.append("CBYP")
        refs, notes = _alloc_refs(roles, used)
        meta = _part_meta([p for p in parts if p.get("role") != "U"])
        return design.ldo_design(result, refs=refs, part_meta=meta, notes=notes)
    raise design.DesignError(
        f"落图还不支持拓扑 {topo}（当前：rc_lpf / divider / sallen_key / ldo_stability）")


def _assert_page_empty(page_uuid: str, label: str) -> None:
    """落图只写空页：不在已有电路上叠画，也让「同一份 playbook 跑两遍」不可能。

    这一步放在生成产物之前——否则一次失败的落图会覆盖掉上一次成功的计划。
    """
    read = canvas.read_page(page_uuid)["result"]
    parts = [c for c in (read.get("components") or [])
             if c.get("componentType") == "part"]
    if parts:
        names = "、".join(sorted(c.get("designator") or "?" for c in parts)[:8])
        raise design.DesignError(
            f"目标页 {label} 已有 {len(parts)} 个器件（{names}…）：落图只写空页。"
            "换一页（--page），或先清空该页再落——不在别人的图上叠画")


def _deck_cross_check(topo: str, result: dict) -> tuple[netlist.Deck, list[str]]:
    """同一组数值生成 deck，并核对「要落的」与「仿的」逐项同源。"""
    rl = math.inf if result.get("rl_ohm") is None else result["rl_ohm"]
    if topo == "rc_lpf":
        deck = netlist.rc_lpf_deck(result["R"], result["C"], result["rs_ohm"], rl,
                                   fmin=10, fmax=1e6)
    elif topo == "divider":
        deck = netlist.divider_deck(result["vin"], result["R1"], result["R2"], rl)
    elif topo == "sallen_key":
        deck = netlist.sallen_key_deck(
            result["R1"], result["R2"], result["C1"], result["C2"],
            result["rs_ohm"], rl, fmin=10, fmax=1e6)
    else:
        raise design.DesignError(f"没有 {topo} 的 deck 生成器")
    return deck, deck.check()


def _design_part_values(topo: str, result: dict) -> list[tuple[str, str, float]]:
    """模型侧的 (role, kind, value)：用于和画布上的器件按类型+数值配对。"""
    if topo == "rc_lpf":
        return [("R", "resistor", float(result["R"])),
                ("C", "capacitor", float(result["C"]))]
    if topo == "divider":
        return [("R1", "resistor", float(result["R1"])),
                ("R2", "resistor", float(result["R2"]))]
    raise design.DesignError(f"没有 {topo} 的画布配对规则")


def _match_refs(wanted: list[tuple[str, str, float]],
                values: dict[str, dict], rel: float = 1e-6):
    """把设计角色配到画布位号：按 (类型, 数值) 唯一匹配，配不上就报错。"""
    mapping: dict[str, str] = {}
    problems: list[str] = []
    used: set[str] = set()
    for role, kind, val in wanted:
        hit = None
        for ref, meta in sorted(values.items()):
            if ref in used:
                continue
            k = meta.get("kind")
            if not k:
                k = {"R": "resistor", "C": "capacitor"}.get(ref[:1].upper())
            if k != kind:
                continue
            try:
                v = netlist.parse_component_value(meta.get("value"))
            except netlist.ConnectivityError:
                continue
            if abs(v - val) <= rel * max(abs(val), 1e-30):
                hit = ref
                break
        if hit is None:
            problems.append(
                f"设计里的 {role}={units.fmt(val, 'F' if kind == 'capacitor' else 'Ω')} "
                f"在画布上找不到同类型同数值的器件")
        else:
            used.add(hit)
            mapping[role] = hit
    return mapping, problems


def _build_canvas_deck(args: argparse.Namespace, result: dict,
                       parts: list[dict]) -> dict:
    """读画布 connectivity + 器件 Value，生成 deck 并与模型 deck 结构核对。"""
    if result.get("C_nominal") is not None:
        raise ParamError(
            "画布 deck 的元件值是标称值，偏压是工作点修正，两者不能混在一起："
            "请去掉 --from-canvas（用模型 deck 对拍），或去掉 --bias-v（只核对画布结构）")
    page_uuid = canvas.resolve_page(args.page)
    conn = canvas.connectivity(page_uuid)
    values = canvas.components_with_values(page_uuid)
    table = ParamTable()
    for ref, meta in values.items():
        rec = table.get(meta.get("lcsc") or "")
        if rec:
            meta["kind"] = rec.kind
    wanted = _design_part_values(args.topo, result)
    mapping, ref_problems = _match_refs(wanted, values)
    boundary, boundary_notes = netlist.boundary_elements(args.topo, result)

    if args.topo == "rc_lpf":
        analyses = ("ac", "op", "tran")
        rl = math.inf if result["rl_ohm"] is None else float(result["rl_ohm"])
        tstop, tstep = xcheck._timing(float(result["R"]), float(result["C"]),
                                      float(result["rs_ohm"]), rl, 0.0,
                                      float(result["fc_actual_hz"]))
    else:
        analyses = ("op",)
        tstop = tstep = None
    cdeck = netlist.from_connectivity(
        conn, values, topology=args.topo, boundary=boundary,
        analyses=analyses, tstop=tstop, tstep=tstep)
    mdeck, mproblems = _deck_cross_check(args.topo, result)
    structure = (netlist.isomorphic(mdeck.text, cdeck.text, name_map=mapping)
                 if not ref_problems else list(ref_problems))

    expected: dict[str, float] = {}
    for role, _kind, val in wanted:
        if role in mapping:
            expected[mapping[role]] = val
    for b in boundary:
        if b.get("value") is not None:
            expected[b["name"]] = float(b["value"])
    value_problems = []
    for name, want in expected.items():
        got = cdeck.values.get(name)
        if got is None:
            value_problems.append(f"画布 deck 缺少 {name}")
        elif abs(got - want) > 1e-9 * max(abs(want), 1e-30):
            value_problems.append(f"{name} 数值：画布 {got!r} / 模型 {want!r}")
    readback = cdeck.check()

    rows = [
        {"name": "ref_match", "value": f"{len(mapping)}/{len(wanted)}",
         "limit": "全部配对", "pass": not ref_problems,
         "note": "；".join(ref_problems)},
        {"name": "canvas_values", "value": f"{len(expected) - len(value_problems)}/{len(expected)}",
         "limit": "全部一致", "pass": not value_problems,
         "note": "；".join(value_problems)},
        {"name": "canvas_structure", "value": "同构" if not structure else "不同",
         "limit": "节点可改名后等价", "pass": not structure,
         "note": "；".join(structure)},
        {"name": "deck_readback", "value": f"{len(readback)} 处",
         "limit": "0 处", "pass": not readback,
         "note": "；".join(readback)},
    ]
    return {
        "page": {"uuid": page_uuid, "label": args.page},
        "mapping": mapping,
        "canvas": {"parts": {r: {"lcsc": v.get("lcsc"), "value": v.get("value")}
                             for r, v in sorted(values.items())},
                   "nets": sorted(n["name"] for n in conn.get("nets") or [])},
        "criteria": rows,
        "model_deck": {"path": None, "text": mdeck.text, "values": mdeck.values,
                       "assertions": mproblems},
        "canvas_deck": {"path": None, "text": cdeck.text, "values": cdeck.values,
                        "origin": "canvas", "notes": boundary_notes},
        "verdict": "match" if all(r["pass"] for r in rows) else "mismatch",
        "_deck": cdeck,
    }


def _strip_deck_texts(info: dict) -> None:
    """报告/JSON 里不重复放大段网表文本（文件里已经有了）。"""
    for key in ("model_deck", "canvas_deck"):
        block = info.get(key)
        if isinstance(block, dict):
            block.pop("text", None)


def _print_canvas_deck(info: dict) -> None:
    page = info["page"]
    print(f"页面: {page['label']}（{page['uuid']}）")
    print(f"画布器件: " + "、".join(
        f"{r}={v.get('value')}({v.get('lcsc')})" for r, v in info["canvas"]["parts"].items()))
    print(f"画布网络: " + "、".join(info["canvas"]["nets"]))
    print(f"角色→位号: " + "、".join(f"{k}→{v}" for k, v in info["mapping"].items()))
    for r in info["criteria"]:
        mark = "✓" if r["pass"] else "✗"
        print(f"  {mark} {r['name']:16} {r['value']}  （要求 {r['limit']}）"
              + (f"  {r['note']}" if r.get("note") else ""))
    print(f"结论: {info['verdict']}（画布 deck 与模型 deck 结构"
          + ("等价" if info["verdict"] == "match" else "不等价") + "）")


def cmd_deck(args: argparse.Namespace) -> int:
    result, parts = _solve_from_args(args)
    if result.get("feasibility") == "infeasible":
        print("✗ 无解，无法生成 deck")
        for e in result.get("errors", []):
            print("  " + e)
        return 2
    if args.topo in ("sallen_key", "ldo_stability"):
        print(f"✗ deck 暂不支持 {args.topo}：画布 deck 只映射 rc_lpf/divider；"
              "模型 deck 请用 xcheck", file=sys.stderr)
        return 2
    if not args.page:
        print("✗ deck 需要 --page：读的是画布，不是本地模型", file=sys.stderr)
        return 2
    info = _build_canvas_deck(args, result, parts)
    info.pop("_deck", None)
    outdir = Path(args.out or "out") / "deck" / (args.report or f"{args.topo}_canvas")
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "model.cir").write_text(info["model_deck"]["text"], encoding="utf-8")
    (outdir / "canvas.cir").write_text(info["canvas_deck"]["text"], encoding="utf-8")
    info["model_deck"]["path"] = str(outdir / "model.cir")
    info["canvas_deck"]["path"] = str(outdir / "canvas.cir")
    _strip_deck_texts(info)
    if args.probe_export:
        ok, detail = canvas.spice_netlist_export()
        info["platform_export"] = {"available": ok, "detail": detail}
    (outdir / "deck.json").write_text(
        json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    info["artifacts"] = {"dir": str(outdir),
                         "model": str(outdir / "model.cir"),
                         "canvas": str(outdir / "canvas.cir")}
    if args.report:
        extras = {"canvas_deck": info, "topology_meta": _topology_meta(args.topo),
                  "params": parts}
        r = report.design_report(result, extras)
        jp, mp = report.write(r, str(outdir), args.report)
        info["artifacts"].update({"report_json": jp, "report_md": mp})
    if args.json:
        _dump(info)
    else:
        _print_canvas_deck(info)
        if "platform_export" in info:
            pe = info["platform_export"]
            print(f"平台导出 sch netlist --type spice: "
                  + ("可用" if pe["available"] else f"不可用（{pe['detail']}）"))
        print(f"deck: {info['artifacts']['model']}  {info['artifacts']['canvas']}")
    return 0 if info["verdict"] == "match" else 2


def _do_reconcile(d: design.Design, page_uuid: str) -> dict:
    read = canvas.read_page(page_uuid)["result"]
    values = canvas.components_with_values(page_uuid)
    chk = canvas.check(page_uuid)
    return reconcile.compare(d, read, values, chk)


def _print_plan(d: design.Design, page_uuid: str, pb: dict, deck_problems: list[str],
                design_problems: list[str], plan_path: str, pb_path: str,
                deck_note: str | None = None) -> None:
    print(f"拓扑: {d.topology}  页面: {page_uuid}")
    print(f"设计网表: {len(d.parts)} 器件 / {len(d.nets)} 网络 / "
          f"{len(d.externals)} 个板外边界")
    for p in d.parts:
        print(f"  {p.ref:4} {p.role:4} {p.display:8} {p.lcsc}  "
              f"{p.mpn}  lib={p.lib_uuid} dev={p.device_uuid}")
    for n in d.nets:
        print(f"  网络 {n.name:4} {design.NET_KIND_LABEL[n.kind]:6} {' '.join(n.pins)}")
    if d.externals:
        print("  板外（进 deck，不落图）: "
              + "、".join(f"{e.role}={e.display}" for e in d.externals))
    ok = not deck_problems and not design_problems
    label = deck_note or "deck 交叉核对"
    verdict = ("一致（要落的与算的是同一组数、同一套引脚）" if deck_note
               else "一致（要落的与仿的是同一组数）")
    print(f"{label}: {verdict if ok else '✗ 不一致'}")
    for line in deck_problems + design_problems:
        print(f"  ✗ {line}")
    s = playbook.summary(pb)
    print(f"playbook: {pb_path}（{s['steps']} 步：guard {s['guard']} / "
          f"place {s['place']} / connect {s['connect']} / save {s['save']} / "
          f"verify {s['verify']}）")
    print(f"plan: {plan_path}")
    for note in d.notes:
        print(f"  ⚠ {note}")


def _print_reconcile(payload: dict, page_uuid: str) -> None:
    c = payload["canvas"]
    print(f"回读: 页面 {page_uuid}，{len(c['parts'])} 器件 / {len(c['nets'])} 网络")
    print("画布上实际是:")
    for ref, v in c["parts"].items():
        print(f"  {ref:4} {str(v.get('lcsc')):11} "
              f"{v.get('value') or v.get('mpn') or '—'}")
    for name, pins in c["nets"].items():
        print(f"  网络 {name:6} {' '.join(pins)}")
    bad = [x for x in payload["criteria"] if not x["pass"]]
    for x in payload["criteria"]:
        mark = "✓" if x["pass"] else "✗"
        print(f"  {mark} {x['name']:12} {x['value']}  （要求 {x['limit']}）")
    if payload["diff"]:
        print("差异:")
        for line in payload["diff"]:
            print(f"  - {line}")
    if payload.get("advisories"):
        print("版式（不影响电气对账）: " + "，".join(payload["advisories"]))
    print(f"结论: {payload['verdict']}（{len(payload['criteria'])} 条判据，"
          f"{len(bad)} 条未通过）")


def _origin(text: str) -> tuple[float, float]:
    try:
        x, y = (float(v) for v in str(text).split(","))
    except Exception as exc:
        raise ParamError(f"--origin 应形如 200,300，收到 {text!r}") from exc
    return (x, y)


def _plan_result_summary(plan: dict) -> dict:
    """reconcile 的独立报告没有"求解结果"一节，用计划里的设计摘要代替。"""
    d = plan.get("design") or {}
    return {
        "topology": d.get("topology"),
        "source": "design netlist（落图计划）",
        "parts": [f"{p['ref']}={p['display']}({p['lcsc']})" for p in d.get("parts") or []],
        "externals": [f"{e['role']}={e.get('display') or e['value']}"
                      for e in d.get("externals") or []],
    }


def _params_from_plan(plan: dict) -> list[dict]:
    """reconcile 的独立报告：从计划里的设计网表重建"参数出处"（不重新求解）。

    计划里只有 LCSC/位号；容差/来源/曲线仍从参数表与芯片库取，
    所以报告里的每个数字还是同一份出处，不是抄计划里的显示值。
    """
    table = ParamTable()
    out: list[dict] = []
    for p in (plan.get("design") or {}).get("parts") or []:
        role, ref, lcsc = p.get("role"), p.get("ref"), p.get("lcsc")
        if p.get("kind") == "opamp":
            try:
                prov = ChipTable().require(lcsc).provenance()
            except ChipError:
                prov = {"role": role, "lcsc": lcsc, "mpn": p.get("mpn"),
                        "value": p.get("display"),
                        "source": "芯片库缺该条目（计划里的历史料？）"}
        elif p.get("kind") == "ldo":
            # LDO 的 U 同样不在参数表里：来源是芯片库条目（压差/热阻/窗口 + 引脚表）
            try:
                prov = LdoTable().require(lcsc).provenance(role or "U")
            except ChipError:
                prov = {"role": role, "lcsc": lcsc, "mpn": p.get("mpn"),
                        "value": p.get("display"),
                        "source": "LDO 芯片库缺该条目（计划里的历史料？）"}
        else:
            rec = table.get(lcsc) if lcsc else None
            prov = (rec.provenance(role) if rec else
                    {"role": role, "lcsc": lcsc, "mpn": p.get("mpn"),
                     "value": p.get("display"), "source": "参数表缺该记录"})
        out.append({**prov, "ref": ref or role})
    return out


def cmd_layout(args: argparse.Namespace) -> int:
    result, parts = _solve_from_args(args)
    if result.get("feasibility") == "infeasible":
        print("✗ 无解，无法落图")
        for e in result.get("errors", []):
            print("  " + e)
        return 2
    if args.topo == "ldo_stability":
        # LDO 落图的两个前提：CIN 必填（判据的输入 ≠ 设计的输入），COUT 是判定对象。
        if not result.get("cin_part"):
            raise design.DesignError(
                "LDO 落图要求输入电容 --cin-part <LCSC>（只落图 + 耐压降额，"
                "不进稳定性判据）：没有输入滤波的 LDO 图是 10 §4 记的失败模式")
        if result.get("cout_uf") is None:
            raise design.DesignError(
                "LDO 落图要求输出电容 --cout-part <LCSC>：没有它就没有稳定性判定的对象")
    if args.topo == "sallen_key":
        bound = {p["role"] for p in parts}
        missing = [f"--{r.lower()}-part" for r in ("R1", "R2", "C1", "C2")
                   if r not in bound]
        if missing or not result.get("opamp_part"):
            need = missing + ([] if result.get("opamp_part") else ["--opamp-part"])
            raise design.DesignError(
                "Sallen-Key 落图要求四颗无源件 + 运放都绑定（缺 "
                + "、".join(need)
                + "）：反解出来的值在画布上没有可采购的符号，不能落图")
    page_uuid = canvas.resolve_page(args.page)
    _assert_page_empty(page_uuid, args.page)
    d = _build_design(args.topo, result, parts)
    # 报告里的"位号"用画布位号（R5/C4/U2），不是模型角色（R1/C1/U）；
    # 运放不在参数表里，单独把芯片库条目补进来，否则报告会漏掉 U 的出处。
    ref_by_role = {p.role: p.ref for p in d.parts}
    parts = [dict(p, ref=ref_by_role.get(p["role"], p.get("role")))
             for p in parts]
    if result.get("opamp_part"):
        parts.append({**result["opamp_part"], "ref": ref_by_role.get("U")})
    if args.topo == "ldo_stability":
        # 无 deck：LDO 的判定是直流工作点 + 手册窗口，没有可扫的传递函数。
        # 同源核对换成「值 + 引脚映射」，证明不了的部分（没有 AC 网表）写进报告，
        # 而不是把这一节删掉让它看起来都过了（ADR-031）。
        deck = None
        deck_problems = []
        deck_note = "同源核对（值 + 引脚映射；本拓扑无 deck）"
        design_problems = d.assert_values_match(result, chip=result.get("part"))
    else:
        deck, deck_problems = _deck_cross_check(args.topo, result)
        deck_note = None
        design_problems = d.assert_deck_matches(deck.values, deck.meta)

    outdir = Path(args.out or "out") / "layout" / (args.report or args.topo)
    outdir.mkdir(parents=True, exist_ok=True)
    pb_path = str(outdir / "playbook.json")
    plan_path = str(outdir / "plan.json")
    # deck 与落图一起留档：报告可查"仿的是哪份网表"（LDO 没有网表，不写空文件）
    deck_block = None
    if deck is not None:
        deck_path = outdir / "deck.cir"
        deck_path.write_text(deck.text, encoding="utf-8")
        deck_block = {
            "path": str(deck_path),
            "values": deck.values,
            "assertions": deck_problems,
            "design_assertions": design_problems,
        }
    else:
        deck_block = {
            "path": None, "values": {},
            "assertions": deck_problems,
            "design_assertions": design_problems,
            "method": "values+pins（LDO 无 AC/瞬态网表，不做 deck 对拍）",
        }
    pb = playbook.build(d, page_uuid,
                        origin=_origin(args.origin), dx=args.dx)
    playbook.write(pb, pb_path)
    plan = {
        "schemaVersion": 1,
        "page": {"uuid": page_uuid, "label": args.page},
        "result": result,
        "design": d.to_dict(),
        "playbook": pb_path,
        "deck": deck_block,
    }
    Path(plan_path).write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n",
                               encoding="utf-8")

    if not args.json:
        _print_plan(d, page_uuid, pb, deck_problems, design_problems, plan_path,
                    pb_path, deck_note)
        if result.get("C_nominal") is not None:
            print(f"  偏压后 C = {result['C_eff_human']}（标称 {result['C_nominal_human']}；"
                  "deck 用有效值，画布仍放标称料）")

    if deck_problems or design_problems:
        # 要落的和仿的不是同一组数：不写画布（ADR-012）
        print("✗ 交叉核对未通过，拒绝落图：先修模型/deck，不要落一张算不准的图")
        return 2

    if not args.apply:
        if args.json:
            _dump({"plan": plan, "playbook": pb, "applied": False})
        else:
            print("未写画布：加 --apply 才落图（先看计划，同意后再写）")
        return 0

    # 写画布不自己实现：只调 easyeda CLI（ADR-001）；写后必须回读（规则 2）
    applied = canvas.apply_playbook(pb_path, page=page_uuid, yes=True)
    payload = _do_reconcile(d, page_uuid)
    payload["page"] = {"uuid": page_uuid, "label": args.page}
    payload["playbook"] = {"path": pb_path, "summary": playbook.summary(pb),
                           "engine": applied}
    payload["applied"] = True

    if args.report:
        extras = {"layout": payload, "topology_meta": _topology_meta(args.topo),
                  "params": parts}
        r = report.design_report(result, extras)
        jp, mp = report.write(r, str(outdir), args.report)
        payload.setdefault("artifacts", {}).update({"report_json": jp, "report_md": mp})

    if args.json:
        _dump(payload)
    else:
        _print_reconcile(payload, page_uuid)
        if args.report:
            print(f"  报告: {payload['artifacts']['report_json']}  "
                  f"{payload['artifacts']['report_md']}")
    return 0 if payload["verdict"] == "match" else 2


def cmd_reconcile(args: argparse.Namespace) -> int:
    path = Path(args.plan)
    if not path.exists():
        print(f"✗ 找不到落图计划: {path}（先跑 layout 生成）", file=sys.stderr)
        return 2
    plan = json.loads(path.read_text(encoding="utf-8"))
    d = design.Design.from_dict(plan["design"])
    page_uuid = canvas.resolve_page(args.page or (plan.get("page") or {}).get("uuid") or "")
    payload = _do_reconcile(d, page_uuid)
    label = args.page or (plan.get("page") or {}).get("label") or page_uuid
    payload["page"] = {"uuid": page_uuid, "label": label}
    payload["playbook"] = {"path": plan.get("playbook"), "summary": None}
    payload["applied"] = False

    if args.report:
        outdir = Path(args.out or "out") / "layout" / args.report
        outdir.mkdir(parents=True, exist_ok=True)
        extras = {"layout": payload, "params": _params_from_plan(plan)}
        base = plan.get("result") or _plan_result_summary(plan)
        r = report.design_report(base, extras)
        jp, mp = report.write(r, str(outdir), args.report)
        payload["artifacts"] = {"report_json": jp, "report_md": mp}

    if args.json:
        _dump(payload)
    else:
        _print_reconcile(payload, page_uuid)
    return 0 if payload["verdict"] == "match" else 2


def _cond_text(rec) -> str:
    c = rec.conditions or {}
    keys = ("package", "dielectric", "voltage_rating", "color", "vr", "if",
            "impedance", "frequency")
    return " ".join(f"{k}={c[k]}" for k in keys if k in c)


def cmd_params(args: argparse.Namespace) -> int:
    table = ParamTable()
    if args.params_cmd == "list":
        recs = list(table.records.values())
        if args.kind:
            recs = [r for r in recs if r.kind == args.kind]
        if args.unknown:
            recs = [r for r in recs if not r.known]
        if args.json:
            _dump([r.to_dict() for r in recs])
            return 0
        print(f"{'LCSC':9} {'型号':24} {'值':12} {'容差':8} {'类型':10} 条件")
        for r in recs:
            print(f"{r.lcsc:9} {r.mpn:24} {str(r.value):12} "
                  f"{str(r.tolerance or 'unknown'):8} {r.kind:10} {_cond_text(r)}")
        print(f"\n共 {len(recs)} 条")
        return 0

    if args.params_cmd == "show":
        rec = table.require(args.lcsc)
        _dump({**rec.to_dict(), "path": str(table.path)})
        return 0

    if args.params_cmd == "audit":
        au = table.audit(args.threshold)
        if args.json:
            _dump(au)
            return 0 if au["ok"] else 1
        st = au["coverage"]
        print(f"参数表: {st['path']}")
        print(f"  条数 {st['count']}；已知容差 {st['known']} "
              f"({100*st['known_pct']:.1f}%)，硬阈值 {100*au['known_threshold']:.0f}%")
        print(f"  有容差语义 {st['tolerance_applicable']} 条，已知 "
              f"{st['applicable_known']} ({100*st['applicable_known_pct']:.1f}%)")
        print(f"  来源+日期 {st['with_source']}/{st['count']}；"
              f"手册页码 {st['with_datasheet_pages']}/{st['count']}；"
              f"显式分布 {st['with_distribution']}/{st['count']}")
        for kind, k in sorted(st["by_kind"].items()):
            print(f"  - {kind:10} {k['known']}/{k['count']}")
        print()
        if au["hard"]:
            print("✗ 必须修：")
            for x in au["hard"]:
                print("  - " + x)
        if au["warn"]:
            print("⚠ 已知缺口（显式列出，不静默通过）：")
            for x in au["warn"]:
                print("  - " + x)
        if au["ok"] and not au["warn"]:
            print("✅ 全部通过")
        elif au["ok"]:
            print("✅ 硬性门禁通过（有已知缺口，均已列出）")
        return 0 if au["ok"] else 1

    if args.params_cmd == "bias":
        rec = table.require(args.lcsc)
        ass = rec.dc_bias_assessment(args.voltage, args.temp)
        ratio = ass["factor"]
        status = ass["status"]
        if ratio is None:
            print(f"{rec.lcsc} {rec.mpn} @ {args.voltage:g}V: 不可评估（{status}）")
            rng = rec.dc_bias_range
            if rng:
                print(f"  曲线范围 0–{rng[1]:g}V（{rec.dc_bias_conditions()}）")
            print("  不把未知当 1.0；报告会标注“偏压降容未评估”")
            return 0
        nominal = rec.numeric_value() if rec.value else None
        eff = f"，有效容值 {units.fmt(nominal * ratio, 'F')} / 标称 {rec.value}" if nominal else ""
        print(f"{rec.lcsc} {rec.mpn} @ {args.voltage:g}V: "
              f"C/C0 = {ratio:.3f}{eff}")
        rng = rec.dc_bias_range or (0.0, 0.0)
        meta = rec.dc_bias_meta or {}
        print(f"  曲线: {len(rec.dc_bias)} 点，0–{rng[1]:g}V，"
              f"@ {rec.dc_bias_conditions()}（{meta.get('axis', 'delta_c_percent')} → C/C0）")
        if meta.get("source_url"):
            sha = (meta.get("curve_sha256") or "")[:12]
            print(f"  来源: {meta['source_url']}")
            print(f"        曲线指纹 {sha}…，取于 {meta.get('fetched_at')}，"
                  f"{meta.get('part_number_note', '')}".rstrip("，"))
        if meta.get("cross_checked_url"):
            print(f"  同源核对: {meta['cross_checked_url']}（逐点一致）")
        if args.temp is not None:
            print(f"  温度 {args.temp:g}℃：与曲线条件一致，可直接使用")
        return 0

    if args.params_cmd == "esr":
        rec = table.require(args.lcsc)
        freq = parse(args.freq)
        val, status = rec.esr_at(freq)
        if val is None:
            print(f"{rec.lcsc} {rec.mpn} @ {freq:g}Hz: 不可评估（{status}）")
            rng = rec.esr_range
            if rng:
                print(f"  曲线范围 {rng[0]:.3g}–{rng[1]:.3g}Hz（{rec.esr_conditions()}）")
            print("  不把未知当 0；报告会标注「ESR 未评估」")
            return 0
        print(f"{rec.lcsc} {rec.mpn} @ {freq:g}Hz: ESR = {val*1e3:.4g}mΩ")
        meta = rec.esr_meta or {}
        rng = rec.esr_range or (0.0, 0.0)
        print(f"  曲线: {len(rec.esr)} 点，{rng[0]:.3g}–{rng[1]:.3g}Hz，"
              f"@ {rec.esr_conditions()}（|Z|_R 的 R 曲线）")
        if meta.get("source_url"):
            sha = (meta.get("curve_sha256") or "")[:12]
            print(f"  来源: {meta['source_url']}")
            print(f"        曲线指纹 {sha}…，取于 {meta.get('fetched_at')}")
        if meta.get("cross_checked_url"):
            print(f"  同源核对: {meta['cross_checked_url']}（逐点一致）")
        cond = (meta.get("conditions") or {})
        if args.temp is not None and cond.get("temperature_c") is not None:
            if abs(args.temp - float(cond["temperature_c"])) > 1.0:
                print(f"  ⚠ 温度 {args.temp:g}℃ 与曲线条件 {float(cond['temperature_c']):g}℃ 不同："
                      "ESR 的温度依赖未建模，不能外推")
        return 0

    raise ParamError(f"未知 params 子命令: {args.params_cmd}")


def cmd_panel(args: argparse.Namespace) -> int:
    """打印面板地址与宿主接线方式；--serve 起服务，--bench 实测延迟。"""
    import os

    from . import panel as panel_mod

    token = os.environ.get("TRACE_TOKEN") or os.environ.get("EDA_DESIGN_TOKEN")
    base = f"http://{args.host}:{args.port}"
    query = []
    if args.topo != "rc_lpf":
        query.append(f"topo={args.topo}")
    if token:
        query.append(f"token={token}")
    url = f"{base}/panel/" + (("?" + "&".join(query)) if query else "")
    # 宿主 API 的 openIFrame(htmlFileName, …) 只接受**扩展包内**的 html 文件，
    # 不能直接把 <iframe src=…> 或远程 URL 传进去；真正的宿主接线是 `.eext`。
    snippet = (
        "// 宿主里请用扩展打开（openIFrame 只接受扩展包内的 html 文件）\n"
        "// 1) 打包并导入一次： ./bin/trace eext\n"
        "// 2) 起服务：            ./bin/trace serve --port 8765\n"
        "// 3) 菜单：              高级 → trace → 打开设计面板")

    if args.bench:
        bench = panel_mod.bench({"topo": args.topo}, n=20)
        if args.json:
            _dump({"ok": True, **bench})
        else:
            print(f"analyze × {bench['n']}：p50 {bench['p50_ms']}ms  p95 {bench['p95_ms']}ms  "
                  f"max {bench['max_ms']}ms（预算 {bench['budget_ms']}ms）")
        if not args.serve:
            return 0

    if args.serve:
        from .server import serve
        serve(args.host, args.port)
        return 0

    if args.json:
        _dump({"ok": True, "url": url, "snippet": snippet,
               "token_required": bool(token)})
        return 0
    print(f"面板地址: {url}")
    print(f"鉴权: {'Bearer token（已设置 TRACE_TOKEN）' if token else '未设置 token（仅本机，无鉴权）'}")
    print("\n宿主接线（v0.8：.eext，不用手打片段）:")
    print(snippet)
    print("\n先起服务: ./bin/trace serve --port %d" % args.port)
    return 0


def cmd_eext(args: argparse.Namespace) -> int:
    """把 eext/ 打成 .eext（确定性的字节；版本从包内 __version__ 注入）。"""
    from . import eext as eext_mod

    try:
        result = eext_mod.build(args.out)
    except eext_mod.EextError as exc:
        print(f"✗ 扩展包构建失败: {exc}", file=sys.stderr)
        return 2

    if args.json:
        _dump({"ok": True, **result})
        return 0

    print(f"扩展包: {result['path']}（{result['bytes']} 字节，v{result['version']}）")
    print(f"sha256: {result['sha256']}")
    print("\n安装（一次）:")
    print("  1. EasyEDA Pro → 高级 → 扩展管理器 → 导入 .eext")
    print("  2. 启用「trace 面板」→ 配置 → 勾选「允许外部交互」")
    print("  3. 起服务: ./bin/trace serve --port 8765")
    print("  4. 菜单: 高级 → trace → 打开设计面板（可在扩展设置里勾「显示在顶部菜单」）")
    print("\n版本门禁: 扩展与服务版本不一致、服务没起时都不会开窗，"
          "并说明该更新哪一边。")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .server import serve
    serve(args.host, args.port)
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="trace",
                                description="原理图设计求解器 + 仿真（数值可审计）")
    p.add_argument("--version", action="version", version=f"trace {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    pd = sub.add_parser("doctor", help="环境与数据体检")
    pd.add_argument("--json", action="store_true",
                    help="机读输出（同一份 checks 渲染两遍；缺项给 null + reason）")
    pd.set_defaults(func=cmd_doctor)

    for name, help_text in (("solve", "给定指标反解元件值"),
                            ("simulate", "AC 扫频 + 容差包络 + Monte Carlo"),
                            ("xcheck", "解析法 vs ngspice 对拍（阶段 2）"),
                            ("layout", "落图：设计网表 → playbook（--apply 才写画布）"),
                            ("deck", "从画布 connectivity 生成 deck，并与模型 deck 结构核对")):
        s = sub.add_parser(name, help=help_text)
        s.add_argument("--topo", required=True, choices=sorted(REGISTRY))
        s.add_argument("--json", action="store_true")
        s.add_argument("--out", default="out")
        s.add_argument("--report", default=None, help="写报告的前缀名")
        s.add_argument("--c-series", default="E12", choices=["E6", "E12", "E24", "E48", "E96"])
        s.add_argument("--r-series", default="E96", choices=["E6", "E12", "E24", "E48", "E96"])
        s.add_argument("--r-part", default=None,
                       help="绑定真实电阻料号（LCSC C 编号），值/容差都取自参数表")
        s.add_argument("--c-part", default=None,
                       help="绑定真实电容料号（LCSC C 编号），值/容差都取自参数表")
        s.add_argument("--r1-part", default=None,
                       help="分压 R1 / Sallen-Key R1 的 LCSC 料号")
        s.add_argument("--r2-part", default=None,
                       help="分压 R2 / Sallen-Key R2 的 LCSC 料号")
        s.add_argument("--c1-part", default=None,
                       help="Sallen-Key C1 的 LCSC 料号（四颗必须一起给）")
        s.add_argument("--c2-part", default=None,
                       help="Sallen-Key C2 的 LCSC 料号（四颗必须一起给）")
        s.add_argument("--opamp-part", default=None,
                       help="Sallen-Key 运放的 LCSC 料号（芯片库：库身份+引脚映射+规格）")
        s.add_argument("--bias-v", type=float, default=None,
                       help="电容直流偏压工作点（V）；需 --c-part，缺曲线即报错")
        s.add_argument("--temp", type=float, default=None,
                       help="环境温度 ℃；电阻温漂进 MC 额外不确定度，不改名义值")
        # rc_lpf
        s.add_argument("--fc", help="目标截止频率，如 1k")
        s.add_argument("--rs", default="0", help="源阻抗，如 1k")
        s.add_argument("--rl", default="inf", help="负载阻抗，如 10k / inf")
        s.add_argument("--c-min", default="100p")
        s.add_argument("--c-max", default="10u")
        s.add_argument("--r-min", default="10")
        s.add_argument("--r-max", default="1M")
        # divider
        s.add_argument("--vin")
        s.add_argument("--vout")
        s.add_argument("--r-total")
        s.add_argument("--i-ma")
        # sallen_key
        s.add_argument("--q", default=None,
                       help="Sallen-Key 的品质因数（如 0.707）；不猜默认值")
        # ldo_stability
        s.add_argument("--part", default=None,
                       help="LDO 的 LCSC 料号（芯片库 ldos.json：压差/热阻/ESR 窗口）")
        s.add_argument("--cout-part", default=None,
                       help="输出电容的 LCSC 料号（参数表：容值 + ESR 曲线 + 偏压降容）")
        s.add_argument("--cin-part", default=None,
                       help="输入电容的 LCSC 料号：只落图 + 耐压降额余量（layout 时必填）")
        s.add_argument("--cbyp-part", default=None,
                       help="旁路电容（100nF）的 LCSC 料号：只落图，不进模型")
        s.add_argument("--iout", default=None, help="负载电流（A），如 0.5 / 500m")
        s.add_argument("--ta", default=None, help="环境温度（℃）")
        s.add_argument("--esr-freq", default=None,
                       help="判定稳定性时取 ESR 的频率（默认 100k，工程假设）")
        s.add_argument("--vout-pk", default=None,
                       help="输出峰值电压（V）：用于 SR / Iout 要求；不给就标未评估")
        s.add_argument("--opamp-gbw", default=None,
                       help="候选运放 GBW（如 10M）：与 requirements 逐条核对")
        s.add_argument("--opamp-sr", type=float, default=None,
                       help="候选运放压摆率，单位 V/µs（不是 V/s）")
        s.add_argument("--opamp-iout-ma", type=float, default=None,
                       help="候选运放输出电流能力，单位 mA")
        if name == "simulate":
            s.add_argument("--fmin", default="10")
            s.add_argument("--fmax", default="1M")
            s.add_argument("--points", type=int, default=61)
            s.add_argument("--mc", type=int, default=200)
            s.add_argument("--tol-r", default=None,
                           help="覆盖电阻容差（默认从参数表取；未绑定器件时 1%%）")
            s.add_argument("--tol-c", default=None,
                           help="覆盖电容容差（默认从参数表取；未绑定器件时 10%%）")
            s.add_argument("--dist", default="auto", choices=["auto", "uniform", "normal"],
                           help="MC 分布：auto=按参数表（缺省 uniform）")
            s.add_argument("--no-png", action="store_true")
        if name == "xcheck":
            s.add_argument("--fmin", default="10")
            s.add_argument("--fmax", default="1M")
            s.add_argument("--ppd", type=int, default=10,
                           help="AC 每十倍频点数（ngspice ac dec）")
            s.add_argument("--tol-pct", type=float, default=None,
                           help="对拍阈值（百分比，默认 5）")
            s.add_argument("--esl", default="0",
                           help="串联 ESL（如 10u），用于观察振铃/过冲；0 表示理想一阶")
            s.add_argument("--no-tran", action="store_true", help="跳过瞬态对拍")
            s.add_argument("--no-png", action="store_true")
            s.add_argument("--from-canvas", action="store_true",
                           help="SPICE 侧改用画布 connectivity 生成的 deck（需 --page）")
            s.add_argument("--page", default=None, help="--from-canvas 时的原理图页")
        if name == "deck":
            s.add_argument("--page", required=True,
                           help="要读的原理图页（uuid 或页名）")
            s.add_argument("--probe-export", action="store_true",
                           help="顺带探测平台 sch netlist --type spice 是否可用")
        if name == "layout":
            s.add_argument("--page", required=True,
                           help="目标原理图页（uuid 或页名）；落图只写这一页")
            s.add_argument("--apply", action="store_true",
                           help="真的写画布（默认只生成计划与 playbook）")
            s.add_argument("--origin", default="200,300",
                           help="落图网格原点，形如 200,300")
            s.add_argument("--dx", type=float, default=120.0,
                           help="器件间距（图纸单位）")
        funcs = {"solve": cmd_solve, "simulate": cmd_simulate,
                 "xcheck": cmd_xcheck, "layout": cmd_layout, "deck": cmd_deck}
        s.set_defaults(func=funcs[name])

    pr = sub.add_parser("params", help="参数表：列表/详情/审计/偏压")
    psub = pr.add_subparsers(dest="params_cmd", required=True)
    pl = psub.add_parser("list", help="列出料号")
    pl.add_argument("--kind", default=None)
    pl.add_argument("--unknown", action="store_true", help="只看容差未知的")
    pl.add_argument("--json", action="store_true")
    ps = psub.add_parser("show", help="单条详情 + 溯源")
    ps.add_argument("lcsc")
    pa = psub.add_parser("audit", help="覆盖率与缺口审计")
    pa.add_argument("--json", action="store_true")
    pa.add_argument("--threshold", type=float, default=0.80)
    pb = psub.add_parser("bias", help="按偏压查电容保持率")
    pb.add_argument("lcsc")
    pb.add_argument("--voltage", type=float, required=True)
    pe = psub.add_parser("esr", help="按频率查电容 ESR（LDO 稳定性用）")
    pe.add_argument("lcsc")
    pe.add_argument("--freq", default="100k", help="频率，如 100k / 1M（默认 100k）")
    pe.add_argument("--temp", type=float, default=None,
                    help="工作温度 ℃：与曲线条件不同即标注未建模")
    pb.add_argument("--temp", type=float, default=None,
                    help="工作温度 ℃；与曲线条件不同则判不可评估（TCC×偏压未建模）")
    pr.set_defaults(func=cmd_params)

    pn = sub.add_parser("panel", help="iframe 面板：地址、宿主接线、延迟实测（阶段 4）")
    pn.add_argument("--host", default="127.0.0.1")
    pn.add_argument("--port", type=int, default=8765)
    pn.add_argument("--serve", action="store_true", help="顺带起服务（前台阻塞）")
    pn.add_argument("--bench", action="store_true", help="跑一次 solve+simulate 延迟实测")
    pn.add_argument("--topo", default="rc_lpf",
                    choices=["rc_lpf", "divider", "sallen_key", "ldo_stability"],
                    help="面板覆盖 rc_lpf / divider / sallen_key / ldo_stability"
                         "（默认 rc_lpf）")
    pn.add_argument("--json", action="store_true")
    pn.set_defaults(func=cmd_panel)

    ee = sub.add_parser("eext", help="打包 EasyEDA Pro 扩展（.eext）：浮窗 + 版本门禁")
    ee.add_argument("--out", default=None, help="输出目录（默认 trace/dist）")
    ee.add_argument("--json", action="store_true")
    ee.set_defaults(func=cmd_eext)

    rc = sub.add_parser("reconcile", help="落图对账：画布回读 vs 设计网表（阶段 3）")
    rc.add_argument("--plan", required=True, help="layout 生成的 plan.json")
    rc.add_argument("--page", default=None, help="覆盖计划里的页面（uuid 或页名）")
    rc.add_argument("--json", action="store_true")
    rc.add_argument("--out", default="out")
    rc.add_argument("--report", default=None)
    rc.set_defaults(func=cmd_reconcile)

    sv = sub.add_parser("serve", help="本地 HTTP 服务")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8765)
    sv.set_defaults(func=cmd_serve)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.cmd == "serve":
        return args.func(args)
    if args.cmd == "doctor":
        return args.func(args)
    try:
        return args.func(args)
    except ParamError as exc:
        print(f"✗ 参数表错误: {exc}", file=sys.stderr)
        return 2
    except ChipError as exc:
        print(f"✗ 芯片库错误: {exc}", file=sys.stderr)
        return 2
    except UnitError as exc:
        print(f"✗ 参数错误: {exc}", file=sys.stderr)
        return 2
    except KeyError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 2
    except design.DesignError as exc:
        print(f"✗ 落图设计不成立: {exc}", file=sys.stderr)
        return 2
    except netlist.ConnectivityError as exc:
        print(f"✗ 画布网表不可用: {exc}", file=sys.stderr)
        return 2
    except canvas.CanvasMissing as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 3
    except canvas.CanvasUnavailable as exc:
        print(f"✗ 画布操作失败: {exc}", file=sys.stderr)
        return 3
    except canvas.StaleRead as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
