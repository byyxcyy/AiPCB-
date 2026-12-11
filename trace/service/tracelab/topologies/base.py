"""统一适配器基类：四个类只实现自己有的能力，没有的返回 ``None`` / 抛可读错误。

v0.17 批 A 第 2 步：``cli`` / ``server`` / ``panel`` 只认这一组方法名，
不再写 ``if topo …``（按拓扑名分支）。新增一个类 = 新声明 + 新模块 + 一个 ``TOPOLOGY``，
调度与展示层不需要改（G1）。

约定（与 13 §4.2 一致）：

- ``solve`` 必有的；``simulate`` / ``xcheck`` / ``deck`` / ``design`` 是可选的，
  **没有就是没有**（``None`` 或 :class:`UnsupportedFeature`），不显示"点了必然报错"的入口；
- 顶层文本与报告节也从这里出：展示层的通用排版留下，类特有的那几行跟着类走；
- 物理方程不在这里——这里只做输入绑定、调用模块的 ``solve()``、组织输出。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..kernel import Outcome, UnsupportedFeature

#: 跨拓扑的"这个 flag 只属于某几类"检查（与 A2 之前 cli 里的顺序一致）。
OPAMP_NUMERIC_FLAGS = ("opamp_gbw", "opamp_sr", "opamp_iout_ma")


def reject_foreign(req) -> None:
    """不适用却显式给了的 flag 一律报错，不静默忽略（unknown ≠ 0 的另一面）。"""
    from ..params import ParamError
    if any(getattr(req, k, None) is not None for k in OPAMP_NUMERIC_FLAGS) \
            and req.topo != "sallen_key":
        raise ParamError("--opamp-* 只对 sallen_key 有意义：别的拓扑的 requirements 为空")
    if getattr(req, "opamp_part", None) and req.topo != "sallen_key":
        raise ParamError("--opamp-part 只对 sallen_key 有意义：别的拓扑没有运放")
    if req.topo != "sallen_key" and (
            getattr(req, "c1_part", None) or getattr(req, "c2_part", None)):
        raise ParamError("--c1-part/--c2-part 只对 sallen_key 有意义")
    if req.topo != "ldo_stability" and (
            getattr(req, "cin_part", None) or getattr(req, "cbyp_part", None)):
        raise ParamError("--cin-part/--cbyp-part 只对 ldo_stability 有意义"
                         "（输入滤波/旁路电容是 LDO 落图的角色）")
    if req.topo != "ldo_stability" and getattr(req, "en_mode", None) \
            not in (None, ""):
        raise ParamError("--en-mode 只对 ldo_stability 有意义（EN 是 LDO 的使能脚）")


@dataclass
class Simulation:
    """一次扫频 + MC 的产物；排版（CSV/PNG/打印）由调用方统一做。"""

    sweep: object
    mc: dict
    title: str
    header: str
    tolerances: dict = field(default_factory=dict)


class TopologyBase:
    """默认什么都不会；子类按需覆盖。"""

    key = ""
    #: 容差分析涉及的角色（面板/报告用；LDO 没有）
    roles: tuple[str, ...] = ()
    #: 是否支持 simulate / xcheck / deck；与对应方法的实现保持一致
    can_simulate = False
    can_xcheck = False
    can_deck = False
    #: 画布 connectivity → deck（只有 rc_lpf / divider 有映射；与模型 deck 无关）
    can_canvas_deck = False
    #: 批 A 第 3 步：能力必须能被声明核对，所以"能不能"要有显式布尔值，
    #: 不能靠"方法是否存在"猜（基类的 design/xcheck 是抛错的占位实现）。
    can_design = False
    can_layout = False
    can_stress = False
    can_suggest = False

    # ---- 求解（必有）----
    def solve(self, req) -> Outcome:            # pragma: no cover - 子类实现
        raise NotImplementedError(self.key)

    # ---- 人类可读输出 ----
    def infeasible_heading(self) -> str:
        return "✗ 无解"

    def render_solve(self, result: dict, parts: list[dict]) -> None:
        """打印拓扑特有的那几行（通用表头/绑定/警告由 CLI 打）。"""

    def render_simulate_header(self, result: dict) -> None:
        """simulate 的第一行（``拓扑: …``）。"""
        print(f"拓扑: {result['topology']}")

    def render_simulate_tail(self, result: dict) -> None:
        """simulate 的收尾补充（例如运放 requirements）。"""

    # ---- 仿真 / 对拍 ----
    def simulate(self, req, result: dict, parts: list[dict]) -> Simulation | None:
        return None

    def xcheck(self, req, result: dict, parts: list[dict], workdir) -> dict:
        raise UnsupportedFeature(f"{self.key} 没有可对拍的 AC/瞬态网表")

    def xcheck_plot_title(self, result: dict) -> str:
        return f"{self.key}  analytic vs ngspice"

    # ---- 余量榜 ----
    def margins(self, result: dict, mc: dict | None, parts: list[dict],
                bias: dict | None, topo_meta: dict):
        return []

    # ---- 落图 ----
    def design_roles(self, result: dict, parts: list[dict]) -> list[str]:
        from ..design import DesignError
        raise DesignError(f"{self.key} 不支持落图")

    def design(self, result: dict, parts: list[dict]):
        from ..design import DesignError
        raise DesignError(f"{self.key} 不支持落图")

    def deck(self, result: dict):
        """模型 deck（落图/对拍的同源核对）；没有就 None。"""
        return None

    def canvas_analyses(self, result: dict) -> dict:
        """画布 deck 要生成的 analyses 与时序（只有 rc 需要 AC/瞬态）。"""
        return {"analyses": ("op",), "tstop": None, "tstep": None}

    def part_values(self, result: dict) -> list[tuple[str, str, float]]:
        from ..netlist import ConnectivityError
        raise ConnectivityError(f"拓扑 {self.key} 还没有画布网表映射")

    # ---- 报告 ----
    def report_section(self, result: dict) -> list[str] | None:
        """报告里类特有的一节；None = 没有。"""
        return None

    def report_handles_requirements(self) -> bool:
        """该类自己写 requirements（LDO），报告不再用通用的运放表。"""
        return False

    def report_uncovered(self, result: dict) -> list[str] | None:
        """该类自己的"未覆盖项"清单；None = 用报告里的通用清单。"""
        return None
