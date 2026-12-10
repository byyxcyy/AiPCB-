"""从求解结果生成 SPICE 网表（deck）。

这里是「计算层与执行层之间唯一契约」的第一半：网表。
component 值一律用求解器产出的数值（不取整、不重算），
并在生成后由 :func:`assert_deck_values` 读回核对——
如果网表里的 R/C 与模型不是同一个数，对拍就没有意义。

网表按拓扑拆开：

- ``rc_lpf``：AC 扫频 + 直流工作点 + 阶跃瞬态，三段写在同一个 deck 里，
  一次 ngspice 进程跑完，rawfile 分开写；
- ``divider``：只有直流工作点（分压是 DC 问题，AC 对此拓扑没有信息量）。

可选 ``esl``（串联寄生电感）用于观察上电振铃/过冲：它是对真实走线/ESL 的
附加假设，默认 0 表示理想一阶网络。报告中必须写明该假设。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field


@dataclass
class Deck:
    text: str
    kind: str
    values: dict[str, float] = field(default_factory=dict)
    raws: dict[str, str] = field(default_factory=dict)

    def check(self) -> list[str]:
        """读回网表里的元件值，与 ``values`` 逐项核对。"""
        return assert_deck_values(self.text, self.values)


def spice_num(value: float) -> str:
    """SPICE 数字：不用 33n 这种简写，避免不同版本/模型对后缀解释不一致。"""
    if not math.isfinite(value):
        raise ValueError(f"SPICE 网表不接受非有限值：{value!r}")
    return f"{value:.12g}"


def rc_lpf_deck(R: float, C: float, rs: float, rl: float, *,
                fmin: float, fmax: float, ppd: int = 10,
                esl: float = 0.0,
                tstop: float | None = None, tstep: float | None = None,
                ac_raw: str = "ac.raw", op_raw: str = "op.raw",
                tran_raw: str | None = "tran.raw") -> Deck:
    """一阶 RC 低通：AC + OP + 阶跃瞬态（可选串联 ESL）。

    拓扑（与 ``topologies/rc_lpf.py`` 的解析模型逐项对应）::

        Vin(in,0) --[Rs]--[R]--+--[Rl]-- 0
                               |
                              [C]
                               |
                               0

    ``tstop`` 缺省 12τ（τ 由含源/负载阻抗的 fc 反推）；``tstep`` 缺省 tstop/2000。
    """
    if fmin <= 0 or fmax <= fmin:
        raise ValueError("要求 0 < fmin < fmax")
    if ppd < 1:
        raise ValueError("每十倍频点数必须 ≥1")
    if tstop is None or tstep is None:
        if tstop is None:
            fc_est = ((rs + R + rl) / (2 * math.pi * (rs + R) * rl * C)
                      if math.isfinite(rl) else 1.0 / (2 * math.pi * (rs + R) * C))
            tstop = 12.0 / (2 * math.pi * fc_est)
        if tstep is None:
            tstep = tstop / 2000.0

    rl_inf = math.isinf(rl)
    rsum = rs + R
    lines = [
        f"* eda-design | rc_lpf | R={spice_num(R)} C={spice_num(C)}"
        f" Rs={spice_num(rs)} Rl={'inf' if rl_inf else spice_num(rl)}"
        f" esl={spice_num(esl)}",
        "* 由求解结果生成；改 deck 而不改模型 = 对拍失效",
        # 瞬态用 0→1V 阶跃；AC 用 1V 小信号；DC 置 1V 让工作点能读出增益。
        # ngspice 在 .op 用 DC 值、在 .tran 用 PULSE 波形，互不干扰。
        "Vin in 0 DC 1 AC 1 PULSE(0 1 0 1n 1n 1 2)",
    ]

    if esl > 0:
        lines.append(f"L in nl {spice_num(esl)}")
        lines.append(f"Rs nl n1 {spice_num(rs)}")
    else:
        lines.append(f"Rs in n1 {spice_num(rs)}")
    lines.append(f"R n1 out {spice_num(R)}")
    lines.append(f"C out 0 {spice_num(C)}")
    if not rl_inf:
        lines.append(f"Rl out 0 {spice_num(rl)}")

    lines += [
        ".control",
        "set filetype=ascii",
        f"ac dec {int(ppd)} {spice_num(fmin)} {spice_num(fmax)}",
        f"write {ac_raw} v(out)",
        "op",
        f"write {op_raw} all",
    ]
    raws = {"ac": ac_raw, "op": op_raw}
    if tran_raw:
        lines += [
            f"tran {spice_num(tstep)} {spice_num(tstop)}",
            f"write {tran_raw} v(out) v(in) i(Vin)",
        ]
        raws["tran"] = tran_raw
    lines += ["quit", ".endc", ".end"]

    values = {"Rs": rs, "R": R, "C": C}
    if esl > 0:
        values["L"] = esl
    if not rl_inf:
        values["Rl"] = rl
    return Deck("\n".join(lines) + "\n", "rc_lpf", values, raws)


def divider_deck(vin: float, R1: float, R2: float, rl: float, *,
                 op_raw: str = "op.raw") -> Deck:
    """电阻分压：直流工作点。"""
    rl_inf = math.isinf(rl)
    lines = [
        f"* eda-design | divider | Vin={spice_num(vin)}"
        f" R1={spice_num(R1)} R2={spice_num(R2)}"
        f" Rl={'inf' if rl_inf else spice_num(rl)}",
        "* 由求解结果生成；只做 DC 工作点",
        f"Vin in 0 DC {spice_num(vin)}",
        f"R1 in out {spice_num(R1)}",
        f"R2 out 0 {spice_num(R2)}",
    ]
    if not rl_inf:
        lines.append(f"Rl out 0 {spice_num(rl)}")
    lines += [
        ".control",
        "set filetype=ascii",
        "op",
        f"write {op_raw} all",
        "quit",
        ".endc",
        ".end",
    ]
    values = {"R1": R1, "R2": R2}
    if not rl_inf:
        values["Rl"] = rl
    return Deck("\n".join(lines) + "\n", "divider", values, {"op": op_raw})


_ELEMENT = re.compile(r"^\s*([RCLV]\w*)\s+(\S+)\s+(\S+)\s+(\S+)", re.IGNORECASE)


def parse_element_values(deck_text: str) -> dict[str, float]:
    """从 deck 里读回 R/C/L 的数值（只认两端口、无表达式的行）。"""
    out: dict[str, float] = {}
    for line in deck_text.splitlines():
        if line.lstrip().startswith(("*", ".")):
            continue
        m = _ELEMENT.match(line)
        if not m:
            continue
        name, _n1, _n2, raw = m.groups()
        if name[0].upper() not in "RCL":
            continue
        try:
            out[name] = float(raw)
        except ValueError:
            continue
    return out


def assert_deck_values(deck_text: str, expected: dict[str, float],
                       rel: float = 1e-9) -> list[str]:
    """核对网表元件值；返回问题列表（空 = 一致）。"""
    got = parse_element_values(deck_text)
    problems: list[str] = []
    for name, want in expected.items():
        if name not in got:
            problems.append(f"网表缺少元件 {name}（期望 {want}）")
            continue
        if abs(got[name] - want) > rel * max(abs(want), 1e-30):
            problems.append(f"网表 {name}={got[name]!r} 与模型 {want!r} 不一致")
    return problems
