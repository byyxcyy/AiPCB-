"""二阶 Sallen-Key 低通（单位增益跟随器）：求解 + 传递函数 + 器件规格要求。

拓扑（含真实源阻抗 Rs；负载 Rl 只决定运放输出电流，不进传递函数）::

    IN --[Rs]--[R1]--A--[R2]--(+)--[运放]--+-- OUT
                     |                     |
                    [C1]------------------+
                     |
    (A 到 OUT 是 C1 的反馈；C2 从 (+) 到地)

    H(s) = 1 / (1 + s·C2·(Rs+R1+R2) + s²·R1R2C1C2·(1+Rs/R1))

    f0   = 1/(2π·√(R1R2C1C2·(1+Rs/R1)))
    Q    = √(R1R2C1C2·(1+Rs/R1)) / (C2·(Rs+R1+R2))
    ζ    = 1/(2Q)

-3 dB 频率由 |H|=1/√2 解出（Q>1/√2 时会高于 f0）::

    x = Ω² = (2 − 1/Q² + √((2 − 1/Q²)² + 4)) / 2,   fc = f0·√x

设计取 R1=R2=R（等阻值），C1 = 4Q²·C2（等阻值时 Q 只由容值比决定），
因此搜索空间是「R × C2 × C1 的 E 系列邻域」；代价函数同时罚 fc 与 Q 的偏差，
再看 R 是否落在工程偏好带。

与一阶 RC 的区别（也是这个拓扑值得单独建模块的原因）：

1. **Q 是独立指标**：fc 与 Q 由四个元件共同决定，不能像 RC 那样只解一个 R；
2. **负载不改变传递函数**：理想运放输出阻抗为 0，Rl 只变成「运放要驱动多大电流」
   的 requirement，而不是增益衰减项；
3. **运放不是理想元件**：拓扑成立的前提是 GBW/SR 够用，所以求解结果必须带
   `requirements`（GBW/SR/Iout），交给选运放阶段，而不是假设它无限快。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .. import binding, series as es, units
from ..kernel import Outcome, UnsupportedFeature
from ..params import ParamError, ParamTable
from ..units import parse
from .base import Simulation, TopologyBase, reject_foreign

# 有效域：超过这个频率，理想运放假设先于数学先失效（GBW 要求会 >10 MHz）
F_MAX_HZ = 100_000.0


@dataclass
class SKResult:
    R1: float
    R2: float
    C1: float
    C2: float
    fc_target: float
    q_target: float
    fc_actual: float
    q_actual: float
    f0: float
    zeta: float
    dc_gain: float
    rs: float
    rl: float
    vout_pk: float | None = None
    requirements: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    sensitivity: dict = field(default_factory=dict)
    feasibility: str = "ok"          # ok | warn | infeasible
    source: str = ("analytic:H=1/(1+s*C2*(Rs+R1+R2)+s^2*R1*R2*C1*C2*(1+Rs/R1))")

    def to_dict(self) -> dict:
        from ..units import fmt
        return {
            "topology": "sallen_key",
            "R1": self.R1, "R2": self.R2, "C1": self.C1, "C2": self.C2,
            "R1_human": fmt(self.R1, "Ω"), "R2_human": fmt(self.R2, "Ω"),
            "C1_human": fmt(self.C1, "F"), "C2_human": fmt(self.C2, "F"),
            "fc_target_hz": self.fc_target,
            "fc_actual_hz": self.fc_actual,
            "fc_error_pct": (100.0 * (self.fc_actual - self.fc_target) / self.fc_target
                             if self.fc_target else None),
            "f0_hz": self.f0,
            "q_target": self.q_target,
            "q_actual": self.q_actual,
            "q_error_pct": (100.0 * (self.q_actual - self.q_target) / self.q_target
                            if self.q_target else None),
            "zeta": self.zeta,
            "dc_gain": self.dc_gain,
            "dc_gain_db": 20 * math.log10(self.dc_gain) if self.dc_gain > 0 else None,
            "rs_ohm": self.rs, "rl_ohm": self.rl,
            "vout_pk_v": self.vout_pk,
            "requirements": self.requirements,
            "feasibility": self.feasibility,
            "warnings": self.warnings, "errors": self.errors,
            "sensitivity": self.sensitivity, "source": self.source,
        }


# --------------------------------------------------------------------------
# 解析模型
# --------------------------------------------------------------------------

def _ab(R1: float, R2: float, C1: float, C2: float, rs: float) -> tuple[float, float]:
    """H(s)=1/(1+A·s+B·s²) 的 A、B（B 是 1/ω0²）。"""
    a = C2 * (rs + R1 + R2)
    b = R1 * R2 * C1 * C2 * (1.0 + rs / R1)
    return a, b


def f0_of(R1: float, R2: float, C1: float, C2: float, rs: float = 0.0) -> float:
    _a, b = _ab(R1, R2, C1, C2, rs)
    return 1.0 / (2 * math.pi * math.sqrt(b))


def q_of(R1: float, R2: float, C1: float, C2: float, rs: float = 0.0) -> float:
    a, b = _ab(R1, R2, C1, C2, rs)
    return math.sqrt(b) / a


def fc3_of(R1: float, R2: float, C1: float, C2: float, rs: float = 0.0) -> float:
    """−3 dB 频率（二阶低通在 Q>1/√2 时高于 f0）。"""
    return f0_of(R1, R2, C1, C2, rs) * math.sqrt(_minus3db_x(q_of(R1, R2, C1, C2, rs)))


def _minus3db_x(q: float) -> float:
    inv = 1.0 / (q * q)
    return (2.0 - inv + math.sqrt((2.0 - inv) ** 2 + 4.0)) / 2.0


def zeta_of(q: float) -> float:
    return 1.0 / (2.0 * q)


def transfer(f: float, R1: float, R2: float, C1: float, C2: float,
             rs: float = 0.0) -> complex:
    """复频响应 H(j2πf)。"""
    s = 1j * 2 * math.pi * f
    a, b = _ab(R1, R2, C1, C2, rs)
    return 1.0 / (1.0 + a * s + b * s * s)


def dc_gain_of(rl: float) -> float:
    """理想跟随器的直流增益；Rl 只影响输出电流，不拉低增益。"""
    return 1.0


# --------------------------------------------------------------------------
# 反解
# --------------------------------------------------------------------------

def _window(value: float, lo: float, hi: float, series: str, n: int = 2) -> list[float]:
    """取 [lo,hi] 内离 value 最近的 n 个标称值（按对数距离）。"""
    cands = es.candidates(max(lo, value / 3.0), min(hi, value * 3.0), series)
    cands.sort(key=lambda x: abs(math.log(x / value)))
    return sorted(cands[:n])


def solve(fc: float, q: float, rs: float = 0.0, rl: float = math.inf,
          vout_pk: float | None = None,
          c_range: tuple[float, float] = (1e-10, 1e-5),
          r_range: tuple[float, float] = (10.0, 1e6),
          c_series: str = "E12", r_series: str = "E96",
          r_pref: tuple[float, float] = (1e3, 1e5),
          r1_fixed: float | None = None, r2_fixed: float | None = None,
          c1_fixed: float | None = None, c2_fixed: float | None = None) -> SKResult:
    """给定 −3 dB 频率 fc 与品质因数 Q，反解等阻值 SK 的 R1=R2 与 C1/C2。

    q 是**设计目标**，不是自由度：等阻值时 Q 只由 C1/C2 的比值决定
    （Q = ½·√(C1/C2)），所以 E 系列取整会让 Q 与 fc 同时偏一点；
    代价函数按 |ln(fc/fc_target)| + 0.7·|ln(Q/Q_target)| 排序，
    不存在"fc 对了、Q 无所谓"的解。

    ``r1_fixed`` 等四个参数是**绑定真实料**（ADR-010）：四颗必须同时给，
    值原样使用、不做 E 系列取整；偏离目标只报警，不自动换值，也不判无解——
    "有这颗料"与"指标达标"是两件事，后者由报告与判据说。

    有效域：fc ≤ 100 kHz（再高要先按运放 GBW 重新评估），Q 建议 0.3–20。
    """
    if fc <= 0:
        raise ValueError("fc 必须为正")
    if q <= 0:
        raise ValueError("Q 必须为正")
    if rs < 0 or rl <= 0:
        raise ValueError("Rs 不能为负、Rl 必须为正（无负载用 inf）")
    warnings: list[str] = []
    errors: list[str] = []

    fixed = (r1_fixed, r2_fixed, c1_fixed, c2_fixed)
    if any(v is not None for v in fixed):
        if not all(v is not None for v in fixed):
            raise ValueError(
                "Sallen-Key 绑定必须四颗无源件齐全（R1/R2/C1/C2）："
                "只绑一部分时，剩下的由反解决定，等于把假设藏进结果")
        R1, R2, C1, C2 = (float(v) for v in fixed)
        if min(R1, R2, C1, C2) <= 0:
            raise ValueError("绑定的元件值必须为正")
        f0 = f0_of(R1, R2, C1, C2, rs)
        qa = q_of(R1, R2, C1, C2, rs)
        fc3 = f0 * math.sqrt(_minus3db_x(qa))
        fc_err = (fc3 - fc) / fc
        q_err = (qa - q) / q
        if abs(fc_err) > 0.02:
            warnings.append(
                f"绑定真实料后 −3 dB 频率 {fc:g} → {fc3:.6g} Hz"
                f"（{100*fc_err:+.2f}%）：值原样使用，不自动换料（ADR-010）")
        if abs(q_err) > 0.10:
            warnings.append(
                f"绑定真实料后 Q {q:g} → {qa:.4g}（{100*q_err:+.1f}%）："
                "等阻值 SK 的 Q 只由 C1/C2 比值决定；要更准需换容值或不等阻值设计")
        if rs > max(R1, R2) / 20:
            warnings.append(
                f"源阻抗 {rs:g}Ω > R/20={max(R1, R2)/20:.4g}Ω：Rs 参与决定 f0/Q"
                f"（实际 f0={f0:.6g} Hz、Q={qa:.4g}）")
        if C1 / C2 > 100:
            warnings.append(
                f"C1/C2={C1/C2:.3g} 过大：Q 对容差与寄生非常敏感，量产不建议")
        if q < 0.5:
            warnings.append(f"Q={q:g} < 0.5：此时 C1 < C2，不是常见的 SK 低通取值")
        if fc > F_MAX_HZ:
            warnings.append(
                f"fc={fc:g} Hz 超出本拓扑声明的有效域 f_max={F_MAX_HZ:g} Hz："
                "数学仍可算，但运放 GBW 要求会 >10 MHz，需按实际运放重新评估")
        sens = _sk_sensitivity(R1, R2, C1, C2, rs)
        reqs = requirements_of(fc3, qa, rl=rl, vout_pk=vout_pk)
        return SKResult(
            R1=R1, R2=R2, C1=C1, C2=C2, fc_target=fc, q_target=q,
            fc_actual=fc3, q_actual=qa, f0=f0, zeta=zeta_of(qa), dc_gain=1.0,
            rs=rs, rl=rl, vout_pk=vout_pk, requirements=reqs,
            warnings=warnings, errors=errors, sensitivity=sens,
            feasibility="warn" if warnings else "ok")

    # 设计目标是 f0，不是 fc：Q 决定 −3 dB 点相对 f0 的位置
    f0_target = fc / math.sqrt(_minus3db_x(q))
    r_cands = [R for R in es.candidates(r_range[0], r_range[1], r_series)]
    if not r_cands:
        return SKResult(
            R1=float("nan"), R2=float("nan"), C1=float("nan"), C2=float("nan"),
            fc_target=fc, q_target=q, fc_actual=float("nan"), q_actual=float("nan"),
            f0=float("nan"), zeta=float("nan"), dc_gain=float("nan"),
            rs=rs, rl=rl, vout_pk=vout_pk,
            errors=[f"R∈[{r_range[0]:g},{r_range[1]:g}]Ω 内没有任何 E 系列标称值"],
            feasibility="infeasible")

    best: tuple[float, float, float, float, float] | None = None  # cost,R,C1,C2
    for R in r_cands:
        # 等阻值：f0 = 1/(2πR√(C1C2)) = 1/(4πQRC2)（因为 √(C1C2)=2Q·C2）
        c2_exact = 1.0 / (4 * math.pi * q * f0_target * R)
        for C2 in _window(c2_exact, c_range[0], c_range[1], c_series, 2):
            c1_exact = 4.0 * q * q * C2
            for C1 in _window(c1_exact, c_range[0], c_range[1], c_series, 2):
                if not (c_range[0] <= C1 <= c_range[1]):
                    continue
                f0a = f0_of(R, R, C1, C2, rs)
                qa = q_of(R, R, C1, C2, rs)
                fc3 = f0a * math.sqrt(_minus3db_x(qa))
                cost = (abs(math.log(fc3 / fc))
                        + 0.7 * abs(math.log(qa / q))
                        + _pref_penalty(R, r_pref))
                if best is None or cost < best[0]:
                    best = (cost, R, C1, C2)

    if best is None:
        lo, hi = c_range
        need_c2 = 1.0 / (4 * math.pi * q * f0_target * r_range[1])
        return SKResult(
            R1=float("nan"), R2=float("nan"), C1=float("nan"), C2=float("nan"),
            fc_target=fc, q_target=q, fc_actual=float("nan"), q_actual=float("nan"),
            f0=float("nan"), zeta=float("nan"), dc_gain=float("nan"),
            rs=rs, rl=rl, vout_pk=vout_pk,
            errors=[f"在 R∈[{r_range[0]:g},{r_range[1]:g}]Ω、C∈[{lo:g},{hi:g}]F 内无解；"
                    f"该 fc/Q 需要 C2≈{need_c2*1e9:.4g}nF（取 R 上限时）"
                    f"，或调整 fc/Q 或放宽容值范围"],
            feasibility="infeasible")

    _, R, C1, C2 = best
    f0 = f0_of(R, R, C1, C2, rs)
    qa = q_of(R, R, C1, C2, rs)
    fc3 = f0 * math.sqrt(_minus3db_x(qa))

    # ---- 判据与警告 ----
    fc_err = (fc3 - fc) / fc
    q_err = (qa - q) / q
    if abs(fc_err) > 0.15 or abs(q_err) > 0.50:
        # 范围内"最接近"的解也偏得离谱：这是无解，不是可接受的取整误差。
        # 报出来（含最接近的取值），但不给 feasibility=warn 让用户误以为能用。
        return SKResult(
            R1=R, R2=R, C1=C1, C2=C2, fc_target=fc, q_target=q,
            fc_actual=fc3, q_actual=qa, f0=f0, zeta=zeta_of(qa),
            dc_gain=1.0, rs=rs, rl=rl, vout_pk=vout_pk,
            errors=[f"在给定 R/C 范围内找不到满足 fc/Q 的解：最接近的一组是 "
                    f"R={R:.4g}Ω、C1={C1:.4g}F、C2={C2:.4g}F，"
                    f"fc 偏 {100*fc_err:+.1f}%、Q 偏 {100*q_err:+.1f}%；"
                    "需要放宽 R/C 范围（--r-min/--r-max/--c-min/--c-max）或改指标"],
            sensitivity={}, feasibility="infeasible")
    if abs(q_err) > 0.10:
        warnings.append(
            f"E 系列取整后 Q {q:g} → {qa:.3g}（{100*q_err:+.1f}%）："
            "等阻值 SK 的 Q 只由 C1/C2 比值决定，E12 里可实现的比值是离散的；"
            "要更准的 Q 需要 E24/E96 容值或不等阻值设计")
    if abs(fc_err) > 0.02:
        warnings.append(f"取整后 −3 dB 频率偏离目标 {100*fc_err:+.2f}%")
    if rs > R / 20:
        warnings.append(
            f"源阻抗 {rs:g}Ω > R/20={R/20:.4g}Ω：Rs 参与决定 f0/Q"
            f"（按 Rs=0 设计，实际 f0={f0:.6g} Hz、Q={qa:.4g}）")
    ratio = C1 / C2
    if ratio > 100:
        warnings.append(f"C1/C2={ratio:.3g} 过大：Q 对容差与寄生非常敏感，量产不建议")
    if q < 0.5:
        warnings.append(f"Q={q:g} < 0.5：此时 C1 < C2，不是常见的 SK 低通取值")
    if fc > F_MAX_HZ:
        warnings.append(
            f"fc={fc:g} Hz 超出本拓扑声明的有效域 f_max={F_MAX_HZ:g} Hz："
            "数学仍可算，但运放 GBW 要求会 >10 MHz，需按实际运放重新评估")

    sens = _sk_sensitivity(R, R, C1, C2, rs)
    reqs = requirements_of(fc3, qa, rl=rl, vout_pk=vout_pk)
    return SKResult(
        R1=R, R2=R, C1=C1, C2=C2, fc_target=fc, q_target=q,
        fc_actual=fc3, q_actual=qa, f0=f0, zeta=zeta_of(qa), dc_gain=1.0,
        rs=rs, rl=rl, vout_pk=vout_pk, requirements=reqs,
        warnings=warnings, errors=errors, sensitivity=sens,
        feasibility="warn" if warnings else "ok")


def _pref_penalty(R: float, r_pref: tuple[float, float]) -> float:
    if R < r_pref[0]:
        return 0.20 * math.log(r_pref[0] / R)
    if R > r_pref[1]:
        return 0.20 * math.log(R / r_pref[1])
    return 0.0


def _sk_sensitivity(R1: float, R2: float, C1: float, C2: float,
                    rs: float) -> dict:
    """灵敏度 = d ln(y) / d ln(x)。

    ``dln_fc_dln_R`` 保留旧口径（R1=R2 同变）；绑定真实料后两颗电阻可能不等，
    这时它退化为 R1 的灵敏度，另给 R1/R2 两条独立值——不把"两旋钮一起转"
    的假设偷偷用到不等阻值上。
    """
    sens = {
        "dln_fc_dln_R1": _sens(lambda v: fc3_of(v, R2, C1, C2, rs), R1),
        "dln_fc_dln_R2": _sens(lambda v: fc3_of(R1, v, C1, C2, rs), R2),
        "dln_fc_dln_C1": _sens(lambda v: fc3_of(R1, R2, v, C2, rs), C1),
        "dln_fc_dln_C2": _sens(lambda v: fc3_of(R1, R2, C1, v, rs), C2),
        "dln_q_dln_C1": _sens(lambda v: q_of(R1, R2, v, C2, rs), C1),
        "dln_q_dln_C2": _sens(lambda v: q_of(R1, R2, C1, v, rs), C2),
        "note": ("灵敏度 = d ln(y) / d ln(x)；R1/R2 各自一列，"
                 "R1=R2 时 dln_fc_dln_R 是两颗同变的旧口径。"
                 "fc 对 R 约为 −1（R 越大 fc 越低），Q 只由 C1/C2 比值决定"),
    }
    if R1 == R2:
        sens["dln_fc_dln_R"] = _sens(lambda v: fc3_of(v, v, C1, C2, rs), R1)
    else:
        sens["dln_fc_dln_R"] = sens["dln_fc_dln_R1"]
        sens["note"] += "（R1≠R2，dln_fc_dln_R 指 R1）"
    return sens


# --------------------------------------------------------------------------
# requirements：拓扑输出"要求"，不输出型号（选货阶段才绑定具体运放）
# --------------------------------------------------------------------------

def requirements_of(fc: float, q: float, *, rl: float = math.inf,
                    vout_pk: float | None = None) -> list[dict]:
    """运放规格要求。能算的给值，算不了的写清"缺什么"（unknown ≠ 0）。

    - GBW ≥ 100·fc：工程规则（02 §3），保证运放极点不侵蚀 Q；
    - SR  ≥ 2π·fc·Vout_pk：正弦在 fc 处的最大斜率；
    - Iout ≥ Vout_pk/Rl：运放必须驱动负载（Rl=∞ 时无此要求）。

    后两条需要输出幅度，没给 ``vout_pk`` 就标 not_evaluated，不默认 1 V。
    """
    reqs: list[dict] = [
        {"name": "GBW", "expr": "100*fc",
         "value_hz": 100.0 * fc, "unit": "Hz", "status": "computed",
         "source": "工程规则：GBW ≥ 100·fc（02 §3「器件规格接口」）；不是厂商判据"},
    ]
    if vout_pk is None:
        reqs.append({"name": "SR", "expr": "2*pi*fc*Vout_pk",
                     "value_v_per_s": None, "unit": "V/s",
                     "status": "not_evaluated",
                     "reason": "缺输出幅度（--vout-pk）：不按 1V 默认值猜"})
        reqs.append({"name": "Iout", "expr": "Vout_pk/Rl",
                     "value_a": None, "unit": "A",
                     "status": "not_evaluated",
                     "reason": "缺输出幅度（--vout-pk）"})
        return reqs
    sr = 2 * math.pi * fc * vout_pk
    reqs.append({"name": "SR", "expr": "2*pi*fc*Vout_pk",
                 "value_v_per_s": sr, "unit": "V/s", "status": "computed",
                 "condition": f"Vout_pk={vout_pk:g} V（正弦 @fc 的最大斜率）",
                 "source": "02 §3「器件规格接口」的 slew_rate 规则"})
    if math.isinf(rl):
        reqs.append({"name": "Iout", "expr": "Vout_pk/Rl",
                     "value_a": None, "unit": "A", "applicable": False,
                     "status": "not_applicable",
                     "reason": "Rl=∞（未给负载）：无输出电流要求，本项不适用"})
    else:
        reqs.append({"name": "Iout", "expr": "Vout_pk/Rl",
                     "value_a": vout_pk / rl, "unit": "A", "status": "computed",
                     "condition": f"Vout_pk={vout_pk:g} V, Rl={rl:g} Ω",
                     "source": "欧姆定律（负载电流）"})
    return reqs


def check_opamp(result: dict, *, gbw_hz: float | None = None,
                sr_v_per_us: float | None = None,
                iout_a: float | None = None) -> dict:
    """用手册上的运放规格逐条核对 requirements；缺的规格标"未匹配"。

    返回值是报告结构，不是布尔：``pass`` 为 None 表示没有可比的数据。
    """
    given = {"GBW": gbw_hz, "SR": (sr_v_per_us * 1e6
                                    if sr_v_per_us is not None else None),
             "Iout": iout_a}
    rows: list[dict] = []
    for req in result.get("requirements") or []:
        name = req["name"]
        actual = given.get(name)
        if req.get("status") == "not_applicable":
            # 不适用 ≠ 未评估：没有负载就没有电流要求，不挡"全部满足"的结论
            rows.append({"name": name, "required": None, "actual": actual,
                         "pass": None, "applicable": False,
                         "note": req.get("reason") or "本项不适用"})
            continue
        if req.get("status") != "computed" or req.get("value_hz", req.get("value_v_per_s",
                                                       req.get("value_a"))) is None:
            rows.append({"name": name, "required": None, "actual": actual,
                         "pass": None,
                         "note": req.get("reason") or "requirement 未计算，没有可比对象"})
            continue
        required = req.get("value_hz", req.get("value_v_per_s", req.get("value_a")))
        if actual is None:
            rows.append({"name": name, "required": required, "actual": None,
                         "pass": None, "note": "未给该运放规格（手册值需人工填）"})
        else:
            rows.append({"name": name, "required": required, "actual": actual,
                         "pass": actual >= required, "note": ""})
    # 有任一项不满足 → mismatch；有任一项没有可比数据 → incomplete（不能算通过）；
    # 全部逐条比较且都满足才是 match。
    if any(r["pass"] is False for r in rows):
        verdict, note = "mismatch", "存在不满足的要求，见上表"
    elif any(r["pass"] is None and r.get("applicable", True) for r in rows):
        verdict, note = "incomplete", ("有要求缺数据（未评估或缺运放规格），"
                                       "不能当作通过")
    else:
        verdict, note = "match", "requirements 逐条都有实测值且全部满足；不适用的项已排除"
    return {"rows": rows, "verdict": verdict, "note": note}


def _sens(fn, x: float, rel: float = 1e-6) -> float:
    y0 = fn(x)
    y1 = fn(x * (1 + rel))
    return math.log(y1 / y0) / math.log(1 + rel)


# --------------------------------------------------------------------------
# 统一适配器（v0.17 批 A 第 2 步）
# --------------------------------------------------------------------------

def _opamp_flags(req) -> dict:
    return {k: getattr(req, k, None)
            for k in ("opamp_gbw", "opamp_sr", "opamp_iout_ma")}


def print_requirements(result: dict) -> None:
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
        print(f"    {mark} {row['name']}: 实测 {_f(row['actual'])} / "
              f"要求 {_f(row['required'])}"
              + (f"  {row['note']}" if row.get("note") else ""))
    print(f"  规格匹配结论: {op['verdict']}（{op['note']}）")
    if op.get("source"):
        print(f"  规格来源: {op['source']}")


class Topology(TopologyBase):
    """Sallen-Key 二阶低通：求解 + 扫频/MC + 对拍 + 落图 + requirements。"""

    key = "sallen_key"
    can_xcheck = True
    can_deck = True
    roles = ("R1", "R2", "C1", "C2")
    can_simulate = True
    can_design = True
    can_layout = True

    def solve(self, req):
        reject_foreign(req)
        if getattr(req, "bias_v", None) is not None:
            raise ParamError("--bias-v 只支持单电容 rc_lpf：SK 有两颗电容、"
                             "偏压工作点要逐颗给，本版未接入（unknown ≠ 1.0）")
        if req.get("r_part") or req.get("c_part"):
            raise ParamError(
                "sallen_key 请用 --r1-part/--r2-part/--c1-part/--c2-part 逐颗绑定；"
                "--r-part/--c-part 属 rc_lpf（四元件才唯一确定 fc 与 Q）")
        if not req.get("q"):
            raise ParamError("--topo sallen_key 需要 --q（品质因数，如 0.707）："
                             "不猜默认值，Q 决定通带平坦度与过冲")
        # 绑定真实料：四颗必须齐全，值原样使用（ADR-010）。
        # 只绑一部分时，剩下的由反解产生，"哪颗是选的、哪颗是算的"就分不清了。
        sk_parts = {role: req.get(f"{role.lower()}_part")
                    for role in ("R1", "R2", "C1", "C2")}
        bound = {role: lcsc for role, lcsc in sk_parts.items() if lcsc}
        parts: list[dict] = []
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
                value, prov = binding.bind_part(table, sk_parts[role], kind, role)
                sk_fixed[role] = value
                parts.append(prov)
        res = solve(
            fc=parse(req.get("fc")), q=parse(req.get("q")),
            rs=parse(req.get("rs", "0")), rl=binding.rl(req.get("rl", "inf")),
            vout_pk=parse(req.vout_pk) if req.get("vout_pk") else None,
            c_range=(parse(req.get("c_min", "100p")),
                     parse(req.get("c_max", "10u"))),
            r_range=(parse(req.get("r_min", "10")),
                     parse(req.get("r_max", "1M"))),
            c_series=req.get("c_series", "E12"),
            r_series=req.get("r_series", "E96"),
            r1_fixed=sk_fixed["R1"], r2_fixed=sk_fixed["R2"],
            c1_fixed=sk_fixed["C1"], c2_fixed=sk_fixed["C2"],
        )
        result = res.to_dict()
        opamp_flags = _opamp_flags(req)
        chip = binding.opamp_from_args(req)
        if chip is not None or any(v is not None for v in opamp_flags.values()):
            if chip is not None:
                result["opamp_part"] = chip.provenance()
            if result.get("feasibility") != "infeasible":
                explicit = any(v is not None for v in opamp_flags.values())
                result["opamp"] = check_opamp(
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
        return Outcome(
            binding.apply_operating_point(
                req, result, parts, None,
                temp_note="SK 的 fc 由 RC 乘积决定、Q 由 C1/C2 比值决定；"
                          "温度只作为电阻的额外不确定度，本版未进 MC；"
                          "电容 TCC 未建模"), parts)

    def render_solve(self, result, parts):
        refs = (f"R1 = R2 = {result['R1_human']}"
                if abs(result["R1"] - result["R2"]) <= 1e-9 * abs(result["R1"])
                else f"R1 = {result['R1_human']}   R2 = {result['R2_human']}")
        print(f"  {refs}   C1 = {result['C1_human']}   C2 = {result['C2_human']}")
        print(f"  fc: 目标 {result['fc_target_hz']:.6g} Hz → 实际 "
              f"{result['fc_actual_hz']:.6g} Hz ({result['fc_error_pct']:+.2f}%)；"
              f"f0={result['f0_hz']:.6g} Hz")
        print(f"  Q : 目标 {result['q_target']:.4g} → 实际 {result['q_actual']:.4g}"
              f" ({result['q_error_pct']:+.2f}%)；ζ={result['zeta']:.4g}")
        print(f"  直流增益: {result['dc_gain']:.4f}（理想跟随器；Rl 只进输出电流要求）")
        s = result["sensitivity"]
        print(f"  灵敏度: dln(fc)/dln(R)={s['dln_fc_dln_R']:+.3f}  "
              f"dln(fc)/dln(C1)={s['dln_fc_dln_C1']:+.3f}  "
              f"dln(Q)/dln(C1)={s['dln_q_dln_C1']:+.3f}")
        print_requirements(result)

    def render_simulate_header(self, result):
        print(f"拓扑: {result['topology']}  R1={result['R1_human']} "
              f"R2={result['R2_human']}  C1={result['C1_human']} "
              f"C2={result['C2_human']}")

    def render_simulate_tail(self, result):
        print_requirements(result)

    def simulate(self, req, result, parts):
        from .. import simulate as sim
        table = ParamTable()
        role_tol: dict[str, float] = {}
        role_dist: dict[str, dict | None] = {}
        tolerances: dict[str, dict] = {}
        for role in ("R1", "R2", "C1", "C2"):
            hit = next((p for p in parts if p["role"] == role), None)
            rec = table.get(hit["lcsc"]) if hit else None
            default = 0.01 if role.startswith("R") else 0.10
            explicit = req.get("tol_r") if role.startswith("R") else req.get("tol_c")
            value, src = binding.resolve_tol(explicit, rec, default, role)
            dist = binding.resolve_dist(_dist_choice(req), rec)
            if dist is not None:
                src = dict(src, **{"dist": src.get("dist") or dist["kind"],
                                   "dist_source": dist.get("source")})
            role_tol[role] = value
            role_dist[role] = dist
            tolerances[role] = src

        rl = math.inf if result.get("rl_ohm") is None else float(result["rl_ohm"])
        sweep = sim.ac_sweep_sk(
            result["R1"], result["R2"], result["C1"], result["C2"],
            result["rs_ohm"], rl,
            fmin=parse(req.get("fmin", "10")), fmax=parse(req.get("fmax", "1M")),
            points=int(req.get("points", 61)), tol=role_tol)
        mc = sim.monte_carlo_sk(
            result["R1"], result["R2"], result["C1"], result["C2"],
            result["rs_ohm"], rl, n=int(req.get("mc", 200)),
            tol=role_tol, dists=role_dist)
        title = (f"Sallen-Key LPF   R1={result['R1_human']} "
                 f"R2={result['R2_human']}   C1={result['C1_human']} "
                 f"C2={result['C2_human']}   fc={sweep.fc_nominal:.4g} Hz  "
                 f"Q={result['q_actual']:.3g}")
        header = (f"拓扑: {result['topology']}  R1={result['R1_human']} "
                  f"R2={result['R2_human']}  C1={result['C1_human']} "
                  f"C2={result['C2_human']}")
        return Simulation(sweep=sweep, mc=mc, title=title, header=header,
                          tolerances=tolerances)

    def xcheck(self, req, result, parts, workdir):
        from .. import xcheck
        if parse(req.get("esl", "0")) > 0:
            raise UnsupportedFeature(
                "sallen_key 的解析模型没有 ESL 附加项："
                "振铃来自二阶极点本身（Q>1/√2）")
        rl = math.inf if result.get("rl_ohm") is None else float(result["rl_ohm"])
        return xcheck.run_sallen_key(
            result["R1"], result["R2"], result["C1"], result["C2"],
            result["rs_ohm"], rl,
            fmin=parse(req.get("fmin", "10")), fmax=parse(req.get("fmax", "1M")),
            ppd=int(req.get("ppd", 10)), do_tran=not req.flag("no_tran"),
            workdir=workdir, tol_pct=req.get("tol_pct"))

    def deck(self, result):
        from .. import netlist
        rl = math.inf if result.get("rl_ohm") is None else float(result["rl_ohm"])
        return netlist.sallen_key_deck(
            result["R1"], result["R2"], result["C1"], result["C2"],
            result["rs_ohm"], rl, fmin=10, fmax=1e6)

    def xcheck_plot_title(self, result):
        return (f"sallen_key  analytic vs ngspice   "
                f"R1=R2={result.get('R1_human', '')}  "
                f"C1={result.get('C1_human', '')}  "
                f"C2={result.get('C2_human', '')}  Q={result.get('q_actual', 0):.3g}")

    def margins(self, result, mc, parts, bias, topo_meta):
        from .. import margins
        return margins.for_sallen_key(result, mc, parts, None, topo_meta)

    def design_roles(self, result, parts):
        from ..design import DesignError
        bound = {p["role"] for p in parts}
        need = {"R1", "R2", "C1", "C2"}
        if not need <= bound:
            raise DesignError(
                "Sallen-Key 落图要求四颗无源件 + 运放都绑定："
                "--r1-part/--r2-part/--c1-part/--c2-part/--opamp-part。"
                "缺任何一颗都意味着画布上有一个反解出来的值，那不是可采购的设计")
        if not result.get("opamp_part"):
            raise DesignError(
                "Sallen-Key 落图需要 --opamp-part <LCSC>："
                "运放没有料号就没有符号与引脚映射，不能拿通用符号顶替")
        return ["R1", "R2", "C1", "C2", "U"]

    def design(self, result, parts):
        from .. import canvas, design
        roles = self.design_roles(result, parts)
        opamp = result["opamp_part"]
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
        refs, notes = binding.alloc_refs(roles, canvas.used_designators())
        return design.sallen_key_design(
            result, refs=refs, part_meta=binding.part_meta(parts),
            opamp=opamp, notes=notes)


def _dist_choice(req):
    value = req.get("dist")
    return None if value in (None, "", "auto") else value


TOPOLOGY = Topology()
