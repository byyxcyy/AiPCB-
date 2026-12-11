"""拓扑声明（``trace.topology/1``）的类型化视图与加载校验。

v0.17 批 A 第 1 步只做**契约层**：声明是唯一接口，模块只负责物理。
本模块不执行 ``models`` 里的表达式（那是给人读的），只校验结构与身份：

- 声明必须能加载、字段形状正确、枚举值合法；
- 声明里的 ``capabilities`` 是"能不能做"，未声明就是 ``None``（unknown），
  不是 ``False``——与参数表的 ``unknown ≠ 0`` 同一条尺子；
- 声明与模块的一致性由 :mod:`tracelab.kernel.registry` 双向校验。

加载失败一律抛 :class:`SpecError`，消息带 key 与文件名，可读、可定位。
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCHEMA = "trace.topology/1"

#: 成熟度分级（ADR-025）：逐级升，不靠"看起来做完了"跨级。
MATURITIES = ("draft", "analytic", "simulated", "golden", "measured")

#: 声明可出现的 capability。``solve`` 是每个类都必须有的。
#: 批 A 第 3 步加入 ``xcheck``（SPICE 对拍）与 ``canvas_deck``（画布 connectivity → deck）：
#: 这两项此前只存在于适配器属性里，面板无从知道，B1 要按声明显隐按钮。
CAPABILITIES = ("solve", "stress", "simulate", "xcheck", "deck", "canvas_deck",
                "design", "layout", "suggest")

#: ``kind`` 目前只有拓扑；芯片库走 ``data/chips/*.json``，不在这里。
KINDS = ("topology",)

#: 输入类型：标量 / 枚举 / 绑定（参数表器件、芯片库芯片）/ 文本。
INPUT_TYPES = ("float", "int", "bool", "enum", "part", "chip", "text")

#: 输入分组：指标（solve）、绑定（binding）、分析参数（simulate）。
INPUT_GROUPS = ("solve", "binding", "simulate")

#: 器件角色允许的 kind，与 ``design.Part.kind`` 同一套词。
PART_KINDS = ("resistor", "capacitor", "inductor", "opamp", "ldo", "diode", "other")

#: 示意图图元类型；IC 用 ``ic``，其引脚按角色名（``U.out``）连。
CIRCUIT_TYPES = PART_KINDS + ("ic",)

#: 面板图元只有三种（13 §7）：多序列折线 / 窗口带+标线 / 表格。
VISUAL_KINDS = ("xy", "bands", "table")

#: 批 A 第 3 步起，注册表里的每个类都必须写全这五节：
#: 缺一节就不是"接口"，A4 生成 CLI、B1 生成表单都无从下手。
INTERFACE_SECTIONS = ("inputs", "outputs", "parts", "circuit", "capabilities")

_NAME_RE = re.compile(r"[a-z][a-z0-9_]*\Z")
_ROLE_RE = re.compile(r"[A-Z][A-Z0-9_]*\Z")

#: "这个输入没写默认值"——``None`` 是合法默认值场景之外的哨兵，不能用它表示未设置。
_UNSET = object()


class SpecError(ValueError):
    """声明不可用（缺文件、字段不合法、与模块不一致）。"""

    def __init__(self, key: str, message: str, source: Path | None = None):
        self.key = key
        self.source = source
        where = f"（{source.name}）" if source else ""
        super().__init__(f"{key}{where}: {message}")


@dataclass(frozen=True)
class Port:
    """拓扑端口：名字必须唯一，类型/角色只作展示与检索用。"""

    name: str
    type: str = "analog"
    role: str = ""
    note: str = ""

    def to_dict(self) -> dict:
        out = {"name": self.name, "type": self.type}
        if self.role:
            out["role"] = self.role
        if self.note:
            out["note"] = self.note
        return out


@dataclass(frozen=True)
class Model:
    """人读的公式条目：**不执行**。执行的公式以结果行的 ``formula`` 为准。"""

    name: str
    expr: str
    note: str = ""

    def to_dict(self) -> dict:
        out = {"name": self.name, "expr": self.expr}
        if self.note:
            out["note"] = self.note
        return out


@dataclass(frozen=True)
class Input:
    """一个输入：``name`` 同时是 CLI flag 名（``r_part`` → ``--r-part``）。

    ``part`` / ``chip`` 走参数表/芯片库下拉；``roles`` 说明它填哪个器件角色。
    ``default`` 用哨兵 ``_UNSET`` 区分"没写默认值"与"默认值是 false/0"。
    """

    name: str
    label: str
    type: str
    required: bool = False
    unit: str = ""
    group: str = "solve"
    default: Any = _UNSET
    range: tuple[float, float] | None = None
    roles: tuple[str, ...] = ()
    table: str = ""
    choices: tuple[str, ...] = ()
    note: str = ""

    @property
    def has_default(self) -> bool:
        return self.default is not _UNSET

    def to_dict(self) -> dict:
        out: dict[str, Any] = {
            "name": self.name, "label": self.label, "type": self.type,
            "required": self.required,
        }
        if self.unit:
            out["unit"] = self.unit
        if self.group != "solve":
            out["group"] = self.group
        if self.has_default:
            out["default"] = self.default
        if self.range is not None:
            out["range"] = list(self.range)
        if self.roles:
            out["roles"] = list(self.roles)
        if self.table:
            out["table"] = self.table
        if self.choices:
            out["choices"] = list(self.choices)
        if self.note:
            out["note"] = self.note
        return out


@dataclass(frozen=True)
class Output:
    """一个可展示的输出：``source`` 指它来自哪一块（result/sweep/mc/…），
    ``visual`` 是图元描述（只有 xy / bands / table 三种，13 §7）。"""

    name: str
    label: str
    source: str
    visual: dict
    unit: str = ""

    def to_dict(self) -> dict:
        out: dict[str, Any] = {
            "name": self.name, "label": self.label, "source": self.source,
            "visual": dict(self.visual),
        }
        if self.unit:
            out["unit"] = self.unit
        return out


@dataclass(frozen=True)
class PartDecl:
    """一个器件角色声明。``required`` 指"落图时必须有"，不是"求解必须有"
    （rc 的 R/C 不绑料也能反解出来，但落图前必须绑真实料）。"""

    role: str
    kinds: tuple[str, ...]
    label: str
    required: bool = True

    def to_dict(self) -> dict:
        return {"role": self.role, "kinds": list(self.kinds),
                "label": self.label, "required": self.required}


@dataclass(frozen=True)
class CircuitPart:
    """示意图里的一个器件：``at`` 是面板坐标（不是 EDA 画布坐标）。"""

    role: str
    type: str
    at: tuple[float, float]
    orient: int = 0

    def to_dict(self) -> dict:
        return {"role": self.role, "type": self.type,
                "at": list(self.at), "orient": self.orient}


@dataclass(frozen=True)
class Circuit:
    """示意图：节点 + 器件坐标 + 连线。**不是网表真值**——
    落图的网表仍由 ``design.py`` 生成（单一来源，13 §4.1）。"""

    nodes: tuple[str, ...]
    parts: tuple[CircuitPart, ...]
    wires: tuple[tuple[str, str], ...]
    note: str = ""

    def to_dict(self) -> dict:
        out: dict[str, Any] = {
            "nodes": list(self.nodes),
            "parts": [p.to_dict() for p in self.parts],
            "wires": [list(w) for w in self.wires],
        }
        if self.note:
            out["note"] = self.note
        return out


@dataclass(frozen=True)
class TopologySpec:
    """一份已校验的拓扑声明。

    ``capabilities`` 为 ``None`` 表示该声明**没有写**这一节（过渡状态，批 A 第 3 步补齐）；
    不能把它当成"全部不支持"，所以 :meth:`supports` 三态返回。
    """

    key: str
    decl_id: str
    title: str
    maturity: str
    maturity_note: str
    ports: tuple[Port, ...]
    variables: dict[str, dict]
    models: tuple[Model, ...]
    validity: dict
    requirements: dict
    capabilities: dict[str, bool] | None
    known_issues: tuple[str, ...]
    source: Path
    inputs: tuple[Input, ...] | None = None
    outputs: tuple[Output, ...] | None = None
    parts: tuple[PartDecl, ...] | None = None
    circuit: Circuit | None = None
    raw: dict = field(default_factory=dict, repr=False, compare=False)

    def supports(self, name: str) -> bool | None:
        """True / False = 声明过；None = 未声明（unknown ≠ False）。"""
        if self.capabilities is None:
            return None
        return self.capabilities.get(name)

    @property
    def part_roles(self) -> tuple[str, ...]:
        """声明的器件角色（A3 前为空）。"""
        return tuple(p.role for p in self.parts or ())

    def input(self, name: str) -> Input | None:
        for item in self.inputs or ():
            if item.name == name:
                return item
        return None

    @property
    def assumptions(self) -> tuple[str, ...]:
        return tuple(self.validity.get("assumptions") or ())

    @property
    def rules(self) -> tuple[str, ...]:
        return tuple(self.validity.get("rules") or ())

    def to_dict(self) -> dict:
        return {
            "schema": SCHEMA,
            "key": self.key,
            "id": self.decl_id,
            "title": self.title,
            "maturity": self.maturity,
            "maturity_note": self.maturity_note,
            "ports": [p.to_dict() for p in self.ports],
            "variables": self.variables,
            "models": [m.to_dict() for m in self.models],
            "validity": self.validity,
            "requirements": self.requirements,
            "capabilities": self.capabilities,
            "inputs": [i.to_dict() for i in self.inputs] if self.inputs is not None else None,
            "outputs": ([o.to_dict() for o in self.outputs]
                        if self.outputs is not None else None),
            "parts": [p.to_dict() for p in self.parts] if self.parts is not None else None,
            "circuit": self.circuit.to_dict() if self.circuit is not None else None,
            "known_issues": list(self.known_issues),
        }


def _fail(key: str, message: str, source: Path | None) -> None:
    raise SpecError(key, message, source)


def _str(key: str, value: Any, what: str, source: Path | None,
         *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        _fail(key, f"{what} 必须是字符串，实际是 {type(value).__name__}", source)
    if not allow_empty and not value.strip():
        _fail(key, f"{what} 不能为空", source)
    return value


def _str_list(key: str, value: Any, what: str, source: Path | None) -> tuple[str, ...]:
    if not isinstance(value, list):
        _fail(key, f"{what} 必须是字符串数组", source)
    out = []
    for i, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            _fail(key, f"{what}[{i}] 必须是非空字符串", source)
        out.append(item)
    return tuple(out)


def _number(key: str, value: Any, what: str, source: Path | None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        _fail(key, f"{what} 必须是数字，实际是 {type(value).__name__}", source)
    if not math.isfinite(float(value)):
        _fail(key, f"{what} 必须是有限数", source)
    return float(value)


def _mapping(key: str, value: Any, what: str, source: Path | None) -> dict:
    if not isinstance(value, dict):
        _fail(key, f"{what} 必须是对象", source)
    return value


def _parse_port(key: str, idx: int, item: Any, source: Path | None) -> Port:
    data = _mapping(key, item, f"ports[{idx}]", source)
    name = _str(key, data.get("name"), f"ports[{idx}].name", source)
    ptype = data.get("type", "analog")
    if not isinstance(ptype, str) or not ptype.strip():
        _fail(key, f"ports[{idx}].type 必须是非空字符串", source)
    role = data.get("role", "")
    if not isinstance(role, str):
        _fail(key, f"ports[{idx}].role 必须是字符串", source)
    note = data.get("note", "")
    if not isinstance(note, str):
        _fail(key, f"ports[{idx}].note 必须是字符串", source)
    return Port(name=name, type=ptype, role=role, note=note)


def _parse_model(key: str, idx: int, item: Any, source: Path | None) -> Model:
    data = _mapping(key, item, f"models[{idx}]", source)
    return Model(
        name=_str(key, data.get("name"), f"models[{idx}].name", source),
        expr=_str(key, data.get("expr"), f"models[{idx}].expr", source),
        note=_str(key, data.get("note", ""), f"models[{idx}].note", source,
                  allow_empty=True),
    )


def _parse_variables(key: str, value: Any, source: Path | None) -> dict[str, dict]:
    data = _mapping(key, value, "variables", source)
    out: dict[str, dict] = {}
    for name, spec in data.items():
        if not isinstance(name, str) or not name.strip():
            _fail(key, "variables 的键必须是非空字符串", source)
        item = _mapping(key, spec, f"variables.{name}", source)
        parsed: dict = {}
        if "unit" in item:
            parsed["unit"] = _str(key, item["unit"], f"variables.{name}.unit", source)
        if "series" in item:
            parsed["series"] = _str(key, item["series"], f"variables.{name}.series",
                                    source)
        if "range" in item:
            rng = item["range"]
            if not isinstance(rng, list) or len(rng) != 2:
                _fail(key, f"variables.{name}.range 必须是 [lo, hi]", source)
            lo = _number(key, rng[0], f"variables.{name}.range[0]", source)
            hi = _number(key, rng[1], f"variables.{name}.range[1]", source)
            if not lo < hi:
                _fail(key, f"variables.{name}.range 必须 lo < hi（{lo:g} ≥ {hi:g}）",
                      source)
            parsed["range"] = [lo, hi]
        out[name] = parsed
    return out


def _parse_validity(key: str, value: Any, source: Path | None) -> dict:
    data = _mapping(key, value, "validity", source)
    for required in ("rules", "assumptions"):
        if required not in data:
            _fail(key, f"validity.{required} 缺失：有效域必须声明", source)
        _str_list(key, data[required], f"validity.{required}", source)
    out = dict(data)
    out["rules"] = list(_str_list(key, data["rules"], "validity.rules", source))
    out["assumptions"] = list(_str_list(key, data["assumptions"],
                                        "validity.assumptions", source))
    return out


def _parse_capabilities(key: str, value: Any, source: Path | None) -> dict[str, bool]:
    data = _mapping(key, value, "capabilities", source)
    out: dict[str, bool] = {}
    for name, enabled in data.items():
        if name not in CAPABILITIES:
            _fail(key, f"capabilities.{name} 不在允许集合 {list(CAPABILITIES)}", source)
        if not isinstance(enabled, bool):
            _fail(key, f"capabilities.{name} 必须是布尔值", source)
        out[name] = enabled
    if out.get("solve") is not True:
        _fail(key, "capabilities.solve 必须为 true（每个类都要能求解）", source)
    return out


def _dupes(values) -> list[str]:
    return sorted({v for v in values if list(values).count(v) > 1})


def _check_default(key: str, where: str, item: Input, source: Path | None) -> None:
    """默认值要么不给，要么与类型/rang/choices 自洽。"""
    if not item.has_default:
        return
    if item.required:
        _fail(key, f"{where}.default 与 required=true 冲突："
                   "必填项没有默认值，否则调用方永远不知道该不该传", source)
    value = item.default
    if item.type in ("float", "int"):
        if isinstance(value, str):
            if item.type == "float" and value == "inf":
                return
            _fail(key, f"{where}.default 必须是数字（float 允许 \"inf\"），"
                       f"实际 {value!r}", source)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            _fail(key, f"{where}.default 必须是数字，实际 {type(value).__name__}", source)
        if item.type == "int" and int(value) != value:
            _fail(key, f"{where}.default 必须是整数，实际 {value!r}", source)
        if item.range is not None and item.range[0] <= float(value) <= item.range[1]:
            return
        if item.range is not None:
            _fail(key, f"{where}.default={value!r} 不在 range {list(item.range)} 内", source)
    elif item.type == "bool":
        if not isinstance(value, bool):
            _fail(key, f"{where}.default 必须是 true/false，实际 {value!r}", source)
    elif item.type == "enum":
        if value not in item.choices:
            _fail(key, f"{where}.default={value!r} 不在 choices {list(item.choices)} 内",
                  source)
    elif not isinstance(value, str) or not value.strip():
        _fail(key, f"{where}.default 必须是非空字符串，实际 {value!r}", source)


def _parse_input(key: str, idx: int, item: Any, source: Path | None) -> Input:
    where = f"inputs[{idx}]"
    data = _mapping(key, item, where, source)
    name = _str(key, data.get("name"), f"{where}.name", source)
    if not _NAME_RE.match(name):
        _fail(key, f"{where}.name={name!r} 必须是小写标识符"
                   "（它同时是 CLI 的 --<name> 与声明里的取值键）", source)
    label = _str(key, data.get("label"), f"{where}.label", source)
    itype = data.get("type")
    if itype not in INPUT_TYPES:
        _fail(key, f"{where}.type 必须是 {list(INPUT_TYPES)} 之一，实际 {itype!r}", source)
    required = data.get("required")
    if not isinstance(required, bool):
        _fail(key, f"{where}.required 必须显式写 true/false（缺省会让人猜它是不是必填）",
              source)
    group = data.get("group", "solve")
    if group not in INPUT_GROUPS:
        _fail(key, f"{where}.group 必须是 {list(INPUT_GROUPS)} 之一，实际 {group!r}", source)
    unit = _str(key, data.get("unit", ""), f"{where}.unit", source, allow_empty=True)
    note = _str(key, data.get("note", ""), f"{where}.note", source, allow_empty=True)

    rng: tuple[float, float] | None = None
    if "range" in data:
        if itype not in ("float", "int"):
            _fail(key, f"{where}.range 只用于 float/int，{itype} 不支持", source)
        raw = data["range"]
        if not isinstance(raw, list) or len(raw) != 2:
            _fail(key, f"{where}.range 必须是 [lo, hi]", source)
        lo = _number(key, raw[0], f"{where}.range[0]", source)
        hi = _number(key, raw[1], f"{where}.range[1]", source)
        if not lo < hi:
            _fail(key, f"{where}.range 必须 lo < hi（{lo:g} ≥ {hi:g}）", source)
        rng = (lo, hi)

    roles: tuple[str, ...] = ()
    if "roles" in data:
        roles = _str_list(key, data["roles"], f"{where}.roles", source)
        if _dupes(roles):
            _fail(key, f"{where}.roles 重复：{_dupes(roles)}", source)
    if itype in ("part", "chip"):
        if not roles:
            _fail(key, f"{where} 是 {itype} 输入，必须写 roles（它填哪个器件角色）", source)
    elif roles:
        _fail(key, f"{where}.roles 只用于 part/chip 输入", source)

    table = ""
    if itype == "chip":
        table = _str(key, data.get("table"), f"{where}.table", source)
        if not _NAME_RE.match(table):
            _fail(key, f"{where}.table={table!r} 必须是芯片库名（小写标识符）", source)
    elif "table" in data:
        _fail(key, f"{where}.table 只用于 chip 输入", source)

    choices: tuple[str, ...] = ()
    if itype == "enum":
        if "choices" not in data:
            _fail(key, f"{where} 是 enum 输入，必须写 choices", source)
        choices = _str_list(key, data["choices"], f"{where}.choices", source)
        if _dupes(choices):
            _fail(key, f"{where}.choices 重复：{_dupes(choices)}", source)
    elif "choices" in data:
        _fail(key, f"{where}.choices 只用于 enum 输入", source)

    parsed = Input(name=name, label=label, type=itype, required=required, unit=unit,
                   group=group, default=data.get("default", _UNSET), range=rng,
                   roles=roles, table=table, choices=choices, note=note)
    _check_default(key, where, parsed, source)
    return parsed


def _parse_inputs(key: str, value: Any, source: Path | None) -> tuple[Input, ...]:
    if not isinstance(value, list) or not value:
        _fail(key, "inputs 必须是非空数组（至少要有指标输入）", source)
    items = tuple(_parse_input(key, i, item, source) for i, item in enumerate(value))
    names = [i.name for i in items]
    if _dupes(names):
        _fail(key, f"inputs 名字重复：{_dupes(names)}", source)
    return items


_VISUAL_KEYS = ("kind", "x", "series", "columns", "note")


def _parse_visual(key: str, where: str, value: Any, source: Path | None) -> dict:
    data = _mapping(key, value, f"{where}.visual", source)
    extra = sorted(set(data) - set(_VISUAL_KEYS))
    if extra:
        _fail(key, f"{where}.visual 有未定义的键 {extra}（只允许 {list(_VISUAL_KEYS)}）",
              source)
    kind = data.get("kind")
    if kind not in VISUAL_KINDS:
        _fail(key, f"{where}.visual.kind 必须是 {list(VISUAL_KINDS)} 之一，"
                   f"实际 {kind!r}", source)
    series = (_str_list(key, data["series"], f"{where}.visual.series", source)
              if "series" in data else ())
    columns = (_str_list(key, data["columns"], f"{where}.visual.columns", source)
               if "columns" in data else ())
    x = _str(key, data.get("x", ""), f"{where}.visual.x", source, allow_empty=True)
    note = _str(key, data.get("note", ""), f"{where}.visual.note", source,
                allow_empty=True)
    if kind in ("xy", "bands"):
        if not series:
            _fail(key, f"{where}.visual.series 必须非空（{kind} 画的就是这组序列）",
                  source)
        if not x:
            _fail(key, f"{where}.visual.x 必须给出（{kind} 的横轴字段）", source)
        if columns:
            _fail(key, f"{where}.visual.columns 只用于 table", source)
    else:
        if not columns:
            _fail(key, f"{where}.visual.columns 必须非空（table 要列出哪几列）", source)
        if series or x:
            _fail(key, f"{where}.visual 的 series/x 只用于 xy/bands", source)
    out = {"kind": kind}
    if x:
        out["x"] = x
    if series:
        out["series"] = list(series)
    if columns:
        out["columns"] = list(columns)
    if note:
        out["note"] = note
    return out


def _parse_output(key: str, idx: int, item: Any, source: Path | None) -> Output:
    where = f"outputs[{idx}]"
    data = _mapping(key, item, where, source)
    name = _str(key, data.get("name"), f"{where}.name", source)
    if not _NAME_RE.match(name):
        _fail(key, f"{where}.name={name!r} 必须是小写标识符", source)
    return Output(
        name=name,
        label=_str(key, data.get("label"), f"{where}.label", source),
        source=_str(key, data.get("source"), f"{where}.source", source),
        visual=_parse_visual(key, where, data.get("visual"), source),
        unit=_str(key, data.get("unit", ""), f"{where}.unit", source, allow_empty=True),
    )


def _parse_outputs(key: str, value: Any, source: Path | None) -> tuple[Output, ...]:
    if not isinstance(value, list) or not value:
        _fail(key, "outputs 必须是非空数组：面板中栏要按它画", source)
    items = tuple(_parse_output(key, i, item, source) for i, item in enumerate(value))
    names = [o.name for o in items]
    if _dupes(names):
        _fail(key, f"outputs 名字重复：{_dupes(names)}", source)
    return items


def _parse_part_decl(key: str, idx: int, item: Any, source: Path | None) -> PartDecl:
    where = f"parts[{idx}]"
    data = _mapping(key, item, where, source)
    role = _str(key, data.get("role"), f"{where}.role", source)
    if not _ROLE_RE.match(role):
        _fail(key, f"{where}.role={role!r} 必须是大写标识符（与设计网表的角色一致）",
              source)
    kinds = _str_list(key, data.get("kinds"), f"{where}.kinds", source)
    bad = [k for k in kinds if k not in PART_KINDS]
    if bad:
        _fail(key, f"{where}.kinds 含未知器件类型 {bad}（允许 {list(PART_KINDS)}）", source)
    required = data.get("required")
    if not isinstance(required, bool):
        _fail(key, f"{where}.required 必须显式写 true/false", source)
    return PartDecl(role=role, kinds=kinds,
                    label=_str(key, data.get("label"), f"{where}.label", source),
                    required=required)


def _parse_parts(key: str, value: Any, source: Path | None) -> tuple[PartDecl, ...]:
    if not isinstance(value, list) or not value:
        _fail(key, "parts 必须是非空数组（板上器件角色）", source)
    items = tuple(_parse_part_decl(key, i, item, source)
                  for i, item in enumerate(value))
    roles = [p.role for p in items]
    if _dupes(roles):
        _fail(key, f"parts 角色重复：{_dupes(roles)}", source)
    return items


def _wire_endpoint(key: str, token: Any, nodes: tuple[str, ...],
                   roles: set[str], where: str, source: Path | None) -> str:
    if not isinstance(token, str) or not token.strip():
        _fail(key, f"{where} 必须是非空字符串（节点名或 <角色>.<端子>）", source)
    if "." in token:
        role, _, term = token.partition(".")
        if role not in roles:
            _fail(key, f"{where} 引用了未声明的器件角色 {role!r}"
                       f"（已声明 {sorted(roles)}）", source)
        if not term.strip():
            _fail(key, f"{where}={token!r} 缺少端子名（例如 R1.a / U.out）", source)
    elif token not in nodes:
        _fail(key, f"{where} 引用了未声明的节点 {token!r}"
                   "（先写进 circuit.nodes，才能连线）", source)
    return token


def _parse_circuit(key: str, value: Any, declared_roles: set[str],
                   source: Path | None) -> Circuit:
    data = _mapping(key, value, "circuit", source)
    nodes = (_str_list(key, data["nodes"], "circuit.nodes", source)
             if "nodes" in data else ())
    if not nodes:
        _fail(key, "circuit.nodes 必须非空：示意图至少要有一条网络", source)
    if _dupes(nodes):
        _fail(key, "circuit.nodes 有重复节点：" + str(_dupes(nodes)), source)

    raw_parts = data.get("parts")
    if not isinstance(raw_parts, list) or not raw_parts:
        _fail(key, "circuit.parts 必须是非空数组（示意图上的器件）", source)
    parts = []
    for idx, item in enumerate(raw_parts):
        where = f"circuit.parts[{idx}]"
        part = _mapping(key, item, where, source)
        role = _str(key, part.get("role"), f"{where}.role", source)
        if role not in declared_roles:
            _fail(key, f"{where}.role={role!r} 不在 parts 声明里"
                       f"（已声明 {sorted(declared_roles)}）", source)
        ptype = part.get("type")
        if ptype not in CIRCUIT_TYPES:
            _fail(key, f"{where}.type 必须是 {list(CIRCUIT_TYPES)} 之一，"
                       f"实际 {ptype!r}", source)
        at = part.get("at")
        if not isinstance(at, list) or len(at) != 2:
            _fail(key, f"{where}.at 必须是 [x, y] 两个坐标", source)
        x = _number(key, at[0], f"{where}.at[0]", source)
        y = _number(key, at[1], f"{where}.at[1]", source)
        orient = part.get("orient", 0)
        if orient not in (0, 90, 180, 270):
            _fail(key, f"{where}.orient 只能是 0/90/180/270（度），实际 {orient!r}",
                  source)
        parts.append(CircuitPart(role=role, type=ptype, at=(x, y), orient=int(orient)))
    roles = [p.role for p in parts]
    if _dupes(roles):
        _fail(key, f"circuit.parts 角色重复：{_dupes(roles)}", source)

    raw_wires = data.get("wires")
    if not isinstance(raw_wires, list) or not raw_wires:
        _fail(key, "circuit.wires 必须是非空数组（每条连线两个端点）", source)
    wires = []
    for idx, item in enumerate(raw_wires):
        where = f"circuit.wires[{idx}]"
        if not isinstance(item, list) or len(item) != 2:
            _fail(key, f"{where} 必须是 [端点, 端点]", source)
        a = _wire_endpoint(key, item[0], nodes, set(roles), f"{where}[0]", source)
        b = _wire_endpoint(key, item[1], nodes, set(roles), f"{where}[1]", source)
        if a == b:
            _fail(key, f"{where} 两端相同（{a}）：自环在示意图上没有意义", source)
        wires.append((a, b))

    used = {token for wire in wires for token in wire}
    unused_nodes = [n for n in nodes if n not in used]
    if unused_nodes:
        _fail(key, f"circuit.nodes 里 {unused_nodes} 没有任何连线："
                   "画出来的节点必须真的接上", source)
    unused_parts = [r for r in roles if not any(t.startswith(r + ".") for t in used)]
    if unused_parts:
        _fail(key, f"circuit.parts 里 {unused_parts} 没有任何连线："
                   "示意图上的器件不能悬空", source)

    return Circuit(nodes=nodes, parts=tuple(parts), wires=tuple(wires),
                   note=_str(key, data.get("note", ""), "circuit.note", source,
                             allow_empty=True))


def require_interface(spec: TopologySpec) -> None:
    """注册表级别的接口完整性检查（批 A 第 3 步起）。

    解析层允许这五节缺席（``None`` = unknown，A1 的过渡状态与外部夹具仍可用），
    但**注册表里的类**必须写全：缺一节就不是接口，A4/B1 无从生成。
    这里同时做跨节一致性检查（角色、连线、可绑定性），错误消息要能直接定位。
    """
    key = spec.key
    missing = [name for name in INTERFACE_SECTIONS
               if getattr(spec, name) is None]
    if missing:
        _fail(key, f"声明缺少 {', '.join(missing)}：批 A 第 3 步起接口必须完整"
                   "（A4 用它生成 CLI，B1 用它生成表单）", spec.source)

    roles = set(spec.part_roles)
    circuit_roles = {p.role for p in spec.circuit.parts}
    if circuit_roles != roles:
        extra = sorted(circuit_roles - roles)
        lost = sorted(roles - circuit_roles)
        _fail(key, f"circuit 与 parts 的器件角色不一致（circuit 多 {extra or '无'}，"
                   f"parts 多 {lost or '无'}）：示意图多画或少画都会让人误判",
              spec.source)

    covered = {role for item in spec.inputs for role in item.roles}
    unbound = sorted(roles - covered)
    if unbound:
        _fail(key, f"器件角色 {unbound} 没有对应的输入：谁都不给料号，就没有入口绑它",
              spec.source)

    if set(spec.capabilities or {}) != set(CAPABILITIES):
        _fail(key, f"capabilities 必须写全 {list(CAPABILITIES)}"
                   f"（当前 {sorted(spec.capabilities or {})}）："
                   "缺项与'不支持'在产物里不可区分", spec.source)

    if not spec.outputs:
        _fail(key, "outputs 不能为空：面板中栏要按它画", spec.source)


def parse_spec(key: str, data: Any, source: Path | None = None) -> TopologySpec:
    """把一份已读入的 JSON 转成 :class:`TopologySpec`，不合法即抛错。"""
    if not isinstance(data, dict):
        _fail(key, f"声明必须是 JSON 对象，实际是 {type(data).__name__}", source)

    if "schema" in data and data["schema"] != SCHEMA:
        _fail(key, f"schema 必须是 {SCHEMA!r}，实际 {data['schema']!r}", source)
    if "kind" in data and data["kind"] not in KINDS:
        _fail(key, f"kind 必须是 {list(KINDS)} 之一，实际 {data['kind']!r}", source)

    title = _str(key, data.get("title"), "title", source)
    maturity = data.get("maturity")
    if maturity not in MATURITIES:
        _fail(key, f"maturity 必须是 {list(MATURITIES)} 之一，实际 {maturity!r}", source)

    decl_id = data.get("id", key)
    if not isinstance(decl_id, str) or not decl_id.strip():
        _fail(key, "id 必须是非空字符串", source)

    ports_raw = data.get("ports")
    if not isinstance(ports_raw, list) or not ports_raw:
        _fail(key, "ports 必须是非空数组", source)
    ports = tuple(_parse_port(key, i, item, source)
                  for i, item in enumerate(ports_raw))
    names = [p.name for p in ports]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        _fail(key, f"ports 名字重复：{dupes}", source)

    models_raw = data.get("models", [])
    if not isinstance(models_raw, list):
        _fail(key, "models 必须是数组", source)
    models = tuple(_parse_model(key, i, item, source)
                   for i, item in enumerate(models_raw))
    mnames = [m.name for m in models]
    mdupes = sorted({n for n in mnames if mnames.count(n) > 1})
    if mdupes:
        _fail(key, f"models 名字重复：{mdupes}", source)

    variables = (_parse_variables(key, data["variables"], source)
                 if "variables" in data else {})
    validity = _parse_validity(key, data.get("validity"), source)
    requirements = _mapping(key, data.get("requirements", {}), "requirements", source)
    capabilities = (_parse_capabilities(key, data["capabilities"], source)
                    if "capabilities" in data else None)
    known_issues = (_str_list(key, data["known_issues"], "known_issues", source)
                    if "known_issues" in data else ())

    inputs = _parse_inputs(key, data["inputs"], source) if "inputs" in data else None
    outputs = _parse_outputs(key, data["outputs"], source) if "outputs" in data else None
    parts = _parse_parts(key, data["parts"], source) if "parts" in data else None
    circuit = (_parse_circuit(key, data["circuit"],
                              {p.role for p in parts or ()}, source)
               if "circuit" in data else None)

    maturity_note = data.get("maturity_note", "")
    if not isinstance(maturity_note, str):
        _fail(key, "maturity_note 必须是字符串", source)

    return TopologySpec(
        key=key, decl_id=decl_id, title=title, maturity=maturity,
        maturity_note=maturity_note, ports=ports, variables=variables,
        models=models, validity=validity, requirements=requirements,
        capabilities=capabilities, known_issues=known_issues,
        inputs=inputs, outputs=outputs, parts=parts, circuit=circuit,
        source=source or Path(f"{key}.json"), raw=dict(data),
    )


def load_spec(key: str, data_dir: Path | str | None = None) -> TopologySpec:
    """从 ``data/topologies/<key>.json`` 读一份声明并校验。"""
    if data_dir is None:
        from .registry import DEFAULT_DATA_DIR
        data_dir = DEFAULT_DATA_DIR
    path = Path(data_dir) / f"{key}.json"
    if not path.is_file():
        raise SpecError(key, "声明文件不存在", path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SpecError(key, f"JSON 解析失败：{exc}", path) from exc
    return parse_spec(key, data, path)
