"""v0.16 第 7 步：文档收口的机械契约。

文档收口的验收是"新用户照 README 一直走到 `layout --apply`"，但最容易漂移的是
版本数字与发布物名字（v0.16 开步时根 README 还停在 v0.13 / 274 个测试）。
这里只钉四件可机械检查的事：安装节存在且覆盖六件事；两个 `.eext` 有区分；
README 指向的发布物就是当前版本；Windows 的口径仍是"未实测"。

测试总数**不钉**：那是每次发布跟着走的数字，钉死只会逼人改测试而不是改文档。
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

from tracelab import __version__

ROOT = Path(__file__).resolve().parents[2]
README = ROOT / "README.md"
RELEASES = ROOT / "releases"


class ReadmeInstallSectionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.text = README.read_text(encoding="utf-8")

    def test_install_section_lists_all_six_items(self) -> None:
        # 12 §1：四层、六件事。少写一件，用户就不知道这一层存在。
        self.assertIn("## 安装（从零开始", self.text, "README 缺安装节")
        for needle in ("Python ≥3.9", "easyeda", "EDA Agent Connector",
                       "install.sh", "trace-panel-", "fetch_ngspice.sh"):
            self.assertIn(needle, self.text, f"安装节缺一项: {needle}")

    def test_two_eext_are_distinguished(self) -> None:
        # ADR-033：把"画布桥"和"只读面板"当成一个包是首装最常见的误判。
        self.assertIn("两个 `.eext` 不是一回事", self.text)
        self.assertIn("画布桥", self.text)
        self.assertIn("只读浮窗面板", self.text)

    def test_release_artifact_matches_version(self) -> None:
        named = set(re.findall(
            r"releases/trace-panel-([0-9]+\.[0-9]+\.[0-9]+)\.eext", self.text))
        self.assertEqual({__version__}, named,
                         "README 指向的发布物版本与 tracelab.__version__ 不一致")
        self.assertTrue((RELEASES / f"trace-panel-{__version__}.eext").is_file(),
                        f"releases/ 里缺 trace-panel-{__version__}.eext")

    def test_windows_entry_is_still_marked_unverified(self) -> None:
        # 12 §2 第 5 步的尺子：没有机器就不写"已验证"。
        self.assertIn("未在 Windows 实测", self.text)


if __name__ == "__main__":
    unittest.main()
