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
