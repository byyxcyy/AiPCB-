"""一阶 RC 低通：求解 + 传递函数 + 有效域判定。

拓扑（含真实源/负载阻抗，不用理想化模型）::

    IN --[Rs]--[R]--+--[Rl]-- (OUT)
                    |
                   [C]
                    |
                   GND

H(s) = Zp / (Rs + R + Zp),  Zp = Rl / (1 + s·Rl·C)
fc   = (Rs + R + Rl) / (2π·(Rs + R)·Rl·C)

候选排序：fc 误差 + R 越出偏好带 + 直流增益被负载拉低，三者加权。
"""

from __future__ import annotations

import cmath
import math
from dataclasses import dataclass, field

from .. import binding, series as es
from ..kernel import Outcome
from ..params import ParamError, ParamTable
from ..units import parse
from .base import Simulation, TopologyBase, reject_foreign


@dataclass
class RCResult:
    R: float
    C: float
    fc_target: float
    fc_actual: float
    dc_gain: float
    rs: float
    rl: float
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    sensitivity: dict = field(default_factory=dict)
    feasibility: str = "ok"          # ok | warn | infeasible
    source: str = "analytic:fc=(Rs+R+Rl)/(2*pi*(Rs+R)*Rl*C)"

    def to_dict(self) -> dict:
        return {
            "topology": "rc_lpf",
            "R": self.R, "C": self.C,
            "R_human": fmt_ohm(self.R), "C_human": fmt_farad(self.C),
            "fc_target_hz": self.fc_target, "fc_actual_hz": self.fc_actual,
            "fc_error_pct": 100.0 * (self.fc_actual - self.fc_target) / self.fc_target,
            "dc_gain": self.dc_gain,
            "dc_gain_db": 20 * math.log10(self.dc_gain) if self.dc_gain > 0 else None,
            "rs_ohm": self.rs, "rl_ohm": self.rl,
            "feasibility": self.feasibility,
            "warnings": self.warnings, "errors": self.errors,
            "sensitivity": self.sensitivity, "source": self.source,
        }


def fmt_ohm(v: float) -> str:
    return es_fmt(v, "Ω")


def fmt_farad(v: float) -> str:
    return es_fmt(v, "F")


def es_fmt(v: float, unit: str) -> str:
    from ..units import fmt
    return fmt(v, unit)


def fc_of(R: float, C: float, rs: float, rl: float) -> float:
    """含源/负载阻抗的实际 -3dB 截止频率。"""
    if math.isinf(rl):
        return 1.0 / (2 * math.pi * (rs + R) * C)
    return (rs + R + rl) / (2 * math.pi * (rs + R) * rl * C)


def dc_gain_of(R: float, rs: float, rl: float) -> float:
    if math.isinf(rl):
        return 1.0
    return rl / (rs + R + rl)


def transfer(f: float, R: float, C: float, rs: float, rl: float) -> complex:
    """复频响应 H(j2πf)。"""
    jw = 1j * 2 * math.pi * f
    if math.isinf(rl):
        zp = 1.0 / (jw * C)
    else:
        zp = rl / (1 + jw * rl * C)
    return zp / (rs + R + zp)


def solve(fc: float, rs: float = 0.0, rl: float = math.inf,
          c_range: tuple[float, float] = (1e-10, 1e-5),
          r_range: tuple[float, float] = (10.0, 1e6),
          c_series: str = "E12", r_series: str = "E96",
          r_pref: tuple[float, float] = (1e3, 1e5),
          r_fixed: float | None = None,
          c_fixed: float | None = None) -> RCResult:
    """给定 fc 与源/负载阻抗，反解一组满足 E 系列的 R/C。

    r_pref 是工程偏好带（噪声/漏电/功耗的折中），不是硬约束：
    命中 fc 的候选里优先选 R 落在带内、且直流增益不被拉垮的解。
    r_fixed/c_fixed 用于绑定真实料：该值原样使用，不再取 E 系列最近值。

    显式区分三种结果：
      - ok          全部判据通过
      - warn        可解但触碰有效域边界（负载/源阻抗主导等）
      - infeasible  参数范围内无解，并说明卡在哪条约束
    """
    if fc <= 0:
        raise ValueError("fc 必须为正")
    if r_fixed is not None and r_fixed <= 0:
        raise ValueError("r_fixed 必须为正")
    if c_fixed is not None and c_fixed <= 0:
        raise ValueError("c_fixed 必须为正")
    warnings: list[str] = []
    errors: list[str] = []

    # 绑定真实料（r_fixed/c_fixed）时，该值就是画布上要落的那个值：
    # 不再取 E 系列最近值，也允许它落在搜索范围之外。
    best: tuple[float, float, float] | None = None  # (cost, R, C)
    Cs = [c_fixed] if c_fixed is not None else es.candidates(c_range[0], c_range[1], c_series)
    for C in Cs:
        if r_fixed is not None:
            R = r_fixed
        else:
            if math.isinf(rl):
                R_exact = 1.0 / (2 * math.pi * fc * C) - rs
            else:
                k = 2 * math.pi * fc * rl * C
                if k <= 1.0:
                    continue  # 该 C 下负载已经把极点压得比目标更低，无解
                A = rs + rl
                R_exact = (A - k * rs) / (k - 1.0)
            if R_exact <= 0 or not (r_range[0] <= R_exact <= r_range[1]):
                continue
            R = es.nearest(R_exact, r_series)
            if not (r_range[0] <= R <= r_range[1]):
                continue
        fc_act = fc_of(R, C, rs, rl)
        gain = dc_gain_of(R, rs, rl)
        cost = _cost(abs(math.log(fc_act / fc)), R, gain, r_pref)
        if best is None or cost < best[0]:
            best = (cost, R, C)

    if best is None:
        if c_fixed is not None:
            if math.isinf(rl):
                need = 1.0 / (2 * math.pi * fc * c_fixed) - rs
                reason = (f"需要 R≈{need:.4g}Ω，不在 R∈"
                          f"[{r_range[0]:g},{r_range[1]:g}]Ω 内")
            else:
                k = 2 * math.pi * fc * rl * c_fixed
                if k <= 1.0:
                    reason = (f"该容值与负载 {rl:g}Ω 组合的极点已低于目标 {fc:g}Hz，"
                              f"需换更小容值")
                else:
                    need = ((rs + rl) - k * rs) / (k - 1.0)
                    reason = (f"需要 R≈{need:.4g}Ω，不在 R∈"
                              f"[{r_range[0]:g},{r_range[1]:g}]Ω 内")
            return RCResult(
                R=float("nan"), C=c_fixed, fc_target=fc, fc_actual=float("nan"),
                dc_gain=float("nan"), rs=rs, rl=rl,
                errors=[f"绑定 C={fmt_farad(c_fixed)} 时无解：{reason}"],
                feasibility="infeasible",
            )
        lo, hi = c_range
        need = 1.0 / (2 * math.pi * fc * hi) - rs
        return RCResult(
            R=float("nan"), C=float("nan"), fc_target=fc, fc_actual=float("nan"),
            dc_gain=float("nan"), rs=rs, rl=rl,
            errors=[f"在 C∈[{lo:g},{hi:g}] F、R∈[{r_range[0]:g},{r_range[1]:g}] Ω 内无解；"
                    f"该 fc 需要 R≈{need:.4g}Ω（对应 C={hi:g}F）或更大容值"],
            feasibility="infeasible",
        )

    _, R, C = best
    fc_act = fc_of(R, C, rs, rl)
    gain = dc_gain_of(R, rs, rl)

    if not math.isinf(rl) and rl < 10 * (rs + R):
        warnings.append(
            f"负载 {rl:g}Ω < 10×(Rs+R)={10*(rs+R):.4g}Ω：直流增益降到 {gain:.3f}，"
            "fc 也被负载拉偏——该拓扑在此阻抗下不再是'独立'的低通"
        )
    if rs > R / 10:
        warnings.append(f"源阻抗 {rs:g}Ω > R/10={R/10:.4g}Ω：源阻抗参与决定 fc")
    if r_fixed is not None or c_fixed is not None:
        if abs(fc_act - fc) / fc > 0.02:
            bound = "、".join(x for x in (
                f"R={fmt_ohm(r_fixed)}" if r_fixed is not None else "",
                f"C={fmt_farad(c_fixed)}" if c_fixed is not None else "") if x)
            warnings.append(f"绑定真实器件（{bound}）后 fc 偏离目标 "
                            f"{100*(fc_act-fc)/fc:+.1f}%：R/C 不是自由变量，需换料或改指标")
    elif abs(fc_act - fc) / fc > 0.10:
        warnings.append(f"标称值取整后 fc 偏移 {100*(fc_act-fc)/fc:+.1f}%")

    sens = {
        "dln_fc_dln_R": _sens(lambda r: fc_of(r, C, rs, rl), R),
        "dln_fc_dln_C": _sens(lambda c: fc_of(R, c, rs, rl), C),
        "note": "灵敏度 = d ln(fc) / d ln(x)；-1 表示严格反比",
    }
    return RCResult(R=R, C=C, fc_target=fc, fc_actual=fc_act, dc_gain=gain,
                    rs=rs, rl=rl, warnings=warnings, errors=errors,
                    sensitivity=sens, feasibility="warn" if warnings else "ok")


def _cost(logerr: float, R: float, gain: float,
          r_pref: tuple[float, float]) -> float:
    """候选排序代价：fc 误差为主，R 越出偏好带 / 增益被负载拉低 各加罚。"""
    cost = logerr
    if R < r_pref[0]:
        cost += 0.20 * math.log(r_pref[0] / R)
    elif R > r_pref[1]:
        cost += 0.20 * math.log(R / r_pref[1])
    cost += 0.50 * max(0.0, 0.95 - gain) / 0.95
    return cost


def _sens(fn, x: float, rel: float = 1e-6) -> float:
    y0 = fn(x)
    y1 = fn(x * (1 + rel))
    return math.log(y1 / y0) / math.log(1 + rel)


# --------------------------------------------------------------------------
# 统一适配器（v0.17 批 A 第 2 步）：CLI / HTTP / 面板只认这一组方法
# --------------------------------------------------------------------------

class Topology(TopologyBase):
    """RC 低通：求解 + 扫频/MC + 对拍 + 落图 + 余量榜。"""

    key = "rc_lpf"
    can_xcheck = True
    roles = ("R", "C")
    can_simulate = True
    can_deck = True
    can_canvas_deck = True
    can_design = True
    can_layout = True

    # ---- 求解 ----
    def solve(self, req):
        reject_foreign(req)
        if req.get("r1_part") or req.get("r2_part"):
            raise ParamError(
                "--r1-part/--r2-part 用于 divider；rc_lpf 请用 --r-part/--c-part")
        r_part = req.get("r_part")
        c_part = req.get("c_part")
        table = ParamTable() if (r_part or c_part) else None
        parts: list[dict] = []
        r_fixed = c_fixed = None
        if r_part:
            r_fixed, prov = binding.bind_part(table, r_part, "resistor", "R")
            parts.append(prov)
        if c_part:
            c_fixed, prov = binding.bind_part(table, c_part, "capacitor", "C")
            parts.append(prov)
        # 偏压乘子必须在求解**前**乘到容值上：否则 R 是按标称 C 选的，
        # 偏压一乘 fc 就跑掉（例如 10µF 在 5V 只剩 2.83µF，R 会小 3.5 倍）。
        bias = binding.resolve_bias(req, parts)
        if c_fixed is not None and bias is not None:
            bias["c_nominal"] = float(c_fixed)
            c_fixed = c_fixed * bias["factor"]
        res = solve(
            fc=parse(req.get("fc")), rs=parse(req.get("rs", "0")),
            rl=binding.rl(req.get("rl", "inf")),
            c_range=(parse(req.get("c_min", "100p")),
                     parse(req.get("c_max", "10u"))),
            r_range=(parse(req.get("r_min", "10")),
                     parse(req.get("r_max", "1M"))),
            c_series=req.get("c_series", "E12"),
            r_series=req.get("r_series", "E96"),
            r_fixed=r_fixed, c_fixed=c_fixed,
        )
        result = res.to_dict()
        if bias is not None and bias.get("c_nominal") is not None:
            rl_val = (math.inf if result.get("rl_ohm") is None
                      else float(result["rl_ohm"]))
            bias["fc_nominal"] = fc_of(
                result["R"], bias["c_nominal"], float(result["rs_ohm"]), rl_val)
        return Outcome(
            binding.apply_operating_point(req, result, parts, bias), parts)

    # ---- 人类可读输出 ----
    def render_solve(self, result, parts):
        if result.get("C_nominal") is not None:
            print(f"  R = {result['R_human']}   C = {result['C_nominal_human']}（标称）"
                  f" → {result['C_eff_human']}（偏压后）")
        else:
            print(f"  R = {result['R_human']}   C = {result['C_human']}")
        print(f"  fc: 目标 {result['fc_target_hz']:.6g} Hz → 实际 "
              f"{result['fc_actual_hz']:.6g} Hz ({result['fc_error_pct']:+.2f}%)")
        print(f"  直流增益: {result['dc_gain']:.4f} "
              f"({result['dc_gain_db']:+.2f} dB)")
        s = result["sensitivity"]
        print(f"  灵敏度: dln(fc)/dln(R)={s['dln_fc_dln_R']:+.3f}  "
              f"dln(fc)/dln(C)={s['dln_fc_dln_C']:+.3f}")

    def render_simulate_header(self, result):
        print(f"拓扑: {result['topology']}  R={result['R_human']} "
              f"C={result['C_human']}")

    # ---- 仿真 / 对拍 ----
    def simulate(self, req, result, parts):
        from .. import simulate as sim
        table = ParamTable()
        r_rec = next((p for p in parts if p["role"] == "R"), None)
        c_rec = next((p for p in parts if p["role"] == "C"), None)
        rec_r = table.get(r_rec["lcsc"]) if r_rec else None
        rec_c = table.get(c_rec["lcsc"]) if c_rec else None
        tol_r, tol_r_src = binding.resolve_tol(req.get("tol_r"), rec_r, 0.01, "R")
        tol_c, tol_c_src = binding.resolve_tol(req.get("tol_c"), rec_c, 0.10, "C")
        dist_r = binding.resolve_dist(_dist_choice(req), rec_r)
        dist_c = binding.resolve_dist(_dist_choice(req), rec_c)
        if dist_r is not None:
            tol_r_src = dict(tol_r_src, **{
                "dist": tol_r_src.get("dist") or dist_r["kind"],
                "dist_source": dist_r.get("source")})
        if dist_c is not None:
            tol_c_src = dict(tol_c_src, **{
                "dist": tol_c_src.get("dist") or dist_c["kind"],
                "dist_source": dist_c.get("source")})
        tolerances = {"R": tol_r_src, "C": tol_c_src}

        rl = math.inf if result.get("rl_ohm") is None else float(result["rl_ohm"])
        # 偏压乘子作用在 C0 上；MC 的中心是 C0×factor，而不是已经乘过的 C
        C_base = float(result.get("C_nominal", result["C"]))
        bias = (result.get("operating_point") or {}).get("bias") or {}
        shift_c = float(bias.get("factor", 1.0))
        extra_r = float(result.get("tempco_extra_frac") or 0.0)
        sweep = sim.ac_sweep(
            result["R"], result["C"], result["rs_ohm"], rl,
            fmin=parse(req.get("fmin", "10")), fmax=parse(req.get("fmax", "1M")),
            points=int(req.get("points", 61)), tol_r=tol_r, tol_c=tol_c)
        mc = sim.monte_carlo(
            result["R"], C_base, result["rs_ohm"], rl,
            tol_r=tol_r, tol_c=tol_c, n=int(req.get("mc", 200)),
            dist_r=dist_r, dist_c=dist_c, shift_c=shift_c, extra_r=extra_r)
        title = (f"RC LPF   R={result['R_human']}   C={result['C_human']}"
                 f"   fc={sweep.fc_nominal:.4g} Hz")
        header = (f"拓扑: {result['topology']}  R={result['R_human']} "
                  f"C={result['C_human']}")
        return Simulation(sweep=sweep, mc=mc, title=title, header=header,
                          tolerances=tolerances)

    def xcheck(self, req, result, parts, workdir):
        from .. import xcheck
        rl = math.inf if result.get("rl_ohm") is None else float(result["rl_ohm"])
        return xcheck.run_rc_lpf(
            result["R"], result["C"], result["rs_ohm"], rl,
            fmin=parse(req.get("fmin", "10")), fmax=parse(req.get("fmax", "1M")),
            ppd=int(req.get("ppd", 10)), esl=parse(req.get("esl", "0")),
            do_tran=not req.flag("no_tran"), workdir=workdir,
            tol_pct=req.get("tol_pct"))

    def xcheck_plot_title(self, result):
        return (f"rc_lpf  analytic vs ngspice   "
                f"R={result.get('R_human', '')}  C={result.get('C_human', '')}")

    # ---- 余量榜 ----
    def margins(self, result, mc, parts, bias, topo_meta):
        from .. import margins
        return margins.for_rc_lpf(result, mc, parts, bias, topo_meta)

    # ---- 落图 ----
    def design_roles(self, result, parts):
        from ..design import DesignError
        bound = {p["role"] for p in parts}
        if not {"R", "C"} <= bound:
            raise DesignError(
                "落图要求同时绑定 R 与 C：--r-part <LCSC> --c-part <LCSC>。"
                "没有料号 = 画布上没有可放置的符号，不能用相似器件顶替")
        return ["R", "C"]

    def design(self, result, parts):
        from .. import canvas, design
        roles = self.design_roles(result, parts)
        refs, notes = binding.alloc_refs(roles, canvas.used_designators())
        return design.rc_lpf_design(result, refs=refs,
                                    part_meta=binding.part_meta(parts), notes=notes)

    def deck(self, result):
        from .. import netlist
        rl = math.inf if result.get("rl_ohm") is None else float(result["rl_ohm"])
        return netlist.rc_lpf_deck(result["R"], result["C"], result["rs_ohm"], rl,
                                   fmin=10, fmax=1e6)

    def canvas_analyses(self, result):
        from .. import xcheck
        rl = math.inf if result["rl_ohm"] is None else float(result["rl_ohm"])
        tstop, tstep = xcheck._timing(
            float(result["R"]), float(result["C"]), float(result["rs_ohm"]), rl,
            0.0, float(result["fc_actual_hz"]))
        return {"analyses": ("ac", "op", "tran"), "tstop": tstop, "tstep": tstep}

    def part_values(self, result):
        return [("R", "resistor", float(result["R"])),
                ("C", "capacitor", float(result["C"]))]


def _dist_choice(req):
    """'auto' 与 None 同义：都表示「按参数表声明的分布」。"""
    value = req.get("dist")
    return None if value in (None, "", "auto") else value


TOPOLOGY = Topology()
