"""契约层：拓扑 = 声明（数据）+ 模块（代码）。

v0.17 批 A 第 1 步引入结构，第 2 步把调度收口到这里：

- :class:`~tracelab.kernel.spec.TopologySpec`：``data/topologies/<key>.json`` 的类型化视图；
- :class:`~tracelab.kernel.result.Result`：``trace.result/1`` 结果信封，
  ``criteria`` / ``stress`` 每行带 ``formula`` + ``condition``；
- :class:`~tracelab.kernel.registry.Registry`：按 key 发现模块并双向校验声明；
- :class:`~tracelab.kernel.request.Request` / ``Outcome``：统一的 ``solve(Request)``
  入口（A2）——CLI / HTTP / 面板共用一份输入形状，模块里不再各写一套参数解析。

批 A 的验收是四个拓扑的旧输出逐字不变（``tools/snapshot_cli.py``）。
"""

from __future__ import annotations

from .registry import (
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
    KINDS,
    MATURITIES,
    SCHEMA as TOPOLOGY_SCHEMA,
    Model,
    Port,
    SpecError,
    TopologySpec,
    load_spec,
    parse_spec,
)

__all__ = [
    "CAPABILITIES", "DOMAINS", "DEFAULT_DATA_DIR", "DRIVER_ATTRIBUTE",
    "FEASIBILITIES", "KINDS", "LEVELS", "MATURITIES", "RESULT_SCHEMA",
    "STATUSES", "TOPOLOGY_SCHEMA", "Criterion", "LoadedTopology", "Model",
    "Outcome", "Port", "Registry", "Request", "RequestError", "Result",
    "ResultError", "SpecError", "StressRow", "TopologySpec", "UnsupportedFeature",
    "check_keys", "default_registry", "load_registry", "load_spec",
    "margin_frac", "parse_spec", "reset_default_registry", "severity_of",
]
