"""芯片库：厂商相关的器件（运放 + LDO）。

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
from .symbols import fingerprint_pairs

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
# 与运放的区别：LDO 的符号脚数不固定（TLV767 7 脚、AMS1117 4 脚），
# 所以引脚归属是"符号上的每一个脚"，不是固定的 5 个角色（ADR-031）；
# 数据侧要 **电学 + 热学 + 稳定性 + 引脚** 四组，缺哪组就标哪组不可评估。
# ==========================================================================

LDO_PATH = DATA_ROOT / "chips" / "ldos.json"

# LDO 符号允许出现引脚角色（ADR-031）。nc 是给"确实不接"的脚留的位置，本版不用：
# 宁可加载失败，也不让一个脚悄悄悬空。
LDO_PIN_ROLES = ("vin", "vout", "gnd", "en", "sns", "ep")

LDO_PIN_ROLE_LABEL = {
    "vin": "输入", "vout": "输出", "gnd": "地", "en": "使能",
    "sns": "取样/反馈", "ep": "散热焊盘",
}


def pin_fingerprint(pins: dict, pin_names: dict) -> str:
    """引脚表指纹：只由"引脚号 + 引脚名"决定，与导出文件的时间戳/client 无关。

    厂商每次导出符号都会换 client id 与 updateTime（实测同一符号两次导出的
    字节不同），所以字节哈希只能当快照；能当"引脚有没有被改"证据的是这个
    规范化指纹。与参数表的 curve_sha256（数据指纹）· sha256_html（页面快照）
    是同一组分工。
    """
    return fingerprint_pairs(
        [(str(n), str(pin_names.get(str(n), "")))
         for nums in pins.values() for n in nums])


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
    #: 手册推荐的输入电容（NOM）。手册只给典型值时它就是"推荐值"，
    #: 不是最小值——低于它只判 warn（影响瞬态/纹波），不影响 ESR 窗口判定。
    cin_uf_nom: float | None
    cin_condition: str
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
    pin_count: int = 0
    pins: dict = field(default_factory=dict)          # 角色 → (引脚号, …)
    pin_names: dict = field(default_factory=dict)     # 引脚号 → 符号里的名字
    required_straps: dict = field(default_factory=dict)   # 手册要求：sns→vout、ep→gnd
    default_straps: dict = field(default_factory=dict)    # 设计默认：en→vin
    pin_source: dict = field(default_factory=dict)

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

    def pin(self, role: str) -> tuple[str, ...]:
        nums = self.pins.get(role)
        if not nums:
            raise ChipError(
                f"{self.lcsc} 的符号没有 {role}（{LDO_PIN_ROLE_LABEL.get(role, role)}）脚")
        return tuple(nums)

    def all_pin_numbers(self) -> tuple[str, ...]:
        return tuple(n for nums in self.pins.values() for n in nums)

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
            "cin_uf_nom": self.cin_uf_nom,
            "cin_condition": self.cin_condition,
            "esr_window_ohm": list(self.esr_window) if self.esr_window else None,
            "esr_frequency_hz": self.esr_frequency_hz,
            "stability_condition": self.stability_condition,
            "stability_note": self.stability_note,
            "datasheet": dict(self.datasheet),
            "pinCount": self.pin_count,
            "pins": {k: list(v) for k, v in self.pins.items()},
            "pinNames": dict(self.pin_names),
            "requiredStraps": dict(self.required_straps),
            "defaultStraps": dict(self.default_straps),
            "pinSource": dict(self.pin_source),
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



def _validate_ldo_pins(data: dict, where: str) -> tuple[int, dict, dict, dict, dict, dict]:
    """符号引脚全归属（ADR-031）：每个脚必须且只能属于一个角色。

    LDO 的失败模式和运放相反：运放是 5 脚、少一个会**接错**；LDO 是 7 脚、
    多一个（EP/第二个 GND），漏掉就是"根本没接"——verify 只报 floatingPins=1，
    对账里才看得出来。所以这里用 pinCount 与脚号并集做机械核对。
    """
    pins = data.get("pins") or {}
    if not isinstance(pins, dict) or not pins:
        raise ChipError(f"{where} 缺少 pins（符号上的每个脚都要有归属，ADR-031）")
    bad = [r for r in pins if r not in LDO_PIN_ROLES]
    if bad:
        raise ChipError(
            f"{where} 的 pins 有未知角色 {bad}；允许 {list(LDO_PIN_ROLES)}"
            "（本版不允许 nc：宁可加载失败，也不让一个脚悄悄悬空）")
    for role in ("vin", "vout", "gnd"):
        if not pins.get(role):
            raise ChipError(
                f"{where} 的引脚映射缺少 {role}（{LDO_PIN_ROLE_LABEL[role]}）")
    seen: dict[str, str] = {}
    normalized: dict[str, tuple[str, ...]] = {}
    for role, nums in pins.items():
        if not isinstance(nums, (list, tuple)) or not nums:
            raise ChipError(f"{where} 的 pins.{role} 必须是非空引脚号列表")
        got: list[str] = []
        for number in nums:
            number = str(number).strip()
            if not number:
                raise ChipError(f"{where} 的 pins.{role} 有空引脚号")
            if number in seen:
                raise ChipError(
                    f"{where} 的引脚 {number} 同时属于 {seen[number]} 与 {role}："
                    "一个脚只能有一个归属")
            seen[number] = role
            got.append(number)
        normalized[role] = tuple(got)

    count = data.get("pinCount")
    if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
        raise ChipError(f"{where} 缺少有效的 pinCount（符号上的脚数）")
    if count != len(seen):
        ordered = sorted(seen, key=lambda n: int(n) if n.isdigit() else 10 ** 9)
        raise ChipError(
            f"{where} 的 pinCount={count}，但 pins 只覆盖 {len(seen)} 个脚 {ordered}："
            "漏了 EP 或第二个地脚——画布上它会悬空，verify 只报 floatingPins=1")

    names = data.get("pin_names") or {}
    if not isinstance(names, dict):
        raise ChipError(f"{where} 的 pin_names 必须是 {{引脚号: 名字}}")
    names = {str(k): str(v) for k, v in names.items()}
    missing = [n for n in seen if not names.get(n, "").strip()]
    if missing:
        raise ChipError(
            f"{where} 的 pin_names 没覆盖引脚 {missing}：回读对账要按脚号 + 名字认脚")

    straps: dict[str, dict] = {}
    for key in ("requiredStraps", "defaultStraps"):
        raw = data.get(key) or {}
        if not isinstance(raw, dict):
            raise ChipError(f"{where} 的 {key} 必须是 {{源角色: 目标角色}}")
        for src, dst in raw.items():
            if src not in normalized:
                raise ChipError(f"{where} 的 {key}.{src} 不是已定义角色")
            if dst not in normalized:
                raise ChipError(
                    f"{where} 的 {key}.{src} → {dst}：目标不是已定义角色")
            if dst == src:
                raise ChipError(f"{where} 的 {key} 把 {src} 绑到自己")
        straps[key] = dict(raw)

    pin_source = data.get("pinSource") or {}
    if not isinstance(pin_source, dict):
        raise ChipError(f"{where} 的 pinSource 必须是对象（记录引脚表从哪来）")
    for key in ("method", "fetchedAt"):
        if not str(pin_source.get(key) or "").strip():
            raise ChipError(f"{where} 的 pinSource 缺少 {key}（引脚表必须可追溯）")
    expected = pin_fingerprint(normalized, names)
    if pin_source.get("pinFingerprint") != expected:
        raise ChipError(
            f"{where} 的 pinSource.pinFingerprint 与 pins/pinNames 不一致："
            f"算出来是 {expected}；引脚表被手改过？用 tools/symbol_pins.py 重新导出")

    return count, normalized, names, straps["requiredStraps"], straps["defaultStraps"], dict(pin_source)


def _validate_ldo(data: dict, where: str) -> LdoChip:
    lcsc = _require_str(data, "lcsc", where)
    where = f"{where}({lcsc})"
    pin_count, pins, pin_names, required, default, pin_source = _validate_ldo_pins(
        data, where)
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

    cin_nom = _opt_num(data, "cin_uf_nom", where)
    cin_cond = str(data.get("cin_condition") or "").strip()
    if cin_nom is not None and not cin_cond:
        raise ChipError(
            f"{where} 有 cin_uf_nom 但缺 cin_condition："
            "没有页码/测试条件的推荐值不可追溯（ADR-015 同一把尺子）")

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
        cin_uf_nom=cin_nom, cin_condition=cin_cond,
        esr_min_ohm=esr_min, esr_max_ohm=esr_max,
        esr_frequency_hz=_opt_num(data, "esr_frequency_hz", where),
        stability_condition=str(data.get("stability_condition") or "").strip(),
        stability_note=str(data.get("stability_note") or "").strip(),
        library_uuid=str(data.get("libraryUuid") or ""),
        device_uuid=str(data.get("deviceUuid") or ""),
        symbol_uuid=_require_str(data, "symbolUuid", where),
        source=_require_str(data, "source", where),
        datasheet=dict(data.get("datasheet") or {}),
        verified=str(data.get("verified") or ""),
        fetched_at=_require_str(data, "fetched_at", where),
        pin_count=pin_count, pins=pins, pin_names=pin_names,
        required_straps=required, default_straps=default, pin_source=pin_source,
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
