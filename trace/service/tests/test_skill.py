"""v0.16 第 3 步：`SKILL.md` 的机械契约。

skill 是 AI 的唯一入口；它一旦写进绝对路径、引用不存在的命令，或长到读不完，
换机器/换版本就失效。这里把 12 §2 第 3 步的验收口径做成可跑的检查：
可移植（无绝对路径）、可执行（命令都在 CLI 里）、够短（≤300 行）、结构齐（§3 大纲）。
"""

from __future__ import annotations

import argparse
import re
import unittest
from pathlib import Path

from tracelab import cli

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / "SKILL.md"

# 计划点名禁止的两类位置（用户 home、系统 bin），再加通用的绝对路径写法。
ABSOLUTE = re.compile(
    r"(?<![\w.-])(?:~[/\\]|/(?:home|Users|usr|opt|tmp|var|etc|root|mnt|media|srv)/"
    r"|[A-Za-z]:[\\/])"
)


def _subcommands(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return dict(action.choices)
    return {}


class SkillContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not SKILL.exists():
            raise unittest.SkipTest(f"没有 {SKILL.name}（v0.16 第 3 步前）")
        cls.text = SKILL.read_text(encoding="utf-8")
        cls.lines = cls.text.splitlines()

    def test_body_length(self) -> None:
        self.assertLessEqual(len(self.lines), 300, "12 §2：skill 正文 ≤300 行")

    def test_frontmatter(self) -> None:
        self.assertTrue(self.text.startswith("---\n"), "缺 YAML frontmatter")
        head = self.text.split("---", 2)[1]
        name = re.search(r"(?m)^name:\s*(\S+)\s*$", head)
        self.assertIsNotNone(name, "frontmatter 缺 name")
        self.assertRegex(name.group(1), r"^[a-z0-9]+(?:-[a-z0-9]+)*$",
                         "skill 名必须是 kebab-case")
        desc = re.search(r"(?m)^description:\s*(\S.+)$", head)
        self.assertIsNotNone(desc, "frontmatter 缺 description")
        self.assertGreater(len(desc.group(1)), 20, "description 要能用于路由")

    def test_no_absolute_paths(self) -> None:
        hits = [(i + 1, line.strip()) for i, line in enumerate(self.lines)
                if ABSOLUTE.search(line)]
        self.assertEqual([], hits, f"skill 里不许出现绝对路径: {hits}")

    def test_install_knowledge_is_a_pointer(self) -> None:
        # ADR-033：安装知识的单一真源是 easyeda-agent 的 environment-setup；
        # skill 只给定位表，不抄安装命令。
        self.assertIn("references/environment-setup.md", self.text)
        self.assertNotIn("curl -", self.text)
        self.assertNotIn("chmod +x", self.text)

    def test_commands_exist(self) -> None:
        parser = cli.build_parser()
        known = set(_subcommands(parser))
        used = set(re.findall(r"\./bin/trace\s+([a-z]+)", self.text))
        self.assertTrue(used, "skill 里至少要能跑一条命令")
        self.assertEqual(set(), used - known, "skill 引用了不存在的子命令")

        params = _subcommands(_subcommands(parser)["params"])
        used_params = set(re.findall(r"\./bin/trace\s+params\s+([a-z]+)", self.text))
        self.assertEqual(set(), used_params - set(params),
                         "skill 引用了不存在的 params 子命令")

    def test_required_sections(self) -> None:
        for needle in ("何时用", "doctor --json", "任务配方", "退出码",
                       "禁忌", "排障", "明确不做"):
            self.assertIn(needle, self.text, f"缺 12 §3 要求的段落: {needle}")


if __name__ == "__main__":
    unittest.main()
