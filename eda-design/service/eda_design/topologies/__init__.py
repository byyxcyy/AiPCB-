"""拓扑求解器注册表。"""

from __future__ import annotations

from . import divider, rc_lpf

REGISTRY = {
    "rc_lpf": {"module": rc_lpf, "title": "一阶 RC 低通"},
    "divider": {"module": divider, "title": "电阻分压"},
}


def get(name: str):
    if name not in REGISTRY:
        raise KeyError(f"未知拓扑 {name!r}；可用: {', '.join(sorted(REGISTRY))}")
    return REGISTRY[name]["module"]
