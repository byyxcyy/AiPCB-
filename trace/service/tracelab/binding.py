"""输入绑定：把「料号 / 偏压 / 温度 / 容差 / 位号」变成求解器要的数值。

v0.17 批 A 第 2 步把这段从 ``cli.py`` 移出来：它既服务于 CLI，也服务于
四个类的 ``TOPOLOGY`` 适配器与 HTTP 服务——放在 ``cli`` 里会让模块反向依赖
命令行（层次倒置），放在这里则是纯粹的输入层。

这里**不做物理**、也不打印：只解析、查表、报错（``ParamError``）。
``args`` 参数同时接受 ``argparse.Namespace`` 与 :class:`tracelab.kernel.Request`
（后者按属性读 ``inputs``），所以旧调用点可以原样保留。
"""

from __future__ import annotations

import math
import re

from . import canvas, units
from .chips import ChipTable
from .params import DATA_ROOT, ParamError, ParamTable
from .units import parse

#: 位号前缀：同一个前缀（如分压的 R1/R2）连续找空位，不跨前缀抢号。
REF_PREFIX = {"R": "R", "C": "C", "R1": "R", "R2": "R", "C1": "C", "C2": "C",
              "CIN": "C", "COUT": "C", "CBYP": "C", "U": "U"}


#: 报告/面板引用的"文档视图"字段。批 A 第 3 步给声明加了机器接口
#: （inputs / outputs / parts / circuit / capabilities），它们**不进报告**：
#: 报告不是声明转储，而且批 A 的验收是"已有命令的输出逐字不变"。
DOC_META_KEYS = ("id", "kind", "title", "ports", "variables", "spec", "models",
                 "requirements", "validity", "tradeoffs", "known_issues",
                 "maturity", "maturity_note")


def topology_meta(topo: str) -> dict:
    """读声明的**文档视图**（说明性字段），报告/面板用它做溯源。

    用允许列表而不是整份 JSON：声明新增接口节时，报告不会跟着变。
    """
    import json
    path = DATA_ROOT / "topologies" / f"{topo}.json"
    if not path.exists():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    return {key: raw[key] for key in DOC_META_KEYS if key in raw}


def tol(text: str) -> float:
    """容差既接受 0.01 也接受 1%。"""
    t = text.strip()
    if t.endswith("%"):
        return float(t[:-1]) / 100.0
    v = parse(t)
    return v / 100.0 if v > 1 else v


def rl(text: str | None) -> float:
    if text in (None, "", "inf", "INF"):
        return math.inf
    return parse(text)


def bind_part(table: ParamTable, lcsc: str, kind: str, role: str
              ) -> tuple[float, dict]:
    """把 LCSC 编号换成真实值：类型必须对，值必须能解析。"""
    rec = table.require(lcsc)
    if rec.kind != kind:
        raise ParamError(f"{lcsc} 是 {rec.kind}，不能当 {kind} 用")
    try:
        value = rec.numeric_value()
    except ParamError as exc:
        raise ParamError(f"{lcsc} 无法参与求解：{exc}") from exc
    return value, rec.provenance(role)


def resolve_tol(explicit: str | None, rec, default: float, label: str
                ) -> tuple[float, dict]:
    """容差优先用显式值，其次参数表，最后才是默认值——并在报告里写明来源。"""
    out: dict
    if explicit is not None:
        val = tol(explicit)
        if rec is not None and rec.tolerance_frac is not None:
            conflict = abs(val - rec.tolerance_frac) > 1e-9
            source = (f"CLI 显式 {val*100:.4g}%（覆盖参数表 {rec.lcsc} {rec.tolerance}）"
                      if conflict else
                      f"CLI 显式 {val*100:.4g}%（与参数表 {rec.lcsc} 一致）")
            out = {"display": fmt_pct(val), "source": source,
                   "note": f"{label} 容差被 CLI 覆盖，参数表值未生效" if conflict else None}
        else:
            out = {"display": fmt_pct(val),
                   "source": f"CLI 显式 {val*100:.4g}%（未绑定器件）", "note": None}
    elif rec is not None:
        val = rec.tolerance_frac
        if val is None:
            raise ParamError(
                f"{rec.lcsc}（{rec.mpn}）容差未知，不参与容差分析；"
                f"若确知请显式传 --tol-{label.lower()} 并说明来源")
        out = {"display": fmt_pct(val),
               "source": f"参数表 {rec.lcsc}（{rec.tolerance}）", "note": None}
    else:
        val = default
        out = {"display": fmt_pct(val),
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


def resolve_dist(choice: str | None, rec) -> dict | None:
    """MC 分布：CLI 覆盖优先；否则用参数表声明；都没有 = uniform（默认口径）。"""
    if choice == "uniform":
        return {"kind": "uniform", "source": "CLI 显式指定 uniform"}
    if choice == "normal":
        return {"kind": "normal", "sigmas_at_limit": 3.0, "truncate": True,
                "source": "CLI 显式指定：规格限按 3σ、截断"}
    return rec.distribution if rec is not None else None


def fmt_pct(v: float) -> str:
    return f"±{v*100:.4g}%"


def tempco_ppm(rec) -> float | None:
    """从参数表取温漂（ppm/℃）；specs 优先，其次解析 conditions.tempco。"""
    val = (rec.specs or {}).get("tempco_ppm")
    if val is not None:
        return abs(float(val))
    text = str((rec.conditions or {}).get("tempco") or "")
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*ppm", text, re.I)
    return abs(float(m.group(1))) if m else None


def resolve_bias(args, parts: list[dict]) -> dict | None:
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


def apply_operating_point(args, result: dict, parts: list[dict],
                          bias: dict | None = None,
                          temp_note: str | None = None) -> dict:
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
            # 温度对本类意味着什么，由类自己说（这里不按拓扑名分支）
            note = temp_note or (f"{topo}：温度只作为电阻的额外不确定度，"
                                 "本版未进 MC；电容 TCC 未建模")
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
        ppm = tempco_ppm(rec_r)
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


def opamp_from_args(args):
    """--opamp-part → 芯片库条目（含引脚映射与库身份）。"""
    lcsc = getattr(args, "opamp_part", None)
    if not lcsc:
        return None
    return ChipTable().require(lcsc)


def alloc_refs(roles: list[str], used: set[str]) -> tuple[dict[str, str], list[str]]:
    """按项目内已用位号分配新位号（避免平台自动改名，保证设计=画布）。"""
    refs: dict[str, str] = {}
    notes: list[str] = []
    next_i: dict[str, int] = {}
    for role in roles:
        prefix = REF_PREFIX.get(role, role[:1])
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


def part_meta(parts: list[dict]) -> dict[str, dict]:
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
