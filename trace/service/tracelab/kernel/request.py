"""统一求解入口：``Request``（输入）与 ``Outcome``（旧结果 + 参数出处）。

v0.17 批 A 第 2 步的边界：

- **只收口入口，不改物理**：四个类的方程仍在各自的模块里，``TOPOLOGY.solve()``
  只是把「CLI/HTTP/面板怎么把输入交进来」统一成一份 ``Request``；
- **输入仍是命名字段**：A2 用已有 CLI/HTTP 的字段名承载（``fc`` / ``vin`` / ``part`` …），
  A4 再由声明生成同一套名字；这一层不猜默认值，缺什么由各模块的适配器报错；
- **旧结果原样保留**：``Outcome.result`` 就是以前 ``to_dict()`` 的那份 dict，
  批 A 的验收是「四个拓扑的人类输出与 JSON 逐字不变」，所以这里不做二次加工。

三态语义沿用 A1：能力没声明是 ``None``（unknown），不是 ``False``。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Mapping


class RequestError(ValueError):
    """请求缺字段/字段不合法（调用方应转成 exit 2 或 HTTP 400）。"""


class UnsupportedFeature(ValueError):
    """该类没有这项能力（例如 LDO 没有 AC 网表可对拍）。

    消息是**给人看的**：面板/CLI 直接转述，不显示一个"点了必然报错"的按钮。
    """


@dataclass(frozen=True)
class Request:
    """一次求解请求。

    属性访问同时支持 ``req.fc`` 与 ``req.get("fc")``：前者让旧编排函数
    （原本吃 ``argparse.Namespace``）可以原样复用，后者便于声明化后按名字取值。
    """

    topology: str
    inputs: Mapping[str, Any] = field(default_factory=dict)
    source: str = "cli"

    def __post_init__(self) -> None:
        if not isinstance(self.topology, str) or not self.topology.strip():
            raise RequestError("Request.topology 必须是非空字符串")
        if not isinstance(self.inputs, Mapping):
            raise RequestError("Request.inputs 必须是映射")
        # 只读副本：一次请求的输入在求解过程中不该被悄悄改写。
        object.__setattr__(self, "inputs", MappingProxyType(dict(self.inputs)))

    # ---- 取值 ----
    @property
    def topo(self) -> str:
        """旧编排函数按 ``args.topo`` 读；统一请求也提供同名视图。"""
        return self.topology

    def get(self, name: str, default: Any = None) -> Any:
        return self.inputs.get(name, default)

    def require(self, name: str) -> Any:
        value = self.inputs.get(name)
        if value in (None, ""):
            raise RequestError(f"{self.topology}: 缺输入 {name!r}")
        return value

    def flag(self, name: str) -> bool:
        """开关类输入（``--from-canvas`` 等）。"""
        return bool(self.inputs.get(name, False))

    def __getattr__(self, name: str) -> Any:
        # 只在正常查找失败时调用；``inputs`` 自己不会走到这里。
        try:
            return self.inputs[name]
        except KeyError:
            raise AttributeError(name) from None

    # ---- 构造 ----
    @classmethod
    def from_namespace(cls, ns: Any, source: str = "cli") -> "Request":
        """从 ``argparse.Namespace`` 构造（CLI 与面板共用）。"""
        values = dict(vars(ns))
        topology = values.get("topo") or values.get("topology")
        if not topology:
            raise RequestError("命名空间里没有 topo/topology，无法确定拓扑")
        values.pop("cmd", None)
        values.pop("func", None)
        # 保留 ``topo`` 这个键：旧编排函数按属性读 ``args.topo``，
        # 统一请求也要能原样被它们消费（``req.topo``）。
        values["topo"] = str(topology)
        return cls(str(topology), values, source)

    @classmethod
    def from_mapping(cls, topology: str, payload: Mapping[str, Any],
                     source: str = "http") -> "Request":
        """从 HTTP/面板的 JSON 对象构造（``payload["topo"]`` 也接受）。"""
        values = dict(payload)
        values.pop("topology", None)
        values["topo"] = topology
        return cls(str(topology), values, source)

    def to_dict(self) -> dict:
        """可序列化视图：不回传 ``func`` 之类不可 JSON 的对象。"""
        inputs = {k: v for k, v in self.inputs.items()
                  if isinstance(v, (str, int, float, bool, type(None), list, dict))}
        return {"topology": self.topology, "source": self.source, "inputs": inputs}


@dataclass
class Outcome:
    """统一求解结果：旧结果 dict 原样 + 参数出处（报告用）。"""

    result: dict
    parts: list[dict] = field(default_factory=list)

    def as_tuple(self) -> tuple[dict, list[dict]]:
        """兼容旧编排函数的返回形状。"""
        return self.result, self.parts
