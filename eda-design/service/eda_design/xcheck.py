"""解析法 vs ngspice 对拍（阶段 2 的核心）。

做法：同一个拓扑、同一组元件值，两条独立通路各算一次，逐点比较。

- 解析通路：``topologies/rc_lpf.py`` 的传递函数/阶跃响应（毫秒级）；
- SPICE 通路：生成的 deck → ngspice 子进程 → ASCII rawfile。

判据（写进报告，不是口头约定）：

====================  ==========================================  ==========
项                    含义                                        阈值
====================  ==========================================  ==========
ac_mag_rel            通带内 |H| 最大相对误差（|H|≥−40 dB）         5 %
ac_mag_db             全扫频最大 dB 误差                          0.5 dB
ac_phase              通带内最大相位误差                          2°
ac_fc                 −3 dB 截止频率相对差                        5 %
ac_dc_gain            直流增益相对差                              5 %
tran_rise             10–90 % 上升时间相对差                      5 %
tran_wave             瞬态波形最大偏差 / 终值                     5 %
tran_overshoot        过冲百分点差（仅有 ESL 时）                 2 pp
tran_inrush           峰值浪涌电流相对差（无 ESL 时）             5 %
====================  ==========================================  ==========

结论只有三种：``match`` / ``mismatch`` / 工具不可用（抛 :class:`SpiceMissing`）。
不把「跑不起来」写成「一致」。
"""

from __future__ import annotations

import cmath
import math
from dataclasses import dataclass, field
from pathlib import Path

from . import netlist, spice
from .topologies import rc_lpf, sallen_key_lpf

# 判据阈值集中在这里，报告与测试引用同一份常量
LIMITS = {
    "ac_mag_rel_pct": 5.0,
    "ac_mag_db": 0.5,
    "ac_phase_deg": 2.0,
    "ac_fc_pct": 5.0,
    "ac_dc_gain_pct": 5.0,
    "tran_rise_pct": 5.0,
    "tran_wave_pct": 5.0,
    "tran_overshoot_pp": 2.0,
    "tran_inrush_pct": 5.0,
}

# 通带比较的下限：|H| ≥ 0.01（−40 dB）。再往下的相对误差没有工程意义，
# 但 dB 误差仍全程比较。
PASSBAND_MIN_MAG = 0.01

# 拓扑名 → 解析模型模块名（报告里写"解析通路 = topologies/<module>.py"）
_SRC_MODULE = {"rc_lpf": "rc_lpf", "sallen_key": "sallen_key_lpf"}


# --------------------------------------------------------------------------
# 解析模型（含可选串联 ESL）
# --------------------------------------------------------------------------

def analytic_ac(f: list[float], R: float, C: float, rs: float, rl: float,
                esl: float = 0.0) -> list[complex]:
    """H(j2πf)；``esl`` > 0 时把串联电感并入（二阶模型，用于振铃演示）。"""
    out = []
    for freq in f:
        jw = 1j * 2 * math.pi * freq
        zp = 1.0 / (jw * C) if math.isinf(rl) else rl / (1 + jw * rl * C)
        out.append(zp / (jw * esl + rs + R + zp))
    return out


@dataclass
class StepModel:
    """二阶阶跃响应的解析形式（esl=0 退化为指数）。"""

    K: float                 # 终值
    wn: float                # 无阻尼自然频率 rad/s
    zeta: float = 0.0        # 阻尼比（一阶时为 0，用 tau 表示）
    tau: float = 0.0         # 一阶时间常数 s

    @property
    def overshoot_pct(self) -> float:
        if self.zeta <= 0 or self.zeta >= 1:
            return 0.0
        return 100.0 * math.exp(-math.pi * self.zeta / math.sqrt(1 - self.zeta ** 2))

    def value(self, t: float) -> float:
        if self.tau > 0:                       # 一阶
            return self.K * (1 - math.exp(-t / self.tau))
        wn, z = self.wn, self.zeta
        if z < 1 - 1e-9:
            wd = wn * math.sqrt(1 - z * z)
            return self.K * (1 - math.exp(-z * wn * t)
                             * (math.cos(wd * t) + z / math.sqrt(1 - z * z) * math.sin(wd * t)))
        if abs(z - 1) <= 1e-9:
            return self.K * (1 - math.exp(-wn * t) * (1 + wn * t))
        root = wn * math.sqrt(z * z - 1)
        s1, s2 = -z * wn + root, -z * wn - root
        return self.K * (1 - (s1 * math.exp(s2 * t) - s2 * math.exp(s1 * t)) / (s1 - s2))


def step_model(R: float, C: float, rs: float, rl: float, esl: float = 0.0) -> StepModel:
    rsum = rs + R
    if esl <= 0:
        if math.isinf(rl):
            return StepModel(K=1.0, wn=0.0, tau=rsum * C)
        tau = rsum * rl * C / (rsum + rl)
        return StepModel(K=rl / (rsum + rl), wn=0.0, tau=tau)
    if math.isinf(rl):
        wn = 1.0 / math.sqrt(esl * C)
        zeta = rsum / (2 * math.sqrt(esl / C))
        return StepModel(K=1.0, wn=wn, zeta=zeta)
    wn = math.sqrt((rsum + rl) / (esl * rl * C))
    zeta = (rsum * rl * C + esl) / (2 * math.sqrt(esl * rl * C * (rsum + rl)))
    return StepModel(K=rl / (rsum + rl), wn=wn, zeta=zeta)


# --------------------------------------------------------------------------
# 通用数值工具
# --------------------------------------------------------------------------

def _db(mag: float) -> float:
    return 20 * math.log10(mag) if mag > 0 else -400.0


def _wrap_deg(deg: float) -> float:
    return (deg + 180.0) % 360.0 - 180.0


def fc_from_curve(f: list[float], mag_db: list[float]) -> float | None:
    """相对低频增益的 −3 dB 点（从高频往低频找最后一次穿越）。"""
    if len(f) < 2:
        return None
    target = mag_db[0] - 3.0
    for i in range(len(f) - 1, 0, -1):
        if mag_db[i] <= target <= mag_db[i - 1]:
            x0, x1 = math.log10(f[i - 1]), math.log10(f[i])
            y0, y1 = mag_db[i - 1], mag_db[i]
            frac = (target - y0) / (y1 - y0) if y1 != y0 else 0.0
            return 10 ** (x0 + frac * (x1 - x0))
    return None


def crossing_time(t: list[float], v: list[float], level: float) -> float | None:
    for i in range(1, len(t)):
        if v[i - 1] < level <= v[i]:
            dv = v[i] - v[i - 1]
            frac = (level - v[i - 1]) / dv if dv else 0.0
            return t[i - 1] + frac * (t[i] - t[i - 1])
    return None


def _pct_delta(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or a == 0:
        return None
    return 100.0 * (b - a) / abs(a)


def _criteria_row(name: str, value, limit, pass_: bool, note: str = "") -> dict:
    return {"name": name, "value": value, "limit": limit, "pass": bool(pass_), "note": note}


# --------------------------------------------------------------------------
# AC 比较
# --------------------------------------------------------------------------

def compare_ac(f: list[float], h_spice: list[complex], R: float, C: float,
               rs: float, rl: float, esl: float = 0.0,
               h_analytic: list[complex] | None = None) -> dict:
    """AC 比较；``h_analytic`` 给定时用它做解析侧（二阶拓扑没有 R/C 单参数形式）。"""
    if len(f) != len(h_spice):
        raise spice.SpiceError(f"AC 点数不一致：f={len(f)} v(out)={len(h_spice)}")
    h_an = (analytic_ac(f, R, C, rs, rl, esl) if h_analytic is None
            else h_analytic)
    if len(h_an) != len(f):
        raise spice.SpiceError(f"解析曲线点数 {len(h_an)} 与扫频 {len(f)} 不一致")
    mag_a = [abs(v) for v in h_an]
    mag_s = [abs(v) for v in h_spice]
    db_a = [_db(m) for m in mag_a]
    db_s = [_db(m) for m in mag_s]

    mask = [i for i, m in enumerate(mag_a) if m >= PASSBAND_MIN_MAG]
    if len(mask) < 3:
        raise spice.SpiceError(
            "扫频范围内通带点不足 3 个（|H|≥−40 dB）：对拍无从谈起，"
            "请把 --fmin 移到 fc 以下或放宽 --fmax")

    rel = [abs(mag_s[i] - mag_a[i]) / mag_a[i] for i in mask]
    idx = mask[max(range(len(rel)), key=lambda k: rel[k])]
    mag_rel_max = 100.0 * max(rel)
    db_err = [abs(db_s[i] - db_a[i]) for i in range(len(f))]
    phase_err = [abs(_wrap_deg(math.degrees(cmath.phase(h_spice[i]))
                              - math.degrees(cmath.phase(h_an[i]))))
                 for i in mask]
    pidx = mask[max(range(len(phase_err)), key=lambda k: phase_err[k])]

    fc_a = fc_from_curve(f, db_a)
    fc_s = fc_from_curve(f, db_s)
    fc_delta = _pct_delta(fc_a, fc_s)

    return {
        "n_points": len(f),
        "fmin_hz": f[0], "fmax_hz": f[-1],
        "passband_points": len(mask),
        "mag_rel_max_pct": mag_rel_max,
        "mag_rel_at_hz": f[idx],
        "mag_db_err_max": max(db_err),
        "mag_db_err_at_hz": f[max(range(len(db_err)), key=lambda k: db_err[k])],
        "phase_err_max_deg": max(phase_err),
        "phase_err_at_hz": f[pidx],
        "fc_analytic_hz": fc_a,
        "fc_spice_hz": fc_s,
        "fc_delta_pct": fc_delta,
        "f_hz": f,
        "analytic_db": db_a,
        "spice_db": db_s,
    }


# --------------------------------------------------------------------------
# 瞬态比较
# --------------------------------------------------------------------------

def compare_tran(t: list[float], v_spice: list[float], i_spice: list[float] | None,
                 R: float, C: float, rs: float, rl: float,
                 esl: float = 0.0, vin_step: float = 1.0,
                 model: StepModel | None = None,
                 inrush_analytic: float | None = None) -> dict:
    """瞬态比较。

    ``model`` 给定时用它做解析侧（二阶 SK 直接给 K/ωn/ζ，不再从 R/C 反推）；
    ``inrush_analytic`` 同理：SK 的初始浪涌是 Vin/(Rs+R1)，不是 Vin/(Rs+R)。
    """
    if model is None:
        model = step_model(R, C, rs, rl, esl)
    K = model.K
    # 阶跃源有 1 ns 上升沿；前 20 ns（或 tstop 的 1%）不参与波形比较
    t_floor = min(20e-9, 0.01 * t[-1]) if t else 0.0
    idx = [i for i, ti in enumerate(t) if ti >= t_floor]
    if len(idx) < 10:
        raise spice.SpiceError("瞬态点太少（<10），无法比较")

    v_an = [model.value(ti) for ti in t]
    wave_err = max(abs(v_spice[i] - v_an[i]) for i in idx) / K * 100.0

    tr_a = crossing_time(t, v_an, 0.1 * K), crossing_time(t, v_an, 0.9 * K)
    tr_s = crossing_time(t, v_spice, 0.1 * K), crossing_time(t, v_spice, 0.9 * K)
    tr_a_v = (tr_a[1] - tr_a[0]) if None not in tr_a else None
    tr_s_v = (tr_s[1] - tr_s[0]) if None not in tr_s else None
    tr_delta = _pct_delta(tr_a_v, tr_s_v)

    over_s = max(0.0, (max(v_spice) - K) / K * 100.0)
    over_a = model.overshoot_pct
    peak_v = max(v_spice)

    inrush_a = inrush_s = inrush_delta = None
    if inrush_analytic is not None:
        inrush_a = inrush_analytic
    if i_spice and (esl <= 0 or inrush_analytic is not None):
        inrush_s = max(abs(min(i_spice)), abs(max(i_spice)))
        if inrush_a is None:
            inrush_a = vin_step / (rs + R)
        inrush_delta = _pct_delta(inrush_a, inrush_s)

    ringing_hz = None
    if esl > 0 and model.zeta < 1:
        ringing_hz = model.wn * math.sqrt(1 - model.zeta ** 2) / (2 * math.pi)

    return {
        "tstop_s": t[-1],
        "n_points": len(t),
        "final_v": K,
        "rise_analytic_s": tr_a_v,
        "rise_spice_s": tr_s_v,
        "rise_delta_pct": tr_delta,
        "overshoot_analytic_pct": over_a,
        "overshoot_spice_pct": over_s,
        "peak_v": peak_v,
        "wave_err_max_pct": wave_err,
        "inrush_analytic_a": inrush_a,
        "inrush_spice_a": inrush_s,
        "inrush_delta_pct": inrush_delta,
        "ringing_hz": ringing_hz,
        "zeta": model.zeta if esl > 0 else None,
        "t_s": t,
        "analytic_v": v_an,
        "spice_v": v_spice,
    }


# --------------------------------------------------------------------------
# 编排
# --------------------------------------------------------------------------

def _engine() -> dict:
    hit = spice.find_ngspice()
    if hit is None:
        raise spice.SpiceMissing(
            "未找到 ngspice。运行 tools/fetch_ngspice.sh，或安装系统包，"
            "或设置 EDA_DESIGN_NGSPICE。")
    binary, origin = hit
    return {"name": "ngspice", "version": spice.version_of(binary),
            "path": str(binary), "source": origin}


def _read_plot(workdir: Path, name: str) -> spice.RawPlot:
    p = workdir / name
    if not p.exists():
        raise spice.SpiceError(f"ngspice 没有写出 {name}（deck 可能中途失败）")
    return spice.parse_raw_file(p)


def _timing(R: float, C: float, rs: float, rl: float, esl: float,
            fc_target: float) -> tuple[float, float]:
    """选择瞬态 tstop/tstep：覆盖最慢时间常数，并在有 ESL 时分辨振铃。"""
    return _timing_for(step_model(R, C, rs, rl, esl))


def _timing_for(m: StepModel) -> tuple[float, float]:
    """按阶跃模型选 ttstop/tstep（一阶看 τ，二阶看 ζ 与 ωn）。"""
    if m.tau > 0:
        # 一阶：fc = 1/(2π·τ) 是精确关系，12τ 足够到 99.999%
        tstop = 12.0 * m.tau
        return tstop, tstop / 2000.0
    if m.zeta < 1:
        t_settle = 10.0 / (m.zeta * m.wn)
        f_ring = m.wn * math.sqrt(1 - m.zeta ** 2) / (2 * math.pi)
    else:
        # 过阻尼：慢极点 ≈ wn(ζ−√(ζ²−1))，不能用 1/(ζwn)（会短 2ζ² 倍）
        slow = m.wn * (m.zeta - math.sqrt(m.zeta ** 2 - 1))
        t_settle = 10.0 / slow if slow > 0 else 1e-3
        f_ring = 0.0
    tstop = max(t_settle, 20.0 / m.wn)
    tstep = min(tstop / 2000.0, 1.0 / (40.0 * f_ring) if f_ring > 0 else tstop / 2000.0)
    return tstop, tstep


def run_rc_lpf(R: float, C: float, rs: float, rl: float, *,
               fmin: float, fmax: float, ppd: int = 10,
               esl: float = 0.0, do_tran: bool = True,
               workdir: Path, tol_pct: float | None = None) -> dict:
    """跑 AC（+瞬态）对拍，返回可直接进报告的结构。"""
    engine = _engine()
    tstop = tstep = None
    if do_tran:
        # 时间步长按“实际”fc（绑定真实料后可能偏离目标）算，不用目标值
        tstop, tstep = _timing(R, C, rs, rl, esl, rc_lpf.fc_of(R, C, rs, rl))
    deck = netlist.rc_lpf_deck(
        R, C, rs, rl, fmin=fmin, fmax=fmax, ppd=ppd, esl=esl,
        tstop=tstop, tstep=tstep,
        tran_raw="tran.raw" if do_tran else None)
    problems = deck.check()
    if problems:
        raise spice.SpiceError("网表读回与模型不一致：" + "；".join(problems))

    run = spice.run_deck(deck.text, Path(workdir), name="rc_lpf.cir")
    ac_plot = _read_plot(Path(workdir), deck.raws["ac"])
    op_plot = _read_plot(Path(workdir), deck.raws["op"])

    f = ac_plot.real(ac_plot.scale_name)
    h_spice = ac_plot.get("v(out)")
    if not ac_plot.is_complex:
        raise spice.SpiceError("AC rawfile 不是复数格式（缺少 Flags: complex）")

    ac = compare_ac(f, h_spice, R, C, rs, rl, esl)
    v_in = float(op_plot.get("v(in)")[0])
    v_out = float(op_plot.get("v(out)")[0])
    dc_spice = v_out / v_in if v_in else float("nan")
    dc_an = rc_lpf.dc_gain_of(R, rs, rl)
    dc_delta = _pct_delta(dc_an, dc_spice)

    tran = None
    if do_tran:
        tp = _read_plot(Path(workdir), deck.raws["tran"])
        tran = compare_tran(tp.real(tp.scale_name),
                            [float(x) for x in tp.get("v(out)")],
                            [float(x) for x in tp.get("i(Vin)")],
                            R, C, rs, rl, esl)

    return _assemble("rc_lpf", engine, deck, run, ac, tran,
                     {"dc_gain_analytic": dc_an, "dc_gain_spice": dc_spice,
                      "dc_delta_pct": dc_delta},
                     esl=esl, tol_pct=tol_pct, workdir=Path(workdir))


def run_divider(vin: float, R1: float, R2: float, rl: float,
                vout_analytic: float, *, workdir: Path,
                tol_pct: float | None = None) -> dict:
    engine = _engine()
    deck = netlist.divider_deck(vin, R1, R2, rl)
    problems = deck.check()
    if problems:
        raise spice.SpiceError("网表读回与模型不一致：" + "；".join(problems))

    run = spice.run_deck(deck.text, Path(workdir), name="divider.cir")
    op = _read_plot(Path(workdir), deck.raws["op"])
    v_out = float(op.get("v(out)")[0])
    v_in = float(op.get("v(in)")[0])
    i_in = float(op.get("i(Vin)")[0])
    delta = _pct_delta(vout_analytic, v_out)

    payload = {
        "topology": "divider",
        "engine": engine,
        "deck": {"path": str(run.deck_path), "values": deck.values,
                 "assertions": problems, "esl": 0.0},
        "ac": None, "tran": None,
        "op": {"v_in": v_in, "v_out": v_out, "i_source_a": i_in,
               "vout_analytic": vout_analytic, "vout_delta_pct": delta,
               "i_source_analytic_a": -vin / (R1 + R2)},
        "runtime_s": run.seconds,
        "criteria": [],
        "verdict": "match",
        "notes": ["分压是 DC 问题：只对工作点，不跑 AC/瞬态",
                  "源电流 i(Vin) 含负载电流；无 Rl 时等于 vin/(R1+R2)"],
    }
    tol = LIMITS["ac_dc_gain_pct"] if tol_pct is None else tol_pct
    payload["criteria"].append(_criteria_row(
        "op_vout", delta, f"±{tol:g}%", delta is not None and abs(delta) <= tol))
    payload["verdict"] = "match" if all(c["pass"] for c in payload["criteria"]) else "mismatch"
    return payload


def run_canvas(deck: netlist.Deck, *, topology: str,
               R: float | None = None, C: float | None = None,
               rs: float | None = None, rl: float | None = None,
               vin: float | None = None, vout_analytic: float | None = None,
               r1: float | None = None, r2: float | None = None,
               do_tran: bool = True, esl: float = 0.0,
               tol_pct: float | None = None, workdir: Path) -> dict:
    """直接跑"画布 deck"：连线来自 connectivity、数值来自器件属性。

    与 ``run_rc_lpf`` 的区别只有一处：SPICE 侧的网表不再由本地模型生成。
    解析侧仍用模型（它是对照组）；两者一致才说明画布上的电路就是模型算的那个。
    """
    engine = _engine()
    problems = deck.check()
    if problems:
        raise spice.SpiceError("画布 deck 读回与自身声明不一致：" + "；".join(problems))
    name = "canvas_rc_lpf.cir" if topology == "rc_lpf" else "canvas_divider.cir"
    run = spice.run_deck(deck.text, Path(workdir), name=name)

    out_node = deck.meta.get("out_node", "out")
    in_node = deck.meta.get("source_node", "in")

    if topology == "divider":
        op = _read_plot(Path(workdir), deck.raws["op"])
        v_out = float(op.get(f"v({out_node})")[0])
        v_in = float(op.get(f"v({in_node})")[0])
        i_in = float(op.get("i(Vin)")[0])
        delta = _pct_delta(vout_analytic, v_out)
        tol = LIMITS["ac_dc_gain_pct"] if tol_pct is None else tol_pct
        payload = {
            "topology": "divider", "engine": engine,
            "deck": {"path": str(run.deck_path), "values": deck.values,
                     "assertions": problems, "esl": 0.0,
                     "origin": "canvas"},
            "ac": None, "tran": None,
            "op": {"v_in": v_in, "v_out": v_out, "i_source_a": i_in,
                   "vout_analytic": vout_analytic, "vout_delta_pct": delta,
                   "i_source_analytic_a": (-vin / (r1 + r2)
                                           if vin is not None and r1 and r2 else None)},
            "runtime_s": run.seconds,
            "criteria": [_criteria_row(
                "op_vout", delta, f"±{tol:g}%", delta is not None and abs(delta) <= tol)],
            "notes": ["SPICE 侧网表由画布 connectivity + 器件 Value 生成",
                      "分压是 DC 问题：只对工作点"],
            "verdict": "match",
        }
        payload["verdict"] = "match" if all(c["pass"] for c in payload["criteria"]) else "mismatch"
        return payload

    if R is None or C is None or rs is None or rl is None:
        raise spice.SpiceError("rc_lpf 画布对拍需要 R/C/rs/rl")
    ac_plot = _read_plot(Path(workdir), deck.raws["ac"])
    op_plot = _read_plot(Path(workdir), deck.raws["op"])
    f = ac_plot.real(ac_plot.scale_name)
    h_spice = ac_plot.get(f"v({out_node})")
    if not ac_plot.is_complex:
        raise spice.SpiceError("AC rawfile 不是复数格式（缺少 Flags: complex）")
    ac = compare_ac(f, h_spice, R, C, rs, rl, esl)
    v_in = float(op_plot.get(f"v({in_node})")[0])
    v_out = float(op_plot.get(f"v({out_node})")[0])
    dc_spice = v_out / v_in if v_in else float("nan")
    dc_an = rc_lpf.dc_gain_of(R, rs, rl)
    dc_delta = _pct_delta(dc_an, dc_spice)
    tran = None
    if do_tran and "tran" in deck.raws:
        tp = _read_plot(Path(workdir), deck.raws["tran"])
        tran = compare_tran(tp.real(tp.scale_name),
                            [float(x) for x in tp.get(f"v({out_node})")],
                            [float(x) for x in tp.get("i(Vin)")],
                            R, C, rs, rl, esl)
    return _assemble("rc_lpf", engine, deck, run, ac, tran,
                     {"dc_gain_analytic": dc_an, "dc_gain_spice": dc_spice,
                      "dc_delta_pct": dc_delta},
                     esl=esl, tol_pct=tol_pct, workdir=Path(workdir))


def run_sallen_key(R1: float, R2: float, C1: float, C2: float,
                   rs: float, rl: float, *,
                   fmin: float, fmax: float, ppd: int = 10,
                   do_tran: bool = True, workdir: Path,
                   tol_pct: float | None = None) -> dict:
    """二阶 Sallen-Key（单位增益）对拍：AC + OP + 阶跃瞬态。

    解析侧用 ``sallen_key_lpf.transfer``（含 Rs）与二阶阶跃闭式解；
    SPICE 侧用理想 VCVS 跟随器（增益 1e6）。两边都不是"同一段代码跑两遍"。
    """
    engine = _engine()
    f0 = sallen_key_lpf.f0_of(R1, R2, C1, C2, rs)
    q = sallen_key_lpf.q_of(R1, R2, C1, C2, rs)
    model = StepModel(K=1.0, wn=2 * math.pi * f0, zeta=1.0 / (2 * q))
    tstop = tstep = None
    if do_tran:
        tstop, tstep = _timing_for(model)
    deck = netlist.sallen_key_deck(
        R1, R2, C1, C2, rs, rl, fmin=fmin, fmax=fmax, ppd=ppd,
        tstop=tstop, tstep=tstep,
        tran_raw="tran.raw" if do_tran else None)
    problems = deck.check()
    if problems:
        raise spice.SpiceError("网表读回与模型不一致：" + "；".join(problems))

    run = spice.run_deck(deck.text, Path(workdir), name="sallen_key.cir")
    ac_plot = _read_plot(Path(workdir), deck.raws["ac"])
    op_plot = _read_plot(Path(workdir), deck.raws["op"])

    f = ac_plot.real(ac_plot.scale_name)
    h_spice = ac_plot.get("v(out)")
    if not ac_plot.is_complex:
        raise spice.SpiceError("AC rawfile 不是复数格式（缺少 Flags: complex）")
    h_an = [sallen_key_lpf.transfer(x, R1, R2, C1, C2, rs) for x in f]
    ac = compare_ac(f, h_spice, R1, C1, rs, rl, h_analytic=h_an)

    v_in = float(op_plot.get("v(in)")[0])
    v_out = float(op_plot.get("v(out)")[0])
    dc_spice = v_out / v_in if v_in else float("nan")
    dc_an = sallen_key_lpf.dc_gain_of(rl)
    dc_delta = _pct_delta(dc_an, dc_spice)

    tran = None
    if do_tran:
        tp = _read_plot(Path(workdir), deck.raws["tran"])
        tran = compare_tran(tp.real(tp.scale_name),
                            [float(x) for x in tp.get("v(out)")],
                            [float(x) for x in tp.get("i(Vin)")],
                            R1, C1, rs, rl, model=model,
                            inrush_analytic=1.0 / (rs + R1))

    payload = _assemble("sallen_key", engine, deck, run, ac, tran,
                        {"dc_gain_analytic": dc_an, "dc_gain_spice": dc_spice,
                         "dc_delta_pct": dc_delta,
                         "f0_hz": f0, "q": q, "zeta": model.zeta},
                        esl=0.0, tol_pct=tol_pct, workdir=Path(workdir))
    payload["notes"].insert(0, (
        f"解析侧：f0={f0:.6g} Hz、Q={q:.4g}（含 Rs={rs:g}Ω）；"
        "SPICE 侧：理想 VCVS 跟随器（增益 1e6，无 GBW/失调/摆幅）"))
    return payload


def _assemble(topo: str, engine: dict, deck: netlist.Deck, run: spice.RunResult,
              ac: dict, tran: dict | None, dc: dict, *, esl: float,
              tol_pct: float | None, workdir: Path) -> dict:
    tol = LIMITS["ac_mag_rel_pct"] if tol_pct is None else tol_pct
    rows = [
        _criteria_row("ac_mag_rel", ac["mag_rel_max_pct"],
                      f"≤{tol:g}%", ac["mag_rel_max_pct"] <= tol,
                      f"@{ac['mag_rel_at_hz']:.4g} Hz"),
        _criteria_row("ac_mag_db", ac["mag_db_err_max"],
                      f"≤{LIMITS['ac_mag_db']:g} dB", ac["mag_db_err_max"] <= LIMITS["ac_mag_db"]),
        _criteria_row("ac_phase", ac["phase_err_max_deg"],
                      f"≤{LIMITS['ac_phase_deg']:g}°",
                      ac["phase_err_max_deg"] <= LIMITS["ac_phase_deg"]),
    ]
    notes = [
        f"解析通路 = topologies/{_SRC_MODULE.get(topo, topo)}.py 的传递函数；"
        "SPICE 通路 = 同一组元件值的 ngspice 网表",
        "网表在建图后已读回核对元件值（不一致会直接报错，不会继续比较）",
    ]
    if deck.origin == "canvas":
        notes.insert(0, "SPICE 侧网表由画布 connectivity + 器件 Value 生成（不是本地模型）")
    # fc 只在两条曲线都能找到 −3 dB 点时比较；都没有就明确写“未比较”，
    # 只有一路有则说明两路不是同一个电路，判失败。
    if ac["fc_delta_pct"] is not None:
        rows.append(_criteria_row("ac_fc", abs(ac["fc_delta_pct"]), f"≤{tol:g}%",
                                  abs(ac["fc_delta_pct"]) <= tol))
    elif ac["fc_analytic_hz"] or ac["fc_spice_hz"]:
        rows.append(_criteria_row("ac_fc", None, f"≤{tol:g}%", False,
                                  "仅一路出现 −3 dB 穿越点"))
    else:
        notes.append("扫频范围内两条曲线都没有 −3 dB 穿越点，fc 未比较")
    if dc["dc_delta_pct"] is not None:
        rows.append(_criteria_row("ac_dc_gain", abs(dc["dc_delta_pct"]),
                                  f"≤{LIMITS['ac_dc_gain_pct']:g}%",
                                  abs(dc["dc_delta_pct"]) <= LIMITS["ac_dc_gain_pct"]))
    if tran:
        rows.append(_criteria_row(
            "tran_rise", abs(tran["rise_delta_pct"]) if tran["rise_delta_pct"] is not None else None,
            f"≤{LIMITS['tran_rise_pct']:g}%",
            tran["rise_delta_pct"] is not None and abs(tran["rise_delta_pct"]) <= LIMITS["tran_rise_pct"]))
        rows.append(_criteria_row("tran_wave", tran["wave_err_max_pct"],
                                  f"≤{LIMITS['tran_wave_pct']:g}%",
                                  tran["wave_err_max_pct"] <= LIMITS["tran_wave_pct"]))
        rows.append(_criteria_row(
            "tran_overshoot", abs(tran["overshoot_spice_pct"] - tran["overshoot_analytic_pct"]),
            f"≤{LIMITS['tran_overshoot_pp']:g} pp",
            abs(tran["overshoot_spice_pct"] - tran["overshoot_analytic_pct"]) <= LIMITS["tran_overshoot_pp"]))
        if tran["inrush_delta_pct"] is not None:
            rows.append(_criteria_row(
                "tran_inrush", abs(tran["inrush_delta_pct"]),
                f"≤{LIMITS['tran_inrush_pct']:g}%",
                abs(tran["inrush_delta_pct"]) <= LIMITS["tran_inrush_pct"]))

    if esl > 0:
        notes.append(f"附加假设：串联 ESL={esl:g} H（用于观察振铃/过冲；0 表示理想一阶）")
    if tran:
        notes.append("阶跃源上升沿 1 ns；前 20 ns 不计入波形偏差")

    payload = {
        "topology": topo,
        "engine": engine,
        "deck": {"path": str(run.deck_path), "values": deck.values,
                 "assertions": deck.check(), "esl": esl,
                 "origin": deck.origin},
        "ac": ac, "tran": tran, "op": dc,
        "runtime_s": run.seconds,
        "criteria": rows,
        "verdict": "match" if all(r["pass"] for r in rows) else "mismatch",
        "notes": notes,
    }
    return payload
