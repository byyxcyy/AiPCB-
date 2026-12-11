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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCHEMA = "trace.topology/1"

#: 成熟度分级（ADR-025）：逐级升，不靠"看起来做完了"跨级。
MATURITIES = ("draft", "analytic", "simulated", "golden", "measured")

#: 声明可出现的 capability。``solve`` 是每个类都必须有的。
CAPABILITIES = ("solve", "stress", "simulate", "deck", "design", "layout", "suggest")

#: ``kind`` 目前只有拓扑；芯片库走 ``data/chips/*.json``，不在这里。
KINDS = ("topology",)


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
    raw: dict = field(default_factory=dict, repr=False, compare=False)

    def supports(self, name: str) -> bool | None:
        """True / False = 声明过；None = 未声明（unknown ≠ False）。"""
        if self.capabilities is None:
            return None
        return self.capabilities.get(name)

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

    maturity_note = data.get("maturity_note", "")
    if not isinstance(maturity_note, str):
        _fail(key, "maturity_note 必须是字符串", source)

    return TopologySpec(
        key=key, decl_id=decl_id, title=title, maturity=maturity,
        maturity_note=maturity_note, ports=ports, variables=variables,
        models=models, validity=validity, requirements=requirements,
        capabilities=capabilities, known_issues=known_issues,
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
