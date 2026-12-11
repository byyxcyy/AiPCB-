"""LDO 稳定性：把芯片库/参数表接到拓扑上（数据编排层）。

CLI 与 HTTP 服务都走这里，避免两条路径各拼一份数据。
拓扑本身（``topologies/ldo_stability.py``）只吃数值，不读 JSON。

v0.15 起多接两颗**只落图、不进判据**的电容：

- ``CIN`` 输入滤波电容：判据不需要（稳定性只看输出端），但**落图必填**——
  10 §4 记的失败模式正是「只有输出电容、没有输入滤波」；
- ``CBYP`` 100nF 旁路：可选，只落图。

两颗都进 ``parts``（角色 ``CIN``/``CBYP``），但拓扑的数值判定不碰它们；
唯一的判据是「输入电容耐压 ≥ 2×Vin」（经验项，见 ``margins.for_ldo``）。
"""

from __future__ import annotations


from . import margins
from .chips import LdoTable
from .params import ParamError, ParamTable
from .topologies import ldo_stability

# 手册通常不写 ESR 的测试频率；工具必须显式取一个频点，并把它标成假设
DEFAULT_ESR_FREQ_HZ = 1e5


def _capacitor(part: str, role: str, table: ParamTable) -> tuple[object, float]:
    """绑定一颗电容料号 → (参数表记录, 容值 µF)。角色名只用于报错。"""
    rec = table.require(part)
    if rec.kind != "capacitor":
        raise ParamError(f"{part} 是 {rec.kind}，不能当{role}用")
    try:
        uf = rec.numeric_value() * 1e6
    except ParamError as exc:
        raise ParamError(f"{part} 无法参与求解：{exc}") from exc
    return rec, uf


def analyze(*, part: str, vin: float, iout: float, ta: float,
            cout_part: str | None = None,
            cin_part: str | None = None,
            cbyp_part: str | None = None,
            en_mode: str = "vin",
            esr_freq_hz: float = DEFAULT_ESR_FREQ_HZ,
            esr_freq_explicit: bool = False) -> tuple[dict, list[dict]]:
    """返回 (结果 dict, 参数出处的 parts)。缺数据不猜：写清不可评估的原因。"""
    if not part:
        raise ParamError("--part 必填：LDO 必须绑定芯片库里的型号")
    if en_mode not in ("vin", "ext"):
        raise ParamError(f"--en-mode 只能是 vin / ext（收到 {en_mode!r}）")
    chip = LdoTable().require(part)
    parts: list[dict] = [chip.provenance(role="U")]
    p = chip.to_dict()
    if en_mode == "ext" and not (p.get("pins") or {}).get("en"):
        raise ParamError(
            f"{p.get('mpn')} 的符号没有 EN 脚：--en-mode ext 只对带使能脚的器件成立")

    cout_uf = None
    cout_eff = None
    esr = None
    band = None
    notes: list[str] = []

    # 只落图、不进判据的两颗电容（CIN 落图必填，CBYP 可选）。
    # 它们必须先进 parts：设计网表要拿他们的 LCSC/库身份，报告也要出处。
    cin_rec = cbyp_rec = None
    cin_uf = None
    table = ParamTable()      # 一张表读一次：面板一次请求里最多三颗电容
    if cin_part:
        cin_rec, cin_uf = _capacitor(cin_part, "输入电容", table)
        parts.append(cin_rec.provenance(role="CIN"))

    if cout_part:
        rec, cout_uf = _capacitor(cout_part, "输出电容", table)
        prov = rec.provenance(role="COUT")
        parts.append(prov)

        # ESR：曲线是 25℃/0V 下的典型值；工作点的温度/偏压偏移没有数据
        esr_val, esr_status = rec.esr_at(esr_freq_hz)
        if esr_val is None:
            notes.append(f"ESR 不可评估（{rec.lcsc}）：{esr_status}")
        else:
            esr = esr_val
            notes.append(
                f"ESR 取 {esr_freq_hz/1e3:.4g}kHz 处的曲线值 {esr*1e3:.3g}mΩ"
                f"（曲线条件 {rec.esr_conditions()}）；"
                "手册未给 ESR 的测试频率，频点由 --esr-freq 指定（工程假设，不是厂商条件）")
            if esr_freq_explicit:
                notes.append("ESR 频点来自 CLI 显式 --esr-freq")
        band = rec.esr_band(*ldo_stability.ESR_BAND_HZ)
        if band is None:
            notes.append(
                f"ESR 曲线不覆盖 {ldo_stability.ESR_BAND_HZ[0]/1e3:g}kHz–"
                f"{ldo_stability.ESR_BAND_HZ[1]/1e6:g}MHz，频段敏感度未计算")
        else:
            notes.append(
                f"ESR 在 {band['lo_hz']/1e3:g}kHz–{band['hi_hz']/1e6:g}MHz 内 "
                f"min {band['min_ohm']*1e3:.3g}mΩ@{band['min_at_hz']/1e3:.4g}kHz、"
                f"max {band['max_ohm']*1e3:.3g}mΩ@{band['max_at_hz']/1e3:.4g}kHz"
                "（频段是工程假设，不是手册条件）")

        # 有效容值：偏压降容曲线（25℃）→ 只用于"稳定性所需的有效容值"判定
        ratio, status = rec.dc_bias_factor(chip.vout_v)
        cond = (rec.dc_bias_meta or {}).get("conditions") or {}
        curve_t = cond.get("temperature_c")
        if ratio is None:
            cout_eff = cout_uf
            notes.append(f"有效容值未乘偏压降容（{rec.lcsc}）：{status}")
        elif curve_t is not None and abs(float(curve_t) - 25.0) > 1.0:
            cout_eff = cout_uf
            notes.append("偏压曲线温度不是 25℃，未用于有效容值")
        else:
            cout_eff = cout_uf * ratio
            notes.append(
                f"有效容值：{cout_uf:g}µF × 偏压 {chip.vout_v:g}V 保持率 "
                f"{ratio:.3f} = {cout_eff:.4g}µF（曲线 @25℃，结温下的偏移未建模）")

    if cbyp_part:
        cbyp_rec, _cbyp_uf = _capacitor(cbyp_part, "旁路电容", table)
        parts.append(cbyp_rec.provenance(role="CBYP"))

    res = ldo_stability.solve(
        part=p, vin=vin, iout=iout, ta=ta,
        cout_uf=cout_uf, cout_eff_uf=cout_eff,
        cin_uf=cin_uf,
        esr_ohm=esr, esr_freq_hz=esr_freq_hz,
        esr_band=band, esr_note="；".join(notes) if notes else "")

    result = res.to_dict()
    result["en_mode"] = en_mode
    # 设计网表要的是"落哪颗"，不是"判哪颗"：CIN/CBYP 的数值与耐压在这里显式给出，
    # 让设计层不必回头读参数表（也就不会与判定用的那颗不一致）。
    result["cin_part"] = _cap_info(cin_rec, "CIN") if cin_rec else None
    result["cbyp_part"] = _cap_info(cbyp_rec, "CBYP") if cbyp_rec else None
    result["margins"] = [m.to_dict() for m in
                         margins.for_ldo(result, None, parts, None, {})]
    result["esr_freq_assumed"] = not esr_freq_explicit
    if not esr_freq_explicit:
        result["assumptions"].append(
            f"ESR 频点 {esr_freq_hz/1e3:.4g}kHz 是默认工程假设（手册未给测试频率）；"
            "用 --esr-freq 可以显式指定")
    if cin_rec is not None:
        if p.get("cin_uf_nom") is not None:
            result["assumptions"].append(
                f"输入电容：手册推荐 {float(p['cin_uf_nom']):g}µF（NOM）；"
                "低于推荐值只判 warn，不进入稳定性判据（稳定性只看输出端）")
        else:
            result["assumptions"].append(
                "输入电容 CIN 只进设计网表与耐压降额余量：该器件手册没有推荐容值，"
                "容值不判（unknown ≠ 满足）")
    return result, parts


def _cap_info(rec, role: str) -> dict:
    """给设计网表用的一颗电容：料号 + 数值（µF）+ 耐压 + 出处。"""
    return {
        "role": role, "lcsc": rec.lcsc, "mpn": rec.mpn,
        "value": rec.value, "value_uf": rec.numeric_value() * 1e6,
        "voltage_rating": (rec.conditions or {}).get("voltage_rating"),
        "source": rec.source,
    }
