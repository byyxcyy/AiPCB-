"""芯片库：厂商相关的器件（当前只有运放）。

为什么单独一层（与 ADR-003 一致）：

- 拓扑库是**厂商无关**的（SK 的传递函数不关心运放型号）；
- 但把 SK 落到画布上必须有**具体符号**：5 个引脚、每个脚接哪条网络，
  由厂商符号决定。TLV9061 的 1 脚是 OUT、2 脚是 V−，而有些库里是反的——
  猜错一个脚，图画出来还是"通过 DRC"的。

所以芯片条目必须带：库身份（library/device/symbol uuid）、**引脚角色 → 引脚号**
映射、引脚名、手册/库规格、来源与日期。引脚映射的来源是"在宿主里放一颗再回读"，
不是抄一个常见封装约定（见 07 实施记录 v0.11）。

``requirements`` 的核对直接用手册规格：能算的逐条比，缺项标"未匹配"。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .params import DATA_ROOT

DEFAULT_PATH = DATA_ROOT / "chips" / "opamps.json"

# 单运放符号必须有的 5 个引脚角色；缺一个就无法把 SK 的 6 条网络接对
PIN_ROLES = ("out", "in_plus", "in_minus", "vcc", "gnd")

PIN_ROLE_LABEL = {
    "out": "输出",
    "in_plus": "同相输入",
    "in_minus": "反相输入",
    "vcc": "正电源",
    "gnd": "地/负电源",
}


class ChipError(ValueError):
    """芯片库数据或用法错误（不可静默降级）。"""


@dataclass(frozen=True)
class Chip:
    lcsc: str
    mpn: str
    manufacturer: str
    kind: str
    package: str
    library_uuid: str
    device_uuid: str
    symbol_uuid: str
    pins: dict[str, str]              # 角色 → 引脚号
    pin_names: dict[str, str]         # 引脚号 → 符号里的名字
    specs: dict[str, float]
    conditions: dict = field(default_factory=dict)
    source: str = ""
    datasheet: dict = field(default_factory=dict)
    verified: str = ""
    fetched_at: str = ""

    @property
    def display(self) -> str:
        """画布上的 Value 可能为空（运放的 Value 是 `={Manufacturer Part}`），
        所以人读的名字用 MPN，而不是硬凑一个数值。"""
        return self.mpn

    def pin(self, role: str) -> str:
        try:
            return self.pins[role]
        except KeyError as exc:
            raise ChipError(
                f"{self.lcsc} 的引脚映射缺少 {role}（{PIN_ROLE_LABEL.get(role, role)}）"
            ) from exc

    def to_dict(self) -> dict:
        return {
            "lcsc": self.lcsc, "mpn": self.mpn, "manufacturer": self.manufacturer,
            "kind": self.kind, "package": self.package,
            "libraryUuid": self.library_uuid, "deviceUuid": self.device_uuid,
            "symbolUuid": self.symbol_uuid,
            "pins": dict(self.pins), "pinNames": dict(self.pin_names),
            "specs": dict(self.specs), "conditions": dict(self.conditions),
            "source": self.source, "datasheet": dict(self.datasheet),
            "verified": self.verified, "fetched_at": self.fetched_at,
        }

    def provenance(self) -> dict:
        """给布局/报告用：与参数表 provenance 同形的字段。"""
        return {
            "role": "U", "kind": self.kind, "lcsc": self.lcsc, "mpn": self.mpn,
            "manufacturer": self.manufacturer, "value": self.display,
            "package": self.package,
            "libraryUuid": self.library_uuid, "uuid": self.device_uuid,
            "symbolUuid": self.symbol_uuid,
            "pins": dict(self.pins), "pinNames": dict(self.pin_names),
            "specs": dict(self.specs),
            "source": self.source, "verified": self.verified,
            "fetched_at": self.fetched_at,
            "datasheet_url": self.datasheet.get("url"),
            "datasheet_pages": list(self.datasheet.get("pages") or []),
            "has_dc_bias": False,
        }


def _require_str(data: dict, key: str, where: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ChipError(f"{where} 缺少 {key}（芯片条目必须能追到型号与来源）")
    return value.strip()


def _validate(data: dict, where: str) -> Chip:
    pins = data.get("pins") or {}
    if not isinstance(pins, dict):
        raise ChipError(f"{where} 的 pins 必须是 {{角色: 引脚号}}")
    missing = [r for r in PIN_ROLES if not pins.get(r)]
    if missing:
        raise ChipError(
            f"{where} 的引脚映射缺少角色 {missing}；SK 需要 "
            f"{'、'.join(PIN_ROLES)} 五个脚，缺一个就接不出这 6 条网络")
    nums = [str(pins[r]) for r in PIN_ROLES]
    if len(set(nums)) != len(nums):
        raise ChipError(f"{where} 的引脚映射有重复引脚号 {nums}")

    pin_names = data.get("pin_names") or {}
    unknown = [n for n in nums if str(n) not in pin_names]
    if unknown:
        raise ChipError(
            f"{where} 的 pin_names 没覆盖引脚 {unknown}：回读对账要按引脚号比集合，"
            "名字也要能对得上")

    specs = data.get("specs") or {}
    for key in ("gbw_hz", "sr_v_per_s", "iout_a"):
        v = specs.get(key)
        if not isinstance(v, (int, float)) or v <= 0:
            raise ChipError(
                f"{where} 缺少有效的规格 {key}：requirements 核对不能用猜的数值")

    return Chip(
        lcsc=_require_str(data, "lcsc", where),
        mpn=_require_str(data, "mpn", where),
        manufacturer=_require_str(data, "manufacturer", where),
        kind=_require_str(data, "kind", where),
        package=_require_str(data, "package", where),
        library_uuid=_require_str(data, "libraryUuid", where),
        device_uuid=_require_str(data, "deviceUuid", where),
        symbol_uuid=_require_str(data, "symbolUuid", where),
        pins={r: str(pins[r]) for r in PIN_ROLES},
        pin_names={str(k): str(v) for k, v in pin_names.items()},
        specs={k: float(v) for k, v in specs.items()
               if isinstance(v, (int, float))},
        conditions=dict(data.get("conditions") or {}),
        source=_require_str(data, "source", where),
        datasheet=dict(data.get("datasheet") or {}),
        verified=str(data.get("verified") or ""),
        fetched_at=_require_str(data, "fetched_at", where),
    )


class ChipTable:
    """只读芯片库。缺字段/缺来源直接拒绝加载，不返回半份数据。"""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path or DEFAULT_PATH)
        if not self.path.exists():
            raise ChipError(f"芯片库不存在：{self.path}")
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        chips = raw.get("chips") or []
        self.records: dict[str, Chip] = {}
        for i, data in enumerate(chips):
            chip = _validate(data, f"{self.path.name}[{i}]")
            if chip.lcsc in self.records:
                raise ChipError(f"芯片库里 {chip.lcsc} 重复")
            self.records[chip.lcsc] = chip

    def require(self, lcsc: str) -> Chip:
        chip = self.records.get(lcsc)
        if chip is None:
            raise ChipError(
                f"芯片库里没有 {lcsc}：运放必须先在 data/chips/ 里登记"
                "（库身份 + 引脚映射 + 手册规格），不能拿「差不多」的符号顶替")
        return chip

    def list(self, kind: str | None = None) -> list[Chip]:
        return [c for c in self.records.values() if kind in (None, c.kind)]


# ==========================================================================
# LDO 芯片库（v0.14）
#
# 与运放同一条原则：厂商无关的"稳定性判据"在拓扑里，具体器件的
# 压差/热阻/ESR 窗口必须能在手册里指出页码与条件。
# 与运放的区别：LDO 不需要 5 个引脚的符号（本版不落图），但需要
# **电学 + 热学 + 稳定性** 三组数据；缺哪组就标哪组不可评估。
# ==========================================================================

LDO_PATH = DATA_ROOT / "chips" / "ldos.json"


@dataclass(frozen=True)
class LdoChip:
    lcsc: str
    mpn: str
    manufacturer: str
    package: str
    vout_v: float
    vout_tol_frac: float
    vin_min_v: float
    vin_max_v: float
    iout_max_a: float
    iq_a: float                 # 典型静态电流
    iq_max_a: float             # 最大静态电流（热预算用最坏值）
    dropout_points: tuple[tuple[float, float], ...]   # [(Iout_A, Vdo_V)]，上限值
    dropout_condition: str
    theta_ja_c_per_w: float
    theta_ja_conditions: str
    tj_max_c: float
    tj_min_c: float
    cout_min_uf: float | None
    cout_max_uf: float | None
    cout_effective_min_uf: float | None
    esr_min_ohm: float | None
    esr_max_ohm: float | None
    esr_frequency_hz: float | None
    stability_condition: str
    stability_note: str
    library_uuid: str
    device_uuid: str
    symbol_uuid: str
    source: str
    datasheet: dict = field(default_factory=dict)
    verified: str = ""
    fetched_at: str = ""

    @property
    def esr_window(self) -> tuple[float, float] | None:
        if self.esr_min_ohm is None or self.esr_max_ohm is None:
            return None
        return self.esr_min_ohm, self.esr_max_ohm

    def dropout_at(self, iout_a: float) -> tuple[float | None, str]:
        """按手册点取压差上限：取"不小于 Iout 的最小测试点"，不内插。

        手册只给了 0.8A/1A 这类离散测试点；在内插出一个 0.5A 的压差之前，
        没有数据支持那条曲线。取更大的测试点当上限是保守的，也是可解释的。
        """
        if iout_a <= 0:
            return 0.0, "ok"
        for i, vdo in self.dropout_points:
            if iout_a <= i:
                return vdo, "ok"
        return None, (f"Iout={iout_a:g}A 超过手册最大测试点 "
                      f"{self.dropout_points[-1][0]:g}A，压差不可评估")

    def provenance(self, role: str = "U") -> dict:
        return {
            "role": role, "kind": "ldo", "lcsc": self.lcsc, "mpn": self.mpn,
            "manufacturer": self.manufacturer, "value": self.mpn,
            "package": self.package,
            "libraryUuid": self.library_uuid, "uuid": self.device_uuid,
            "symbolUuid": self.symbol_uuid,
            "source": self.source, "verified": self.verified,
            "fetched_at": self.fetched_at,
            "datasheet_url": self.datasheet.get("url"),
            "datasheet_pages": list(self.datasheet.get("pages") or []),
            "has_dc_bias": False, "has_esr": False,
        }

    def to_dict(self) -> dict:
        d = self.provenance()
        d.update({
            "vout_v": self.vout_v, "vout_tol_frac": self.vout_tol_frac,
            "vin_min_v": self.vin_min_v, "vin_max_v": self.vin_max_v,
            "iout_max_a": self.iout_max_a,
            "iq_a": self.iq_a, "iq_max_a": self.iq_max_a,
            "dropout_points": [list(p) for p in self.dropout_points],
            "dropout_condition": self.dropout_condition,
            "theta_ja_c_per_w": self.theta_ja_c_per_w,
            "theta_ja_conditions": self.theta_ja_conditions,
            "tj_max_c": self.tj_max_c, "tj_min_c": self.tj_min_c,
            "cout_min_uf": self.cout_min_uf, "cout_max_uf": self.cout_max_uf,
            "cout_effective_min_uf": self.cout_effective_min_uf,
            "esr_window_ohm": list(self.esr_window) if self.esr_window else None,
            "esr_frequency_hz": self.esr_frequency_hz,
            "stability_condition": self.stability_condition,
            "stability_note": self.stability_note,
            "datasheet": dict(self.datasheet),
        })
        return d


def _num(data: dict, key: str, where: str, *, positive: bool = True) -> float:
    v = data.get(key)
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        raise ChipError(f"{where} 缺少数值 {key}")
    if positive and v <= 0:
        raise ChipError(f"{where} 的 {key} 必须 > 0（收到 {v!r}）")
    return float(v)


def _opt_num(data: dict, key: str, where: str) -> float | None:
    v = data.get(key)
    if v is None:
        return None
    if not isinstance(v, (int, float)) or isinstance(v, bool) or v <= 0:
        raise ChipError(f"{where} 的 {key} 必须为空或 > 0（收到 {v!r}）")
    return float(v)


def _validate_ldo(data: dict, where: str) -> LdoChip:
    lcsc = _require_str(data, "lcsc", where)
    where = f"{where}({lcsc})"
    points = data.get("dropout_points") or []
    if not isinstance(points, list) or not points:
        raise ChipError(f"{where} 缺少 dropout_points（压差不能猜）")
    pts: list[tuple[float, float]] = []
    for item in points:
        try:
            i, v = float(item[0]), float(item[1])
        except (TypeError, ValueError, IndexError) as exc:
            raise ChipError(f"{where} 的 dropout_points 项非法: {item!r}") from exc
        if i <= 0 or v <= 0:
            raise ChipError(f"{where} 的 dropout_points 必须为正: {item!r}")
        pts.append((i, v))
    if any(b[0] <= a[0] for a, b in zip(pts, pts[1:])):
        raise ChipError(f"{where} 的 dropout_points 必须按电流严格递增")

    tj_max = _num(data, "tj_max_c", where)
    tj_min = _num(data, "tj_min_c", where, positive=False)
    if tj_min >= tj_max:
        raise ChipError(f"{where} 的 tj_min_c 必须小于 tj_max_c")

    esr_min = _opt_num(data, "esr_min_ohm", where)
    esr_max = _opt_num(data, "esr_max_ohm", where)
    if (esr_min is None) != (esr_max is None):
        raise ChipError(f"{where} 的 esr_min_ohm/esr_max_ohm 必须同时给或同时缺")
    if esr_min is not None and esr_min >= esr_max:
        raise ChipError(f"{where} 的 ESR 窗口上下限颠倒（{esr_min} ≥ {esr_max}）")
    if esr_min is not None:
        cond = str(data.get("stability_condition") or "").strip()
        if not cond:
            raise ChipError(f"{where} 有 ESR 窗口但缺 stability_condition（条件不可比）")

    return LdoChip(
        lcsc=lcsc,
        mpn=_require_str(data, "mpn", where),
        manufacturer=_require_str(data, "manufacturer", where),
        package=_require_str(data, "package", where),
        vout_v=_num(data, "vout_v", where),
        vout_tol_frac=_num(data, "vout_tol_frac", where),
        vin_min_v=_num(data, "vin_min_v", where),
        vin_max_v=_num(data, "vin_max_v", where),
        iout_max_a=_num(data, "iout_max_a", where),
        iq_a=_num(data, "iq_a", where),
        iq_max_a=_num(data, "iq_max_a", where),
        dropout_points=tuple(pts),
        dropout_condition=str(data.get("dropout_condition") or "").strip(),
        theta_ja_c_per_w=_num(data, "theta_ja_c_per_w", where),
        theta_ja_conditions=str(data.get("theta_ja_conditions") or "").strip(),
        tj_max_c=tj_max, tj_min_c=tj_min,
        cout_min_uf=_opt_num(data, "cout_min_uf", where),
        cout_max_uf=_opt_num(data, "cout_max_uf", where),
        cout_effective_min_uf=_opt_num(data, "cout_effective_min_uf", where),
        esr_min_ohm=esr_min, esr_max_ohm=esr_max,
        esr_frequency_hz=_opt_num(data, "esr_frequency_hz", where),
        stability_condition=str(data.get("stability_condition") or "").strip(),
        stability_note=str(data.get("stability_note") or "").strip(),
        library_uuid=str(data.get("libraryUuid") or ""),
        device_uuid=str(data.get("deviceUuid") or ""),
        symbol_uuid=str(data.get("symbolUuid") or ""),
        source=_require_str(data, "source", where),
        datasheet=dict(data.get("datasheet") or {}),
        verified=str(data.get("verified") or ""),
        fetched_at=_require_str(data, "fetched_at", where),
    )


class LdoTable:
    """只读 LDO 芯片库。缺页码/条件/来源直接拒绝加载。"""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path or LDO_PATH)
        if not self.path.exists():
            raise ChipError(f"LDO 芯片库不存在：{self.path}")
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.records: dict[str, LdoChip] = {}
        for i, data in enumerate(raw.get("chips") or []):
            chip = _validate_ldo(data, f"{self.path.name}[{i}]")
            if chip.lcsc in self.records:
                raise ChipError(f"LDO 芯片库里 {chip.lcsc} 重复")
            self.records[chip.lcsc] = chip

    def require(self, lcsc: str) -> LdoChip:
        chip = self.records.get(lcsc)
        if chip is None:
            raise ChipError(
                f"LDO 芯片库里没有 {lcsc}：必须先在 data/chips/ldos.json 登记"
                "手册页码、条件与来源，不能拿「差不多」的型号顶替")
        return chip

    def list(self) -> list[LdoChip]:
        return list(self.records.values())
