"""电阻分压：求解 + 负载误差 + 功耗判定。

    VIN --[R1]--+--[R2]-- GND
                |
              (VOUT) --[RL]-- GND（可选）
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .. import binding, series as es
from ..kernel import Outcome
from ..params import ParamError, ParamTable
from ..units import fmt, parse
from .base import TopologyBase, reject_foreign


@dataclass
class DividerResult:
    R1: float
    R2: float
    vin: float
    vout_target: float
    vout_actual: float
    rl: float
    i_divider_a: float
    p_divider_w: float
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    feasibility: str = "ok"
    source: str = "analytic:vout=vin*R2'/(R1+R2'), R2'=R2||RL"

    def to_dict(self) -> dict:
        return {
            "topology": "divider",
            "R1": self.R1, "R2": self.R2,
            "R1_human": fmt(self.R1, "Ω"), "R2_human": fmt(self.R2, "Ω"),
            "vin": self.vin, "vout_target": self.vout_target,
            "vout_actual": self.vout_actual,
            "vout_error_pct": 100 * (self.vout_actual - self.vout_target) / self.vout_target,
            "rl_ohm": None if math.isinf(self.rl) else self.rl,
            "i_divider_ma": self.i_divider_a * 1e3,
            "p_divider_mw": self.p_divider_w * 1e3,
            "feasibility": self.feasibility,
            "warnings": self.warnings, "errors": self.errors,
            "source": self.source,
        }


def solve(vin: float, vout: float, r_total: float | None = None,
          i_ma: float | None = None, rl: float = math.inf,
          r_series: str = "E96", p_max_w: float | None = None,
          r1_fixed: float | None = None, r2_fixed: float | None = None) -> DividerResult:
    """反解分压电阻；``r1_fixed/r2_fixed`` 用于绑定真实料（值原样使用）。

    只绑一颗时，另一颗仍按 E 系列反解——这样"手上有一袋 10k、想知道配多大"
    也能问；两颗都绑时完全不取整（ADR-010）。
    """
    if not (0 < vout < vin):
        raise ValueError("要求 0 < vout < vin")
    if r1_fixed is not None and r1_fixed <= 0:
        raise ValueError("r1_fixed 必须 > 0")
    if r2_fixed is not None and r2_fixed <= 0:
        raise ValueError("r2_fixed 必须 > 0")
    if r1_fixed is None and r2_fixed is None:
        if r_total is None:
            if i_ma is None:
                raise ValueError("r_total 与 i_ma 至少给一个")
            r_total = vin / (i_ma * 1e-3)

    k = vout / vin
    warnings: list[str] = []
    errors: list[str] = []

    best: tuple[float, float, float, float] | None = None  # (|err|, R1, R2, p)
    if r1_fixed is not None or r2_fixed is not None:
        if r1_fixed is not None and r2_fixed is not None:
            R1, R2 = float(r1_fixed), float(r2_fixed)
        elif r1_fixed is not None:
            R1 = float(r1_fixed)
            R2 = es.nearest(R1 * k / (1 - k), r_series)
        else:
            R2 = float(r2_fixed)
            R1 = es.nearest(R2 * (1 - k) / k, r_series)
        if R1 <= 0 or R2 <= 0:
            return DividerResult(
                R1=float("nan"), R2=float("nan"), vin=vin, vout_target=vout,
                vout_actual=float("nan"), rl=rl, i_divider_a=float("nan"),
                p_divider_w=float("nan"),
                errors=["绑定值与目标分压比不成立（R1/R2 必须 > 0）"],
                feasibility="infeasible",
            )
        r2p = R2 if math.isinf(rl) else (R2 * rl) / (R2 + rl)
        v_act = vin * r2p / (R1 + r2p)
        p = vin * vin / (R1 + R2)
        best = (abs(v_act - vout) / vout, R1, R2, p)
    else:
        nominal_r2 = r_total * k
        for R2 in es.candidates(nominal_r2 / 3, nominal_r2 * 3, r_series):
            R1 = es.nearest(R2 * (1 - k) / k, r_series)
            if R1 <= 0:
                continue
            r2p = R2 if math.isinf(rl) else (R2 * rl) / (R2 + rl)
            v_act = vin * r2p / (R1 + r2p)
            err = abs(v_act - vout) / vout
            p = vin * vin / (R1 + R2)
            if best is None or err < best[0] - 1e-12 or (abs(err - best[0]) <= 1e-12 and p < best[3]):
                best = (err, R1, R2, p)

    if best is None:
        return DividerResult(
            R1=float("nan"), R2=float("nan"), vin=vin, vout_target=vout,
            vout_actual=float("nan"), rl=rl, i_divider_a=float("nan"),
            p_divider_w=float("nan"),
            errors=["在给定 R 范围内无解"], feasibility="infeasible",
        )

    _, R1, R2, p = best
    r2p = R2 if math.isinf(rl) else (R2 * rl) / (R2 + rl)
    v_act = vin * r2p / (R1 + r2p)
    i_div = vin / (R1 + R2)

    rel = abs(v_act - vout) / vout
    if (r1_fixed is not None or r2_fixed is not None) and rel > 0.02:
        warnings.append(
            f"绑定的真实料使 Vout 偏离目标 {rel*100:.2f}%（>2%）："
            "值原样使用，不自动换料（ADR-010）")
    elif rel > 0.005:
        warnings.append(f"取整+负载后输出偏差 {rel*100:.2f}%（>0.5%）")
    if not math.isinf(rl):
        i_load = v_act / rl
        if i_load > 0.1 * i_div:
            warnings.append(
                f"负载电流 {i_load*1e3:.3g}mA 超过分压电流 {i_div*1e3:.3g}mA 的 10%："
                "R2 被负载旁路，输出会明显偏低"
            )
    if p_max_w is not None and p > p_max_w:
        warnings.append(f"分压支路功耗 {p*1e3:.3g}mW 超过上限 {p_max_w*1e3:.3g}mW")

    return DividerResult(R1=R1, R2=R2, vin=vin, vout_target=vout,
                         vout_actual=v_act, rl=rl, i_divider_a=i_div,
                         p_divider_w=p, warnings=warnings, errors=errors,
                         feasibility="warn" if warnings else "ok")


# --------------------------------------------------------------------------
# 统一适配器（v0.17 批 A 第 2 步）
# --------------------------------------------------------------------------

class Topology(TopologyBase):
    """电阻分压：DC 工作点，没有 AC 仿真；有画布 deck 与落图。"""

    key = "divider"
    can_xcheck = True
    roles = ("R1", "R2")
    can_deck = True
    can_canvas_deck = True
    can_design = True
    can_layout = True

    def solve(self, req):
        reject_foreign(req)
        if req.get("r_part") or req.get("c_part"):
            raise ParamError("分压请用 --r1-part/--r2-part；"
                             "--r-part/--c-part 属于 rc_lpf")
        r1_part = req.get("r1_part")
        r2_part = req.get("r2_part")
        table = ParamTable() if (r1_part or r2_part) else None
        parts: list[dict] = []
        r1_fixed = r2_fixed = None
        if r1_part:
            r1_fixed, prov = binding.bind_part(table, r1_part, "resistor", "R1")
            parts.append(prov)
        if r2_part:
            r2_fixed, prov = binding.bind_part(table, r2_part, "resistor", "R2")
            parts.append(prov)
        bias = binding.resolve_bias(req, parts)
        res = solve(
            vin=parse(req.get("vin")), vout=parse(req.get("vout")),
            r_total=parse(req.r_total) if req.get("r_total") else None,
            i_ma=parse(req.i_ma) if req.get("i_ma") else None,
            rl=binding.rl(req.get("rl", "inf")),
            r_series=req.get("r_series", "E96"),
            r1_fixed=r1_fixed, r2_fixed=r2_fixed,
        )
        result = res.to_dict()
        return Outcome(
            binding.apply_operating_point(
                req, result, parts, bias,
                temp_note="分压比由电阻比值决定；同种电阻同向漂移，"
                          "一阶上温度不进结果"), parts)

    def render_solve(self, result, parts):
        print(f"  R1 = {result['R1_human']}   R2 = {result['R2_human']}")
        print(f"  Vout: 目标 {result['vout_target']:.4g} V → 实际 "
              f"{result['vout_actual']:.4f} V ({result['vout_error_pct']:+.2f}%)")
        print(f"  分压电流 {result['i_divider_ma']:.4g} mA，"
              f"功耗 {result['p_divider_mw']:.4g} mW")

    def xcheck(self, req, result, parts, workdir):
        from .. import xcheck
        rl = math.inf if result.get("rl_ohm") is None else float(result["rl_ohm"])
        return xcheck.run_divider(
            result["vin"], result["R1"], result["R2"], rl,
            result["vout_actual"], workdir=workdir,
            tol_pct=req.get("tol_pct"))

    def margins(self, result, mc, parts, bias, topo_meta):
        from .. import margins
        return margins.for_divider(result, None, parts, None, topo_meta)

    def design_roles(self, result, parts):
        from ..design import DesignError
        bound = {p["role"] for p in parts}
        if not {"R1", "R2"} <= bound:
            raise DesignError(
                "分压落图要求同时绑定 R1 与 R2：--r1-part <LCSC> --r2-part <LCSC>。"
                "只绑一颗时另一颗是反解出来的，画布上仍然缺一个真实料号")
        return ["R1", "R2"]

    def design(self, result, parts):
        from .. import canvas, design
        roles = self.design_roles(result, parts)
        refs, notes = binding.alloc_refs(roles, canvas.used_designators())
        return design.divider_design(result, refs=refs,
                                     part_meta=binding.part_meta(parts),
                                     notes=notes)

    def deck(self, result):
        from .. import netlist
        rl = math.inf if result.get("rl_ohm") is None else float(result["rl_ohm"])
        return netlist.divider_deck(result["vin"], result["R1"], result["R2"], rl)

    def part_values(self, result):
        return [("R1", "resistor", float(result["R1"])),
                ("R2", "resistor", float(result["R2"]))]


TOPOLOGY = Topology()
