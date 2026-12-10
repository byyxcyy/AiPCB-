"""面板的数据层：把"一次设计"整理成 iframe 能直接渲染的一份 JSON。

分工（与 ADR-001/ADR-020 一致）：

- 数值全部来自求解器/参数表，面板只做展示与发意图；
- 面板**不写画布**：这里没有任何 ``eda.*`` / ``sch apply`` 调用；
- 计算在服务端完成（iframe 里只有浏览器 JS，一次 MC 会卡死 EDA）。

复用 CLI 的同一套编排（``cli._solve_from_args``），所以
"面板上看到的数"与"命令行算出的数"是同一段代码，不是两份实现。
"""

from __future__ import annotations

import math
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from . import __version__, cli, margins, simulate, units, xcheck
from .params import ParamError, ParamTable
from .topologies import get as get_topology

DEFAULT_RC = {
    "fc": "1.45k", "rs": "100", "rl": "1M",
    "r_part": "C21190", "c_part": "C14663",
    "bias_v": None, "temp": None,
}
DEFAULT_DIVIDER = {
    "vin": "5", "vout": "3.4", "rl": "1M", "i_ma": "1",
    "r1_part": "C23162", "r2_part": "C25804",
}

UNCOVERED = [
    "温度-偏压耦合（TCC × DC bias）未建模：温度不等于曲线条件时直接拒绝",
    "电容温度系数（TCC）未建模：温度只作为电阻的额外不确定度",
    "批次分布未建模：容差用参数表声明的分布假设（截断正态 = 工程假设）",
    "寄生 ESL/ESR 未建模：当前是集总一阶（或显式 --esl 的二阶）",
    "EMC/干扰、机械与散热未评估",
]

DECISIONS = [
    {"id": "ADR-001", "note": "写画布只有 easyeda CLI 一个入口；面板只读 + 发意图"},
    {"id": "ADR-006", "note": "解析法优先（毫秒级），ngspice 用于对拍/非线性"},
    {"id": "ADR-010", "note": "绑定真实料后值原样使用，偏离只报警"},
    {"id": "ADR-014", "note": "电气判据与版式提示分开，不互相冒充"},
    {"id": "ADR-017", "note": "偏压乘子是确定性工作点，必须显式给"},
    {"id": "ADR-018", "note": "容差分布是假设，报告必须写明来源"},
]


def params_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "panel"


# --------------------------------------------------------------------------
# 输入 → 同一套 CLI 编排
# --------------------------------------------------------------------------

def _norm(payload: dict) -> dict:
    topo = str(payload.get("topo") or "").strip()
    if topo not in ("rc_lpf", "divider"):
        raise ValueError(f"未知拓扑: {topo!r}")
    base = dict(DEFAULT_RC if topo == "rc_lpf" else DEFAULT_DIVIDER)
    for k in base:
        if payload.get(k) not in (None, ""):
            base[k] = payload[k]
    # 允许显式清空可选绑定
    for k in ("r_part", "c_part", "r1_part", "r2_part"):
        if k in payload and payload[k] in (None, ""):
            base[k] = None
    for k in ("bias_v", "temp"):
        if k in payload:
            base[k] = None if payload[k] in (None, "") else float(payload[k])
    base["topo"] = topo
    base["mc"] = int(payload.get("mc") or 200)
    base["points"] = int(payload.get("points") or 81)
    base["dist"] = str(payload.get("dist") or "auto")
    if base.get("bias_v") is not None and float(base["bias_v"]) < 0:
        raise ValueError("偏压必须 ≥ 0V")
    if base.get("temp") is not None and not (-55.0 <= float(base["temp"]) <= 200.0):
        raise ValueError("温度应在 -55..200℃（超出就不该外推）")
    if not 10 <= base["mc"] <= 2000:
        raise ValueError("MC 样本数应在 10..2000")
    if not 11 <= base["points"] <= 501:
        raise ValueError("扫频点数应在 11..501")
    return base


def _namespace(spec: dict) -> SimpleNamespace:
    """构造与 argparse.Namespace 同形的对象，直接喂给 CLI 的编排函数。"""
    return SimpleNamespace(
        topo=spec["topo"],
        r_part=spec.get("r_part"), c_part=spec.get("c_part"),
        r1_part=spec.get("r1_part"), r2_part=spec.get("r2_part"),
        bias_v=spec.get("bias_v"), temp=spec.get("temp"),
        fc=spec.get("fc") or "", rs=spec.get("rs") or "0",
        rl=spec.get("rl") or "inf",
        c_min="100p", c_max="10u", r_min="10", r_max="1M",
        c_series="E12", r_series="E96",
        vin=spec.get("vin") or "", vout=spec.get("vout") or "",
        r_total=spec.get("r_total") or None, i_ma=spec.get("i_ma") or None,
    )


def solve_only(payload: dict) -> tuple[dict, list[dict], dict, SimpleNamespace]:
    """只求解（不扫频），返回 (result, parts, spec, args)。"""
    spec = _norm(payload)
    ns = _namespace(spec)
    result, parts = cli._solve_from_args(ns)
    return result, parts, spec, ns


# --------------------------------------------------------------------------
# 主入口：一份可直接渲染的状态
# --------------------------------------------------------------------------

def analyze(payload: dict) -> dict:
    t0 = time.perf_counter()
    spec = _norm(payload)
    ns = _namespace(spec)
    result, parts = cli._solve_from_args(ns)
    t_solve = time.perf_counter()

    table = ParamTable()
    topo_meta = _topology_meta(spec["topo"])
    tol_info, dist_r, dist_c = _tolerances(spec, parts, table)
    fidelity = "analytic"
    sweep = mc = None

    if result.get("feasibility") == "infeasible":
        payload_out = _base_payload(result, parts, spec, topo_meta, table, tol_info)
        payload_out["margins"] = []
        payload_out["margin_summary"] = {"fail": 1, "warn": 0, "ok": 0, "info": 0,
                                         "headline": "无解：" + "；".join(result.get("errors") or [])}
        payload_out["candidates"] = {"items": [], "excluded": [],
                                     "price_note": _PRICE_NOTE}
        payload_out["timing"] = _timing(t_solve, time.perf_counter(), t0)
        payload_out["uncovered"] = _uncovered(spec, parts, bias=None)
        return payload_out

    if spec["topo"] == "rc_lpf":
        sweep, mc = _simulate(spec, result, dist_r, dist_c, table, parts)
        t_sim = time.perf_counter()
        margin_items = margins.for_rc_lpf(
            result, mc, parts, (result.get("operating_point") or {}).get("bias"),
            topo_meta)
    else:
        t_sim = time.perf_counter()
        margin_items = margins.for_divider(result, None, parts, None, topo_meta)

    out = _base_payload(result, parts, spec, topo_meta, table, tol_info)
    out["sweep"] = sweep.to_dict() if sweep else None
    out["mc"] = mc
    out["margins"] = [m.to_dict() for m in margin_items]
    out["margin_summary"] = margins.summarize(margin_items)
    out["candidates"] = _candidates(spec, result, parts, table, margin_items)
    out["timing"] = _timing(t_solve, t_sim, t0)
    out["fidelity"] = fidelity
    out["uncovered"] = _uncovered(spec, parts,
                                  (result.get("operating_point") or {}).get("bias"))
    return out


_PRICE_NOTE = "参数表没有价格/库存字段：不编价差，只给电气余量（Δfc / ΔVout）"


def _timing(t_solve: float, t_sim: float, t0: float) -> dict:
    total = (time.perf_counter() - t0) * 1e3
    return {
        "solve_ms": round((t_solve - t0) * 1e3, 2),
        "simulate_ms": round((t_sim - t_solve) * 1e3, 2),
        "total_ms": round(total, 2),
    }


def _topology_meta(topo: str) -> dict:
    import json
    from .params import DATA_ROOT
    path = DATA_ROOT / "topologies" / f"{topo}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _tolerances(spec: dict, parts: list[dict], table: ParamTable):
    """容差与分布：与 cmd_simulate 同样的口径（参数表 → 默认值，分布跟随器件）。"""
    role_map = {"rc_lpf": {"R": "R", "C": "C"},
                "divider": {"R1": "R1", "R2": "R2"}}[spec["topo"]]
    tol_info: dict[str, dict] = {}
    recs: dict[str, object] = {}
    defaults = {"R": 0.01, "C": 0.10, "R1": 0.01, "R2": 0.01}
    for role in role_map.values():
        p = next((x for x in parts if x.get("role") == role), None)
        rec = table.get(p["lcsc"]) if p else None
        recs[role] = rec
        tol, src = cli._resolve_tol(None, rec, defaults[role], role)
        dist = cli._resolve_dist(spec.get("dist") if spec.get("dist") != "auto" else None, rec)
        if dist is not None:
            src = dict(src, **{"dist": src.get("dist") or dist["kind"],
                               "dist_source": dist.get("source")})
        tol_info[role] = dict(src, value=tol)
    return tol_info, cli._resolve_dist(
        spec.get("dist") if spec.get("dist") != "auto" else None,
        recs.get("R")), cli._resolve_dist(
        spec.get("dist") if spec.get("dist") != "auto" else None, recs.get("C"))


def _simulate(spec: dict, result: dict, dist_r, dist_c,
              table: ParamTable, parts: list[dict]):
    p_r = next((x for x in parts if x.get("role") == "R"), None)
    p_c = next((x for x in parts if x.get("role") == "C"), None)
    rec_r = table.get(p_r["lcsc"]) if p_r else None
    rec_c = table.get(p_c["lcsc"]) if p_c else None
    tol_r = cli._resolve_tol(None, rec_r, 0.01, "R")[0]
    tol_c = cli._resolve_tol(None, rec_c, 0.10, "C")[0]
    rl = math.inf if result.get("rl_ohm") is None else float(result["rl_ohm"])
    C_base = float(result.get("C_nominal", result["C"]))
    bias = (result.get("operating_point") or {}).get("bias") or {}
    shift_c = float(bias.get("factor", 1.0))
    extra_r = float(result.get("tempco_extra_frac") or 0.0)
    sweep = simulate.ac_sweep(
        result["R"], result["C"], result["rs_ohm"], rl,
        fmin=10.0, fmax=1e6, points=spec["points"], tol_r=tol_r, tol_c=tol_c)
    mc = simulate.monte_carlo(
        result["R"], C_base, result["rs_ohm"], rl,
        tol_r=tol_r, tol_c=tol_c, n=spec["mc"],
        dist_r=dist_r, dist_c=dist_c, shift_c=shift_c, extra_r=extra_r)
    return sweep, mc


def _base_payload(result: dict, parts: list[dict], spec: dict, topo_meta: dict,
                  table: ParamTable, tol_info: dict) -> dict:
    return {
        "ok": True,
        "service": "eda-design",
        "version": __version__,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "topology": {
            "id": spec["topo"],
            "title": topo_meta.get("title") or spec["topo"],
            "maturity": topo_meta.get("maturity"),
            "validity": topo_meta.get("validity") or {},
            "known_issues": topo_meta.get("known_issues") or [],
            "assumptions": (topo_meta.get("validity") or {}).get("assumptions") or [],
        },
        "inputs": spec,
        "result": result,
        "parts": parts,
        "operating_point": result.get("operating_point"),
        "tolerances": tol_info,
        "provenance": _provenance(result, parts, spec, topo_meta, table),
        "params_catalog": _catalog(table),
        "sweep": None,
        "mc": None,
        "fidelity": "analytic",
    }


def _provenance(result: dict, parts: list[dict], spec: dict, topo_meta: dict,
                table: ParamTable) -> dict:
    return {
        "parts": parts,
        "formulas": _formulas(result, spec),
        "assumptions": (topo_meta.get("validity") or {}).get("assumptions") or [],
        "known_issues": topo_meta.get("known_issues") or [],
        "decisions": DECISIONS,
        "audit_note": "所有数值来自求解器；参数出处见每个器件的 source / datasheet_pages",
    }


def _formulas(result: dict, spec: dict) -> list[dict]:
    if spec["topo"] == "rc_lpf":
        R, C = result["R"], result["C"]
        rs = result["rs_ohm"]
        rl = math.inf if result.get("rl_ohm") is None else result["rl_ohm"]
        rl_s = "∞" if math.isinf(rl) else f"{rl:g}"
        fc = result["fc_actual_hz"]
        return [
            {"label": "fc",
             "expr": "fc = (Rs+R+Rl) / (2π·(Rs+R)·Rl·C)",
             "substituted": f"({rs:g}+{R:g}+{rl_s}) / (2π·({rs:g}+{R:g})·{rl_s}·{C:g})",
             "value": units.fmt(fc, "Hz")},
            {"label": "直流增益",
             "expr": "H0 = Rl / (Rs+R+Rl)",
             "substituted": f"{rl_s} / ({rs:g}+{R:g}+{rl_s})",
             "value": f"{result['dc_gain']:.6f}"},
            {"label": "传递函数",
             "expr": "H(s) = Zp/(Rs+R+Zp), Zp = Rl/(1+s·Rl·C)",
             "substituted": "s = j·2πf", "value": "扫频 10 Hz – 1 MHz"},
        ]
    R1, R2 = result["R1"], result["R2"]
    return [
        {"label": "Vout",
         "expr": "Vout = Vin·R2'/(R1+R2'), R2' = R2||Rl",
         "substituted": f"Vin={result['vin']:g}V, R1={R1:g}Ω, R2={R2:g}Ω, "
                        f"Rl={'∞' if result.get('rl_ohm') is None else result['rl_ohm']}",
         "value": f"{result['vout_actual']:.6f} V"},
        {"label": "分压电流", "expr": "I = Vin/(R1+R2)",
         "substituted": f"{result['vin']:g}/({R1:g}+{R2:g})",
         "value": f"{result['i_divider_ma']:.4g} mA"},
        {"label": "功耗", "expr": "P = Vin²/(R1+R2)",
         "substituted": f"{result['vin']:g}²/({R1:g}+{R2:g})",
         "value": f"{result['p_divider_mw']:.4g} mW"},
    ]


def _catalog(table: ParamTable) -> list[dict]:
    out = []
    for rec in table.records.values():
        out.append({
            "lcsc": rec.lcsc, "mpn": rec.mpn, "kind": rec.kind,
            "value": rec.value, "tolerance": rec.tolerance,
            "manufacturer": rec.manufacturer,
            "voltage_rating": (rec.conditions or {}).get("voltage_rating"),
            "has_dc_bias": rec.has_dc_bias,
            "tolerance_frac": rec.tolerance_frac,
        })
    return sorted(out, key=lambda x: (x["kind"], x["value"] or ""))


def _uncovered(spec: dict, parts: list[dict], bias: dict | None) -> list[str]:
    items = list(UNCOVERED)
    if spec["topo"] == "rc_lpf":
        if not bias:
            items.insert(0, "偏压降容：未给工作点（--bias-v），按标称 C 计算")
        if not any(p.get("role") == "C" for p in parts):
            items.insert(0, "未绑定真实电容：用的是理想 E 系列值（无容差来源）")
        if not any(p.get("role") == "R" for p in parts):
            items.insert(0, "未绑定真实电阻：用的是理想 E 系列值（无容差来源）")
    else:
        items.insert(0, "Monte Carlo / 容差包络：本版只覆盖 rc_lpf，分压未做容差分析")
        if not any(p.get("role") in ("R1", "R2") for p in parts):
            items.insert(0, "未绑定真实电阻：用的是理想 E 系列值（无容差来源）")
    return items


# --------------------------------------------------------------------------
# 候选替换：只从参数表里选真实料
# --------------------------------------------------------------------------

def _candidates(spec: dict, result: dict, parts: list[dict], table: ParamTable,
                margin_items: list[margins.Margin]) -> dict:
    if result.get("feasibility") == "infeasible":
        return {"items": [], "excluded": [], "price_note": _PRICE_NOTE}
    try:
        if spec["topo"] == "rc_lpf":
            items, excluded = _candidates_rc(spec, result, parts, table)
        else:
            items, excluded = _candidates_divider(spec, result, parts, table)
    except (ParamError, ValueError) as exc:
        return {"items": [], "excluded": [{"lcsc": "—", "reason": str(exc)}],
                "price_note": _PRICE_NOTE, "note": "候选计算失败"}
    note = ("参数表内没有比现值更接近目标的料" if not items
            else "候选只来自参数表里的真实料；按 |Δfc| 排序")
    return {"items": items, "excluded": excluded, "price_note": _PRICE_NOTE,
            "note": note}


def _rated(rec) -> float | None:
    import re
    text = str((rec.conditions or {}).get("voltage_rating") or "")
    m = re.match(r"\s*([0-9]+(?:\.[0-9]+)?)", text)
    return float(m.group(1)) if m else None


def _candidates_rc(spec: dict, result: dict, parts: list[dict],
                   table: ParamTable) -> tuple[list[dict], list[dict]]:
    R, C = float(result["R"]), float(result["C"])
    rs = float(result["rs_ohm"])
    rl = math.inf if result.get("rl_ohm") is None else float(result["rl_ohm"])
    fc_t = float(result["fc_target_hz"])
    cur_err = abs(100.0 * (result["fc_actual_hz"] - fc_t) / fc_t)
    bias = (result.get("operating_point") or {}).get("bias") or {}
    v_bias = float(bias["voltage_v"]) if bias.get("voltage_v") is not None else None
    cur_c = next((p["lcsc"] for p in parts if p.get("role") == "C"), None)
    cur_r = next((p["lcsc"] for p in parts if p.get("role") == "R"), None)
    items: list[dict] = []
    excluded: list[dict] = []

    for rec in table.records.values():
        if rec.kind == "capacitor":
            role, cur = "C", cur_c
            if rec.lcsc == cur:
                continue
            value = rec.numeric_value()
            factor, note = 1.0, "未给偏压工作点，按标称值"
            if v_bias is not None:
                ass = rec.dc_bias_assessment(v_bias)
                if ass["factor"] is None:
                    excluded.append({"lcsc": rec.lcsc, "mpn": rec.mpn,
                                     "reason": f"偏压 {v_bias:g}V 不可评估：{ass['status']}"})
                    continue
                factor = float(ass["factor"])
                note = f"偏压 {v_bias:g}V 保持率 {factor:.1%} → 有效 {units.fmt(value*factor, 'F')}"
            rated = _rated(rec)
            if v_bias is not None and rated is not None and rated < v_bias:
                excluded.append({"lcsc": rec.lcsc, "mpn": rec.mpn,
                                 "reason": f"额定 {rated:g}V < 工作点 {v_bias:g}V"})
                continue
            fc_new = _fc_of(R, value * factor, rs, rl)
            err = abs(100.0 * (fc_new - fc_t) / fc_t)
        elif rec.kind == "resistor":
            role, cur = "R", cur_r
            if rec.lcsc == cur:
                continue
            value = rec.numeric_value()
            fc_new = _fc_of(value, C, rs, rl)
            err = abs(100.0 * (fc_new - fc_t) / fc_t)
            note = "R 参与 Rs+R：同时改变 fc 与直流增益"
            rated = None
        else:
            continue
        delta = err - cur_err
        verdict = "better" if delta < -0.5 else ("worse" if delta > 0.5 else "same")
        gain_new = 1.0 if math.isinf(rl) else rl / (rs + (value if role == "R" else R) + rl)
        items.append({
            "lcsc": rec.lcsc, "mpn": rec.mpn, "role": role,
            "value": rec.value, "tolerance": rec.tolerance,
            "manufacturer": rec.manufacturer,
            "fc_hz": fc_new, "err_pct": err,
            "delta_err_pp": delta, "verdict": verdict,
            "gain": gain_new, "delta_gain": gain_new - float(result["dc_gain"]),
            "notes": [note],
            "price": None,
        })

    # 只留"能把偏差压到能用范围"的候选；把 4.7k 塞进 1k 的位置不是候选，是噪声
    limit_keep = max(cur_err * 3.0, 2.0)
    items = [x for x in items if x["err_pct"] <= limit_keep]
    items.sort(key=lambda x: (x["err_pct"], x["lcsc"]))
    return items[:6], excluded[:4]


def _fc_of(R: float, C: float, rs: float, rl: float) -> float:
    if math.isinf(rl):
        return 1.0 / (2 * math.pi * (rs + R) * C)
    return (rs + R + rl) / (2 * math.pi * (rs + R) * rl * C)


def _candidates_divider(spec: dict, result: dict, parts: list[dict],
                        table: ParamTable) -> tuple[list[dict], list[dict]]:
    R1, R2 = float(result["R1"]), float(result["R2"])
    vin = float(result["vin"])
    vt = float(result["vout_target"])
    rl = math.inf if result.get("rl_ohm") is None else float(result["rl_ohm"])
    cur_err = abs(100.0 * (result["vout_actual"] - vt) / vt)
    cur = {p.get("role"): p.get("lcsc") for p in parts}
    items: list[dict] = []
    excluded: list[dict] = []

    for role, other, fixed in (("R1", R2, R1), ("R2", R1, R2)):
        for rec in table.records.values():
            if rec.kind != "resistor" or rec.lcsc == cur.get(role):
                continue
            v = rec.numeric_value()
            r1, r2 = (v, other) if role == "R1" else (other, v)
            vout = _vout(vin, r1, r2, rl)
            err = abs(100.0 * (vout - vt) / vt)
            delta = err - cur_err
            verdict = "better" if delta < -0.5 else ("worse" if delta > 0.5 else "same")
            items.append({
                "lcsc": rec.lcsc, "mpn": rec.mpn, "role": role,
                "value": rec.value, "tolerance": rec.tolerance,
                "manufacturer": rec.manufacturer,
                "vout_v": vout, "err_pct": err,
                "delta_err_pp": delta, "verdict": verdict,
                "notes": [f"替换 {role}，另一颗保持 {units.fmt(other, 'Ω')}"],
                "price": None,
            })

    limit_keep = max(cur_err * 3.0, 2.0)
    items = [x for x in items if x["err_pct"] <= limit_keep]
    items.sort(key=lambda x: (x["err_pct"], x["lcsc"]))
    return items[:6], excluded[:4]


def _vout(vin: float, R1: float, R2: float, rl: float) -> float:
    r2p = R2 if math.isinf(rl) else (R2 * rl) / (R2 + rl)
    return vin * r2p / (R1 + r2p)


# --------------------------------------------------------------------------
# 其它端点用的数据
# --------------------------------------------------------------------------

def bench(payload: dict, n: int = 20) -> dict:
    """跑 n 次 analyze，给 p50/p95/max —— "300ms 内更新"要有实测依据。"""
    times = []
    for _ in range(max(1, n)):
        t0 = time.perf_counter()
        analyze(payload)
        times.append((time.perf_counter() - t0) * 1e3)
    times.sort()
    pick = lambda p: times[min(len(times) - 1, int(round(p * (len(times) - 1))))]  # noqa: E731
    return {"n": len(times), "p50_ms": round(pick(0.5), 2),
            "p95_ms": round(pick(0.95), 2), "max_ms": round(times[-1], 2),
            "budget_ms": 300}


def run_xcheck(payload: dict) -> dict:
    """面板的"SPICE 对拍"按钮：同一组元件值，解析 vs ngspice。"""
    result, parts, spec, ns = solve_only(payload)
    if result.get("feasibility") == "infeasible":
        raise ValueError("无解，无法对拍")
    import tempfile
    with tempfile.TemporaryDirectory(prefix="eda-panel-") as td:
        if spec["topo"] == "rc_lpf":
            rl = math.inf if result["rl_ohm"] is None else float(result["rl_ohm"])
            out = xcheck.run_rc_lpf(
                result["R"], result["C"], result["rs_ohm"], rl,
                fmin=10.0, fmax=1e6, ppd=10, esl=0.0, do_tran=True,
                workdir=Path(td))
        else:
            rl = math.inf if result["rl_ohm"] is None else float(result["rl_ohm"])
            out = xcheck.run_divider(result["vin"], result["R1"], result["R2"], rl,
                                     result["vout_actual"], workdir=Path(td))
    # 只回面板需要的字段：criteria / verdict / engine；原始曲线留在服务端临时目录
    return {
        "fidelity": "spice",
        "verdict": out.get("verdict"),
        "criteria": out.get("criteria") or [],
        "engine": out.get("engine"),
        "topology": spec["topo"],
    }


def catalog_endpoint() -> dict:
    return {"ok": True, "items": _catalog(ParamTable())}
