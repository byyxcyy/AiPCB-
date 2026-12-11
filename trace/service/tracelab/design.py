"""设计网表（Design Netlist）：计算层与执行层之间「唯一契约」的第二半。

阶段 3 之前，求解结果只有一种去向：生成 SPICE deck。现在它有第二种去向：
落到画布上。两者必须是**同一份数据**的两个视图，否则「仿真通过」证明不了
「画布正确」。

这里把拓扑拆成三类东西，边界写死在数据结构里：

====================  ================================================
board parts           要落图的器件（有 LCSC、有库 identiy、有位号）
external elements     板外边界：源阻抗 Rs、负载 Rl、激励源 Vin
                      它们进 deck，但不进画布——必须显式声明，不能偷偷丢
nets                  网络及其类型（电源 / 地 / 端口 / 本地信号）
====================  ================================================

``assert_deck_matches`` 把「要落的」与「仿的」逐项对齐：同一个 role 在
设计和 deck 里必须是同一个数值。这样「落图不算数，仿真算数」的口子被堵死。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .units import fmt

# 网络类型 → easyeda 连接器认的 flag kind。
# 决定画布上出现的是电源符号、地符号、端口还是网络标签。
NET_FLAG_KIND = {
    "power": "power",
    "ground": "ground",
    "port_in": "net_port_in",
    "port_out": "net_port_out",
    "local": "net_label",
}

# 网络类型 → 显示名（报告/CLI 用中文，避免把 net_port_in 漏给用户）
NET_KIND_LABEL = {
    "power": "电源",
    "ground": "地",
    "port_in": "输入端口",
    "port_out": "输出端口",
    "local": "本地信号",
}


class DesignError(ValueError):
    """设计网表无法成立（缺料号、缺库身份、位号冲突…），不做静默降级。"""


@dataclass(frozen=True)
class Part:
    """一个要落图的器件。"""

    ref: str                 # 位号：R1 / C1（已避让项目内其它页）
    role: str                # 模型元素名：R / C / R1 / R2
    kind: str                # resistor / capacitor / opamp
    value: float             # 基本单位数值（Ω / F），与 deck 用的是同一个数
    display: str             # 与人/与库一致的写法（1kΩ、100nF）；运放是 MPN
    pins: tuple[str, ...]    # 该符号的引脚号，按符号定义
    lcsc: str | None = None
    mpn: str | None = None
    lib_uuid: str | None = None      # device library uuid（sch place --lib）
    device_uuid: str | None = None   # device uuid（sch place --uuid）
    # deck 里的模型：value=按数值落进网表；ideal_vcvs=理想运放（增益 model_param），
    # 没有"元件值"可比，必须由 deck.meta 显式声明同一个模型（ADR-024/026）；
    # ldo=**没有 deck 表示**（LDO 无 AC/瞬态网表），model_param 存器件输出电压
    # （身份字段：落图前要核对"落的是 3.3V 档还是 5V 档"），同源核对走
    # ``assert_values_match`` 而不是 ``assert_deck_matches``（ADR-031）。
    model: str = "value"
    model_param: float | None = None

    @property
    def placeable(self) -> bool:
        return bool(self.lcsc and self.lib_uuid and self.device_uuid)

    def to_dict(self) -> dict:
        return {
            "ref": self.ref, "role": self.role, "kind": self.kind,
            "value": self.value, "display": self.display,
            "pins": list(self.pins),
            "lcsc": self.lcsc, "mpn": self.mpn,
            "device": {"libraryUuid": self.lib_uuid, "uuid": self.device_uuid},
            "model": self.model, "modelParam": self.model_param,
        }


@dataclass(frozen=True)
class External:
    """板外边界元素：进 deck，不进画布。"""

    role: str            # deck 里的元件名：Rs / Rl / Vin
    value: float
    unit: str
    note: str

    @property
    def display(self) -> str:
        return fmt(self.value, self.unit)

    def to_dict(self) -> dict:
        return {"role": self.role, "value": self.value, "unit": self.unit,
                "display": self.display, "note": self.note}


@dataclass(frozen=True)
class Net:
    """一条网络：名字 + 类型 + 挂在上面的引脚（``REF.PIN``）。"""

    name: str
    kind: str
    pins: tuple[str, ...]

    def to_dict(self) -> dict:
        return {"name": self.name, "kind": self.kind,
                "kindLabel": NET_KIND_LABEL[self.kind], "pins": list(self.pins)}


@dataclass
class Design:
    topology: str
    parts: list[Part]
    externals: list[External]
    nets: list[Net]
    notes: list[str] = field(default_factory=list)

    # ---- 查询 ----
    @property
    def board_refs(self) -> list[str]:
        return [p.ref for p in self.parts]

    def pin_net(self, ref: str, pin: str) -> str | None:
        key = f"{ref}.{pin}"
        for n in self.nets:
            if key in n.pins:
                return n.name
        return None

    def net_by_name(self, name: str) -> Net | None:
        return next((n for n in self.nets if n.name == name), None)

    def part(self, ref: str) -> Part | None:
        return next((p for p in self.parts if p.ref == ref), None)

    def all_pins(self) -> list[str]:
        return [f"{p.ref}.{pin}" for p in self.parts for pin in p.pins]

    # ---- 导出 ----
    def to_dict(self) -> dict:
        return {
            "schemaVersion": 1,
            "topology": self.topology,
            "parts": [p.to_dict() for p in self.parts],
            "externals": [e.to_dict() for e in self.externals],
            "nets": [n.to_dict() for n in self.nets],
            "notes": list(self.notes),
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Design":
        parts = [Part(
            ref=p["ref"], role=p["role"], kind=p["kind"], value=float(p["value"]),
            display=p["display"], pins=tuple(p["pins"]),
            lcsc=p.get("lcsc"), mpn=p.get("mpn"),
            lib_uuid=(p.get("device") or {}).get("libraryUuid"),
            device_uuid=(p.get("device") or {}).get("uuid"),
            model=p.get("model") or "value",
            model_param=(float(p["modelParam"])
                         if p.get("modelParam") is not None else None),
        ) for p in data["parts"]]
        ext = [External(role=e["role"], value=float(e["value"]),
                        unit=e["unit"], note=e["note"])
               for e in data.get("externals") or []]
        nets = [Net(name=n["name"], kind=n["kind"], pins=tuple(n["pins"]))
                for n in data["nets"]]
        return cls(topology=data["topology"], parts=parts, externals=ext,
                   nets=nets, notes=list(data.get("notes") or []))

    # ---- 判据：要落的 ≡ 仿的 ----
    def assert_deck_matches(self, deck_values: dict[str, float],
                            deck_meta: dict | None = None,
                            rel: float = 1e-9) -> list[str]:
        """板内器件与板外边界，都必须在 deck 里是同一个数。

        ``deck_values`` 是 ``netlist.Deck.values``（键为 deck 元件名）。
        理想运放没有"元件值"：它要求 ``deck_meta`` 明确声明同一个模型增益
        （当前是 ``opamp_gain``），否则不能算"仿真与落图同源"（ADR-024）。
        返回问题列表（空 = 一致的数值来源）。
        """
        deck_meta = deck_meta or {}
        for p in self.parts:
            if p.model == "ldo":
                raise DesignError(
                    f"{p.ref}（{p.mpn}）的模型是 ldo：本拓扑没有 AC/瞬态网表，"
                    "deck 同源核对不适用。改用 assert_values_match（值 + 引脚映射同源）")
        want: dict[str, float] = {}
        problems: list[str] = []
        for p in self.parts:
            if p.model == "ideal_vcvs":
                gain = deck_meta.get("opamp_gain")
                if gain is None:
                    problems.append(
                        f"deck 未声明 {p.role}（{p.mpn}）的理想运放模型："
                        "没有 opamp_gain 就没有可比的对象，不能默认一致")
                elif abs(float(gain) - float(p.model_param or 0)) > rel * max(
                        abs(float(gain)), 1.0):
                    problems.append(
                        f"deck 的运放增益 {gain!r} 与设计声明的 "
                        f"{p.model_param!r} 不同源")
                continue
            want[p.role] = p.value
        for e in self.externals:
            want[e.role] = e.value
        for role, value in want.items():
            if role not in deck_values:
                problems.append(f"deck 缺少设计元素 {role}（设计值 {value:g}）")
                continue
            got = deck_values[role]
            if abs(got - value) > rel * max(abs(value), 1e-30):
                problems.append(
                    f"deck {role}={got!r} 与设计（落图）{value!r} 不同源")
        for role in deck_values:
            if role not in want:
                problems.append(f"deck 多出设计里没有的元素 {role}")
        return problems

    def assert_placeable(self) -> list[Part]:
        """所有板内器件都必须能落图（料号 + 库身份齐全）。"""
        bad = [p for p in self.parts if not p.placeable]
        if bad:
            detail = "、".join(
                f"{p.ref}（{p.role}，{p.display}）缺 "
                + ("LCSC" if not p.lcsc else "库身份") for p in bad)
            raise DesignError(
                f"无法落图：{detail}。落图要求器件绑定真实料号（--r-part/--c-part），"
                "否则画布上没有可放置的符号；不能用相似器件顶替")
        return self.parts

    def assert_values_match(self, result: dict, *, table=None,
                            chip=None) -> list[str]:
        """无 deck 拓扑的同源核对：值 + 引脚映射，而不是网表对拍。

        LDO 没有 AC/瞬态网表，``assert_deck_matches`` 无从谈起；但「要落的 ≡ 算的」
        这条要求不变，只是证明对象换成三组：

        - ``COUT`` 的数值 == 判定用的那颗（``result['cout_uf']``）；
        - ``CIN`` / ``CBYP`` 的数值 == **参数表当前记录**（防手改设计网表）；
        - ``U`` 的 MPN / 脚数 / 引脚集合 == 芯片库条目；Vout == 判定的那颗。

        返回问题列表（空 = 一致）。缺表/缺条目按错误处理——**unknown ≠ 一致**。
        """
        from .params import ParamError, ParamTable

        problems: list[str] = []
        table = table if table is not None else ParamTable()
        parts = {p.role: p for p in self.parts}

        # 1) 输出电容：必须就是判定用的那一颗
        cout = parts.get("COUT")
        if cout is None:
            problems.append("设计网表缺少 COUT：没有输出电容就没有稳定性判定的对象")
        else:
            want = result.get("cout_uf")
            if want is None:
                problems.append("求解结果没有 cout_uf：判定的那颗与落的那颗无法对齐")
            elif abs(cout.value - float(want) * 1e-6) > 1e-12 * max(cout.value, 1e-30):
                problems.append(
                    f"COUT 数值 {cout.value!r} 与判定用的 {float(want) * 1e-6!r} 不同源")

        # 2) CIN / CBYP：与参数表**当前**记录比（计划里的旧值会被抓出来）
        for role in ("CIN", "CBYP"):
            p = parts.get(role)
            if p is None:
                if role == "CIN":
                    problems.append(
                        "设计网表缺少 CIN：输入滤波电容是落图必填"
                        "（判据的输入 ≠ 设计的输入，v0.15 §10 拍板 1）")
                continue
            rec = table.get(p.lcsc or "")
            if rec is None:
                problems.append(f"{role} 的料号 {p.lcsc} 不在参数表里：无法核对数值")
                continue
            try:
                want = rec.numeric_value()
            except ParamError as exc:
                problems.append(f"{role}（{p.lcsc}）无法取数值：{exc}")
                continue
            if abs(p.value - want) > 1e-12 * max(want, 1e-30):
                problems.append(
                    f"{role} 数值 {p.value!r} 与参数表 {p.lcsc}={want!r} 不一致"
                    "（设计网表被手改过？）")

        # 3) LDO 芯片：型号、脚数、引脚集合、输出电压都必须指向同一颗
        u = parts.get("U")
        if u is None:
            problems.append("设计网表缺少 U（LDO 芯片本体）")
        else:
            if not u.mpn:
                problems.append("U 没有 MPN：画布上无法按型号核对身份")
            if chip is not None:
                chip_mpn = getattr(chip, "mpn", None)
                if chip_mpn is None and isinstance(chip, dict):
                    chip_mpn = chip.get("mpn")
                if u.mpn != chip_mpn:
                    problems.append(
                        f"U 的 MPN {u.mpn!r} 与芯片库 {chip_mpn!r} 不同源")
                nums = (chip.all_pin_numbers() if hasattr(chip, "all_pin_numbers")
                        else tuple(n for v in (chip.get("pins") or {}).values()
                                   for n in (v if isinstance(v, (list, tuple)) else [v])))
                want_pins = {str(n) for n in nums}
                if set(u.pins) != want_pins:
                    problems.append(
                        f"U 的引脚集合 {sorted(u.pins)} 与芯片库 {sorted(want_pins)} 不一致："
                        "漏一个脚在画布上就是悬空，verify 只报 floatingPins=1")
            want_vout = result.get("vout_v")
            if want_vout is None:
                problems.append("求解结果没有 vout_v：无法核对落的是哪一档输出电压")
            elif u.model_param is not None and abs(
                    float(u.model_param) - float(want_vout)) > 1e-9:
                problems.append(
                    f"U 的 vout {u.model_param!r}V 与判定用的 {want_vout!r}V 不同源")
        return problems


# --------------------------------------------------------------------------
# 拓扑 → 设计网表
# --------------------------------------------------------------------------

def _pin_names(count: int) -> tuple[str, ...]:
    """两脚无源符号的引脚号就是 1/2（符号定义如此，回读时再核对）。"""
    return tuple(str(i + 1) for i in range(count))


def rc_lpf_design(result: dict, *,
                  refs: dict[str, str] | None = None,
                  part_meta: dict[str, dict] | None = None,
                  notes: list[str] | None = None) -> Design:
    """RC 低通 → 设计网表。

    模型（与 ``topologies/rc_lpf.py`` 逐项对应）::

        SRC --[Rs]-- IN --[R]-- OUT --[Rl]-- GND
                                  |
                                 [C]
                                  |
                                 GND

    落在画布上的只有 R 与 C；Rs 是源阻抗、Rl 是负载，属于板外边界。
    它们照样进 deck（否则 fc 与增益算的不是这块板），但**不落图**，
    并在报告里作为「外部条件」列出——不能既不算也不说。
    """
    refs = refs or {}
    part_meta = part_meta or {}
    R, C = float(result["R"]), float(result["C"])
    rs = float(result.get("rs_ohm") or 0.0)
    rl = result.get("rl_ohm")
    rl = float("inf") if rl is None else float(rl)

    r_ref = refs.get("R", "R1")
    c_ref = refs.get("C", "C1")
    r_meta = part_meta.get("R") or {}
    c_meta = part_meta.get("C") or {}

    def _part(ref: str, role: str, kind: str, value: float, display: str,
              meta: dict) -> Part:
        return Part(ref=ref, role=role, kind=kind, value=value,
                    display=display, pins=_pin_names(2),
                    lcsc=meta.get("lcsc"), mpn=meta.get("mpn"),
                    lib_uuid=meta.get("libraryUuid"),
                    device_uuid=meta.get("uuid"))

    parts = [
        _part(r_ref, "R", "resistor", R, r_meta.get("value") or result.get("R_human", ""),
              r_meta),
        _part(c_ref, "C", "capacitor", C, c_meta.get("value") or result.get("C_human", ""),
              c_meta),
    ]

    externals = [
        External("Rs", rs, "Ω", "源阻抗：板外，进 deck 不落图"),
    ]
    if rl != float("inf"):
        externals.append(External("Rl", rl, "Ω", "负载阻抗：板外，进 deck 不落图"))

    nets = [
        Net("IN", "port_in", (f"{r_ref}.1",)),
        Net("OUT", "port_out", (f"{r_ref}.2", f"{c_ref}.1")),
        Net("GND", "ground", (f"{c_ref}.2",)),
    ]
    return Design("rc_lpf", parts, externals, nets, list(notes or []))


def divider_design(result: dict, *,
                   refs: dict[str, str] | None = None,
                   part_meta: dict[str, dict] | None = None,
                   notes: list[str] | None = None) -> Design:
    """电阻分压 → 设计网表。

    模型（与 ``topologies/divider.py`` 逐项对应）::

        VIN --[R1]-- VOUT --[R2]-- GND
                       |
                     (Rl) 板外负载

    板上只有 R1/R2 两颗；Vin（激励）与 Rl（负载）是板外边界，进 deck 不落图。
    网络名沿用求解器端口名（VIN/VOUT/GND），回读对账按同名网络逐引脚比。
    """
    refs = refs or {}
    part_meta = part_meta or {}
    R1, R2 = float(result["R1"]), float(result["R2"])
    vin = float(result["vin"])
    rl = result.get("rl_ohm")
    rl = float("inf") if rl is None else float(rl)

    r1_ref = refs.get("R1", "R1")
    r2_ref = refs.get("R2", "R2")

    def _part(ref: str, role: str, value: float, display: str, meta: dict) -> Part:
        return Part(ref=ref, role=role, kind="resistor", value=value,
                    display=display, pins=_pin_names(2),
                    lcsc=meta.get("lcsc"), mpn=meta.get("mpn"),
                    lib_uuid=meta.get("libraryUuid"),
                    device_uuid=meta.get("uuid"))

    m1, m2 = part_meta.get("R1") or {}, part_meta.get("R2") or {}
    parts = [
        _part(r1_ref, "R1", R1, m1.get("value") or result.get("R1_human", ""), m1),
        _part(r2_ref, "R2", R2, m2.get("value") or result.get("R2_human", ""), m2),
    ]
    externals = [External("Vin", vin, "V", "激励源：板外，进 deck 不落图")]
    if rl != float("inf"):
        externals.append(External("Rl", rl, "Ω", "负载阻抗：板外，进 deck 不落图"))

    nets = [
        Net("VIN", "power", (f"{r1_ref}.1",)),
        Net("VOUT", "port_out", (f"{r1_ref}.2", f"{r2_ref}.1")),
        Net("GND", "ground", (f"{r2_ref}.2",)),
    ]
    return Design("divider", parts, externals, nets, list(notes or []))


def sallen_key_design(result: dict, *,
                      refs: dict[str, str] | None = None,
                      part_meta: dict[str, dict] | None = None,
                      opamp: dict | None = None,
                      notes: list[str] | None = None) -> Design:
    """Sallen-Key（单位增益）→ 设计网表。

    模型（与 ``netlist.sallen_key_deck`` 逐项对应）::

        IN --[R1]-- N1 --[R2]-- N2 --(+)运放(-)── OUT
                    |                       |
                   [C1]--------------------+
                    |
        N2 --[C2]-- GND                    OUT 同时接运放反相输入（跟随器）

    板上 5 颗：R1/R2/C1/C2 + 1 颗运放。运放的 5 个脚不是按"常见封装约定"猜的，
    而是来自芯片库的**角色 → 引脚号**映射（``data/chips/opamps.json``）：
    TLV9061 的 1=OUT、2=V−、3=IN+、4=IN−、5=V+，接错一个脚 DRC 仍会过。

    板外边界：Rs（源阻抗）与 Rl（负载）进 deck 不落图。
    运放供电 VCC 只落图不建模：模型是理想 VCVS，不含电源电流/摆幅；
    VCC 必须由板上电源轨驱动，报告里点名，不能当成"图上有就算完"。
    """
    refs = refs or {}
    part_meta = part_meta or {}
    if not opamp:
        raise DesignError(
            "Sallen-Key 落图需要运放型号（--opamp-part <LCSC>）："
            "没有符号与引脚映射就画不出 5 脚器件，不能用通用运放符号顶替")
    R1, R2 = float(result["R1"]), float(result["R2"])
    C1, C2 = float(result["C1"]), float(result["C2"])
    rs = float(result.get("rs_ohm") or 0.0)
    rl = result.get("rl_ohm")
    rl = float("inf") if rl is None else float(rl)

    r1_ref = refs.get("R1", "R1")
    r2_ref = refs.get("R2", "R2")
    c1_ref = refs.get("C1", "C1")
    c2_ref = refs.get("C2", "C2")
    u_ref = refs.get("U", "U1")

    def _passive(ref: str, role: str, kind: str, value: float, display: str,
                 meta: dict) -> Part:
        return Part(ref=ref, role=role, kind=kind, value=value,
                    display=display, pins=_pin_names(2),
                    lcsc=meta.get("lcsc"), mpn=meta.get("mpn"),
                    lib_uuid=meta.get("libraryUuid"),
                    device_uuid=meta.get("uuid"))

    m1 = part_meta.get("R1") or {}
    m2 = part_meta.get("R2") or {}
    mc1 = part_meta.get("C1") or {}
    mc2 = part_meta.get("C2") or {}

    pins = {role: str(num) for role, num in (opamp.get("pins") or {}).items()}
    need = ("out", "in_plus", "in_minus", "vcc", "gnd")
    missing = [r for r in need if not pins.get(r)]
    if missing:
        raise DesignError(
            f"运放 {opamp.get('mpn') or opamp.get('lcsc')} 缺少引脚角色 {missing}："
            "芯片库必须给出 5 个脚的角色→引脚号映射")

    parts = [
        _passive(r1_ref, "R1", "resistor", R1,
                 m1.get("value") or result.get("R1_human", ""), m1),
        _passive(r2_ref, "R2", "resistor", R2,
                 m2.get("value") or result.get("R2_human", ""), m2),
        _passive(c1_ref, "C1", "capacitor", C1,
                 mc1.get("value") or result.get("C1_human", ""), mc1),
        _passive(c2_ref, "C2", "capacitor", C2,
                 mc2.get("value") or result.get("C2_human", ""), mc2),
        Part(ref=u_ref, role="U", kind="opamp", value=0.0,
             display=opamp.get("mpn") or opamp.get("lcsc") or "opamp",
             pins=tuple(sorted(pins.values(), key=lambda s: int(s))),
             lcsc=opamp.get("lcsc"), mpn=opamp.get("mpn"),
             lib_uuid=opamp.get("libraryUuid"),
             device_uuid=opamp.get("uuid") or opamp.get("deviceUuid"),
             model="ideal_vcvs", model_param=1e6),
    ]

    externals = [External("Rs", rs, "Ω", "源阻抗：板外，进 deck 不落图")]
    if rl != float("inf"):
        externals.append(External("Rl", rl, "Ω", "负载阻抗：板外，进 deck 不落图"))

    nets = [
        Net("IN", "port_in", (f"{r1_ref}.1",)),
        # N1：R1 与 R2 之间，C1 从这里接到 OUT
        Net("N1", "local", (f"{r1_ref}.2", f"{r2_ref}.1", f"{c1_ref}.1")),
        # N2：R2 之后，C2 下地，运放同相输入
        Net("N2", "local", (f"{r2_ref}.2", f"{c2_ref}.1", f"{u_ref}.{pins['in_plus']}")),
        # 单位增益反馈：OUT 同时接运放输出与反相输入，C1 回接到 OUT
        Net("OUT", "port_out", (f"{u_ref}.{pins['out']}",
                                f"{u_ref}.{pins['in_minus']}", f"{c1_ref}.2")),
        Net("GND", "ground", (f"{c2_ref}.2", f"{u_ref}.{pins['gnd']}")),
        # 供电是真实网络，但不进模型：理想 VCVS 没有电源脚
        Net("VCC", "power", (f"{u_ref}.{pins['vcc']}",)),
    ]

    out_notes = list(notes or [])
    out_notes.append(
        f"运放 {opamp.get('mpn')}：引脚 "
        + "、".join(f"{k}={pins[k]}" for k in need)
        + "（来自芯片库的角色→引脚号映射，不是按封装猜的）")
    out_notes.append(
        "运放供电 VCC 只落图：模型是理想 VCVS（增益 1e6），不含电源电流/摆幅/GBW；"
        "VCC 必须由板上电源轨驱动，否则这颗运放不工作")
    out_notes.append(
        "画布上运放的 Value 是 `={Manufacturer Part}`（不是数值），"
        "对账按 MPN 比对；四颗无源件按参数表 Value 比对")
    return Design("sallen_key", parts, externals, nets, out_notes)


# LDO 的「角色 → 网络」：固定角色先定三条电源轨，其余由芯片库的 straps 决定。
# straps 归芯片库（手册要求 SNS→VOUT、EP→GND；设计默认 EN→VIN），
# 不在这一层写死——换成第 3 颗 LDO 只改 JSON（ADR-031）。
LDO_BASE_NET = {"vin": "VIN", "vout": "VOUT", "gnd": "GND"}

# 网络 → 类型：LDO 的三条网络都是电源轨/地，画成端口符号语义不对
LDO_NET_KIND = {"VIN": "power", "VOUT": "power", "GND": "ground",
                # 外部使能：EN 是板上的一条数字输入，画成输入端口
                "EN": "port_in"}


def ldo_design(result: dict, *,
               refs: dict[str, str] | None = None,
               part_meta: dict[str, dict] | None = None,
               notes: list[str] | None = None) -> Design:
    """LDO 稳压 → 设计网表（4 器件 / 3 网络 / 引脚全归属）。

    模型（与 ``topologies/ldo_stability.py`` 的判据对应）::

        VIN ──┬── U.IN ── U.EN(默认绑 VIN) ──┬── CIN → GND
              │                              │
              └── CIN.1                      └── (CBYP 可选，与 COUT 并联)
        VOUT ─┬── U.OUT ── U.SNS(手册要求) ──┬── COUT → GND
              │                              └── CBYP → GND
        GND ── U.GND(可多脚) ── U.EP(散热焊盘) ── CIN.2 / COUT.2 / CBYP.2

    与 SK 的关键差别：**没有 deck**。LDO 的判定是直流工作点 + 手册窗口，
    没有可扫的传递函数，所以 ``Part.model="ldo"``，
    ``assert_deck_matches`` 对它抛错，同源核对走 ``assert_values_match``。

    引脚归属来自芯片库（``result["part"]["pins"]``）：符号上的每个脚都必须
    落到一条网络上，漏一个（EP 或第二个 GND）就是画布上的悬空脚。
    网络由「固定角色 + requiredStraps + defaultStraps」生成，不写死脚号——
    TLV767 是 7 脚、AMS1117 是 4 脚，同一段代码自动生成不同的网络表。
    """
    refs = refs or {}
    part_meta = part_meta or {}
    chip = result.get("part") or {}
    if not chip:
        raise DesignError(
            "LDO 落图需要芯片库条目（--part <LCSC>）：没有引脚归属与库身份，"
            "画不出 7 脚/4 脚符号，也不能按封装猜")

    pins = {role: [str(n) for n in nums]
            for role, nums in (chip.get("pins") or {}).items()}
    count = int(chip.get("pinCount") or 0)
    if not pins:
        raise DesignError(f"{chip.get('mpn')} 的芯片库条目没有 pins：无法生成网络表")
    covered = {n for nums in pins.values() for n in nums}
    if count and len(covered) != count:
        raise DesignError(
            f"{chip.get('mpn')} 的 pinCount={count}，但引脚归属只覆盖 "
            f"{len(covered)} 个脚：漏了 EP / 第二个地脚，画布上会悬空")

    # 角色 → 网络：先固定 vin/vout/gnd，再按 straps 把 en/sns/ep 接到目标网络。
    role_net: dict[str, str] = {}
    for role, net in LDO_BASE_NET.items():
        if pins.get(role):
            role_net[role] = net
    for key in ("requiredStraps", "defaultStraps"):
        for src, dst in (chip.get(key) or {}).items():
            if src not in pins:
                raise DesignError(f"{chip.get('mpn')} 的 strap {src}→{dst}：源脚不存在")
            if dst not in role_net:
                raise DesignError(
                    f"{chip.get('mpn')} 的 strap {src}→{dst}：目标角色没有网络"
                    f"（{dst} 不在 {sorted(role_net)}）")
            role_net[src] = role_net[dst]

    unassigned = [r for r in pins if r not in role_net]
    if unassigned:
        raise DesignError(
            f"{chip.get('mpn')} 的引脚角色 {unassigned} 没有网络归属："
            "每个脚都必须落到一条网络上（ADR-031）")

    # EN 接法：vin = 显式常开（芯片库 defaultStraps 的默认设计）；
    # ext = 外部使能，EN 单独成一条输入端口网络，不再借 VIN。
    en_mode = str(result.get("en_mode") or "vin")
    if en_mode not in ("vin", "ext"):
        raise DesignError(f"EN 接法 {en_mode!r} 非法：只能是 vin / ext")
    if "en" in pins:
        if en_mode == "ext":
            role_net["en"] = "EN"
        else:
            role_net.setdefault("en", "VIN")

    # 每颗无源件的两个脚落在哪两条网络上（CIN 输入侧、COUT/CBYP 输出侧）
    caps = [("CIN", "VIN"), ("COUT", "VOUT"), ("CBYP", "VOUT")]
    needed = ["U"]
    for role, _top in caps:
        if role == "CIN" and not result.get("cin_part"):
            # 只给 COUT 是合法的求解输入（判稳定性），落图才要求 CIN：
            # 这里不造一颗没有数值来源的 CIN，留给 assert_values_match 报"缺少 CIN"。
            continue
        if role == "CBYP" and not result.get("cbyp_part"):
            continue
        needed.append(role)

    def _cap_part(role: str) -> Part:
        ref = refs.get(role)
        if not ref:
            raise DesignError(
                f"{role} 没有分配位号：落图前必须先读项目已用位号再分配（ADR-027），"
                "不能拿 '?' 占位")
        ref = ref
        meta = part_meta.get(role) or {}
        # COUT 的数值来自判定结果（cout_uf，单位 µF）；CIN/CBYP 来自参数表记录
        if role == "COUT":
            info = {}
            uf = float(result["cout_uf"])
        else:
            info = result.get("cin_part" if role == "CIN" else "cbyp_part") or {}
            uf = float(info["value_uf"])
        return Part(ref=ref, role=role, kind="capacitor", value=uf * 1e-6,
                    display=meta.get("value") or info.get("value") or f"{uf:g}µF",
                    pins=_pin_names(2),
                    lcsc=meta.get("lcsc") or info.get("lcsc"),
                    mpn=meta.get("mpn") or info.get("mpn"),
                    lib_uuid=meta.get("libraryUuid"),
                    device_uuid=meta.get("uuid"))

    if result.get("cout_uf") is None:
        raise DesignError(
            "LDO 落图需要输出电容（--cout-part）：没有它就判不了稳定性，"
            "也没有可落的 COUT")

    parts = [Part(ref=refs.get("U", "U1"), role="U", kind="ldo", value=0.0,
                  display=chip.get("mpn") or chip.get("lcsc") or "LDO",
                  pins=tuple(sorted(covered, key=lambda s: int(s) if s.isdigit() else 10**9)),
                  lcsc=chip.get("lcsc"), mpn=chip.get("mpn"),
                  lib_uuid=chip.get("libraryUuid"),
                  device_uuid=chip.get("uuid"),
                  model="ldo", model_param=float(chip.get("vout_v") or 0.0) or None)]
    for role in needed[1:]:
        parts.append(_cap_part(role))

    # 网络：先把芯片引脚按角色放进去，再挂无源件
    members: dict[str, list[str]] = {net: [] for net in role_net.values()}
    for role, nums in pins.items():
        net = role_net[role]
        members[net].extend(f"{parts[0].ref}.{n}" for n in nums)
    for role, top in caps:
        p = next((x for x in parts if x.role == role), None)
        if p is None:
            continue
        members[top].append(f"{p.ref}.1")
        members["GND"].append(f"{p.ref}.2")

    nets = [Net(name, LDO_NET_KIND[name], tuple(members[name]))
            for name in ("VIN", "VOUT", "GND", "EN") if name in members and members[name]]

    out_notes = list(notes or [])
    out_notes.append(
        f"{chip.get('mpn')}：{count} 脚全部有归属（"
        + "、".join(f"{role}={','.join(pins[role])}" for role in sorted(pins))
        + "）；SNS→VOUT、EP→GND 是手册要求"
        + ("，EN→VIN 是设计默认（常开）" if en_mode == "vin" else
           "，EN→外部端口 EN（外部使能）"))
    out_notes.append(
        "本拓扑**没有 deck**：LDO 的判定是直流工作点 + 手册窗口，没有 AC/瞬态网表；"
        "同源核对是「值 + 引脚映射」，不是网表对拍")
    out_notes.append(
        "CIN 只落图、不进稳定性判据（唯一判据是耐压 ≥2×Vin）；"
        "CBYP 只落图，不进模型")
    if "en" in pins:
        if en_mode == "vin":
            out_notes.append("EN 绑 VIN = 显式常开（--en-mode vin，默认）")
        else:
            out_notes.append(
                "EN 接外部端口 EN（--en-mode ext）：使能由上电时序/外部逻辑驱动，"
                "本设计不含上拉/分压/延时电路；悬空即关闭输出")
    return Design("ldo_stability", parts, [], nets, out_notes)
