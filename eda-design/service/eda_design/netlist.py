"""从求解结果生成 SPICE 网表（deck）。

这里是「计算层与执行层之间唯一契约」的第一半：网表。
component 值一律用求解器产出的数值（不取整、不重算），
并在生成后由 :func:`assert_deck_values` 读回核对——
如果网表里的 R/C 与模型不是同一个数，对拍就没有意义。

网表按拓扑拆开：

- ``rc_lpf``：AC 扫频 + 直流工作点 + 阶跃瞬态，三段写在同一个 deck 里，
  一次 ngspice 进程跑完，rawfile 分开写；
- ``sallen_key``：同上，运放用理想 VCVS（1e6）实现单位增益跟随器；
- ``divider``：只有直流工作点（分压是 DC 问题，AC 对此拓扑没有信息量）。

可选 ``esl``（串联寄生电感）用于观察上电振铃/过冲：它是对真实走线/ESL 的
附加假设，默认 0 表示理想一阶网络。报告中必须写明该假设。
"""

from __future__ import annotations

import itertools
import math
import re
from dataclasses import dataclass, field


@dataclass
class Deck:
    text: str
    kind: str
    values: dict[str, float] = field(default_factory=dict)
    raws: dict[str, str] = field(default_factory=dict)
    origin: str = "model"          # model | canvas
    meta: dict = field(default_factory=dict)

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
    # Vin 也要进 values：它是设计网表里的板外边界，assert_deck_matches 会逐项比
    values = {"Vin": vin, "R1": R1, "R2": R2}
    if not rl_inf:
        values["Rl"] = rl
    return Deck("\n".join(lines) + "\n", "divider", values, {"op": op_raw})


def sallen_key_deck(R1: float, R2: float, C1: float, C2: float,
                    rs: float, rl: float, *,
                    fmin: float, fmax: float, ppd: int = 10,
                    tstop: float | None = None, tstep: float | None = None,
                    ac_raw: str = "ac.raw", op_raw: str = "op.raw",
                    tran_raw: str | None = "tran.raw") -> Deck:
    """二阶 Sallen-Key 低通（单位增益）：AC + OP + 阶跃瞬态。

    拓扑（与 ``topologies/sallen_key_lpf.py`` 的解析模型逐项对应）::

        Vin(in,0) --[Rs]--[R1]--n2--[R2]--np--(+)E1(-)--out
                                |                    |
                              [C1]------------------+
                                |
        np --[C2]-- 0                       E1: out = 1e6*(np-out)

    运放用 ``E1``（VCVS，增益 1e6）实现单位增益跟随器：这是**理想运放模型**，
    没有 GBW/压摆率/失调——那些只以 requirements 形式交给选运放阶段。
    Rl 从 out 到地：只影响运放输出电流，不改变理想模型的传递函数。
    """
    if fmin <= 0 or fmax <= fmin:
        raise ValueError("要求 0 < fmin < fmax")
    if ppd < 1:
        raise ValueError("每十倍频点数必须 ≥1")
    f0 = 1.0 / (2 * math.pi * math.sqrt(R1 * R2 * C1 * C2))
    q = math.sqrt(R1 * R2 * C1 * C2) / (C2 * (rs + R1 + R2))
    zeta = 1.0 / (2 * q)
    if tstop is None:
        # 二阶：按最慢时间常数（高 Q 时是 10/(ζωn)）取，一阶的 12/ωn 只是下限
        tstop = max(12.0, 10.0 / zeta) / (2 * math.pi * f0)
    if tstep is None:
        tstep = tstop / 2000.0

    rl_inf = math.isinf(rl)
    lines = [
        f"* eda-design | sallen_key | R1={spice_num(R1)} R2={spice_num(R2)}"
        f" C1={spice_num(C1)} C2={spice_num(C2)} Rs={spice_num(rs)}"
        f" Rl={'inf' if rl_inf else spice_num(rl)}",
        "* 由求解结果生成；运放是理想 VCVS（增益 1e6），不含 GBW/失调/摆幅",
        "Vin in 0 DC 1 AC 1 PULSE(0 1 0 1n 1n 1 2)",
        f"Rs in n1 {spice_num(rs)}",
        f"R1 n1 n2 {spice_num(R1)}",
        f"R2 n2 np {spice_num(R2)}",
        f"C1 n2 out {spice_num(C1)}",
        f"C2 np 0 {spice_num(C2)}",
        "E1 out 0 np out 1e6",
    ]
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
            f"write {tran_raw} v(out) v(in) v(np) i(Vin)",
        ]
        raws["tran"] = tran_raw
    lines += ["quit", ".endc", ".end"]

    values = {"Rs": rs, "R1": R1, "R2": R2, "C1": C1, "C2": C2}
    if not rl_inf:
        values["Rl"] = rl
    deck = Deck("\n".join(lines) + "\n", "sallen_key", values, raws)
    deck.meta = {"opamp_gain": 1e6, "zeta": zeta, "f0": f0}
    return deck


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
        kind = name[0].upper()
        if kind == "V":
            # 电压源只读 DC 值：它是设计里的板外激励，必须参与同源核对
            dc = re.search(r"\bDC\s+(\S+)", line)
            if dc:
                try:
                    out[name] = float(dc.group(1))
                except ValueError:
                    pass
            continue
        if kind not in "RCL":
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


# --------------------------------------------------------------------------
# 从画布 connectivity IR 生成 deck（替代不可用的 sch netlist --type spice）
# --------------------------------------------------------------------------

class ConnectivityError(ValueError):
    """画布连接信息不足以生成网表（缺引脚、缺值、多脚器件…）。"""


_UNIT_SUFFIX = re.compile(r"\s*(ohms?|Ω|F|H)\s*$", re.IGNORECASE)


def parse_component_value(text: str | None) -> float:
    if text is None:
        raise ConnectivityError("器件缺 Value：没有值就不能进网表，不能用相似料顶替")
    raw = _UNIT_SUFFIX.sub("", str(text))
    try:
        from .units import UnitError, parse
        return parse(raw)
    except UnitError as exc:
        raise ConnectivityError(f"Value {text!r} 无法解析为数值: {exc}") from exc


def _kind_of(ref: str, value_meta: dict | None, param_kind: str | None = None) -> str:
    """器件类型：优先参数表，其次位号前缀（R/C/L）。"""
    if param_kind in ("resistor", "capacitor", "inductor"):
        return param_kind
    prefix = (ref or "")[:1].upper()
    if prefix == "R":
        return "resistor"
    if prefix == "C":
        return "capacitor"
    if prefix == "L":
        return "inductor"
    raise ConnectivityError(
        f"无法判断 {ref} 的器件类型（位号不是 R/C/L 前缀，参数表也没有）："
        "不猜类型，先补参数表或用 --kind 显式指定")


def _spice_node(name: str, net_roles: dict[str, str]) -> str:
    """网络名 → SPICE 节点名；地统一成 0。"""
    if net_roles.get(name) == "ground" or name.upper() in ("GND", "AGND", "0"):
        return "0"
    node = re.sub(r"[^A-Za-z0-9_.+-]", "_", name)
    if not node or node[0].isdigit():
        node = "n_" + node
    return node


def boundary_elements(topology: str, result: dict) -> tuple[list[dict], list[str]]:
    """板外边界 → 网表元件（与 design.External 一一对应）。

    返回 (元素列表, 说明)。元素是纯数据，不依赖任何 EDA：

    - rc_lpf：``Vin`` 接在合成源节点 ``N_SRC`` 与地之间；``Rs`` 从 ``N_SRC``
      接到画布网络 ``IN``；``Rl`` 从 ``OUT`` 到地。
    - divider：``Vin`` 直接接在画布网络 ``VIN`` 与地之间；``Rl`` 从 ``VOUT`` 到地。
    """
    rl = result.get("rl_ohm")
    rl = float("inf") if rl is None else float(rl)
    out: list[dict] = []
    notes: list[str] = []
    if topology == "rc_lpf":
        rs = float(result.get("rs_ohm") or 0.0)
        out.append({"name": "Vin", "kind": "v", "p": "N_SRC", "n": "0",
                    "dc": 1.0, "ac": 1.0, "pulse": True,
                    "note": "激励：板外，AC 1V / 阶跃 0→1V / DC 1V"})
        # Rs 即使为 0 也保留元件行：模型 deck 同样固定有一条 Rs，
        # 这样两张 deck 的元件集合才对得上（0Ω 是"理想源"的显式表达）。
        out.append({"name": "Rs", "kind": "r", "p": "N_SRC", "n": "IN",
                    "value": rs, "note": "源阻抗：板外"})
        if not math.isinf(rl):
            out.append({"name": "Rl", "kind": "r", "p": "OUT", "n": "0",
                        "value": rl, "note": "负载：板外"})
        else:
            notes.append("Rl=∞：deck 里没有负载支路（与模型一致）")
        if rs <= 0:
            notes.append("Rs=0：0Ω 源阻抗是显式假设（模型 deck 同样有这一行）")
    elif topology == "divider":
        vin = float(result["vin"])
        out.append({"name": "Vin", "kind": "v", "p": "VIN", "n": "0",
                    "dc": vin, "ac": 0.0, "pulse": False,
                    "note": "激励：板外，直流工作点"})
        if not math.isinf(rl):
            out.append({"name": "Rl", "kind": "r", "p": "VOUT", "n": "0",
                        "value": rl, "note": "负载：板外"})
        if math.isinf(rl):
            notes.append("Rl=∞：deck 里没有负载支路（与模型一致）")
    else:
        raise ConnectivityError(f"拓扑 {topology} 还没有画布网表映射")
    return out, notes


def from_connectivity(conn: dict, values: dict[str, dict], *,
                      topology: str, boundary: list[dict],
                      analyses: tuple[str, ...] = ("ac", "op", "tran"),
                      fmin: float = 10.0, fmax: float = 1e6,
                      ppd: int = 10,
                      tstop: float | None = None, tstep: float | None = None,
                      raws: dict[str, str] | None = None) -> Deck:
    """把 ``easyeda sch connectivity`` 的 IR 转成 SPICE deck。

    这是"仿的网表 = 画布上那张图"的直接做法：元件值来自画布器件属性，
    连接来自官方 connectivity（不是本地模型）。平台自带的
    ``sch netlist --type spice`` 在本机实测不可用（返回 no file），
    所以生成路径自己走，但**数据来源仍是画布**。
    """
    comps = {c["id"]: c for c in conn.get("components") or []}
    nets = {n["id"]: n for n in conn.get("nets") or []}
    if not comps:
        raise ConnectivityError("connectivity 里没有器件：先确认读到的是目标页")

    pin_net: dict[tuple[str, str], str] = {}
    for c in conn.get("connections") or []:
        net = nets.get(c.get("netId"))
        if not net:
            raise ConnectivityError(f"连接指向不存在的网络 {c.get('netId')!r}")
        pin_net[(c.get("componentId"), str(c.get("pinNumber")))] = net["name"]

    net_roles = {n["name"]: n.get("role") or "signal" for n in nets.values()}
    used_nodes: set[str] = set()
    elements: list[dict] = []
    values_out: dict[str, float] = {}
    refs: list[str] = []

    for cid, comp in comps.items():
        ref = comp.get("ref") or comp.get("designator")
        if not ref:
            raise ConnectivityError(f"器件 {cid} 没有位号")
        pins = [str(p.get("number")) for p in comp.get("pins") or []]
        if len(pins) != 2:
            raise ConnectivityError(
                f"{ref} 有 {len(pins)} 个引脚：画布网表生成只支持两脚无源件")
        missing = [p for p in pins if (cid, p) not in pin_net]
        if missing:
            raise ConnectivityError(f"{ref} 的引脚 {missing} 没有网络（悬空件不能进网表）")
        n1, n2 = (_spice_node(pin_net[(cid, p)], net_roles) for p in pins)
        meta = values.get(ref) or {}
        kind = _kind_of(ref, meta, meta.get("kind"))
        val = parse_component_value(meta.get("value"))
        elements.append({"name": ref, "kind": kind, "p": n1, "n": n2,
                         "value": val})
        values_out[ref] = val
        refs.append(ref)
        used_nodes.update((n1, n2))

    for b in boundary:
        for node in (b["p"], b["n"]):
            if node not in used_nodes and node != "0":
                if node == "N_SRC":
                    continue
                if node not in {n["name"] for n in nets.values()}:
                    raise ConnectivityError(
                        f"板外边界 {b['name']} 指向网络 {node!r}，画布上没有这个网络")
        elements.append(b)
        if b.get("value") is not None:
            values_out[b["name"]] = float(b["value"])

    if topology == "rc_lpf":
        need = {"IN", "OUT"}
        have = {n["name"] for n in nets.values()}
        if not need <= have:
            raise ConnectivityError(
                "rc_lpf 需要画布网络 IN/OUT/GND，实际有: " + "、".join(sorted(have)))

    lines = [f"* eda-design | {topology} | 从画布 connectivity 生成",
             "* 元件值与连接来自画布；板外边界由命令行显式给出"]
    for e in elements:
        if e["kind"] == "v":
            line = f"{e['name']} {e['p']} {e['n']} DC {spice_num(e['dc'])}"
            if e.get("ac"):
                line += f" AC {spice_num(e['ac'])}"
            if e.get("pulse"):
                line += " PULSE(0 1 0 1n 1n 1 2)"
            lines.append(line)
        else:
            lines.append(f"{e['name']} {e['p']} {e['n']} {spice_num(e['value'])}")

    if tstop is None:
        tstop, tstep = _default_timing(elements)
    if tstep is None:
        tstep = tstop / 2000.0
    names = raws or {"ac": "ac.raw", "op": "op.raw", "tran": "tran.raw"}
    # 画布网络名与模型节点名会撞车（例如画布的 IN 与模型的 in）。
    # 这里显式记录"激励节点/输出节点"，对拍时按名字读，不靠大小写碰运气。
    src_node = next((b["p"] for b in boundary if b["kind"] == "v"), "in")
    out_node = ("OUT" if topology == "rc_lpf" else "VOUT")

    lines.append(".control")
    lines.append("set filetype=ascii")
    if "ac" in analyses:
        lines += [f"ac dec {int(ppd)} {spice_num(fmin)} {spice_num(fmax)}",
                  f"write {names['ac']} v({out_node})"]
    if "op" in analyses:
        lines += ["op", f"write {names['op']} all"]
    if "tran" in analyses:
        lines += [f"tran {spice_num(tstep)} {spice_num(tstop)}",
                  f"write {names['tran']} v({out_node}) v({src_node}) i(Vin)"]
    lines += ["quit", ".endc", ".end"]
    return Deck("\n".join(lines) + "\n", topology, values_out,
                {k: names[k] for k in analyses}, origin="canvas",
                meta={"refs": refs, "boundary": [b["name"] for b in boundary],
                      "nets": sorted(n["name"] for n in nets.values()),
                      "source_node": src_node, "out_node": out_node})


def _default_timing(elements: list[dict]) -> tuple[float, float]:
    """按 RC 估算瞬态时长；没有 C 时给一个短窗口。"""
    cap = next((e["value"] for e in elements
                if e["kind"] == "capacitor"), None)
    res = sum(e["value"] for e in elements
              if e["kind"] == "resistor" and e.get("name") != "Rl")
    if cap is None or not res:
        return 1e-3, 5e-7
    tstop = 12.0 * res * cap
    return tstop, tstop / 2000.0


# --------------------------------------------------------------------------
# 结构等价：模型 deck ≡ 画布 deck（允许节点/元件改名）
# --------------------------------------------------------------------------

_ELEMENT_LINE = re.compile(
    r"^\s*([RCLV]\w*)\s+(\S+)\s+(\S+)\s+(\S+)(.*)$", re.IGNORECASE)


def deck_elements(deck_text: str) -> list[dict]:
    """解析 R/C/L/V 元件行；V 只取 DC/AC 值（不比较波形细节）。"""
    out: list[dict] = []
    for line in deck_text.splitlines():
        if not line.strip() or line.lstrip().startswith(("*", ".", "+")):
            continue
        m = _ELEMENT_LINE.match(line)
        if not m:
            continue
        name, n1, n2, raw, rest = m.groups()
        kind = name[0].upper()
        if kind == "V":
            dm = re.search(r"\bDC\s+(\S+)", line)
            am = re.search(r"\bAC\s+(\S+)", line)
            out.append({"name": name, "kind": "v", "p": n1, "n": n2,
                        "value": float(dm.group(1)) if dm else 0.0,
                        "ac": float(am.group(1)) if am else 0.0})
        else:
            out.append({"name": name, "kind": kind, "p": n1, "n": n2,
                        "value": float(raw)})
    return out


def isomorphic(model_deck: str, canvas_deck: str,
               name_map: dict[str, str] | None = None,
               rel: float = 1e-9) -> list[str]:
    """判断两张 deck 是否是同一个电路（节点可改名、元件名按 name_map 对齐）。

    返回问题列表；空 = 结构等价。判据是机械的：元件集合、数值、节点连通关系
    三者都要对上；"看起来一样"不算。
    """
    name_map = name_map or {}
    a = deck_elements(model_deck)
    b = deck_elements(canvas_deck)
    problems: list[str] = []
    if len(a) != len(b):
        problems.append(f"元件数不同：模型 {len(a)} / 画布 {len(b)}")
        return problems

    renamed = []
    for e in a:
        e = dict(e)
        e["name"] = name_map.get(e["name"], e["name"])
        renamed.append(e)
    by_name_b = {e["name"].upper(): e for e in b}
    for e in renamed:
        other = by_name_b.get(e["name"].upper())
        if other is None:
            problems.append(f"画布 deck 缺少元件 {e['name']}（模型里有）")
            continue
        if abs(other["value"] - e["value"]) > rel * max(abs(e["value"]), 1e-30):
            problems.append(f"{e['name']} 数值不同：模型 {e['value']!r} / "
                            f"画布 {other['value']!r}")
    if problems:
        return problems

    A_nodes = sorted({n.upper() for e in renamed for n in (e["p"], e["n"])})
    B_nodes = sorted({n.upper() for e in b for n in (e["p"], e["n"])})
    if len(A_nodes) != len(B_nodes):
        problems.append(f"节点数不同：模型 {len(A_nodes)} / 画布 {len(B_nodes)}")
        return problems
    if len(A_nodes) > 8:
        problems.append(f"节点数 {len(A_nodes)} 超过 8，结构比较未做（不假装通过）")
        return problems

    base = {e["name"].upper(): (e["p"].upper(), e["n"].upper()) for e in b}

    for perm in itertools.permutations(B_nodes):
        mapping = dict(zip(A_nodes, perm))
        ok = True
        for e in renamed:
            p, n = mapping[e["p"].upper()], mapping[e["n"].upper()]
            bp, bn = base[e["name"].upper()]
            if {p, n} != {bp, bn}:
                ok = False
                break
        if ok:
            return []
    problems.append("连通关系不同：找不到使两张 deck 等价的节点对应（电路不是同一个）")
    return problems

