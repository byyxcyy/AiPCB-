"""拓扑注册表：按 ``key`` 发现模块，加载声明，双向校验。

v0.17 批 A 的边界：

- **A1 只加结构**；**A2 起调度走这里**：``cli`` / ``server`` / ``panel`` 按 key 取
  ``driver``（模块里的 ``TOPOLOGY`` 适配器），不再写 ``if topo …``（按拓扑名分支）；
- **双向校验**：有模块没声明、有声明没模块，都算漂移，加载即失败——
  这正是方案 §1 说的"JSON 是说明、代码才是事实"的病根；
- **A3 起再加两道**：声明必须写全接口五节（``require_interface``），且
  ``capabilities`` 要与适配器的 ``can_*`` 属性逐项一致（``_validate_capabilities``）；
- 顺序固定（按 key 排序），结果可复现；没有缓存层，4 份小 JSON 直接读。

模块只需要有一个可调用的 ``solve``（物理求解）；统一入口是 ``TOPOLOGY.solve(Request)``。
没有 ``TOPOLOGY`` 的旧式模块仍可加载（A1 的测试与外部夹具），此时
:attr:`LoadedTopology.driver` 为 ``None``——**这不是"不支持"，是"还没接适配器"**。
其余能力（simulate / deck / design / stress）由声明里的 ``capabilities`` 表达，
未声明是 ``None``（unknown），不是 ``False``。
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .spec import CAPABILITIES, SpecError, TopologySpec, load_spec, require_interface

#: ``service/tracelab/kernel/registry.py`` → ``trace/data/topologies``
DEFAULT_DATA_DIR = Path(__file__).resolve().parents[3] / "data" / "topologies"

#: 模块里统一适配器的属性名（``TOPOLOGY.solve(Request) -> Outcome``）
DRIVER_ATTRIBUTE = "TOPOLOGY"

#: capability → 适配器上的布尔属性（批 A 第 3 步）。
#: 声明说"能做"而适配器没有这个方法，或反过来，都是漂移——加载即失败。
CAPABILITY_FLAGS = {
    "simulate": "can_simulate",
    "xcheck": "can_xcheck",
    "deck": "can_deck",
    "canvas_deck": "can_canvas_deck",
    "design": "can_design",
    "layout": "can_layout",
    "stress": "can_stress",
    "suggest": "can_suggest",
}


@dataclass(frozen=True)
class LoadedTopology:
    """一个类：声明（接口）+ 模块（物理）+ 可选适配器（统一入口）。"""

    key: str
    spec: TopologySpec
    module: Any
    registry_title: str = ""
    driver: Any = None

    def supports(self, capability: str) -> bool | None:
        return self.spec.supports(capability)

    @property
    def solve(self):
        """物理求解函数（旧签名，测试与模块内复用）。"""
        return getattr(self.module, "solve")

    def solve_request(self, request):
        """统一入口；没有适配器时给出可读错误，而不是静默走旧路径。"""
        if self.driver is None:
            raise SpecError(self.key, f"模块没有 {DRIVER_ATTRIBUTE} 适配器"
                                      "（A2 要求每个类都提供统一 solve(Request)）")
        return self.driver.solve(request)

    def has(self, capability: str) -> bool:
        """适配器是否真的提供了某项能力（``None``/缺失都算没有）。"""
        return callable(getattr(self.driver, capability, None))


class Registry:
    """不可变注册表：构造时已校验，之后只读。"""

    def __init__(self, entries: dict[str, LoadedTopology], data_dir: Path):
        self._entries = dict(entries)
        self.data_dir = Path(data_dir)

    def keys(self) -> list[str]:
        return sorted(self._entries)

    def all(self) -> list[LoadedTopology]:
        return [self._entries[key] for key in self.keys()]

    def specs(self) -> list[TopologySpec]:
        return [entry.spec for entry in self.all()]

    def get(self, key: str) -> LoadedTopology:
        if key not in self._entries:
            raise KeyError(f"未知拓扑 {key!r}；可用: {', '.join(self.keys())}")
        return self._entries[key]

    def supports(self, key: str, capability: str) -> bool | None:
        return self.get(key).supports(capability)

    def __len__(self) -> int:
        return len(self._entries)

    def __iter__(self):
        return iter(self.all())

    def __contains__(self, key: object) -> bool:
        return key in self._entries

    def __repr__(self) -> str:
        return f"Registry({', '.join(self.keys())})"


def _normalize_modules(modules: Any) -> dict[str, Any]:
    """接受 ``{key: module}``、``{key: {"module": m, "title": t}}`` 或两者的混合。"""
    if modules is None:
        package = importlib.import_module("tracelab.topologies")
        raw = getattr(package, "REGISTRY")
    else:
        raw = modules
    if not isinstance(raw, dict):
        raise TypeError("modules 必须是 {key: module} 或 {key: {module, title}}")
    out: dict[str, Any] = {}
    for key, entry in raw.items():
        if not isinstance(key, str) or not key.strip():
            raise SpecError(repr(key), "注册表的 key 必须是非空字符串")
        module = entry.get("module") if isinstance(entry, dict) else entry
        if module is None:
            raise SpecError(key, "注册表条目没有 module")
        out[key] = module
    return out


def _validate_driver(key: str, module: Any) -> Any:
    """校验模块适配器：key 必须一致，solve 必须可调用。

    没写 ``TOPOLOGY`` 的模块保持可加载（兼容 A1 测试与外部夹具），
    但一旦写了就必须自洽——声明与代码漂移在这里失败，而不是等面板点出错。
    """
    driver = getattr(module, DRIVER_ATTRIBUTE, None)
    if driver is None:
        return None
    declared = getattr(driver, "key", None)
    if declared != key:
        raise SpecError(key, f"{DRIVER_ATTRIBUTE}.key={declared!r} 与模块 key 不一致")
    solve = getattr(driver, "solve", None)
    if not callable(solve):
        raise SpecError(key, f"{DRIVER_ATTRIBUTE} 没有可调用的 solve(Request)")
    return driver


def _validate_capabilities(key: str, spec: TopologySpec, driver: Any) -> None:
    """声明里的能力必须与适配器一致（双向）。

    只在有适配器时做：旧式模块（``driver is None``）保持可加载，
    没有适配器就无从核对，不能猜。
    """
    if driver is None:
        return
    declared = spec.capabilities or {}
    for name in CAPABILITIES:
        if name not in declared:
            raise SpecError(key, f"capabilities.{name} 未声明：批 A 第 3 步起要写全"
                                 f" {list(CAPABILITIES)}（缺项 ≠ 不支持）")
        if name == "solve":
            continue
        flag = CAPABILITY_FLAGS[name]
        actual = bool(getattr(driver, flag, False))
        if declared[name] != actual:
            raise SpecError(
                key, f"capabilities.{name}={declared[name]} 与适配器 "
                     f"{DRIVER_ATTRIBUTE}.{flag}={actual} 不一致："
                     "声明与代码漂移（改一边就得改另一边）")


def load_registry(data_dir: Path | str | None = None, modules: Any = None) -> Registry:
    """加载并校验全部拓扑。

    :param data_dir: 声明目录，默认 ``data/topologies``
    :param modules: 模块注册表；默认 ``tracelab.topologies.REGISTRY``
    :raises SpecError: 声明缺失/非法、接口不完整、能力与适配器不一致、
        模块缺失 ``solve``、声明与模块不对应
    """
    directory = Path(data_dir) if data_dir is not None else DEFAULT_DATA_DIR
    if not directory.is_dir():
        raise SpecError("<registry>", f"声明目录不存在：{directory}", directory)

    module_map = _normalize_modules(modules)
    decl_keys = {p.stem for p in directory.glob("*.json") if p.is_file()}

    missing = sorted(set(module_map) - decl_keys)
    for key in missing:
        raise SpecError(key, f"有模块但没有声明：{directory / (key + '.json')}")

    orphans = sorted(decl_keys - set(module_map))
    for key in orphans:
        raise SpecError(key, "有声明但没有注册的模块（声明与代码漂移）",
                        directory / f"{key}.json")

    entries: dict[str, LoadedTopology] = {}
    for key in sorted(module_map):
        module = module_map[key]
        solve = getattr(module, "solve", None)
        if not callable(solve):
            raise SpecError(key, "模块没有可调用的 solve()")
        spec = load_spec(key, directory)
        require_interface(spec)
        driver = _validate_driver(key, module)
        _validate_capabilities(key, spec, driver)
        entries[key] = LoadedTopology(key=key, spec=spec, module=module,
                                      driver=driver)

    return Registry(entries, directory)


def check_keys(registry: Registry, keys: Iterable[str]) -> list[str]:
    """返回缺失的 key 列表（给测试/诊断用，不抛错）。"""
    return sorted(set(keys) - set(registry.keys()))


_DEFAULT_REGISTRY: Registry | None = None


def default_registry() -> Registry:
    """进程内默认注册表（4 份小 JSON + 模块导入，加载一次即可）。

    注册表构造后只读，所以缓存安全；测试要验证"文件改了会失败"时直接调
    :func:`load_registry`（不带缓存），不要依赖这里的单例。
    """
    global _DEFAULT_REGISTRY
    if _DEFAULT_REGISTRY is None:
        _DEFAULT_REGISTRY = load_registry()
    return _DEFAULT_REGISTRY


def reset_default_registry() -> None:
    """清掉缓存（只给测试用；生产路径不需要）。"""
    global _DEFAULT_REGISTRY
    _DEFAULT_REGISTRY = None
