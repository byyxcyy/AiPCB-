"""契约层：拓扑 = 声明（数据）+ 模块（代码）。

v0.17 批 A 第 1 步引入结构，第 2 步把调度收口到这里，第 3 步补齐声明接口：

- :class:`~tracelab.kernel.spec.TopologySpec`：``data/topologies/<key>.json`` 的类型化视图；
  A3 起还带 ``inputs`` / ``outputs`` / ``parts`` / ``circuit``——CLI（A4）与面板（B1）
  从同一份声明长出来，不再各写一套；
- :class:`~tracelab.kernel.result.Result`：``trace.result/1`` 结果信封，
  ``criteria`` / ``stress`` 每行带 ``formula`` + ``condition``；
- :class:`~tracelab.kernel.registry.Registry`：按 key 发现模块并双向校验声明
  （含 ``capabilities`` ↔ 适配器 ``can_*`` 的逐项核对）；
- :class:`~tracelab.kernel.request.Request` / ``Outcome``：统一的 ``solve(Request)``
  入口（A2）——CLI / HTTP / 面板共用一份输入形状，模块里不再各写一套参数解析。

批 A 的验收是四个拓扑的旧输出逐字不变（``tools/snapshot_cli.py``）。
"""

from __future__ import annotations

from .registry import (
    CAPABILITY_FLAGS,
    DEFAULT_DATA_DIR,
    DRIVER_ATTRIBUTE,
    LoadedTopology,
    Registry,
    check_keys,
    default_registry,
    load_registry,
    reset_default_registry,
)
from .request import Outcome, Request, RequestError, UnsupportedFeature
from .result import (
    DOMAINS,
    FEASIBILITIES,
    LEVELS,
    SCHEMA as RESULT_SCHEMA,
    STATUSES,
    Criterion,
    Result,
    ResultError,
    StressRow,
    margin_frac,
    severity_of,
)
from .spec import (
    CAPABILITIES,
    CIRCUIT_TYPES,
    INPUT_GROUPS,
    INPUT_TYPES,
    INTERFACE_SECTIONS,
    KINDS,
    MATURITIES,
    PART_KINDS,
    SCHEMA as TOPOLOGY_SCHEMA,
    VISUAL_KINDS,
    Circuit,
    CircuitPart,
    Input,
    Model,
    Output,
    PartDecl,
    Port,
    SpecError,
    TopologySpec,
    load_spec,
    parse_spec,
    require_interface,
)

__all__ = [
    "CAPABILITIES", "CAPABILITY_FLAGS", "CIRCUIT_TYPES", "DOMAINS",
    "DEFAULT_DATA_DIR", "DRIVER_ATTRIBUTE", "FEASIBILITIES", "INPUT_GROUPS",
    "INPUT_TYPES", "INTERFACE_SECTIONS", "KINDS", "LEVELS", "MATURITIES",
    "PART_KINDS", "RESULT_SCHEMA", "STATUSES", "TOPOLOGY_SCHEMA", "VISUAL_KINDS",
    "Circuit", "CircuitPart", "Criterion", "Input", "LoadedTopology", "Model",
    "Outcome", "Output", "PartDecl", "Port", "Registry", "Request", "RequestError",
    "Result", "ResultError", "SpecError", "StressRow", "TopologySpec",
    "UnsupportedFeature", "check_keys", "default_registry", "load_registry",
    "load_spec", "margin_frac", "parse_spec", "require_interface",
    "reset_default_registry", "severity_of",
]
