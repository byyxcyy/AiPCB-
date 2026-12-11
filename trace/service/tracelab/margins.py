"""余量榜：把"判据"变成"离失败还有多远"。

面板的第一屏不是波形，而是**危险度排序**：哪条判据最先被触碰、还差多少。
这里只做纯计算，不碰 HTTP / DOM，所以每条余量都能被单测钉住。

三种口径必须分开（与 ADR-014 一致）：

- ``hard``：代码里会报错/警告的判据（负载旁路、源阻抗、fc 偏差、增益、有效域）；
- ``experience``：工程经验带（耐压降额、分压功耗、ADC 阻抗），**不是**厂商判据；
- ``info``：缺工作点/缺数据，只陈述事实，不给"通过"。

``margin_frac`` 的定义统一为：**1 = 恰好压在限值上，0 = 余量用尽，<0 = 已越限**。
但"多小的余量算紧张"必须按量纲分别定义（``warn_frac``）：
增益 0.9989 离 0.95 只差 5%，并不紧张；而 fc 偏差用掉 80% 预算就该报警。
用一个全局阈值会把正常设计吓成红色——那是另一种"假信号"。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

# 分压功耗与源阻抗的参考带：0603 电阻 1/10 W、ADC 采样友好的上限。
# 它们在报告里标成 experience，不冒充厂商判据。
DIVIDER_P_MAX_W = 0.1
DIVIDER_R_MAX_OHM = 100e3

# 电容耐压按 50% 降额（工程惯例，不是厂商规则）
DERATING_FACTOR = 2.0


@dataclass
class Margin:
    id: str
    label: str
    group: str
    actual: float
    limit: float
    direction: str          # "min"：actual 必须 ≥ limit；"max"：必须 ≤ limit
    unit: str
    display: str
    limit_display: str
    margin_frac: float
    severity: str           # fail | warn | ok | info
    kind: str               # hard | experience | info
    why: str
    source: str
    warn_frac: float = 0.25  # 余量低于它算"余量不足"（按各判据的量纲调）
    details: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "id": self.id, "label": self.label, "group": self.group,
            "actual": self.actual, "limit": self.limit,
            "direction": self.direction, "unit": self.unit,
            "display": self.display, "limit_display": self.limit_display,
            "margin_frac": self.margin_frac, "severity": self.severity,
            "kind": self.kind, "why": self.why, "source": self.source,
            "warn_frac": self.warn_frac, "details": self.details,
        }


def _severity(margin: float, warn_frac: float = 0.25) -> str:
    if margin < 0:
        return "fail"
    if margin < warn_frac:
        return "warn"
    return "ok"


def _ratio_margin(actual: float, limit: float, direction: str) -> float:
    """归一化余量：min → actual/limit - 1；max → 1 - actual/limit。"""
    if limit == 0:
        return math.inf
    if direction == "min":
        return actual / limit - 1.0
    return 1.0 - actual / limit


def _mk(id: str, label: str, group: str, actual: float, limit: float,
        direction: str, unit: str, display: str, limit_display: str,
        warn_frac: float, kind: str, why: str, source: str,
        details: dict | None = None, margin_frac: float | None = None) -> Margin:
    m = _ratio_margin(actual, limit, direction) if margin_frac is None else margin_frac
    return Margin(
        id=id, label=label, group=group, actual=actual, limit=limit,
        direction=direction, unit=unit, display=display,
        limit_display=limit_display, margin_frac=m,
        severity=_severity(m, warn_frac), kind=kind, why=why, source=source,
        warn_frac=warn_frac, details=details or {})


def _ohm(v: float) -> str:
    from .units import fmt
    return fmt(v, "Ω")


def _hz(v: float) -> str:
    from .units import fmt
    return fmt(v, "Hz")


def _rated_voltage(rec) -> float | None:
    """参数表记录或它的 provenance 字典都可以（两者都带 conditions）。"""
    cond = getattr(rec, "conditions", None)
    if cond is None and isinstance(rec, dict):
        cond = rec.get("conditions")
    import re
    text = str((cond or {}).get("voltage_rating") or "")
    m = re.match(r"\s*([0-9]+(?:\.[0-9]+)?)", text)
    return float(m.group(1)) if m else None


def _bound(parts: list[dict], role: str) -> dict | None:
    return next((p for p in parts if p.get("role") == role), None)


def for_rc_lpf(result: dict, mc: dict | None, parts: list[dict],
               bias: dict | None, topo_meta: dict) -> list[Margin]:
    R = float(result["R"])
    rs = float(result["rs_ohm"])
    rl = math.inf if result.get("rl_ohm") is None else float(result["rl_ohm"])
    fc_act = float(result["fc_actual_hz"])
    fc_t = float(result["fc_target_hz"])
    gain = float(result["dc_gain"])
    bound = bool(parts)
    out: list[Margin] = []

    # 1) 负载旁路：Rl >= 10(Rs+R)
    if math.isinf(rl):
        out.append(_mk(
            "load", "负载旁路", "阻抗", actual=math.inf, limit=1.0, direction="min",
            unit="×", display="∞（无负载 Rl=inf）", limit_display="≥ 1×",
            warn_frac=0.25, kind="hard",
            why="负载与 RC 并联，会把极点往前推、把直流增益拉低",
            source="validity: Rl >= 10*(Rs+R)", margin_frac=1.0))
    else:
        ratio = rl / (10 * (rs + R))
        out.append(_mk(
            "load", "负载旁路", "阻抗", actual=ratio, limit=1.0, direction="min",
            unit="×", display=f"Rl/(10(Rs+R)) = {ratio:.3g}×",
            limit_display="≥ 1×", warn_frac=0.25, kind="hard",
            why="负载与 RC 并联，会把极点往前推、把直流增益拉低",
            source="validity: Rl >= 10*(Rs+R)",
            details={"ratio": ratio, "rl_ohm": rl, "gain": gain}))

    # 2) 源阻抗：Rs <= R/10
    if rs <= 0:
        out.append(_mk(
            "source", "源阻抗占比", "阻抗", actual=0.0, limit=R / 10, direction="max",
            unit="Ω", display="Rs = 0Ω（无源阻抗）", limit_display=f"≤ {_ohm(R/10)}",
            warn_frac=0.1, kind="hard",
            why="源阻抗与 R 串联，参与决定 fc；理想源下这一项不存在",
            source="validity: Rs <= R/10", margin_frac=1.0))
    else:
        ratio = rs / (R / 10)
        out.append(_mk(
            "source", "源阻抗占比", "阻抗", actual=rs, limit=R / 10, direction="max",
            unit="Ω", display=f"Rs = {_ohm(rs)}（占 R/10 的 {ratio*100:.1f}%）",
            limit_display=f"≤ {_ohm(R/10)}", warn_frac=0.1, kind="hard",
            why="源阻抗与 R 串联，参与决定 fc；超过 R/10 后 fc 由它主导",
            source="validity: Rs <= R/10", details={"ratio": ratio}))

    # 3) fc 相对目标
    fc_limit = 2.0 if bound else 10.0
    err = abs(100.0 * (fc_act - fc_t) / fc_t)
    out.append(_mk(
        "fc", "fc 偏离目标", "指标", actual=err, limit=fc_limit, direction="max",
        unit="%", display=f"|Δfc| = {err:.2f}%", limit_display=f"≤ {fc_limit:g}%",
        warn_frac=0.5, kind="hard",
        why=("绑定真实料后值不可再取整，2% 是「这颗料能不能用」的线"
             if bound else "自由选值时 E 系列取整的量化误差，10% 是兜底线"),
        source="ADR-010（绑定料值原样使用）/ rc_lpf 取整判据",
        details={"fc_target_hz": fc_t, "fc_actual_hz": fc_act}))

    # 4) 直流增益
    out.append(_mk(
        "gain", "直流增益", "指标", actual=gain, limit=0.95, direction="min",
        unit="", display=f"H0 = {gain:.4f}", limit_display="≥ 0.95",
        warn_frac=0.01, kind="hard",
        why="负载分压会让通带增益下降；0.95 是「基本无衰减」的工程线",
        source="rc_lpf 偏好带：gain < 0.95 计入代价"))

    # 5) 容差带是否仍在目标 ±10% 内（用 MC 的 p5/p95，而不是四角包络）
    if mc and mc.get("fc_p05_hz"):
        # 容差预算 ±15%：比"目标 ±10%"宽，是因为 ±10% 电容本身就会把
        # p5–p95 顶到 ±9% 附近；用 ±10% 当预算会让正常设计永远"失败"。
        # 这是工程预算，不是厂商判据，所以在 why/source 里写明。
        lo_t, hi_t = 0.85 * fc_t, 1.15 * fc_t
        p5, p95 = float(mc["fc_p05_hz"]), float(mc["fc_p95_hz"])
        slack = min(p5 - lo_t, hi_t - p95)
        out.append(_mk(
            "band", "容差带覆盖", "容差", actual=slack, limit=0.0, direction="min",
            unit="Hz", display=f"p5–p95 = {_hz(p5)}–{_hz(p95)}",
            limit_display=f"目标 ±15%（容差预算）= {_hz(lo_t)}–{_hz(hi_t)}",
            warn_frac=0.2, kind="hard", margin_frac=slack / (0.15 * fc_t),
            why="名义值命中不等于批次能命中；容差带越界说明换料或收紧容差",
            source=(f"Monte Carlo n={mc.get('n')}，分布：{mc.get('note', '未知')}"),
            details={"p05_hz": p5, "p95_hz": p95, "lo_hz": lo_t, "hi_hz": hi_t,
                     "spread_pct": mc.get("spread_pct")}))

    # 6) 耐压降额（需要偏压工作点与料号）
    c_part = _bound(parts, "C")
    if c_part and bias and bias.get("voltage_v") is not None:
        from .params import ParamTable
        rec = ParamTable().get(c_part["lcsc"])
        rated = _rated_voltage(rec) if rec else None
        v = float(bias["voltage_v"])
        if rated is None:
            out.append(_mk(
                "derating", "耐压降额", "降额", actual=math.nan, limit=DERATING_FACTOR,
                direction="min", unit="×", display="额定电压未知",
                limit_display="≥ 2× 工作点", warn_frac=0.2, kind="info",
                margin_frac=0.0, why="没有额定电压就无法判断降额",
                source="参数表 conditions.voltage_rating"))
        else:
            ratio = rated / (DERATING_FACTOR * v)
            out.append(_mk(
                "derating", "耐压降额", "降额", actual=ratio, limit=1.0, direction="min",
                unit="×", display=f"{rated:g}V / (2×{v:g}V) = {ratio:.2f}×",
                limit_display="≥ 1×（即额定 ≥ 2×工作点）",
                warn_frac=0.2, kind="experience",
                why="陶瓷电容的实际耐压与介质有关；50% 降额是经验规则，不是厂商判据",
                source="工程经验：Vrated ≥ 2×Vbias（50% 降额）",
                details={"rated_v": rated, "bias_v": v}))

    # 7) 模型有效域
    f_max = float((topo_meta.get("validity") or {}).get("f_max_hz") or 0) or None
    if f_max:
        out.append(_mk(
            "validity", "模型有效域", "有效域", actual=fc_act, limit=f_max,
            direction="max", unit="Hz", display=f"fc = {_hz(fc_act)}",
            limit_display=f"≤ f_max = {_hz(f_max)}", warn_frac=0.5, kind="hard",
            why="超出集总参数模型的频率上限后，解析结果不再可信",
            source="topology.validity.f_max_hz"))

    return _rank(out)


def for_divider(result: dict, mc: dict | None, parts: list[dict],
                bias: dict | None, topo_meta: dict) -> list[Margin]:
    R1, R2 = float(result["R1"]), float(result["R2"])
    vin = float(result["vin"])
    vout = float(result["vout_actual"])
    vout_t = float(result["vout_target"])
    rl = math.inf if result.get("rl_ohm") is None else float(result["rl_ohm"])
    i_div = float(result["i_divider_ma"])
    p_mw = float(result["p_divider_mw"])
    bound = bool(parts)
    out: list[Margin] = []

    lim = 2.0 if bound else 0.5
    err = abs(100.0 * (vout - vout_t) / vout_t)
    out.append(_mk(
        "vout", "输出偏差", "指标", actual=err, limit=lim, direction="max",
        unit="%", display=f"|ΔVout| = {err:.2f}%", limit_display=f"≤ {lim:g}%",
        warn_frac=0.5, kind="hard",
        why=("绑定真实料后值不可再取整，2% 是「这颗料能不能用」的线"
             if bound else "自由选值时 E96 取整 + 负载误差的兜底线"),
        source="ADR-010 / divider 取整判据",
        details={"vout_target_v": vout_t, "vout_actual_v": vout}))

    if math.isinf(rl):
        out.append(_mk(
            "load", "负载旁路", "阻抗", actual=0.0, limit=0.1, direction="max",
            unit="×", display="∞（无负载 Rl=inf）", limit_display="负载电流 ≤ 10% 分压电流",
            warn_frac=0.25, kind="hard", margin_frac=1.0,
            why="负载会与 R2 并联，把输出拉低",
            source="validity: 负载电流 <= 10% 分压电流"))
    else:
        i_load = vout / rl * 1e3
        ratio = i_load / i_div if i_div else 0.0
        out.append(_mk(
            "load", "负载旁路", "阻抗", actual=ratio, limit=0.1, direction="max",
            unit="×", display=f"负载/分压电流 = {ratio*100:.1f}%",
            limit_display="≤ 10%", warn_frac=0.25, kind="hard",
            why="负载与 R2 并联，电流占比超过 10% 后输出明显偏低",
            source="validity: 负载电流 <= 10% 分压电流",
            details={"i_load_ma": i_load, "i_divider_ma": i_div}))

    out.append(_mk(
        "power", "分压支路功耗", "降额", actual=p_mw, limit=DIVIDER_P_MAX_W * 1e3,
        direction="max", unit="mW", display=f"P = {p_mw:.3g}mW",
        limit_display=f"≤ {DIVIDER_P_MAX_W*1e3:.0f}mW（0603 1/10W 参考）",
        warn_frac=0.2, kind="experience",
        why="功耗与阻抗是一对矛盾：阻值越小越抗干扰，但功耗越大",
        source="工程经验：0603 厚膜 1/10W，按满额参考（未计温度降额）",
        details={"p_mw": p_mw}))

    r_sum = R1 + R2
    out.append(_mk(
        "impedance", "源阻抗上限", "阻抗", actual=r_sum, limit=DIVIDER_R_MAX_OHM,
        direction="max", unit="Ω", display=f"R1+R2 = {_ohm(r_sum)}",
        limit_display=f"≤ {_ohm(DIVIDER_R_MAX_OHM)}（ADC 友好参考）",
        warn_frac=0.2, kind="experience",
        why="高阻分压对 ADC 采样时间不友好（known_issues）",
        source="拓扑 known_issues；100kΩ 是经验参考，不是硬判据"))

    return _rank(out)


def for_sallen_key(result: dict, mc: dict | None, parts: list[dict],
                   bias: dict | None, topo_meta: dict) -> list[Margin]:
    """二阶 SK 的余量榜：fc 与 Q 是两个独立指标，运放余量单独一档。

    与 RC 的差异（不能照搬）：
    - Rl 不拉低增益、不进 fc：它只变成 Iout 要求（``result["opamp"]`` 里核对）；
    - Q 必须单列：只盯 fc 时，E12 容值比会把 Q 推到 0.5 或 1.2，通带形状已经变了；
    - 运放规格是「要求 vs 实测」，没有运放就没有可核对的数（info，不给"通过"）。
    """
    R1, R2 = float(result["R1"]), float(result["R2"])
    C1, C2 = float(result["C1"]), float(result["C2"])
    rs = float(result["rs_ohm"])
    fc_act = float(result["fc_actual_hz"])
    fc_t = float(result["fc_target_hz"])
    q_act = float(result["q_actual"])
    q_t = float(result["q_target"])
    r_ref = max(R1, R2)
    out: list[Margin] = []

    # 1) −3 dB 频率偏离目标（2%：取整/绑定后的线）
    err = abs(100.0 * (fc_act - fc_t) / fc_t)
    out.append(_mk(
        "fc", "−3 dB 偏离目标", "指标", actual=err, limit=2.0, direction="max",
        unit="%", display=f"|Δfc| = {err:.2f}%", limit_display="≤ 2%",
        warn_frac=0.5, kind="hard",
        why="fc 由四颗元件共同决定；2% 是「这组料能不能用」的线",
        source="sallen_key 判据：取整或绑定真实料后 fc 偏差 >2% 报错",
        details={"fc_target_hz": fc_t, "fc_actual_hz": fc_act,
                 "f0_hz": result.get("f0_hz")}))

    # 2) Q 偏离目标（Q 是独立指标，不能当 fc 的附属品）
    q_err = abs(100.0 * (q_act - q_t) / q_t)
    out.append(_mk(
        "q", "Q 偏离目标", "指标", actual=q_err, limit=10.0, direction="max",
        unit="%", display=f"|ΔQ| = {q_err:.2f}%（Q {q_t:g}→{q_act:.4g}）",
        limit_display="≤ 10%", warn_frac=0.5, kind="hard",
        why="Q 决定通带峰值与过冲；只对 fc 会让等阻值设计的 Q 悄悄跑偏",
        source="sallen_key 判据：取整后 Q 偏差 >10% 报错",
        details={"q_target": q_t, "q_actual": q_act,
                 "zeta": result.get("zeta")}))

    # 3) 源阻抗占比（SK 按 Rs≈0 设计，Rs 会同时动 f0 与 Q）
    if rs <= 0:
        out.append(_mk(
            "source", "源阻抗占比", "阻抗", actual=0.0, limit=r_ref / 20,
            direction="max", unit="Ω", display="Rs = 0Ω（无源阻抗）",
            limit_display=f"≤ {_ohm(r_ref/20)}", warn_frac=0.1, kind="hard",
            margin_frac=1.0,
            why="源阻抗与 R1 串联，参与决定 f0/Q；理想源下这一项不存在",
            source="sallen_key 判据：Rs > R/20 报错"))
    else:
        ratio = rs / (r_ref / 20)
        out.append(_mk(
            "source", "源阻抗占比", "阻抗", actual=rs, limit=r_ref / 20,
            direction="max", unit="Ω",
            display=f"Rs = {_ohm(rs)}（占 R/20 的 {ratio*100:.1f}%）",
            limit_display=f"≤ {_ohm(r_ref/20)}", warn_frac=0.1, kind="hard",
            why="源阻抗与 R1 串联，参与决定 f0/Q；超过后实际 f0/Q 与设计值分家",
            source="sallen_key 判据：Rs > R/20 报错",
            details={"ratio": ratio, "f0_hz": result.get("f0_hz")}))

    # 4) 容值比：C1/C2 越大，Q 对容差与寄生越敏感
    ratio_c = C1 / C2
    out.append(_mk(
        "ratio", "容值比 C1/C2", "拓扑", actual=ratio_c, limit=100.0,
        direction="max", unit="×", display=f"C1/C2 = {ratio_c:.3g}",
        limit_display="≤ 100×", warn_frac=0.2, kind="hard",
        why="等阻值时 Q=½√(C1/C2)；比值越大，Q 对容差/寄生越敏感，量产不建议",
        source="sallen_key 判据：C1/C2 > 100 报错"))

    # 5) 容差带覆盖（fc 与 Q 各一条；用 MC 的 p5/p95，不用四角包络）
    if mc and mc.get("fc_p05_hz"):
        lo_t, hi_t = 0.85 * fc_t, 1.15 * fc_t
        p5, p95 = float(mc["fc_p05_hz"]), float(mc["fc_p95_hz"])
        slack = min(p5 - lo_t, hi_t - p95)
        out.append(_mk(
            "band", "fc 容差带", "容差", actual=slack, limit=0.0, direction="min",
            unit="Hz", display=f"p5–p95 = {_hz(p5)}–{_hz(p95)}",
            limit_display=f"目标 ±15% = {_hz(lo_t)}–{_hz(hi_t)}",
            warn_frac=0.2, kind="hard", margin_frac=slack / (0.15 * fc_t),
            why="名义值命中不等于批次能命中；容差带越界说明要换料或收紧容差",
            source=(f"Monte Carlo n={mc.get('n')}，分布：{mc.get('note', '未知')}"),
            details={"p05_hz": p5, "p95_hz": p95, "lo_hz": lo_t, "hi_hz": hi_t,
                     "spread_pct": mc.get("spread_pct")}))
    if mc and mc.get("q_p05"):
        lo_q, hi_q = 0.85 * q_t, 1.15 * q_t
        p5, p95 = float(mc["q_p05"]), float(mc["q_p95"])
        slack = min(p5 - lo_q, hi_q - p95)
        out.append(_mk(
            "band_q", "Q 容差带", "容差", actual=slack, limit=0.0, direction="min",
            unit="", display=f"p5–p95 = {p5:.4g}–{p95:.4g}",
            limit_display=f"目标 ±15% = {lo_q:.4g}–{hi_q:.4g}",
            warn_frac=0.2, kind="hard", margin_frac=slack / (0.15 * q_t),
            why="Q 的批次离散决定通带是否仍然平坦；±15% 是工程预算，不是厂商判据",
            source=(f"Monte Carlo n={mc.get('n')}，分布：{mc.get('note', '未知')}"),
            details={"q_p05": p5, "q_p95": p95, "q_spread_pct": mc.get("q_spread_pct")}))

    # 6) 运放余量：requirements 是拓扑输出，这里逐条比"实测 / 要求"
    op = result.get("opamp")
    if not op:
        out.append(_mk(
            "opamp", "运放规格", "运放", actual=None, limit=1.0, direction="min",
            unit="×", display="未绑定运放", limit_display="≥ 1×",
            warn_frac=0.25, kind="info", margin_frac=1.0,
            why="没有运放就没有可比对的规格；requirements 只是「需要什么」",
            source="ADR-024：运放非理想性只在 requirements，不进仿真"))
    else:
        for row in op.get("rows") or []:
            name = row["name"]
            req, act = row.get("required"), row.get("actual")
            mid = f"opamp_{name.lower()}"
            label = f"运放 {name} 余量"
            if row.get("applicable") is False:
                out.append(_mk(
                    mid, label, "运放", actual=None, limit=1.0, direction="min",
                    unit="×", display="不适用（Rl=∞，无输出电流要求）",
                    limit_display="≥ 1×", warn_frac=0.25, kind="info",
                    margin_frac=1.0, why="没有负载就没有输出电流要求",
                    source=op.get("source") or "requirements"))
                continue
            if req is None or act is None:
                out.append(_mk(
                    mid, label, "运放", actual=None, limit=1.0, direction="min",
                    unit="×", display="未评估（缺运放规格或输出幅度）",
                    limit_display="≥ 1×", warn_frac=0.25, kind="info",
                    margin_frac=1.0,
                    why="缺数据不给「通过」：unknown ≠ 满足",
                    source=row.get("note") or op.get("source") or "requirements"))
                continue
            ratio = float(act) / float(req) if req else math.inf
            out.append(_mk(
                mid, label, "运放", actual=ratio, limit=1.0, direction="min",
                unit="×", display=f"{_opamp_fmt(name, act)} / {_opamp_fmt(name, req)}"
                                  f" = {ratio:.3g}×",
                limit_display="≥ 1×", warn_frac=0.25, kind="hard",
                why="规格不足时运放极点会侵蚀 Q、压摆率/输出电流会导致失真",
                source=op.get("source") or "芯片库 / CLI 规格",
                details={"required_si": req, "actual_si": act}))

    # 7) 模型有效域
    f_max = float((topo_meta.get("validity") or {}).get("f_max_hz") or 0) or None
    if f_max:
        out.append(_mk(
            "validity", "模型有效域", "有效域", actual=fc_act, limit=f_max,
            direction="max", unit="Hz", display=f"fc = {_hz(fc_act)}",
            limit_display=f"≤ f_max = {_hz(f_max)}", warn_frac=0.5, kind="hard",
            why="超出后运放 GBW 要求会先失效，解析模型不再可信",
            source="topology.validity.f_max_hz"))

    return _rank(out)


def for_ldo(result: dict, mc: dict | None, parts: list[dict],
            bias: dict | None, topo_meta: dict) -> list[Margin]:
    """LDO 的余量榜：压差、结温、输出电容、ESR 窗口（双侧）。

    与 RC/SK 的差异：没有被反解的元件值，也没有"fc 偏离"这类指标；
    危险度最高的是**结温**（热设计错会烧）与**ESR 窗口**（不稳会振荡）。
    ESR 是双侧判据，拆成"距下限"和"距上限"两条，避免用一个正数掩盖另一侧。
    """
    out: list[Margin] = []
    headroom = float(result["headroom_v"])
    dropout = result.get("dropout_v")

    # 1) 压差
    if dropout is None:
        out.append(_mk(
            "dropout", "压差余量", "供电", actual=headroom, limit=0.0,
            direction="min", unit="V", display=f"Vin−Vout = {headroom:.4g}V",
            limit_display="手册压差不可评估", warn_frac=0.2, kind="info",
            margin_frac=1.0, why="手册没有覆盖该 Iout 的压差点",
            source="ldos.json dropout_points"))
    else:
        out.append(_mk(
            "dropout", "压差余量", "供电", actual=headroom, limit=dropout,
            direction="min", unit="V",
            display=f"Vin−Vout = {headroom:.4g}V（手册上限 {dropout:.4g}V）",
            limit_display=f"≥ {dropout:.4g}V", warn_frac=0.2, kind="hard",
            why="Vin−Vout 低于压差后 LDO 失去调整能力，输出随负载跌落",
            source=result.get("dropout_condition") or "datasheet dropout",
            details={"iout_a": result.get("iout_a")}))

    # 2) 结温：余量按"从环境到上限"归一（0 = 正好等于环境温度）
    tj = float(result["tj_c"])
    tj_max = float(result["tj_max_c"])
    ta = float(result["ta_c"])
    span = max(tj_max - ta, 1e-9)
    out.append(_mk(
        "tj", "结温", "热", actual=tj, limit=tj_max, direction="max", unit="℃",
        display=f"Tj = {tj:.1f}℃（Ta={ta:g}℃）",
        limit_display=f"≤ {tj_max:g}℃",
        warn_frac=0.2, kind="hard",
        margin_frac=(tj_max - tj) / span,
        why="Tj 由 Ta + Pd·θJA 决定；θJA 依赖封装与铜面积，跨板照搬会算错",
        source=(f"θJA={result.get('theta_ja_c_per_w'):g}℃/W；"
                f"{result.get('part', {}).get('theta_ja_conditions') or ''}"),
        details={"pd_w": result.get("pd_w"), "ta_c": ta,
                 "theta_ja": result.get("theta_ja_c_per_w")}))

    # 3) 有效输出电容（稳定性所需）
    cout_eff = result.get("cout_eff_uf")
    ceff_min = result.get("cout_effective_min_uf")
    if result.get("cout_uf") is None:
        out.append(_mk(
            "cout", "输出电容", "稳定性", actual=None, limit=1.0, direction="min",
            unit="µF", display="未绑定输出电容", limit_display="≥ 手册下限",
            warn_frac=0.2, kind="info", margin_frac=1.0,
            why="没有输出电容就无法判定容值与 ESR", source="参数表 --cout-part"))
    elif ceff_min is None:
        out.append(_mk(
            "cout", "输出电容", "稳定性", actual=cout_eff, limit=1.0,
            direction="min", unit="µF",
            display=f"{cout_eff:.4g}µF（手册未给下限）",
            limit_display="手册未给", warn_frac=0.2, kind="info",
            margin_frac=1.0, why="手册没有给出输出电容要求",
            source="ldos.json stability"))
    else:
        out.append(_mk(
            "cout", "有效输出电容", "稳定性", actual=cout_eff, limit=ceff_min,
            direction="min", unit="µF",
            display=f"{cout_eff:.4g}µF（标称 {result['cout_uf']:.4g}µF，含偏压降容）",
            limit_display=f"≥ {ceff_min:g}µF（稳定性下限）", warn_frac=0.2,
            kind="hard",
            why="LDO 的内部补偿依赖输出电容；有效容值不足会破坏环路",
            source="datasheet COUT / 有效容值条件（p.5 脚注）"))

    # 4) ESR 窗口：拆成下限/上限两条
    window = result.get("esr_window_ohm")
    esr = result.get("esr_ohm")
    if not window:
        out.append(_mk(
            "esr", "ESR 窗口", "稳定性", actual=None, limit=1.0, direction="min",
            unit="×", display="手册未给 ESR 窗口（不可评估）", limit_display="—",
            warn_frac=0.2, kind="info", margin_frac=1.0,
            why="没有窗口就没有可比对的边界；不借用别家/别封装的数字",
            source="ldos.json stability_note"))
    elif esr is None:
        out.append(_mk(
            "esr", "ESR 窗口", "稳定性", actual=None, limit=1.0, direction="min",
            unit="×", display="ESR 不可评估（缺曲线/超频段）",
            limit_display=f"[{window[0]*1e3:g}, {window[1]*1e3:g}]mΩ",
            warn_frac=0.2, kind="info", margin_frac=1.0,
            why="缺 ESR 数据不给「通过」：unknown ≠ 满足",
            source=result.get("esr_note") or "参数表 ESR 曲线"))
    else:
        lo, hi = float(window[0]), float(window[1])
        out.append(_mk(
            "esr_lo", "ESR 距下限", "稳定性", actual=esr / lo, limit=1.0,
            direction="min", unit="×",
            display=f"{_ohm(esr)} / {_ohm(lo)} = {esr/lo:.3g}×",
            limit_display=f"≥ 1×（{_ohm(lo)}）", warn_frac=0.2, kind="hard",
            why="ESR 太低时环路零点移出有效频段，相位裕度可能不足",
            source=("datasheet COUT ESR 窗口下限；"
                    f"取 {result.get('esr_freq_hz', 0)/1e3:.4g}kHz 处 ESR"),
            details={"esr_ohm": esr, "lo_ohm": lo,
                     "freq_hz": result.get("esr_freq_hz")}))
        out.append(_mk(
            "esr_hi", "ESR 距上限", "稳定性", actual=hi / esr, limit=1.0,
            direction="min", unit="×",
            display=f"{_ohm(hi)} / {_ohm(esr)} = {hi/esr:.3g}×",
            limit_display=f"≥ 1×（{_ohm(hi)}）", warn_frac=0.2, kind="hard",
            why="ESR 太高会把零点推进环路带宽内，稳定性变差",
            source=("datasheet COUT ESR 窗口上限；"
                    f"取 {result.get('esr_freq_hz', 0)/1e3:.4g}kHz 处 ESR"),
            details={"esr_ohm": esr, "hi_ohm": hi,
                     "freq_hz": result.get("esr_freq_hz")}))

    # 5) 输入电容耐压：只落图/降额，判据里没有它。
    #    归到"降额"而不是"稳定性"：它不改变稳定性结论，但少了输入滤波，
    #    图就是 10 §4 记的那种失败模式（判据的输入 ≠ 设计的输入）。
    cin = _bound(parts, "CIN")
    if cin is None:
        out.append(_mk(
            "cin", "输入电容耐压", "降额", actual=None, limit=DERATING_FACTOR,
            direction="min", unit="×", display="未绑定输入电容",
            limit_display=f"额定 ≥ {DERATING_FACTOR:g}× Vin", warn_frac=0.2,
            kind="info", margin_frac=1.0,
            why="CIN 只落图、不进稳定性判据；没有它这张图缺输入滤波",
            source="设计网表 --cin-part（落图必填）"))
    else:
        rated = _rated_voltage(cin)
        vin = float(result["vin_v"])
        if rated is None:
            out.append(_mk(
                "cin", "输入电容耐压", "降额", actual=None,
                limit=DERATING_FACTOR, direction="min", unit="×",
                display="额定电压未知", limit_display=f"≥ {DERATING_FACTOR:g}× Vin",
                warn_frac=0.2, kind="info", margin_frac=0.0,
                why="没有额定电压就无法判断降额",
                source="参数表 conditions.voltage_rating"))
        else:
            ratio = rated / (DERATING_FACTOR * vin)
            out.append(_mk(
                "cin", "输入电容耐压", "降额", actual=ratio, limit=1.0,
                direction="min", unit="×",
                display=f"{rated:g}V / ({DERATING_FACTOR:g}×{vin:g}V) = {ratio:.2f}×",
                limit_display=f"≥ 1×（即额定 ≥ {DERATING_FACTOR:g}× Vin）",
                warn_frac=0.2, kind="experience",
                why="输入电容承受的直流偏压是 Vin（LDO 输入侧不降额）；"
                    "50% 降额是工程规则，不是厂商判据",
                source="工程经验：Vrated ≥ 2×Vin（与 rc_lpf 的耐压降额同一口径）",
                details={"rated_v": rated, "vin_v": vin}))

    # 6) 输入电容容值：手册推荐值（NOM）。它不是稳定性判据的一部分，
    #    所以等级是 experience（低 → warn），缺手册值/缺绑定都标 info。
    cin_uf = result.get("cin_uf")
    cin_nom = result.get("cin_uf_nom")
    if cin_uf is None:
        out.append(_mk(
            "cin_val", "输入电容容值", "降额", actual=None, limit=1.0,
            direction="min", unit="µF", display="未绑定输入电容",
            limit_display="≥ 手册推荐值", warn_frac=0.2, kind="info",
            margin_frac=1.0, why="没有 CIN 就无法比对容值；落图也要求 CIN",
            source="设计网表 --cin-part"))
    elif cin_nom is None:
        out.append(_mk(
            "cin_val", "输入电容容值", "降额", actual=cin_uf, limit=1.0,
            direction="min", unit="µF",
            display=f"{cin_uf:.4g}µF（手册未给推荐值）",
            limit_display="手册未给", warn_frac=0.2, kind="info",
            margin_frac=1.0, why="该器件手册没有输入电容推荐值（unknown ≠ 满足）",
            source="ldos.json cin_uf_nom"))
    else:
        out.append(_mk(
            "cin_val", "输入电容容值", "降额", actual=cin_uf, limit=cin_nom,
            direction="min", unit="µF",
            display=f"{cin_uf:.4g}µF（手册推荐 {cin_nom:g}µF）",
            limit_display=f"≥ {cin_nom:g}µF（手册 NOM）", warn_frac=0.2,
            kind="experience",
            why="手册给的是典型推荐值：低于它影响输入瞬态与纹波，"
                "不改变 ESR 窗口判定",
            source=result.get("part", {}).get("cin_condition") or "ldos.json cin_uf_nom",
            details={"cin_uf": cin_uf, "cin_uf_nom": cin_nom},
            # 经验项：只区分"达标 / 低于推荐"，不让等号落在 warn 区
            margin_frac=1.0 if cin_uf >= cin_nom else 0.0))

    return _rank(out)


def _opamp_fmt(name: str, value: float) -> str:
    from .units import fmt
    if name == "GBW":
        return fmt(value, "Hz")
    if name == "SR":
        return f"{value / 1e6:.4g} V/µs"
    if name == "Iout":
        return f"{value * 1e3:.4g} mA"
    return f"{value:.4g}"


def _rank(items: list[Margin]) -> list[Margin]:
    order = {"fail": 0, "warn": 1, "ok": 2, "info": 3}
    return sorted(items, key=lambda x: (order.get(x.severity, 9), x.margin_frac))


def summarize(items: list[Margin]) -> dict:
    fails = [x for x in items if x.severity == "fail"]
    warns = [x for x in items if x.severity == "warn"]
    if fails:
        headline = f"{len(fails)} 条已越限：" + "、".join(x.label for x in fails)
    elif warns:
        headline = f"{len(warns)} 条余量不足：" + "、".join(x.label for x in warns)
    else:
        headline = "全部判据有余量"
    return {
        "fail": len(fails), "warn": len(warns),
        "ok": sum(1 for x in items if x.severity == "ok"),
        "info": sum(1 for x in items if x.severity == "info"),
        "headline": headline,
    }
