"""批 A 基线快照的回归测试（v0.17）。

基线文件在 ``service/tests/snapshots/``：每个用例一份 ``.out``（整段输出），
一份 ``index.json``（argv / 退出码 / 输出流 / 环境）。

这里只做三件事：

1. **逐字比对**：4 个拓扑的 solve / simulate / xcheck / layout 计划 / 报告 / 参数表；
2. **覆盖守卫**：拓扑库里的每个类都必须有 solve 基线，防止「加了类忘了钉」；
3. **无孤儿文件**：改名/删用例后留下的基线会被发现，而不是悄悄失效。

重写基线只走 ``python3 tools/snapshot_cli.py --apply``，规则见
``snapshot_cases.py`` 的模块 docstring。
"""

from __future__ import annotations

import unittest

from tracelab import spice
from tracelab.topologies import REGISTRY

try:                      # python3 -m unittest service.tests.test_snapshots
    from . import snapshot_cases as snap
except ImportError:       # python3 -m unittest discover -s service/tests
    import snapshot_cases as snap


class SnapshotCoverageTest(unittest.TestCase):
    def test_every_topology_has_solve_snapshots(self):
        for key in sorted(REGISTRY):
            for suffix in (".text", ".json"):
                name = f"solve.{key}{suffix}"
                with self.subTest(case=name):
                    self.assertIn(name, snap.CASES_BY_NAME)

    def test_index_matches_cases(self):
        index = snap.read_index()
        self.assertEqual(index.get("schema"), snap.INDEX_SCHEMA)
        self.assertEqual(sorted(index.get("cases") or {}),
                         sorted(snap.CASES_BY_NAME))

    def test_no_orphan_snapshot_files(self):
        known = {"index.json"}
        for name, case in snap.CASES_BY_NAME.items():
            known.add(snap.snapshot_path(name).name)
            for artifact in case.get("artifacts") or ():
                known.add(f"{name}.{artifact.rsplit('.', 1)[-1]}")
        actual = {p.name for p in snap.SNAP_DIR.iterdir() if p.is_file()}
        leftovers = sorted(actual - known)
        self.assertEqual(leftovers, [], "多余的快照文件（用例改名或删除后没清理）")


class SnapshotTextTest(unittest.TestCase):
    def test_snapshots_match(self):
        index = snap.read_index().get("cases") or {}
        found = spice.find_ngspice()
        version = spice.version_of(found[0]) if found else None
        problems: list[str] = []
        for name, case in snap.CASES_BY_NAME.items():
            with self.subTest(case=name):
                entry = index.get(name)
                if case.get("requires") == "ngspice":
                    if found is None:
                        self.skipTest("没有 ngspice：xcheck 基线不比对")
                    recorded = (entry or {}).get("env", {}).get("ngspice")
                    if entry is not None and recorded != version:
                        self.skipTest(
                            f"ngspice 版本不同（基线 {recorded} / 本机 {version}）："
                            "换引擎后用 tools/snapshot_cli.py --apply 重生成")
                problems.extend(snap.compare(name, case, entry))
        if problems:
            self.fail("\n".join(problems))


if __name__ == "__main__":
    unittest.main()
