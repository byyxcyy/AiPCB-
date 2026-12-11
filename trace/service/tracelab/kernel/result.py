"""结果信封 ``trace.result/1``：让每一行判据/应力都"可追"。

v0.17 批 A 第 1 步只定义结构与校验，不改任何既有输出：

- ``criteria`` / ``stress`` 每一行必须有 ``formula`` 与 ``condition``；
- 给不出值就 ``status="not_evaluated"`` **并写 ``missing``**，不许省略这一行；
- ``margin_frac`` 只有一种含义（ADR-021，2026-12-11 按其实现口径统一）：
  ``0`` = 恰好压在限值，``1`` = 余量等于限值本身，``<0`` = 已越限；
- 旧键（``result`` / ``sweep`` / ``mc`` / ``margins`` …）由调用方保留，
  本信封只**增量**添加新键（批 A 的验收是旧输出逐字不变）。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any

from .spec import MATURITIES

SCHEMA = "trace.result/1"

FEASIBILITIES = ("ok", "warn", "infeasible")
STATUSES = ("pass", "warn", "fail", "not_evaluated", "not_applicable")
LEVELS = ("hard", "experience", "info")
DOMAINS = ("dc", "ac", "switching")
DIRECTIONS = ("min", "max")


class ResultError(ValueError):
    """结果行不满足信封契约。"""


def margin_frac(actual: float, limit: float, direction: str) -> float:
    """归一化余量，与 ``margins._ratio_margin`` 同一公式（有测试钉住两侧一致）。

    - ``direction="min"``：actual 必须 ≥ limit，返回 ``actual/limit - 1``；
    - ``direction="max"``：actual 必须 ≤ limit，返回 ``1 - actual/limit``；
    - limit == 0 时返回 ``inf``（与旧实现一致，调用方自己决定怎么显示）。
    """
    if direction not in DIRECTIONS:
        raise ValueError(f"direction 必须是 {DIRECTIONS} 之一，实际 {direction!r}")
    if limit == 0:
        return math.inf
    if direction == "min":
        return actual / limit - 1.0
    return 1.0 - actual / limit


def severity_of(margin: float, warn_frac: float = 0.25) -> str:
    """余量分级（与 ``margins._severity`` 一致）：<0 fail，<warn_frac warn。"""
    if margin < 0:
        return "fail"
    if margin < warn_frac:
        return "warn"
    return "ok"


def _require_text(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ResultError(f"{what} 必须是非空字符串")
    return value


@dataclass
class Criterion:
    """一条判据。``status`` 不是 ``pass`` 时必须能回答"为什么"。"""

    id: str
    label: str
    status: str
    level: str = "hard"
    value: float | None = None
    unit: str = ""
    limit: float | None = None
    direction: str | None = None
    margin_frac: float | None = None
    formula: str = ""
    substituted: str = ""
    condition: str = ""
    source: str = ""
    missing: str = ""
    why: str = ""
    warn_frac: float = 0.25

    def __post_init__(self) -> None:
        _require_text(self.id, "criterion.id")
        _require_text(self.label, "criterion.label")
        if self.status not in STATUSES:
            raise ResultError(f"criterion {self.id!r}: status 必须是 {STATUSES} 之一")
        if self.level not in LEVELS:
            raise ResultError(f"criterion {self.id!r}: level 必须是 {LEVELS} 之一")
        _require_text(self.formula, f"criterion {self.id!r}: formula")
        _require_text(self.condition, f"criterion {self.id!r}: condition")
        if self.status == "not_evaluated":
            _require_text(self.missing,
                          f"criterion {self.id!r}: not_evaluated 必须写 missing")
        if self.status == "not_applicable":
            _require_text(self.why,
                          f"criterion {self.id!r}: not_applicable 必须写 why")
        if self.direction is not None and self.direction not in DIRECTIONS:
            raise ResultError(f"criterion {self.id!r}: direction 必须是 {DIRECTIONS}"
                              f" 之一，实际 {self.direction!r}")
        if self.margin_frac is None and self.value is not None \
                and self.limit is not None and self.direction is not None:
            self.margin_frac = margin_frac(self.value, self.limit, self.direction)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "level": self.level,
            "status": self.status,
            "value": self.value,
            "unit": self.unit,
            "limit": self.limit,
            "direction": self.direction,
            "margin_frac": self.margin_frac,
            "warn_frac": self.warn_frac,
            "formula": self.formula,
            "substituted": self.substituted,
            "condition": self.condition,
            "source": self.source,
            "missing": self.missing,
            "why": self.why,
        }


@dataclass
class StressRow:
    """一条工作点/应力读数。``domain`` 决定口径（直流 / 交流 / 开关）。"""

    role: str
    quantity: str
    value: float
    unit: str = ""
    domain: str = "dc"
    condition: str = ""
    formula: str = ""
    substituted: str = ""
    op: str = ""
    rating: float | None = None
    margin_frac: float | None = None

    def __post_init__(self) -> None:
        _require_text(self.role, "stress.role")
        _require_text(self.quantity, "stress.quantity")
        _require_text(self.condition, "stress.condition")
        _require_text(self.formula, "stress.formula")
        if self.domain not in DOMAINS:
            raise ResultError(f"stress {self.role}.{self.quantity}: domain 必须是"
                              f" {DOMAINS} 之一，实际 {self.domain!r}")
        if isinstance(self.value, bool) or not isinstance(self.value, (int, float)):
            raise ResultError(f"stress {self.role}.{self.quantity}: value 必须是数字")
        if self.rating is not None and self.margin_frac is None:
            # 额定值天然是上限；没有额定值就没有余量（只报数值），不编一个。
            self.margin_frac = margin_frac(float(self.value), self.rating, "max")

    def to_dict(self) -> dict:
        return {
            "role": self.role,
            "quantity": self.quantity,
            "value": self.value,
            "unit": self.unit,
            "domain": self.domain,
            "op": self.op,
            "condition": self.condition,
            "formula": self.formula,
            "substituted": self.substituted,
            "rating": self.rating,
            "margin_frac": self.margin_frac,
        }


@dataclass
class Result:
    """``trace.result/1`` 信封。

    只承载"标准答案"；拓扑特有的旧字段仍由调用方原样返回（批 A 不破快照）。
    """

    key: str
    title: str
    maturity: str
    feasibility: str = "ok"
    inputs: dict = field(default_factory=dict)
    parts: list = field(default_factory=list)
    values: dict = field(default_factory=dict)
    criteria: list[Criterion] = field(default_factory=list)
    stress: list[StressRow] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    uncovered: list[str] = field(default_factory=list)
    provenance: list[dict] = field(default_factory=list)

    def __post_init__(self) -> None:
        _require_text(self.key, "result.key")
        _require_text(self.title, "result.title")
        if self.maturity not in MATURITIES:
            raise ResultError(f"result.maturity 不合法：{self.maturity!r}")
        if self.feasibility not in FEASIBILITIES:
            raise ResultError(f"result.feasibility 必须是 {FEASIBILITIES} 之一")
        ids = []
        for row in self.criteria:
            if not isinstance(row, Criterion):
                raise ResultError("criteria 里必须是 Criterion")
            if row.id in ids:
                raise ResultError(f"criterion id 重复：{row.id!r}")
            ids.append(row.id)
        for row in self.stress:
            if not isinstance(row, StressRow):
                raise ResultError("stress 里必须是 StressRow")
        failed = [row.id for row in self.criteria if row.status == "fail"]
        if failed and self.feasibility == "ok":
            raise ResultError(
                f"有 fail 判据 {failed} 时 feasibility 不能是 'ok'"
                "（unknown 与失败都必须显式）")

    def to_dict(self) -> dict:
        return {
            "schema": SCHEMA,
            "topology": {"key": self.key, "title": self.title,
                         "maturity": self.maturity},
            "feasibility": self.feasibility,
            "inputs": self.inputs,
            "parts": self.parts,
            "values": self.values,
            "criteria": [row.to_dict() for row in self.criteria],
            "stress": [row.to_dict() for row in self.stress],
            "warnings": list(self.warnings),
            "uncovered": list(self.uncovered),
            "provenance": list(self.provenance),
        }

    def to_json(self, **kwargs: Any) -> str:
        """确定性 JSON：键顺序由 ``to_dict`` 固定，中文不转义。"""
        kwargs.setdefault("ensure_ascii", False)
        return json.dumps(self.to_dict(), **kwargs)
