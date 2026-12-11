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
from .chips import ChipError, ChipTable
from .params import ParamError, ParamTable
from .topologies.sallen_key_lpf import fc3_of as sk_fc3, q_of as sk_q

DEFAULT_RC = {
    "fc": "1.45k", "rs": "100", "rl": "1M",
    "r_part": "C21190", "c_part": "C1591",
    "bias_v": None, "temp": None,
}
DEFAULT_DIVIDER = {
    "vin": "5", "vout": "3.4", "rl": "1M", "i_ma": "1",
    "r1_part": "C23162", "r2_part": "C25804",
}
# Sallen-Key 的默认值就是 07 实施记录 v0.11 落到真实画布的那一组：
# 34k×2 / 6.8nF / 3.3nF + TLV9061IDBVR；面板看到的是同一组数。
DEFAULT_SK = {
    "fc": "1k", "q": "0.707", "rs": "100", "rl": "1M", "vout_pk": "1",
    "r1_part": "C23008", "r2_part": "C23008",
    "c1_part": "C84723", "c2_part": "C1613",
    "opamp_part": "C398358",
}
# LDO 的默认值就是 v0.15 落到真实画布 LDO_S6 的那一组：
# TLV76733（C2867572）+ 10µF/25V 输出 + 1µF/50V 输入 + 100nF 旁路。
# CIN/CBYP 是"只落图"的角色：判稳定性不需要，但落图要它们（ADR-031 拍板 1）。
DEFAULT_LDO = {
    "vin": "5", "iout": "0.5", "ta": "25",
    "part": "C2867572", "cout_part": "C15850",
    "cin_part": "C15849", "cbyp_part": "C1525",
    "en_mode": "vin", "esr_freq": "",
}

# 每个拓扑的容差角色（SK 四颗各自有容差，不能用一个 ±1%/±10% 代表整张图）
ROLES = {
    "rc_lpf": ("R", "C"),
    "divider": ("R1", "R2"),
    "sallen_key": ("R1", "R2", "C1", "C2"),
    # LDO 没有被反解的元件值，也没有容差分析：电容值来自参数表，判据是窗口
    "ldo_stability": (),
}

UNCOVERED = [
    "温度-偏压耦合（TCC × DC bias）未建模：温度不等于曲线条件时直接拒绝",
    "电容温度系数（TCC）未建模：温度只作为电阻的额外不确定度",
    "批次分布未建模：容差用参数表声明的分布假设（截断正态 = 工程假设）",
    "寄生 ESL/ESR 未建模：当前是集总一阶（或显式 --esl 的二阶）",
    "EMC/干扰、机械与散热未评估",
]

UNCOVERED_SK = [
    "运放只有理想 VCVS 模型：GBW/压摆率/失调/输出摆幅/噪声都不在仿真里（ADR-024）",
    "VCC 供电网络只落图、不进模型：电源电流/去耦/上电时序未评估",
    "偏压：SK 有两颗电容、工作点要逐颗给，本版未接入（unknown ≠ 1.0）",
    "温度：只对 rc_lpf 的电阻温漂建模；SK 的电容 TCC 未建模",
    "二阶模型的容差包络是 16 个角点（每颗元件取 ± 极值），不是逐点扫描",
]

UNCOVERED_LDO = [
    "相位裕度/环路增益：没有厂商的 A0/极点参数，本版不反推 PM；"
    "稳定性只按手册声明的 COUT/ESR 窗口判定（ADR-030）",
    "ESR 的温度与直流偏压依赖：曲线是 25℃/0V 典型值，Tj 与输出偏压下的偏移未建模",
    "ESR 的判定频点是工程假设（默认 100kHz）：手册通常不给测试频率，"
    "同一颗电容在 100kHz 与 1MHz 可差 2 倍",
    "θJA 的板级差异：手册值是 JEDEC 测试板；实际铜面积/层数/散热过孔未建模",
    "负载瞬态、纹波、PSRR、噪声：未评估（只看直流工作点与稳定性窗口）",
    "CIN/CBYP 只落图：CIN 只判耐压降额（容值不判），CBYP 不进任何判据",
    "EN 固定绑 VIN（常开）：外部使能控制与上电时序未建模",
    "本拓扑没有 SPICE 对拍：LDO 没有 AC/瞬态网表，所以面板禁用对拍按钮",
]

DECISIONS = [
    {"id": "ADR-001", "note": "写画布只有 easyeda CLI 一个入口；面板只读 + 发意图"},
    {"id": "ADR-006", "note": "解析法优先（毫秒级），ngspice 用于对拍/非线性"},
    {"id": "ADR-010", "note": "绑定真实料后值原样使用，偏离只报警"},
    {"id": "ADR-014", "note": "电气判据与版式提示分开，不互相冒充"},
    {"id": "ADR-017", "note": "偏压乘子是确定性工作点，必须显式给"},
    {"id": "ADR-018", "note": "容差分布是假设，报告必须写明来源"},
]


def _driver(topo: str):
    """按 key 取统一适配器（与 CLI / HTTP 同一条求解入口）。"""
    from . import kernel
    return kernel.default_registry().get(topo).driver


def params_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "panel"


# --------------------------------------------------------------------------
# 输入 → 同一套 CLI 编排
# --------------------------------------------------------------------------

def _norm(payload: dict) -> dict:
    topo = str(payload.get("topo") or "").strip()
    if topo not in ("rc_lpf", "divider", "sallen_key", "ldo_stability"):
        raise ValueError(
            f"面板暂不支持拓扑 {topo!r}（支持 rc_lpf / divider / sallen_key / "
            "ldo_stability）")
    base = dict({"rc_lpf": DEFAULT_RC, "divider": DEFAULT_DIVIDER,
                 "sallen_key": DEFAULT_SK, "ldo_stability": DEFAULT_LDO}[topo])
    for k in base:
        if payload.get(k) not in (None, ""):
            base[k] = payload[k]
    # 允许显式清空可选绑定
    for k in ("r_part", "c_part", "r1_part", "r2_part", "c1_part", "c2_part",
              "opamp_part", "part", "cout_part", "cin_part", "cbyp_part",
              "en_mode"):
        if k in payload and payload[k] in (None, ""):
            base[k] = None
    for k in ("bias_v", "temp", "vout_pk"):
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
    if topo == "ldo_stability":
        # LDO 没有可扫的传递函数：MC 和偏压输入都是"看起来在算"的假象，
        # 直接报错而不是静默忽略（与 SK 的偏压口径一致）。
        for key, why in (("mc", "LDO 没有容差分析：判据是压差/结温/窗口，不是分布"),
                         ("bias_v", "LDO 不接偏压输入：输出电容的偏压由 Vout 决定，"
                                    "工具会自动乘降容（--bias-v 属 rc_lpf）")):
            if payload.get(key) not in (None, ""):
                raise ValueError(why)
        for key, label in (("vin", "Vin"), ("iout", "Iout"), ("ta", "Ta")):
            if not str(base.get(key) or "").strip():
                raise ValueError(f"LDO 需要 {label}（工作点决定压差与结温）")
        if not base.get("part"):
            raise ValueError("LDO 必须绑定芯片库型号（--part）")
        mode = str(base.get("en_mode") or "vin")
        if mode not in ("vin", "ext"):
            raise ValueError("EN 接法只支持 vin（常开）/ ext（外部使能）")
    if topo == "sallen_key":
        # SK 不接偏压：工作点要逐颗给，单个 --bias-v 表达不了（ADR-024）
        if base.get("bias_v") is not None:
            raise ValueError("SK 不接偏压：两颗电容工作点不同，本版未接入（unknown ≠ 1.0）")
        q = float(base.get("q") or 0)
        if not 0 < q <= 20:
            raise ValueError("Q 应在 (0, 20]：Q 决定通带峰值与过冲，不能默认")
        if base.get("vout_pk") is not None and float(base["vout_pk"]) <= 0:
            raise ValueError("输出峰值 Vout_pk 必须 > 0（SR/Iout 要求需要它）")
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
        c1_part=spec.get("c1_part"), c2_part=spec.get("c2_part"),
        opamp_part=spec.get("opamp_part"),
        bias_v=spec.get("bias_v"), temp=spec.get("temp"),
        fc=spec.get("fc") or "", rs=spec.get("rs") or "0",
        rl=spec.get("rl") or "inf",
        q=spec.get("q") or None,
        vout_pk=spec.get("vout_pk"),
        c_min="100p", c_max="10u", r_min="10", r_max="1M",
        c_series="E12", r_series="E96",
        vin=spec.get("vin") or "", vout=spec.get("vout") or "",
        r_total=spec.get("r_total") or None, i_ma=spec.get("i_ma") or None,
        # LDO：芯片库型号 + 三颗电容 + ESR 频点（空 = 默认 100k，标为假设）
        part=spec.get("part"), cout_part=spec.get("cout_part"),
        cin_part=spec.get("cin_part"), cbyp_part=spec.get("cbyp_part"),
        en_mode=spec.get("en_mode"),
        iout=spec.get("iout"), ta=spec.get("ta"),
        esr_freq=spec.get("esr_freq") or None,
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
    tol_info, dists = _tolerances(spec, parts, table)
    display_parts = _display_parts(spec, result, parts)
    fidelity = "analytic"
    sweep = mc = None

    if result.get("feasibility") == "infeasible":
        payload_out = _base_payload(result, display_parts, spec, topo_meta, table,
                                    tol_info)
        payload_out["margins"] = []
        payload_out["margin_summary"] = {"fail": 1, "warn": 0, "ok": 0, "info": 0,
                                         "headline": "无解：" + "；".join(result.get("errors") or [])}
        payload_out["candidates"] = {"items": [], "excluded": [],
                                     "price_note": _PRICE_NOTE}
        payload_out["timing"] = _timing(t_solve, time.perf_counter(), t0)
        payload_out["uncovered"] = _uncovered(result, spec, display_parts, bias=None)
        return payload_out

    if spec["topo"] == "rc_lpf":
        sweep, mc = _simulate_rc(spec, result, tol_info, dists)
    elif spec["topo"] == "sallen_key":
        sweep, mc = _simulate_sk(spec, result, tol_info, dists)
    else:
        # 分压是 DC、LDO 是工作点判定：都没有扫频/MC，显式 None，
        # 让前端与测试都能断言"没有假装仿真"（ADR-030）。
        sweep = mc = None
    t_sim = time.perf_counter()
    # 余量榜由类的适配器给（A2）：面板不再 if/elif 选 margins.for_*。
    margin_items = _driver(spec["topo"]).margins(
        result, mc, display_parts,
        (result.get("operating_point") or {}).get("bias"), topo_meta)

    out = _base_payload(result, display_parts, spec, topo_meta, table, tol_info)
    out["sweep"] = sweep.to_dict() if sweep else None
    out["mc"] = mc
    out["esr_curve"] = (_esr_curve(result, display_parts, table)
                        if spec["topo"] == "ldo_stability" else None)
    out["margins"] = [m.to_dict() for m in margin_items]
    out["margin_summary"] = margins.summarize(margin_items)
    out["candidates"] = _candidates(spec, result, parts, table, margin_items)
    out["timing"] = _timing(t_solve, t_sim, t0)
    out["fidelity"] = fidelity
    out["uncovered"] = _uncovered(result, spec, display_parts,
                                  (result.get("operating_point") or {}).get("bias"))
    return out


def _display_parts(spec: dict, result: dict, parts: list[dict]) -> list[dict]:
    """面板的"器件"包含运放（若已绑定）：溯源/候选/余量榜都要能看到它。

    运放不是参数表里的阻容，provenance 来自芯片库（库身份 + 引脚映射 + 库规格）；
    它没有容差，所以容差分析仍只用四颗无源件。
    """
    out = list(parts)
    if spec["topo"] == "sallen_key" and result.get("opamp_part"):
        out.append(result["opamp_part"])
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


def _tolerances(spec: dict, parts: list[dict], table: ParamTable
                ) -> tuple[dict[str, dict], dict[str, dict | None]]:
    """容差与分布：与 cmd_simulate 同样的口径（参数表 → 默认值，分布跟随器件）。

    返回 (每颗的容差来源, 每颗的分布声明)。SK 是四颗各自一份：
    真实料规格不同，用一个 ±1%/±10% 代表整张图会把误差算小。
    """
    tol_info: dict[str, dict] = {}
    dists: dict[str, dict | None] = {}
    choice = spec.get("dist")
    for role in ROLES[spec["topo"]]:
        p = next((x for x in parts if x.get("role") == role), None)
        rec = table.get(p["lcsc"]) if p else None
        default = 0.01 if role.startswith("R") else 0.10
        tol, src = cli._resolve_tol(None, rec, default, role)
        dist = cli._resolve_dist(None if choice == "auto" else choice, rec)
        if dist is not None:
            src = dict(src, **{"dist": src.get("dist") or dist["kind"],
                               "dist_source": dist.get("source")})
        tol_info[role] = dict(src, value=tol)
        dists[role] = dist
    return tol_info, dists


def _simulate_rc(spec: dict, result: dict, tol_info: dict, dists: dict):
    tol_r = tol_info["R"]["value"]
    tol_c = tol_info["C"]["value"]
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
        dist_r=dists.get("R"), dist_c=dists.get("C"),
        shift_c=shift_c, extra_r=extra_r)
    return sweep, mc


def _simulate_sk(spec: dict, result: dict, tol_info: dict, dists: dict):
    """SK 的扫频与 MC：四颗元件逐颗容差/分布，fc 与 Q 双分布。"""
    roles = ("R1", "R2", "C1", "C2")
    tol = {role: tol_info[role]["value"] for role in roles}
    rl = math.inf if result.get("rl_ohm") is None else float(result["rl_ohm"])
    sweep = simulate.ac_sweep_sk(
        result["R1"], result["R2"], result["C1"], result["C2"],
        result["rs_ohm"], rl,
        fmin=10.0, fmax=1e6, points=spec["points"], tol=tol)
    mc = simulate.monte_carlo_sk(
        result["R1"], result["R2"], result["C1"], result["C2"],
        result["rs_ohm"], rl, n=spec["mc"], tol=tol,
        dists={role: dists.get(role) for role in roles})
    return sweep, mc


def _base_payload(result: dict, parts: list[dict], spec: dict, topo_meta: dict,
                  table: ParamTable, tol_info: dict) -> dict:
    return {
        "ok": True,
        "service": "trace",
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
        "ldo_catalog": _ldo_catalog() if spec["topo"] == "ldo_stability" else [],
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
    if spec["topo"] == "sallen_key":
        R1, R2 = result["R1"], result["R2"]
        C1, C2 = result["C1"], result["C2"]
        rs = result["rs_ohm"]
        rl_s = "∞" if result.get("rl_ohm") is None else f"{result['rl_ohm']:g}"
        return [
            {"label": "f0",
             "expr": "f0 = 1 / (2π·√(R1·R2·C1·C2·(1+Rs/R1)))",
             "substituted": f"R1={R1:g}, R2={R2:g}, C1={C1:g}, C2={C2:g}, Rs={rs:g}",
             "value": units.fmt(result["f0_hz"], "Hz")},
            {"label": "Q",
             "expr": "Q = √(R1R2C1C2(1+Rs/R1)) / (C2·(Rs+R1+R2))",
             "substituted": f"C1/C2={C1/C2:.4g}（等阻值时 Q=½·√(C1/C2)）",
             "value": f"{result['q_actual']:.4f}（ζ={result['zeta']:.4f}）"},
            {"label": "−3 dB fc",
             "expr": "fc = f0·√x，x = (2−1/Q²+√((2−1/Q²)²+4))/2",
             "substituted": f"f0={result['f0_hz']:.6g} Hz, Q={result['q_actual']:.4g}",
             "value": units.fmt(result["fc_actual_hz"], "Hz")},
            {"label": "直流增益",
             "expr": "H0 = 1（理想跟随器；Rl 只进输出电流要求）",
             "substituted": f"Rl={rl_s}",
             "value": f"{result['dc_gain']:.4f}"},
        ]
    if spec["topo"] == "ldo_stability":
        win = result.get("esr_window_ohm")
        cin_uf = result.get("cin_uf")
        cin_nom = result.get("cin_uf_nom")
        if cin_uf is None:
            cin_sub, cin_val = "未绑定 CIN", "—"
        elif cin_nom is None:
            cin_sub, cin_val = f"{cin_uf:.4g} µF；手册未给推荐值", "—"
        else:
            cin_sub = f"{cin_uf:.4g} µF；推荐 {cin_nom:g} µF"
            cin_val = "✅" if cin_uf >= cin_nom else "⚠ 低于推荐"
        return [
            {"label": "压差",
             "expr": "headroom = Vin − Vout；要求 ≥ Vdo(Iout)",
             "substituted": f"{result['vin_v']:g} − {result['vout_v']:g} = "
                            f"{result['headroom_v']:.4g} V；手册上限 "
                            f"{result.get('dropout_v') if result.get('dropout_v') is not None else '—'} V",
             "value": (f"余量 {result['dropout_margin_pct']:+.1f}%"
                       if result.get("dropout_margin_pct") is not None else "不可评估")},
            {"label": "功耗",
             "expr": "Pd = (Vin−Vout)·Iout + Vin·Iq_max",
             "substituted": f"({result['vin_v']:g}−{result['vout_v']:g})·{result['iout_a']:g} "
                            f"+ {result['vin_v']:g}·{result['part'].get('iq_max_a', 0):g}",
             "value": f"{result['pd_w']:.4g} W"},
            {"label": "结温",
             "expr": "Tj = Ta + Pd·θJA",
             "substituted": f"{result['ta_c']:g} + {result['pd_w']:.4g}·"
                            f"{result['theta_ja_c_per_w']:g}",
             "value": f"{result['tj_c']:.1f} ℃ / {result['tj_max_c']:g} ℃"},
            {"label": "有效容值",
             "expr": "Cout_eff = Cout · dc_bias_factor(Vout)",
             "substituted": f"{result.get('cout_uf') or 0:.4g} µF × 偏压 "
                            f"{result['vout_v']:g} V 保持率",
             "value": (f"{result['cout_eff_uf']:.4g} µF"
                       if result.get("cout_eff_uf") is not None else "未绑定")},
            {"label": "ESR 窗口",
             "expr": "ESR_min ≤ ESR(Cout, f) ≤ ESR_max",
             "substituted": (f"f = {result['esr_freq_hz']/1e3:.4g} kHz；窗口 "
                             f"[{win[0]*1e3:g}, {win[1]*1e3:g}] mΩ" if win else "手册未给窗口"),
             "value": (f"{result['esr_ohm']*1e3:.4g} mΩ"
                       if result.get("esr_ohm") is not None else "不可评估")},
            {"label": "输入电容",
             "expr": "CIN ≥ 手册推荐值（NOM，经验项）",
             "substituted": cin_sub,
             "value": cin_val},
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


def _uncovered(result: dict, spec: dict, parts: list[dict],
               bias: dict | None) -> list[str]:
    if spec["topo"] == "ldo_stability":
        items = list(UNCOVERED_LDO)
        if result.get("stability") == "not_evaluated":
            items.insert(0, "稳定性不可评估：" + (result.get("esr_note") or
                                                  "手册未给窗口 / 缺 ESR 数据"))
        if result.get("esr_freq_assumed"):
            items.insert(0, "ESR 频点是默认值 100kHz（工程假设），不是厂商条件")
        if not result.get("cout_uf"):
            items.insert(0, "未绑定输出电容：容值与 ESR 窗口都无法判定")
        return items
    if spec["topo"] == "sallen_key":
        items = list(UNCOVERED_SK)
        opamp = result.get("opamp_part")
        if not opamp:
            items.insert(0, "未绑定运放：requirements 只给要求，无法逐条核对"
                            "（--opamp-part 从芯片库取规格）")
        elif not result.get("opamp"):
            items.insert(0, "运放已绑定但 requirements 未核对（无解或未计算）")
        reqs = result.get("requirements") or []
        if any(r.get("status") == "not_evaluated" for r in reqs):
            items.insert(0, "SR/Iout 未评估：缺输出幅度（--vout-pk），不按 1V 猜")
        items.append("参考：拓扑 = 等阻值（R1=R2）单位增益 SK 低通；K>1 未建")
        return items
    items = list(UNCOVERED)
    if spec["topo"] == "rc_lpf":
        if not bias:
            items.insert(0, "偏压降容：未给工作点（--bias-v），按标称 C 计算")
        if not any(p.get("role") == "C" for p in parts):
            items.insert(0, "未绑定真实电容：用的是理想 E 系列值（无容差来源）")
        if not any(p.get("role") == "R" for p in parts):
            items.insert(0, "未绑定真实电阻：用的是理想 E 系列值（无容差来源）")
    else:
        items.insert(0, "Monte Carlo / 容差包络：本版只覆盖 rc_lpf / sallen_key，分压未做容差分析")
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
        elif spec["topo"] == "sallen_key":
            items, excluded = _candidates_sk(spec, result, parts, table)
        elif spec["topo"] == "ldo_stability":
            items, excluded = _candidates_ldo(spec, result, parts, table)
        else:
            items, excluded = _candidates_divider(spec, result, parts, table)
    except (ParamError, ValueError) as exc:
        return {"items": [], "excluded": [{"lcsc": "—", "reason": str(exc)}],
                "price_note": _PRICE_NOTE, "note": "候选计算失败"}
    if spec["topo"] == "sallen_key":
        note = ("候选只来自参数表里的真实料；只列换上去后 fc 仍 ≤2%、Q 仍 ≤10% 的料，"
                "按两者中较大的偏差排序" if items else
                "参数表里没有能让 fc ≤2% 且 Q ≤10% 同时成立的替代料")
        return {"items": items, "excluded": excluded, "price_note": _PRICE_NOTE,
                "note": note, "opamp_note": _opamp_note(result)}
    if spec["topo"] == "ldo_stability":
        note = ("候选只来自参数表里的真实料；三条同时满足才列：ESR(f) 落在手册窗口内、"
                "有效容值 ≥ 手册稳定性下限、额定电压 ≥ 2×Vout" if items else
                "参数表里没有同时满足「ESR 在窗口内 + 有效容值够 + 耐压 ≥2×Vout」的替代料")
        return {"items": items, "excluded": excluded, "price_note": _PRICE_NOTE,
                "note": note}
    note = ("参数表内没有比现值更接近目标的料" if not items
            else "候选只来自参数表里的真实料；按 |Δfc| 排序")
    return {"items": items, "excluded": excluded, "price_note": _PRICE_NOTE,
            "note": note}


def _opamp_note(result: dict) -> str:
    chip = result.get("opamp_part")
    if not chip:
        return ("未绑定运放：requirements 只给出要求（GBW/SR/Iout），"
                "选货时要逐条核对手册值")
    return (f"芯片库当前只登记了 {chip['lcsc']} {chip['mpn']}：换运放要先登记"
            "库身份 / 角色→引脚号映射 / 库规格（ADR-026），面板不按封装猜")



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


def _candidates_sk(spec: dict, result: dict, parts: list[dict],
                   table: ParamTable) -> tuple[list[dict], list[dict]]:
    """SK 的候选：换一颗无源件，重算 fc 与 Q。

    与 RC 的区别：候选必须同时让 fc ≤2% 且 Q ≤10%——只报"fc 更近"会把
    Q 从 0.72 推到 1.2 的料也算成改进，而 Q 才是二阶的独立指标。
    """
    vals = {"R1": float(result["R1"]), "R2": float(result["R2"]),
            "C1": float(result["C1"]), "C2": float(result["C2"])}
    rs = float(result["rs_ohm"])
    fc_t = float(result["fc_target_hz"])
    q_t = float(result["q_target"])
    cur = {p.get("role"): p.get("lcsc") for p in parts}
    cur_score = max(abs(100.0 * (result["fc_actual_hz"] - fc_t) / fc_t),
                    abs(100.0 * (result["q_actual"] - q_t) / q_t))
    items: list[dict] = []
    excluded: list[dict] = []

    for role in ("R1", "R2", "C1", "C2"):
        kind = "resistor" if role.startswith("R") else "capacitor"
        for rec in table.records.values():
            if rec.kind != kind or rec.lcsc == cur.get(role):
                continue
            p = dict(vals)
            p[role] = rec.numeric_value()
            fc_new = sk_fc3(p["R1"], p["R2"], p["C1"], p["C2"], rs)
            q_new = sk_q(p["R1"], p["R2"], p["C1"], p["C2"], rs)
            fc_err = abs(100.0 * (fc_new - fc_t) / fc_t)
            q_err = abs(100.0 * (q_new - q_t) / q_t)
            if fc_err > 2.0 or q_err > 10.0:
                # 换上去就不满足判据的料不是"候选"，是另一个失败的设计；
                # 但它往往是最接近的替代，写进 excluded 说明"差在哪"。
                if fc_err <= 2.0 and q_err <= 50.0:
                    excluded.append({"lcsc": rec.lcsc, "mpn": rec.mpn,
                                     "reason": f"替换 {role} 后 Q 偏 {q_err:.1f}% > 10%"})
                elif q_err <= 10.0 and fc_err <= 50.0:
                    excluded.append({"lcsc": rec.lcsc, "mpn": rec.mpn,
                                     "reason": f"替换 {role} 后 fc 偏 {fc_err:.1f}% > 2%"})
                continue
            score = max(fc_err, q_err)
            delta = score - cur_score
            verdict = "better" if delta < -0.5 else ("worse" if delta > 0.5 else "same")
            items.append({
                "lcsc": rec.lcsc, "mpn": rec.mpn, "role": role,
                "value": rec.value, "tolerance": rec.tolerance,
                "manufacturer": rec.manufacturer,
                "fc_hz": fc_new, "q": q_new,
                "fc_err_pct": fc_err, "q_err_pct": q_err,
                "err_pct": score, "delta_err_pp": delta, "verdict": verdict,
                "notes": [f"替换 {role}；fc {fc_new:.6g} Hz、Q {q_new:.4g}"],
                "price": None,
            })
    items.sort(key=lambda x: (x["err_pct"], x["lcsc"]))
    return items[:6], excluded[:4]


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


# LDO 的候选门槛（与判据同一口径，不是"排序副产物"）：
# ESR(f) 落在手册窗口内 + 有效容值 ≥ 稳定性下限 + 额定 ≥ 2×Vout（工程降额）。
def _candidates_ldo(spec: dict, result: dict, parts: list[dict],
                    table: ParamTable) -> tuple[list[dict], list[dict]]:
    window = result.get("esr_window_ohm")
    freq = float(result.get("esr_freq_hz") or 1e5)
    vout = float(result["vout_v"])
    ceff_min = result.get("cout_effective_min_uf")
    cur = next((p.get("lcsc") for p in parts if p.get("role") == "COUT"), None)
    cur_esr = result.get("esr_ohm")
    items: list[dict] = []
    excluded: list[dict] = []

    for rec in table.records.values():
        if rec.kind != "capacitor" or rec.lcsc == cur:
            continue
        if not window:
            excluded.append({
                "lcsc": rec.lcsc, "mpn": rec.mpn,
                "reason": "该 LDO 手册没有 ESR 窗口：换电容也无法判定稳定性（不借用别家数字）"})
            continue
        esr, status = rec.esr_at(freq)
        if esr is None:
            excluded.append({"lcsc": rec.lcsc, "mpn": rec.mpn,
                             "reason": f"ESR 不可评估：{status}"})
            continue
        if not (window[0] <= esr <= window[1]):
            excluded.append({
                "lcsc": rec.lcsc, "mpn": rec.mpn,
                "reason": f"ESR {esr*1e3:.4g}mΩ @ {freq/1e3:.4g}kHz 不在窗口 "
                          f"[{window[0]*1e3:g}, {window[1]*1e3:g}]mΩ 内"})
            continue
        try:
            uf = rec.numeric_value() * 1e6
        except ParamError as exc:
            excluded.append({"lcsc": rec.lcsc, "mpn": rec.mpn,
                             "reason": f"容值无法解析：{exc}"})
            continue
        ratio, bias_status = rec.dc_bias_factor(vout)
        eff = uf * (ratio if ratio is not None else 1.0)
        if ceff_min is not None and eff < ceff_min:
            excluded.append({
                "lcsc": rec.lcsc, "mpn": rec.mpn,
                "reason": f"有效容值 {eff:.4g}µF < 稳定性下限 {ceff_min:g}µF"
                          + ("" if ratio is not None else "（缺偏压曲线，按标称值算）")})
            continue
        rated = _rated(rec)
        if rated is None:
            excluded.append({"lcsc": rec.lcsc, "mpn": rec.mpn,
                             "reason": "额定电压未知：无法判 2×Vout 降额"})
            continue
        if rated < 2.0 * vout:
            excluded.append({
                "lcsc": rec.lcsc, "mpn": rec.mpn,
                "reason": f"额定 {rated:g}V < 2×{vout:g}V（工程降额）"})
            continue
        # 排序用"距窗口边界最近的一侧"：越居中越安全
        thin = min(esr / window[0] - 1.0, window[1] / esr - 1.0)
        items.append({
            "lcsc": rec.lcsc, "mpn": rec.mpn, "role": "COUT",
            "value": rec.value, "tolerance": rec.tolerance,
            "manufacturer": rec.manufacturer,
            "esr_ohm": esr, "esr_freq_hz": freq, "margin_frac": thin,
            "cout_eff_uf": eff, "voltage_rating": rated,
            "notes": [f"ESR {esr*1e3:.4g}mΩ 距窗口边界 {100*thin:.1f}%；"
                      f"有效 {eff:.4g}µF；额定 {rated:g}V"],
            "price": None,
        })
    # 距窗口边界越远越安全（thin 越大越好）；同分按料号升序，保证结果稳定
    items.sort(key=lambda x: (-x["margin_frac"], x["lcsc"]))
    return items[:6], excluded[:6]


def _esr_curve(result: dict, parts: list[dict],
               table: ParamTable | None = None) -> dict | None:
    """ESR(f) 曲线（≤80 点，双对数等距降采样）+ 手册窗口 + 判定频点。

    这是**参数表查询**，不是仿真：curve 上的每个点都有厂商出处（``params esr``
    同一条曲线）。面板把"查表"画成曲线，不能因此叫"仿真过"（06 §1.1）。
    """
    cout = next((p for p in parts if p.get("role") == "COUT"), None)
    if not cout:
        return None
    rec = (table or ParamTable()).get(cout.get("lcsc") or "")
    if rec is None or not rec.has_esr:
        return {"points": [], "conditions": None,
                "reason": (rec.esr_note if rec is not None else
                           "参数表里没有这颗电容"), "window_ohm": None,
                "marker_hz": None, "marker_ohm": None, "band": None}
    pts = sorted((float(f), float(r)) for f, r in rec.esr)
    sampled = _log_sample(pts, 80)
    window = result.get("esr_window_ohm")
    band = rec.esr_band(1e4, 1e7)
    return {
        "points": [[f, r] for f, r in sampled],
        "n_total": len(pts),
        "conditions": rec.esr_conditions(),
        "window_ohm": list(window) if window else None,
        "marker_hz": float(result.get("esr_freq_hz") or 1e5),
        "marker_ohm": result.get("esr_ohm"),
        "band": band,
        "source": rec.esr_meta.get("source_url") if rec.esr_meta else None,
        "fetched_at": rec.esr_meta.get("fetched_at") if rec.esr_meta else None,
    }


def _log_sample(pts: list[tuple[float, float]], limit: int) -> list[tuple[float, float]]:
    """双对数等距降采样：保留首尾与自谐振谷（曲线的最低点），不改变形状。"""
    import math as _m
    if len(pts) <= limit:
        return pts
    lo, hi = _m.log10(pts[0][0]), _m.log10(pts[-1][0])
    want = {lo + (hi - lo) * i / (limit - 1) for i in range(limit)}
    # 先按目标位置挑最近的点，再强制加入最低点（自谐振谷是关键特征）
    picked = sorted({min(pts, key=lambda p: abs(_m.log10(p[0]) - x)) for x in want},
                    key=lambda p: p[0])
    low = min(pts, key=lambda p: p[1])
    if low not in picked:
        picked = sorted([*picked, low], key=lambda p: p[0])
    return picked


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
    if spec["topo"] == "ldo_stability":
        raise ValueError(
            "LDO 没有 AC/瞬态网表可对拍：它是工作点判定（压差/结温/手册窗口），"
            "面板禁用这个按钮不是降级，而是没有可比的第二条通路（ADR-030）")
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
        elif spec["topo"] == "sallen_key":
            rl = math.inf if result["rl_ohm"] is None else float(result["rl_ohm"])
            out = xcheck.run_sallen_key(
                result["R1"], result["R2"], result["C1"], result["C2"],
                result["rs_ohm"], rl,
                fmin=10.0, fmax=1e6, ppd=10, do_tran=True, workdir=Path(td))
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
    return {"ok": True, "items": _catalog(ParamTable()),
            "opamps": _opamp_catalog(), "ldos": _ldo_catalog()}


def _ldo_catalog() -> list[dict]:
    """LDO 芯片库：下拉框只列登记过引脚全归属 + 手册页码的型号（ADR-031）。"""
    from .chips import ChipError, LdoTable
    try:
        table = LdoTable()
    except ChipError:
        return []
    return [chip.to_dict() for chip in table.records.values()]


def _opamp_catalog() -> list[dict]:
    """芯片库里的运放：面板的"运放"下拉框只列登记过的（引脚映射已核实）。"""
    try:
        table = ChipTable()
    except ChipError:
        return []
    return [chip.to_dict() for chip in table.records.values()]
