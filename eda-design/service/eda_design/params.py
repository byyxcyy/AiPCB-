"""参数表：带条件、容差、来源。

规则（与 ADR-002 一致）：
- 缺失即 unknown，绝不默认 0；
- 每个值必须能回答"在什么条件下测得、谁给的、什么时候取的"；
- 跨条件比较必须报错，而不是悄悄给出数字；
- 偏压曲线缺失时返回 None，不得当作 1.0。

`tolerance` 只对"有容差语义"的料（阻容/晶振/磁珠）适用；
LED/二极管/TVS 用极限值（max/typ）而不是 ±%，它们的 tolerance 为 null 属于
"不适用"，不计入容差覆盖率分母（见 `tolerance_applies`）。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import units

DATA_ROOT = Path(__file__).resolve().parents[2] / "data"
DEFAULT_PATH = DATA_ROOT / "params" / "params.json"

# ±1% / ±0.25% / 10% / +/-5% / ±10ppm
_TOL_RE = re.compile(r"^\s*(?:±|\+/-|\+-)?\s*([0-9]+(?:\.[0-9]+)?)\s*(%|ppm)\s*$", re.I)
_VALUE_UNIT_RE = re.compile(r"\s*(ohms?|Ω|F|H|Hz)\s*$", re.I)
_SPEC_KEY = {"resistor": "resistance_ohm", "capacitor": "capacitance_f",
             "crystal": "freq_hz", "ferrite": "impedance_ohm"}
_CONDITION_KEYS = ("package", "dielectric", "voltage_rating")

# 这些器件的"容差"不是 ±% 语义，覆盖率统计时单列
NO_TOLERANCE_KINDS = frozenset({"led", "diode", "tvs"})


class ParamError(ValueError):
    """参数表数据或用法错误（不可静默降级）。"""


def parse_tolerance(text: str | float | int | None) -> float | None:
    """'±10%' → 0.10；None → None（unknown，不是 0）。"""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        v = float(text)
        if not 0 <= v < 1:
            raise ParamError(f"容差应为分数（0..1），收到 {text!r}")
        return v
    m = _TOL_RE.match(str(text))
    if not m:
        raise ParamError(f"无法解析容差: {text!r}（应形如 ±1% 或 ±10ppm）")
    amount, unit = float(m.group(1)), m.group(2).lower()
    return amount / 100.0 if unit == "%" else amount * 1e-6


@dataclass
class ParamRecord:
    lcsc: str
    mpn: str
    kind: str
    value: str | None = None
    tolerance: str | None = None
    manufacturer: str | None = None
    conditions: dict = field(default_factory=dict)
    specs: dict = field(default_factory=dict)
    dc_bias: list | None = None
    dc_bias_status: str | None = None
    source: str | None = None
    datasheet: dict = field(default_factory=dict)
    verified: str | None = None
    fetched_at: str | None = None

    # ---- 基本判定 ----
    @property
    def known(self) -> bool:
        """值与容差都已知，才允许参与容差分析。"""
        return self.value is not None and self.tolerance is not None

    @property
    def tolerance_applies(self) -> bool:
        return self.kind not in NO_TOLERANCE_KINDS

    @property
    def tolerance_frac(self) -> float | None:
        return parse_tolerance(self.tolerance)

    @property
    def has_source(self) -> bool:
        return bool(self.source) and bool(self.fetched_at)

    @property
    def has_datasheet_pages(self) -> bool:
        return bool(self.datasheet.get("pages"))

    @property
    def comparable(self) -> bool:
        """条件缺失 → 不可与他人横比。"""
        return bool(self.conditions)

    # ---- 数值 ----
    def numeric_value(self) -> float:
        """返回基本单位数值（Ω/F/Hz）；字段缺失时报错，不猜。"""
        keys = {"resistor": "resistance_ohm", "capacitor": "capacitance_f",
                "crystal": "freq_hz", "ferrite": "impedance_ohm"}
        key = keys.get(self.kind)
        if key and isinstance(self.specs, dict) and self.specs.get(key) is not None:
            return float(self.specs[key])
        if self.value is None:
            raise ParamError(f"{self.lcsc} 缺 value，不能参与求解")
        text = re.sub(r"\s*(ohms?|Ω|F|H|Hz)\s*$", "", str(self.value), flags=re.I)
        try:
            return units.parse(text)
        except units.UnitError as exc:
            raise ParamError(f"{self.lcsc} 的 value {self.value!r} 无法解析: {exc}") from exc

    # ---- 偏压曲线 ----
    def dc_bias_factor(self, voltage: float) -> tuple[float | None, str]:
        """给定偏压返回容值保持率；缺曲线/超范围返回 None 与原因。"""
        if self.kind != "capacitor":
            return None, "非电容，无偏压曲线语义"
        if not self.dc_bias:
            return None, f"偏压曲线未采集（{self.dc_bias_status or 'unknown'}）"
        pts = sorted((float(v), float(r)) for v, r in self.dc_bias)
        if not pts:
            return None, "偏压曲线为空"
        if voltage < pts[0][0] or voltage > pts[-1][0]:
            return None, (f"偏压 {voltage:g}V 超出曲线范围 "
                          f"[{pts[0][0]:g}, {pts[-1][0]:g}]V")
        if len(pts) == 1:
            return pts[0][1], "ok"
        for (v0, r0), (v1, r1) in zip(pts, pts[1:]):
            if v0 <= voltage <= v1:
                if v1 == v0:
                    return r0, "ok"
                k = (voltage - v0) / (v1 - v0)
                return r0 + (r1 - r0) * k, "ok"
        return None, "插值失败"

    # ---- 溯源 ----
    def provenance(self, role: str | None = None) -> dict:
        ds = self.datasheet or {}
        d = {
            "lcsc": self.lcsc,
            "mpn": self.mpn,
            "manufacturer": self.manufacturer,
            "kind": self.kind,
            "value": self.value,
            "tolerance": self.tolerance,
            "tolerance_frac": self.tolerance_frac,
            "conditions": self.conditions,
            "source": self.source,
            "datasheet_url": ds.get("url"),
            "datasheet_pages": ds.get("pages") or [],
            "datasheet_sha256": ds.get("sha256"),
            "verified": self.verified,
            "fetched_at": self.fetched_at,
            "has_dc_bias": bool(self.dc_bias),
            "dc_bias_status": self.dc_bias_status,
        }
        if role:
            d["role"] = role
        return d

    def to_dict(self) -> dict:
        d = self.provenance()
        d.update({
            "specs": self.specs,
            "dc_bias": self.dc_bias,
            "dc_bias_status": self.dc_bias_status,
            "known": self.known,
            "tolerance_applies": self.tolerance_applies,
        })
        return d


class ParamTable:
    def __init__(self, path: Path | None = None):
        self.path = path or DEFAULT_PATH
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ParamError(f"参数表不存在: {self.path}") from exc
        except json.JSONDecodeError as exc:
            raise ParamError(f"参数表 JSON 解析失败: {exc}") from exc

        self.schema_version = raw.get("schemaVersion", 1)
        self.records: dict[str, ParamRecord] = {}
        self.errors: list[str] = []
        for item in raw.get("parts", []):
            try:
                rec = ParamRecord(**item)
            except TypeError as exc:
                self.errors.append(f"{item.get('lcsc', '?')}: 字段非法（{exc}）")
                continue
            if rec.lcsc in self.records:
                self.errors.append(f"{rec.lcsc}: 重复的 LCSC 编号")
                continue
            self.records[rec.lcsc] = rec
        self._validate()
        if self.errors:
            raise ParamError("参数表校验失败：\n- " + "\n- ".join(self.errors))

    # ---- 校验 ----
    def _validate(self) -> None:
        for rec in self.records.values():
            if not rec.lcsc or not rec.kind or not rec.mpn:
                self.errors.append(f"{rec.lcsc or '?'}: lcsc/mpn/kind 不能为空")
            if not rec.value:
                self.errors.append(f"{rec.lcsc}: 缺 value（不允许参与求解）")
            if rec.tolerance is not None:
                try:
                    parse_tolerance(rec.tolerance)
                except ParamError as exc:
                    self.errors.append(f"{rec.lcsc}: {exc}")
            if not isinstance(rec.conditions, dict):
                self.errors.append(f"{rec.lcsc}: conditions 必须是对象")
            if not isinstance(rec.specs, dict):
                self.errors.append(f"{rec.lcsc}: specs 必须是对象")
            else:
                key = _SPEC_KEY.get(rec.kind)
                spec_val = rec.specs.get(key) if key else None
                if spec_val is not None and rec.value:
                    text = _VALUE_UNIT_RE.sub("", str(rec.value))
                    try:
                        parsed = units.parse(text)
                    except units.UnitError:
                        parsed = None
                    if parsed is not None and abs(parsed - float(spec_val)) > 1e-9 * max(abs(float(spec_val)), 1.0):
                        self.errors.append(
                            f"{rec.lcsc}: value={rec.value!r} 与 specs.{key}={spec_val} 不一致")
            if rec.dc_bias:
                try:
                    pts = [[float(v), float(r)] for v, r in rec.dc_bias]
                except (TypeError, ValueError):
                    self.errors.append(f"{rec.lcsc}: dc_bias 必须是 [[V, ratio], ...]")
                    continue
                if any(r <= 0 for _, r in pts):
                    self.errors.append(f"{rec.lcsc}: dc_bias 的保持率必须为正")

    # ---- 查询 ----
    def get(self, lcsc: str) -> ParamRecord | None:
        return self.records.get(lcsc)

    def require(self, lcsc: str) -> ParamRecord:
        rec = self.get(lcsc)
        if rec is None:
            raise ParamError(f"参数表里没有 {lcsc}；unknown 不等于 0")
        return rec

    def require_known_tolerance(self, lcsc: str) -> tuple[ParamRecord, float]:
        rec = self.require(lcsc)
        frac = rec.tolerance_frac
        if frac is None:
            raise ParamError(
                f"{lcsc}（{rec.mpn}）容差未知，不参与容差分析；"
                f"若确知请显式传 --tol，并在报告中标注来源"
            )
        return rec, frac

    def find(self, kind: str, value: str) -> list[ParamRecord]:
        return [r for r in self.records.values()
                if r.kind == kind and r.value == value]

    def by_kind(self) -> dict[str, list[ParamRecord]]:
        out: dict[str, list[ParamRecord]] = {}
        for r in self.records.values():
            out.setdefault(r.kind, []).append(r)
        return out

    # ---- 跨条件比较 ----
    def assert_comparable(self, a: ParamRecord | str, b: ParamRecord | str) -> None:
        """横比之前先确认"同一件事"：同类、同值、条件齐备。"""
        ra = self.require(a) if isinstance(a, str) else a
        rb = self.require(b) if isinstance(b, str) else b
        if ra.kind != rb.kind:
            raise ParamError(f"{ra.lcsc} 与 {rb.lcsc} 类型不同（{ra.kind}/{rb.kind}），不可横比")
        if not ra.comparable or not rb.comparable:
            raise ParamError(f"{ra.lcsc} 或 {rb.lcsc} 缺 conditions，条件不可比")
        try:
            va, vb = ra.numeric_value(), rb.numeric_value()
        except ParamError:
            va = vb = None
        if va is not None and vb is not None and abs(va - vb) > 0.02 * max(abs(va), abs(vb)):
            raise ParamError(f"{ra.lcsc}({ra.value}) 与 {rb.lcsc}({rb.value}) 值不同，不可横比")
        diffs = [k for k in _CONDITION_KEYS
                 if k in ra.conditions and k in rb.conditions
                 and ra.conditions[k] != rb.conditions[k]]
        if diffs:
            detail = ", ".join(f"{k}: {ra.conditions[k]} vs {rb.conditions[k]}" for k in diffs)
            raise ParamError(f"{ra.lcsc} 与 {rb.lcsc} 条件不同（{detail}），不可横比")

    # ---- 统计 / 审计 ----
    def stats(self) -> dict:
        recs = list(self.records.values())
        known = [r for r in recs if r.known]
        applicable = [r for r in recs if r.tolerance_applies]
        applicable_known = [r for r in applicable if r.known]
        kinds = {}
        for kind, rs in self.by_kind().items():
            kinds[kind] = {"count": len(rs), "known": sum(1 for r in rs if r.known)}
        return {
            "path": str(self.path),
            "schema_version": self.schema_version,
            "count": len(recs),
            "known": len(known),
            "known_pct": (len(known) / len(recs)) if recs else 0.0,
            "tolerance_applicable": len(applicable),
            "applicable_known": len(applicable_known),
            "applicable_known_pct": (len(applicable_known) / len(applicable)) if applicable else 1.0,
            "with_source": sum(1 for r in recs if r.has_source),
            "with_datasheet_pages": sum(1 for r in recs if r.has_datasheet_pages),
            "by_kind": kinds,
        }

    def audit(self, known_threshold: float = 0.80) -> dict:
        """返回结构化的审计结果：hard 必须修，warn 必须显示。"""
        st = self.stats()
        hard: list[str] = []
        warn: list[str] = []

        if st["known_pct"] < known_threshold:
            hard.append(f"已知容差 {st['known']}/{st['count']} = "
                        f"{100*st['known_pct']:.1f}% < {100*known_threshold:.0f}%")

        for r in self.records.values():
            if not r.has_source:
                hard.append(f"{r.lcsc}: 缺 source 或 fetched_at（不可追溯）")
            if not r.comparable:
                warn.append(f"{r.lcsc}: 缺 conditions，跨条件不可比")
            if not r.has_datasheet_pages:
                note = (r.datasheet or {}).get("note") or "无页码"
                warn.append(f"{r.lcsc}: 无手册页码（{note}）")
            if not r.known and r.tolerance_applies:
                warn.append(f"{r.lcsc}: 容差未知，不参与容差分析")
            if (r.kind == "capacitor" and r.tolerance_applies
                    and (r.specs or {}).get("capacitance_f", 0) >= 1e-6
                    and not r.dc_bias):
                warn.append(f"{r.lcsc}（{r.value}）: 缺偏压曲线，偏压降容未评估")
        return {
            "ok": not hard,
            "known_threshold": known_threshold,
            "coverage": st,
            "hard": hard,
            "warn": warn,
        }
