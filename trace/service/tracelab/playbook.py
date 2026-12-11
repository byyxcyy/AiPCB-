"""设计网表 → `easyeda sch apply` playbook（落图）。

只生成**声明式**文件，不直接改画布：改画布的唯一入口仍是 ``easyeda`` CLI
（ADR-001）。生成器本身是纯函数，可以在没有 EDA 的机器上跑、可以进单测。

步骤顺序固定，每一段都有存在理由：

1. ``guard-empty`` —— 目标页必须没有已放器件。不在别人的图上叠画，
   也避免同一份 playbook 被跑两遍（重复落图会产生"看起来多了一颗"）。
2. ``place-*`` —— 按位号放器件，坐标由确定性网格算出（可复现，不靠"美观"）。
3. ``net-*`` —— 每个引脚连到它该在的网络：电源/地用 flag，端口用 net_port，
   本地信号用 net_label。**逐引脚**声明，而不是"画一条线连过去"，
   这样网络归属在文件里就是显式的。
4. ``save`` —— 落完必须保存，否则画布与磁盘状态不一致。
5. ``verify-*`` —— 立刻回读，要求「无悬空引脚」且「网络数符合设计」。
   注意：这只是护栏；逐引脚的对账在 ``reconcile`` 里做，两者不互相替代。
"""

from __future__ import annotations

import json

from .design import Design, DesignError, NET_FLAG_KIND

# 落图坐标：确定性 > 好看。改这里等于改所有图的版式，所以要写进文档。
GRID_ORIGIN = (200.0, 300.0)
GRID_DX = 120.0

# 引脚到网络标记的桩线长度。30（工具默认）时标记会压在器件本体上，
# 实测 60 能把 marker-overlap 降到 0；这是版式参数，改了要重跑 sch check。
STUB_OFFSET = 60.0

# 每个拓扑的放置表：role → (x, y, rotation)。
# 用固定坐标而不是自动排布，是因为这一步要"可复现、可对账"，
# 不是要"排得好看"；版式优化交给 easyeda 的 layout-lint/destagger。
LAYOUT: dict[str, dict[str, tuple]] = {
    # R 水平放在 OUT 左侧，C 转 270° 竖在 R 下方：
    # 两颗料的引脚朝向不同，桩线才不会互相压到（marker-overlap）。
    "rc_lpf": {
        "R": (200.0, 300.0, 0.0),
        "C": (200.0, 430.0, 270.0),
    },
    # 分压：R1 横放、R2 竖放在其右端下方，VOUT 节点落在 R1.2/R2.1 之间。
    "divider": {
        "R1": (200.0, 300.0, 0.0),
        "R2": (200.0, 430.0, 270.0),
    },
    # SK：R1/R2 横排，C1/C2 竖排在下方，运放放右侧、其 +IN 朝左对着 N2。
    # 坐标仍是"可复现"，不是"好看"；标记重叠用 sch check / destagger 另修。
    "sallen_key": {
        "R1": (200.0, 300.0, 0.0),
        "R2": (360.0, 300.0, 0.0),
        "C1": (280.0, 430.0, 270.0),
        "C2": (440.0, 430.0, 270.0),
        # TLV9061 的符号：OUT/V-/IN+ 在左，IN-/V+ 在右。不镜像时 IN+ 朝左，
        # 正好对着 R6/C5 的 N2；OUT 也在左，就近回接 C4。
        "U": (600.0, 330.0, 0.0),
    },
    # LDO：TLV767 的符号 OUT/GND/SNS 在**左**、EN/GND/IN/EP 在**右**，
    # 与"左进右出"的直觉相反。所以**不镜像**：COUT 放左侧接 OUT，
    # CIN 放右侧接 IN——先按符号原样摆，压标再调（镜像会翻转引脚方位，v0.11 踩过）。
    #
    # v0.17 欠账批（2026-12-11）：13 个标记原来挤在 U 边上（10 处 marker-overlap），
    # 只靠 destagger 收敛到 4–5 处就卡住——算法会把旗子挪到"不压导线"的空位，
    # 而电容的旗子正好占住了那些空位。这里把两颗水平放置的电容抬到 U 的上方
    # （y=200），让 U 左右两侧只剩自己的旗子；CBYP 竖放在 U 下方（y=470）。
    # 坐标仍是"可复现、可对账"，不是自动排版。
    "ldo_stability": {
        "CIN": (760.0, 600.0, 0.0),
        "COUT": (300.0, 600.0, 0.0),
        "U": (520.0, 330.0, 0.0),
        "CBYP": (520.0, 470.0, 270.0),
    },
}


def layout_xy(index: int, *, origin: tuple[float, float] = GRID_ORIGIN,
              dx: float = GRID_DX) -> tuple[float, float]:
    """兜底网格：拓扑没给放置表时用，保证任何设计都有确定坐标。"""
    x0, y0 = origin
    return (x0 + dx * index, y0)


def position(topology: str, role: str, index: int, *,
             origin: tuple[float, float] = GRID_ORIGIN,
             dx: float = GRID_DX) -> tuple[float, float, float, bool]:
    table = LAYOUT.get(topology) or {}
    if role in table:
        v = table[role]
        return (v[0], v[1], v[2], bool(v[3]) if len(v) > 3 else False)
    x, y = layout_xy(index, origin=origin, dx=dx)
    return (x, y, 0.0, False)


def build(design: Design, page_uuid: str, *, name: str | None = None,
          origin: tuple[float, float] = GRID_ORIGIN,
          dx: float = GRID_DX) -> dict:
    """把设计网表编译成 version 1 playbook。"""
    parts = design.assert_placeable()

    steps: list[dict] = [{
        "id": "guard-empty",
        "action": "schematic.components.list",
        "payload": {},
        "assert": {"$.count": "<=1"},
    }]

    for i, p in enumerate(parts):
        x, y, rot, mirror = position(design.topology, p.role, i,
                                     origin=origin, dx=dx)
        flags = {
            "lib": p.lib_uuid,
            "uuid": p.device_uuid,
            "x": x,
            "y": y,
            "designator": p.ref,
        }
        if rot:
            flags["rotation"] = rot
        if mirror:
            flags["mirror"] = True
        steps.append({"id": f"place-{p.ref}", "run": "sch place", "flags": flags})

    for net in design.nets:
        kind = NET_FLAG_KIND.get(net.kind)
        if kind is None:
            raise DesignError(f"网络 {net.name} 的类型 {net.kind} 没有对应的连接器 flag")
        for pinref in net.pins:
            ref, _, pin = pinref.partition(".")
            steps.append({
                "id": f"net-{ref}-{pin}",
                "run": "sch connect",
                "flags": {"pin": f"{ref}:{pin}", "kind": kind, "net": net.name,
                          "offset": STUB_OFFSET},
            })

    steps.append({
        "id": "save",
        "action": "schematic.save",
        "payload": {},
        "assert": {"$.saved": "true"},
    })
    steps.append({
        "id": "verify-landed",
        "run": "sch read",
        "flags": {"no-check": True},
        "assert": {
            "$.floatingPins": "len==0",
            "$.nets": f"len=={len(design.nets)}",
            "$.netlistAvailable": "true",
        },
    })

    return {
        "version": 1,
        "meta": {
            "name": name or f"trace {design.topology} 落图",
            "doc": page_uuid,
        },
        "defaults": {"timeoutSec": 90, "retry": 0, "continueOnError": False},
        "steps": steps,
    }


def write(playbook: dict, path: str) -> str:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(playbook, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    return path


def summary(playbook: dict) -> dict:
    """给 CLI/报告用的摘要：各类步数，不含执行结果。"""
    kinds = {"guard": 0, "place": 0, "connect": 0, "save": 0, "verify": 0}
    for s in playbook.get("steps") or []:
        sid = s.get("id", "")
        if sid.startswith("guard"):
            kinds["guard"] += 1
        elif sid.startswith("place"):
            kinds["place"] += 1
        elif sid.startswith("net-"):
            kinds["connect"] += 1
        elif sid == "save":
            kinds["save"] += 1
        elif sid.startswith("verify"):
            kinds["verify"] += 1
    return {"steps": len(playbook.get("steps") or []), **kinds}
