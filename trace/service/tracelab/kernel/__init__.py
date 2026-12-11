"""契约层：拓扑 = 声明（数据）+ 模块（代码）。

v0.17 批 A 第 1 步只引入结构，不改动任何既有行为：

- :class:`~tracelab.kernel.spec.TopologySpec`：``data/topologies/<key>.json`` 的类型化视图；
- :class:`~tracelab.kernel.result.Result`：``trace.result/1`` 结果信封，
  ``criteria`` / ``stress`` 每行带 ``formula`` + ``condition``；
- :class:`~tracelab.kernel.registry.Registry`：按 key 发现模块并双向校验声明。

A2 才把 ``solve()`` / ``cli`` / ``server`` / ``margins`` 迁到这些结构上；
批 A 的验收是四个拓扑的旧输出逐字不变（``tools/snapshot_cli.py``）。
"""

from __future__ import annotations

from .registry import (
    DEFAULT_DATA_DIR,
    LoadedTopology,
    Registry,
    check_keys,
    load_registry,
)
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
    "CAPABILITIES", "DOMAINS", "DEFAULT_DATA_DIR", "FEASIBILITIES", "KINDS",
    "LEVELS", "MATURITIES", "RESULT_SCHEMA", "STATUSES", "TOPOLOGY_SCHEMA",
    "Criterion", "LoadedTopology", "Model", "Port", "Registry", "Result",
    "ResultError", "SpecError", "StressRow", "TopologySpec", "check_keys",
    "load_registry", "load_spec", "margin_frac", "parse_spec", "severity_of",
]
