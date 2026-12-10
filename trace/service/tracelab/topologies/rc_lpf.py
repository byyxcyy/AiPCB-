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

from .. import series as es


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
