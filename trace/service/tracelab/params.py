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
import math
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


# 容差分布：只接受能说清来源的分布假设。
# - uniform : 规格限内均匀（最保守的上限估计，等同于"只知道限值"）
# - normal  : 以规格限为 Nσ 的截断正态（默认 3σ）；N 与截断必须显式写出
DIST_KINDS = ("uniform", "normal")


def parse_tolerance_dist(raw) -> dict | None:
    """解析 ``tolerance_dist``；缺省返回 None（由调用方决定用什么默认口径）。"""
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = {"kind": raw}
    if not isinstance(raw, dict):
        raise ParamError(f"tolerance_dist 必须是对象，收到 {raw!r}")
    kind = str(raw.get("kind") or "").strip().lower()
    if kind not in DIST_KINDS:
        raise ParamError(f"tolerance_dist.kind 必须是 {DIST_KINDS} 之一，收到 {kind!r}")
    source = str(raw.get("source") or "").strip()
    if not source:
        raise ParamError("tolerance_dist 缺 source（分布是假设，必须写明依据；ADR-018）")
    out = {"kind": kind, "source": source}
    if kind == "normal":
        sigmas = raw.get("sigmas_at_limit", 3.0)
        try:
            sigmas = float(sigmas)
        except (TypeError, ValueError) as exc:
            raise ParamError(f"tolerance_dist.sigmas_at_limit 非数值: {sigmas!r}") from exc
        if sigmas <= 0:
            raise ParamError("tolerance_dist.sigmas_at_limit 必须 > 0")
        out["sigmas_at_limit"] = sigmas
        out["truncate"] = bool(raw.get("truncate", True))
    return out


def _rated_voltage(rec: "ParamRecord") -> float | None:
    """从 conditions.voltage_rating（如 '25V'）取额定电压数值；缺则 None。"""
    text = str((rec.conditions or {}).get("voltage_rating") or "")
    m = re.match(r"\s*([0-9]+(?:\.[0-9]+)?)", text)
    return float(m.group(1)) if m else None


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
    tolerance_dist: dict | None = None
    manufacturer: str | None = None
    conditions: dict = field(default_factory=dict)
    specs: dict = field(default_factory=dict)
    dc_bias: list | None = None
    dc_bias_status: str | None = None
    dc_bias_note: str | None = None
    dc_bias_meta: dict = field(default_factory=dict)
    esr: list | None = None
    esr_status: str | None = None
    esr_note: str | None = None
    esr_meta: dict = field(default_factory=dict)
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
    def distribution(self) -> dict | None:
        """容差分布假设；None = 参数表没给分布（不假装知道）。"""
        return parse_tolerance_dist(self.tolerance_dist)

    @property
    def tolerance_sigma(self) -> float | None:
        """normal 分布下 1σ 的分数；未声明或 uniform 返回 None。"""
        dist = self.distribution
        tol = self.tolerance_frac
        if not dist or dist["kind"] != "normal" or tol is None:
            return None
        return tol / dist["sigmas_at_limit"]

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
    @property
    def has_dc_bias(self) -> bool:
        return bool(self.dc_bias)

    @property
    def dc_bias_range(self) -> tuple[float, float] | None:
        if not self.dc_bias:
            return None
        pts = sorted((float(v), float(r)) for v, r in self.dc_bias)
        return pts[0][0], pts[-1][0]

    def dc_bias_conditions(self) -> str:
        """曲线的测量条件（温度/频率/交流电平），缺一不可比。"""
        meta = self.dc_bias_meta or {}
        c = meta.get("conditions") or {}
        if not c:
            return "条件未知"
        parts = []
        if c.get("temperature_c") is not None:
            parts.append(f"{float(c['temperature_c']):g}℃")
        if c.get("frequency_hz") is not None:
            f = float(c["frequency_hz"])
            if f >= 1e6:
                parts.append(f"{f/1e6:g}MHz")
            elif f >= 1e3:
                parts.append(f"{f/1e3:g}kHz")
            else:
                parts.append(f"{f:g}Hz")
        if c.get("ac_level_vrms") is not None:
            parts.append(f"{float(c['ac_level_vrms']):g}Vrms")
        return " / ".join(parts) if parts else "条件未知"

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

    def dc_bias_assessment(self, voltage: float,
                           temperature_c: float | None = None) -> dict:
        """偏压工作点的完整判定：保持率 + 条件 + 为什么能用/不能用。

        ADR-016 的接入前提是"交代清楚工作点从哪来、温度怎么处理"。
        这里把温度写进判定：曲线只在它的测量温度下成立；给一个不同温度又
        没有 TCC×DC bias 模型时，宁可返回不可评估，也不外推。
        """
        meta = self.dc_bias_meta or {}
        cond = meta.get("conditions") or {}
        curve_temp = cond.get("temperature_c")
        out = {
            "lcsc": self.lcsc,
            "voltage_v": float(voltage),
            "temperature_c": None if temperature_c is None else float(temperature_c),
            "curve_temperature_c": None if curve_temp is None else float(curve_temp),
            "curve_conditions": self.dc_bias_conditions() if self.has_dc_bias else None,
            "source_url": meta.get("source_url"),
            "curve_sha256": meta.get("curve_sha256"),
            "interpolation": "linear" if self.has_dc_bias else None,
            "factor": None,
            "status": "",
            "temperature_ok": None,
        }
        ratio, status = self.dc_bias_factor(voltage)
        if ratio is None:
            out["status"] = status
            return out
        if (temperature_c is not None and curve_temp is not None
                and abs(float(temperature_c) - float(curve_temp)) > 1.0):
            out["status"] = (
                f"温度 {float(temperature_c):g}℃ 与曲线条件 {float(curve_temp):g}℃ 不同；"
                "温度-偏压耦合（TCC×DC bias）未建模，不能外推")
            out["temperature_ok"] = False
            return out
        out["factor"] = ratio
        out["status"] = "ok"
        out["temperature_ok"] = True
        return out

    # ---- ESR(f) 曲线（LDO 稳定性用） ----
    @property
    def has_esr(self) -> bool:
        return bool(self.esr)

    @property
    def esr_range(self) -> tuple[float, float] | None:
        if not self.esr:
            return None
        pts = sorted((float(f), float(r)) for f, r in self.esr)
        return pts[0][0], pts[-1][0]

    def esr_conditions(self) -> str:
        meta = self.esr_meta or {}
        c = meta.get("conditions") or {}
        if not c:
            return "条件未知"
        parts = []
        if c.get("temperature_c") is not None:
            parts.append(f"{float(c['temperature_c']):g}℃")
        if c.get("dc_bias_v") is not None:
            parts.append(f"{float(c['dc_bias_v']):g}Vdc")
        if c.get("ac_level_vrms") is not None:
            parts.append(f"{float(c['ac_level_vrms']):g}Vrms")
        return " / ".join(parts) if parts else "条件未知"

    def esr_at(self, frequency_hz: float) -> tuple[float | None, str]:
        """给定频率返回 ESR(Ω)；缺曲线/超范围返回 None 与原因（不默认外推）。

        插值用对数-对数：ESR 与频率在双对数坐标下近似分段线性，
        比线性插值更接近厂商曲线的形状。
        """
        if self.kind != "capacitor":
            return None, "非电容，无 ESR 语义"
        if not self.esr:
            return None, f"ESR 曲线未采集（{self.esr_status or 'unknown'}）"
        pts = sorted((float(f), float(r)) for f, r in self.esr)
        if frequency_hz <= 0:
            return None, f"频率必须为正（{frequency_hz:g}Hz）"
        if frequency_hz < pts[0][0] or frequency_hz > pts[-1][0]:
            return None, (f"频率 {frequency_hz:g}Hz 超出 ESR 曲线范围 "
                          f"[{pts[0][0]:g}, {pts[-1][0]:g}]Hz")
        for (f0, r0), (f1, r1) in zip(pts, pts[1:]):
            if f0 <= frequency_hz <= f1:
                if f1 == f0:
                    return r0, "ok"
                t = ((math.log(frequency_hz) - math.log(f0))
                     / (math.log(f1) - math.log(f0)))
                return math.exp(math.log(r0) + (math.log(r1) - math.log(r0)) * t), "ok"
        return None, "插值失败"

    def esr_band(self, lo_hz: float, hi_hz: float) -> dict | None:
        """在 [lo, hi] 内找 ESR 最小/最大点（用曲线原始点，不插值找极值）。"""
        if not self.esr:
            return None
        pts = sorted((float(f), float(r)) for f, r in self.esr)
        inside = [(f, r) for f, r in pts if lo_hz <= f <= hi_hz]
        if not inside:
            return None
        fmin, rmin = min(inside, key=lambda p: p[1])
        fmax, rmax = max(inside, key=lambda p: p[1])
        return {"lo_hz": lo_hz, "hi_hz": hi_hz, "n": len(inside),
                "min_ohm": rmin, "min_at_hz": fmin,
                "max_ohm": rmax, "max_at_hz": fmax}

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
            "tolerance_dist": self.distribution,
            "tolerance_sigma": self.tolerance_sigma,
            "conditions": self.conditions,
            "source": self.source,
            "datasheet_url": ds.get("url"),
            "datasheet_pages": ds.get("pages") or [],
            "datasheet_sha256": ds.get("sha256"),
            "verified": self.verified,
            "fetched_at": self.fetched_at,
            "has_dc_bias": self.has_dc_bias,
            "dc_bias_status": self.dc_bias_status,
            "dc_bias_note": self.dc_bias_note,
            "dc_bias_range": self.dc_bias_range,
            "dc_bias_conditions": (self.dc_bias_conditions() if self.has_dc_bias else None),
            "dc_bias_meta": self.dc_bias_meta or None,
            "has_esr": self.has_esr,
            "esr_status": self.esr_status,
            "esr_note": self.esr_note,
            "esr_range": self.esr_range,
            "esr_conditions": (self.esr_conditions() if self.has_esr else None),
            "esr_at_100k_ohm": (self.esr_at(1e5)[0] if self.has_esr else None),
            "esr_meta": self.esr_meta or None,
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
            "esr": self.esr,
            "esr_status": self.esr_status,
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
            if rec.tolerance_dist is not None:
                try:
                    dist = parse_tolerance_dist(rec.tolerance_dist)
                except ParamError as exc:
                    self.errors.append(f"{rec.lcsc}: {exc}")
                    dist = None
                if dist is None:
                    self.errors.append(f"{rec.lcsc}: tolerance_dist 为空")
                elif rec.tolerance is None:
                    self.errors.append(
                        f"{rec.lcsc}: 有 tolerance_dist 但缺 tolerance（分布没有分母）")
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
                self._validate_curve(rec)
            if rec.esr:
                self._validate_esr(rec)

    def _validate_curve(self, rec: ParamRecord) -> None:
        """曲线必须是"可追溯的曲线"：有来源、有条件、坐标自洽。

        ADR-002：宁可标"未采集"，也不接受一条说不清出处的曲线。
        """
        name = rec.lcsc
        try:
            pts = [[float(v), float(r)] for v, r in rec.dc_bias]
        except (TypeError, ValueError):
            self.errors.append(f"{name}: dc_bias 必须是 [[V, ratio], ...]")
            return
        if len(pts) < 2:
            self.errors.append(f"{name}: dc_bias 至少 2 个点（否则等于一个假设）")
        if any(r <= 0 or r > 1.5 for _, r in pts):
            self.errors.append(f"{name}: dc_bias 的保持率必须在 (0, 1.5]")
        xs = [v for v, _ in pts]
        if any(b <= a for a, b in zip(xs, xs[1:])):
            self.errors.append(f"{name}: dc_bias 电压必须严格递增")
        if xs and abs(xs[0]) > 1e-9:
            self.errors.append(f"{name}: dc_bias 必须从 0V 起（首点 {xs[0]:g}V）")
        if pts and pts[0][1] > 1.02:
            self.errors.append(f"{name}: 0V 保持率应≈1.0，收到 {pts[0][1]:g}")
        meta = rec.dc_bias_meta or {}
        if not meta.get("source_url"):
            self.errors.append(f"{name}: 有曲线但缺 dc_bias_meta.source_url（不可追溯，按 ADR-002 拒绝）")
        if not (meta.get("conditions") or {}):
            self.errors.append(f"{name}: 有曲线但缺 dc_bias_meta.conditions（条件不可比）")
        if not meta.get("fetched_at"):
            self.errors.append(f"{name}: 有曲线但缺 dc_bias_meta.fetched_at")
        sha = str(meta.get("curve_sha256") or "")
        if len(sha) != 64:
            self.errors.append(f"{name}: 有曲线但缺 dc_bias_meta.curve_sha256（无法判断数据是否漂移）")

    def _validate_esr(self, rec: ParamRecord) -> None:
        """ESR(f) 曲线：坐标自洽 + 可追溯，且不能拿 DC bias 的曲线冒充。

        与 dc_bias 的区别：ESR 在自谐振点两侧先降后升，**不能**要求单调；
        但必须有来源、有条件、有指纹，否则 LDO 的窗口判定就成了"看起来差不多"。
        """
        name = rec.lcsc
        try:
            pts = [[float(f), float(r)] for f, r in rec.esr]
        except (TypeError, ValueError):
            self.errors.append(f"{name}: esr 必须是 [[Hz, ohm], ...]")
            return
        if len(pts) < 2:
            self.errors.append(f"{name}: esr 至少 2 个点（否则等于一个假设）")
            return
        if any(f <= 0 for f, _ in pts):
            self.errors.append(f"{name}: esr 频率必须为正")
        if any(b <= a for a, b in zip([f for f, _ in pts], [f for f, _ in pts][1:])):
            self.errors.append(f"{name}: esr 频率必须严格递增")
        if any(r <= 0 for _, r in pts):
            self.errors.append(f"{name}: esr 的电阻必须为正")
        if any(r > 1e6 for _, r in pts):
            self.errors.append(f"{name}: esr 出现 >1MΩ 的点，疑似量纲错误（应为 Ω）")
        span = pts[-1][0] / pts[0][0]
        if span < 10:
            self.errors.append(f"{name}: esr 频率跨度只有 {span:.1f}×，不能覆盖 LDO 频段")
        meta = rec.esr_meta or {}
        if not meta.get("source_url"):
            self.errors.append(f"{name}: 有 ESR 曲线但缺 esr_meta.source_url（不可追溯）")
        if not (meta.get("conditions") or {}):
            self.errors.append(f"{name}: 有 ESR 曲线但缺 esr_meta.conditions（条件不可比）")
        if not meta.get("fetched_at"):
            self.errors.append(f"{name}: 有 ESR 曲线但缺 esr_meta.fetched_at")
        sha = str(meta.get("curve_sha256") or "")
        if len(sha) != 64:
            self.errors.append(f"{name}: 有 ESR 曲线但缺 esr_meta.curve_sha256（无法判断漂移）")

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
            "with_dc_bias": sum(1 for r in recs if r.has_dc_bias),
            "with_esr": sum(1 for r in recs if r.has_esr),
            "with_distribution": sum(1 for r in recs if r.distribution),
            "capacitors": sum(1 for r in recs if r.kind == "capacitor"),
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
            if (r.kind in ("resistor", "capacitor") and r.tolerance_frac is not None
                    and not r.distribution):
                warn.append(f"{r.lcsc}: 未声明容差分布，Monte Carlo 用均匀分布"
                            "（仅上限估计；ADR-018）")
            if r.kind == "capacitor" and not r.dc_bias:
                extra = f"；{r.dc_bias_note}" if r.dc_bias_note else ""
                warn.append(f"{r.lcsc}（{r.value}）: 缺偏压曲线，偏压降容未评估{extra}")
            elif r.kind == "capacitor" and r.dc_bias:
                hi = (r.dc_bias_range or (0.0, 0.0))[1]
                rated = _rated_voltage(r)
                if rated is not None and hi + 1e-9 < rated:
                    warn.append(f"{r.lcsc}（{r.value}）: 偏压曲线只到 {hi:g}V，"
                                f"额定 {rated:g}V，以上不可评估")
            if r.kind == "capacitor":
                if not r.esr:
                    extra = f"；{r.esr_note}" if r.esr_note else ""
                    warn.append(f"{r.lcsc}（{r.value}）: 缺 ESR 曲线，LDO 稳定性不可评估{extra}")
                else:
                    rng = r.esr_range or (0.0, 0.0)
                    if rng[0] > 1e5:
                        warn.append(f"{r.lcsc}（{r.value}）: ESR 曲线从 {rng[0]:.3g}Hz 起，"
                                    "100kHz 处的 ESR 不可评估")
        return {
            "ok": not hard,
            "known_threshold": known_threshold,
            "coverage": st,
            "hard": hard,
            "warn": warn,
        }
