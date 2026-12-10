"""LDO 稳定性：压差、结温、输出电容与 ESR 窗口（v0.14）。

这个拓扑与 RC/SK 的不同点：**没有被反解的元件值**。LDO 是有源芯片，
"设计"是选一颗器件 + 给工作点（Vin / Iout / Ta）+ 选输出电容，
然后回答三件事：

1. **压差**：Vin − Vout 是否大于该 Iout 下的手册压差上限；
2. **结温**：Tj = Ta + Pd·θJA 是否在推荐结温内，余量多少；
3. **稳定性窗口**：输出电容的容值与 ESR 是否落在手册给出的范围内。

稳定性只做**手册声明的窗口**（ADR-030）：
- TLV767 手册 p.5 给出 COUT 1–220µF、COUT ESR 2–500mΩ → 可判定；
- 有的厂商（如永裕泰 AMS1117 精简手册）根本不写 ESR 要求 → 判 **不可评估**，
  不借用别的厂商的 0.1–0.5Ω 数字；
- 手册没给 ESR 的测试频率，所以工具要求显式 `--esr-freq`（默认 100 kHz，
  作为工程假设写进报告），并用 ESR 曲线在 10k–10M 频段扫描做敏感度提示。

本版**不**用三极点环路模型去反推相位裕度：那需要 A0/极点位置，
LDO 手册通常不给；编一组参数算出来的 45° 只会是"看起来科学"（ADR-030）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

# 工程判据（不是厂商判据，报告里逐条标注来源）
DROPOUT_HEADROOM = 1.20      # 压差余量：headroom ≥ 1.2×Vdo 才算不紧张
TJ_DERATING = 0.80           # 结温降额：Tj ≤ 0.8×Tj_max 才算有余量
ESR_WARN_FRAC = 0.20         # ESR 距窗口边界 <20% 算"余量不足"
ESR_BAND_HZ = (1e4, 1e7)     # 敏感度扫描频段（工程假设，不是手册条件）


@dataclass
class LdoResult:
    part: dict
    vin_v: float
    vout_v: float
    iout_a: float
    ta_c: float
    headroom_v: float
    dropout_v: float | None
    dropout_condition: str
    pd_w: float
    tj_c: float
    tj_max_c: float
    theta_ja_c_per_w: float
    cout_uf: float | None
    cout_eff_uf: float | None
    cout_min_uf: float | None
    cout_max_uf: float | None
    cout_effective_min_uf: float | None
    esr_freq_hz: float
    esr_ohm: float | None
    esr_window: tuple[float, float] | None
    esr_band: dict | None
    esr_status: str                 # ok | fail | not_evaluated
    esr_note: str
    stability: str                  # pass | fail | not_evaluated
    requirements: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    feasibility: str = "ok"
    source: str = ("analytic:headroom=Vin-Vout; Pd=(Vin-Vout)*Iout+Vin*Iq; "
                   "Tj=Ta+Pd*theta_JA; stability=datasheet ESR/Cout window")

    # ---- 派生量 ----
    @property
    def dropout_margin_v(self) -> float | None:
        if self.dropout_v is None:
            return None
        return self.headroom_v - self.dropout_v

    @property
    def dropout_margin_pct(self) -> float | None:
        if not self.dropout_v:
            return None
        return 100.0 * (self.headroom_v / self.dropout_v - 1.0)

    @property
    def tj_margin_c(self) -> float:
        return self.tj_max_c - self.tj_c

    @property
    def tj_margin_pct(self) -> float:
        return 100.0 * self.tj_margin_c / self.tj_max_c

    @property
    def esr_margin_pct(self) -> float | None:
        if not self.esr_window or self.esr_ohm is None:
            return None
        lo, hi = self.esr_window
        return 100.0 * min(self.esr_ohm / lo - 1.0, hi / self.esr_ohm - 1.0)

    def to_dict(self) -> dict:
        return {
            "topology": "ldo_stability",
            "part": self.part,
            "vin_v": self.vin_v, "vout_v": self.vout_v,
            "iout_a": self.iout_a, "ta_c": self.ta_c,
            "headroom_v": self.headroom_v,
            "dropout_v": self.dropout_v,
            "dropout_condition": self.dropout_condition,
            "dropout_margin_v": self.dropout_margin_v,
            "dropout_margin_pct": self.dropout_margin_pct,
            "pd_w": self.pd_w,
            "tj_c": self.tj_c, "tj_max_c": self.tj_max_c,
            "tj_margin_c": self.tj_margin_c, "tj_margin_pct": self.tj_margin_pct,
            "theta_ja_c_per_w": self.theta_ja_c_per_w,
            "cout_uf": self.cout_uf, "cout_eff_uf": self.cout_eff_uf,
            "cout_min_uf": self.cout_min_uf,
            "cout_max_uf": self.cout_max_uf,
            "cout_effective_min_uf": self.cout_effective_min_uf,
            "esr_freq_hz": self.esr_freq_hz,
            "esr_ohm": self.esr_ohm,
            "esr_window_ohm": list(self.esr_window) if self.esr_window else None,
            "esr_margin_pct": self.esr_margin_pct,
            "esr_band": self.esr_band,
            "esr_status": self.esr_status,
            "esr_note": self.esr_note,
            "stability": self.stability,
            "requirements": self.requirements,
            "requirement_verdict": _verdict(self.requirements),
            "warnings": self.warnings, "errors": self.errors,
            "assumptions": self.assumptions,
            "feasibility": self.feasibility,
            "source": self.source,
        }


def solve(*, part: dict, vin: float, iout: float, ta: float,
          cout_uf: float | None = None, cout_eff_uf: float | None = None,
          esr_ohm: float | None = None, esr_freq_hz: float = 1e5,
          esr_band: dict | None = None, esr_note: str = "") -> LdoResult:
    """给工作点，判定压差/结温/稳定性。

    ``part`` 是 ``LdoChip.to_dict()`` 的副本；这里只读，不加载数据层。
    ``cout_eff_uf`` 是乘过偏压降容后的有效容值（没给时退化为标称值并标注）。
    """
    if vin <= 0 or iout < 0 or ta < -100:
        raise ValueError("工作点非法：Vin>0、Iout≥0、Ta 合理")
    vout = float(part["vout_v"])
    warnings: list[str] = []
    errors: list[str] = []
    assumptions: list[str] = []

    # ---- 1. 输入/输出范围 ----
    if vin < float(part["vin_min_v"]) or vin > float(part["vin_max_v"]):
        errors.append(
            f"Vin={vin:g}V 超出器件推荐范围 "
            f"[{part['vin_min_v']:g}, {part['vin_max_v']:g}]V")
    if iout > float(part["iout_max_a"]) + 1e-12:
        errors.append(
            f"Iout={iout:g}A 超过器件最大输出 {part['iout_max_a']:g}A")
    if vin - vout <= 0:
        errors.append(f"Vin={vin:g}V ≤ Vout={vout:g}V：LDO 无法工作")

    # ---- 2. 压差 ----
    dropout, dstatus = _dropout_at(part, iout)
    headroom = vin - vout
    if dropout is None:
        warnings.append(f"压差不可评估：{dstatus}")
    elif headroom < dropout:
        errors.append(
            f"压差不足：Vin−Vout={headroom:.3g}V < 手册上限 {dropout:.3g}V"
            f"（{part.get('dropout_condition') or '条件未注明'}）→ 输出会跌落/失去调整")
    elif headroom < DROPOUT_HEADROOM * dropout:
        warnings.append(
            f"压差余量紧张：Vin−Vout={headroom:.3g}V，仅为手册上限 "
            f"{dropout:.3g}V 的 {headroom/dropout:.2f}×（工程线 {DROPOUT_HEADROOM:g}×）")

    # ---- 3. 结温 ----
    pd = headroom * iout + vin * float(part["iq_max_a"])
    theta = float(part["theta_ja_c_per_w"])
    tj = ta + pd * theta
    tj_max = float(part["tj_max_c"])
    if tj > tj_max:
        errors.append(
            f"结温超限：Tj={tj:.1f}℃ > {tj_max:g}℃"
            f"（Ta={ta:g}℃，Pd=(Vin−Vout)·Iout+Vin·Iq={pd:.3g}W，"
            f"θJA={theta:g}℃/W，{part.get('theta_ja_conditions') or '条件未注明'}）")
    elif tj > TJ_DERATING * tj_max:
        warnings.append(
            f"结温余量不足：Tj={tj:.1f}℃ 超过 {100*TJ_DERATING:.0f}%×{tj_max:g}℃ "
            f"= {TJ_DERATING*tj_max:.1f}℃（工程降额线，不是厂商判据）")

    # ---- 4. 输出电容：容值 ----
    cmin = part.get("cout_min_uf")
    cmax = part.get("cout_max_uf")
    ceff_min = part.get("cout_effective_min_uf")
    cout_eff = cout_uf if cout_eff_uf is None else cout_eff_uf
    if cout_uf is None:
        warnings.append(
            "未绑定输出电容：容值与 ESR 窗口都无法判定（不按「典型 10µF」猜）")
    else:
        if ceff_min is not None and cout_eff is not None and cout_eff < ceff_min:
            errors.append(
                f"有效输出电容不足：{cout_eff:.3g}µF < 手册稳定性下限 "
                f"{ceff_min:g}µF（标称 {cout_uf:.3g}µF）")
        if cmin is not None and cout_uf < cmin:
            warnings.append(
                f"输出电容 {cout_uf:.3g}µF 低于手册推荐下限 {cmin:g}µF"
                f"（有效值 {cout_eff:.3g}µF 仍需 ≥{ceff_min or 0:g}µF）")
        if cmax is not None and cout_uf > cmax:
            warnings.append(
                f"输出电容 {cout_uf:.3g}µF 超过手册推荐上限 {cmax:g}µF："
                "上电浪涌与环路都可能变差")

    # ---- 5. 稳定性窗口（ESR） ----
    window = part.get("esr_window_ohm")
    window = tuple(window) if window else None
    stability, esr_status, esr_msg = _stability(window, esr_ohm, cout_uf,
                                                esr_freq_hz, part)
    if esr_status == "fail":
        errors.append(esr_msg)
    elif esr_status == "not_evaluated":
        warnings.append(esr_msg)
    elif esr_ohm is not None and window:
        lo, hi = window
        thin = min(esr_ohm / lo - 1.0, hi / esr_ohm - 1.0)
        if thin < ESR_WARN_FRAC:
            warnings.append(
                f"ESR 距窗口边界仅 {100*thin:.1f}%（{_esr(esr_ohm)}，窗口 "
                f"[{_esr(lo)}, {_esr(hi)}]）：余量不足，频点或温度稍有变化就可能越界")
    if esr_note:
        assumptions.append(esr_note)

    # 频段敏感度：窗口在 10k–10M 内某处被越过 → 提示，不直接判失败
    if window and esr_band:
        lo, hi = window
        band_min = esr_band.get("min_ohm")
        band_max = esr_band.get("max_ohm")
        if band_min is not None and band_min < lo:
            warnings.append(
                f"ESR 曲线在 {esr_band['min_at_hz']/1e3:.4g}kHz 处降到 "
                f"{_esr(band_min)}，低于窗口下限 {_esr(lo)}："
                "手册没给 ESR 的测试频率，这个频点的结论取决于频率假设")
        if band_max is not None and band_max > hi:
            warnings.append(
                f"ESR 曲线在 {esr_band['max_at_hz']/1e3:.4g}kHz 处升到 "
                f"{_esr(band_max)}，超过窗口上限 {_esr(hi)}")

    # ---- 6. requirements ----
    reqs = _requirements(part, vin, iout, ta, headroom, dropout, tj, tj_max,
                         cout_uf, cout_eff, window, esr_ohm, esr_status)
    warnings = list(dict.fromkeys(warnings))
    errors = list(dict.fromkeys(errors))
    feasibility = "infeasible" if errors else ("warn" if warnings else "ok")
    return LdoResult(
        part=part, vin_v=vin, vout_v=vout, iout_a=iout, ta_c=ta,
        headroom_v=headroom, dropout_v=dropout,
        dropout_condition=str(part.get("dropout_condition") or ""),
        pd_w=pd, tj_c=tj, tj_max_c=tj_max, theta_ja_c_per_w=theta,
        cout_uf=cout_uf, cout_eff_uf=cout_eff,
        cout_min_uf=cmin, cout_max_uf=cmax, cout_effective_min_uf=ceff_min,
        esr_freq_hz=esr_freq_hz, esr_ohm=esr_ohm, esr_window=window,
        esr_band=esr_band, esr_status=esr_status, esr_note=esr_msg,
        stability=stability, requirements=reqs,
        warnings=warnings, errors=errors, assumptions=assumptions,
        feasibility=feasibility)


def _esr(v: float) -> str:
    if v >= 1:
        return f"{v:.4g}Ω"
    if v >= 1e-3:
        return f"{v*1e3:.4g}mΩ"
    return f"{v*1e6:.4g}µΩ"


def _dropout_at(part: dict, iout: float) -> tuple[float | None, str]:
    """与 LdoChip.dropout_at 同一口径：取不小于 Iout 的最小测试点。"""
    pts = [(float(i), float(v)) for i, v in part.get("dropout_points") or []]
    if not pts:
        return None, "芯片条目没有压差点"
    if iout <= 0:
        return 0.0, "ok"
    for i, v in pts:
        if iout <= i:
            return v, "ok"
    return None, (f"Iout={iout:g}A 超过手册最大测试点 {pts[-1][0]:g}A，"
                  "压差不可评估")


def _stability(window: tuple[float, float] | None, esr: float | None,
               cout_uf: float | None, freq: float, part: dict
               ) -> tuple[str, str, str]:
    """返回 (stability, esr_status, 说明)。

    ``not_evaluated`` 是正常输出，不是错误：缺数据就不给"通过"。
    """
    if window is None:
        note = part.get("stability_note") or (
            "该器件手册没有给出 COUT/ESR 稳定性窗口")
        return "not_evaluated", "not_evaluated", f"稳定性不可评估：{note}"
    lo, hi = window
    if cout_uf is None:
        return ("not_evaluated", "not_evaluated",
                "未绑定输出电容：ESR 窗口无对象可判")
    if esr is None:
        return ("not_evaluated", "not_evaluated",
                f"缺 {freq/1e3:.4g}kHz 处的 ESR：不能判定窗口 "
                f"[{lo*1e3:g}, {hi*1e3:g}]mΩ")
    if esr < lo:
        return ("fail", "fail",
                f"ESR 低于窗口下限：{_esr(esr)} < {_esr(lo)}"
                "（ESR 太低时环路零点不起作用/相位裕度不足）")
    if esr > hi:
        return ("fail", "fail",
                f"ESR 高于窗口上限：{_esr(esr)} > {_esr(hi)}"
                "（ESR 零点进入环路带宽内，稳定性变差）")
    return "pass", "ok", f"ESR={_esr(esr)} 落在窗口 [{_esr(lo)}, {_esr(hi)}] 内"


def _requirements(part: dict, vin: float, iout: float, ta: float,
                  headroom: float, dropout: float | None,
                  tj: float, tj_max: float,
                  cout_uf: float | None, cout_eff: float | None,
                  window: tuple[float, float] | None, esr: float | None,
                  esr_status: str) -> list[dict]:
    rows: list[dict] = []

    # 压差
    rows.append({
        "name": "Dropout", "unit": "V",
        "expr": "Vin − Vout ≥ Vdo(Iout)",
        "required": dropout, "actual": headroom,
        "pass": None if dropout is None else headroom >= dropout,
        "note": part.get("dropout_condition") or "",
    })

    # 结温
    rows.append({
        "name": "Tj", "unit": "℃",
        "expr": "Tj = Ta + Pd·θJA ≤ Tj_max",
        "required": tj_max, "actual": tj,
        "pass": tj <= tj_max,
        "note": f"Ta={ta:g}℃；θJA={part['theta_ja_c_per_w']:g}℃/W；"
                f"{part.get('theta_ja_conditions') or ''}",
    })

    # 输出电容
    if part.get("cout_min_uf") is None and part.get("cout_effective_min_uf") is None:
        rows.append({
            "name": "Cout", "unit": "µF", "expr": "COUT ≥ 手册下限",
            "required": None, "actual": cout_uf, "pass": None,
            "note": "手册未给输出电容范围（不可评估）",
        })
    else:
        req_c = part.get("cout_min_uf") or part.get("cout_effective_min_uf")
        rows.append({
            "name": "Cout", "unit": "µF",
            "expr": "COUT ≥ {:.4g}µF（有效 ≥ {:.4g}µF）".format(
                part.get("cout_min_uf") or 0.0,
                part.get("cout_effective_min_uf") or 0.0),
            "required": req_c, "actual": cout_uf,
            "pass": None if cout_uf is None else (
                cout_uf >= float(part.get("cout_min_uf") or 0.0)
                and (part.get("cout_effective_min_uf") is None
                     or (cout_eff or 0.0) >= part["cout_effective_min_uf"])),
            "note": (f"有效值 {cout_eff:.4g}µF（含偏压降容）"
                     if cout_eff is not None else "未计偏压降容"),
        })

    # ESR
    if window is None:
        rows.append({
            "name": "ESR", "unit": "Ω",
            "expr": "ESR ∈ 手册窗口",
            "required": None, "actual": esr, "pass": None,
            "note": "手册未给 ESR 窗口（不可评估）",
        })
    else:
        rows.append({
            "name": "ESR", "unit": "Ω",
            "expr": f"{window[0]*1e3:g}mΩ ≤ ESR ≤ {window[1]*1e3:g}mΩ",
            "required": list(window), "actual": esr,
            "pass": (None if esr is None else window[0] <= esr <= window[1]),
            "note": "" if esr_status == "ok" else "缺 ESR 数据",
        })
    return rows


def _verdict(rows: list[dict]) -> str:
    if any(r["pass"] is False for r in rows):
        return "mismatch"
    if any(r["pass"] is None for r in rows):
        return "incomplete"
    return "match"
