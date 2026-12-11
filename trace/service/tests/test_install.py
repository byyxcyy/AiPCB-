"""v0.16 第 4 步：安装器的机械验收。

12 §2 第 4 步的验收口径逐条落成可跑的检查：
临时 ``HOME`` 下 ``--dry-run`` 零写入；真装只写 skill 目录；重复运行幂等；
不覆盖同名用户 skill；失败只报告不删东西；要确认才落盘；``--uninstall`` 只删自己装的。

每个用例都把 ``HOME`` 指到临时目录——安装器写的是用户目录，测试绝不碰真 home。
``easyeda`` 是有意不注入的：临时 HOME 下探测不到，doctor 走"缺画布"的 warn 分支，
这正好顺带验证安装器**没有**回退到 passwd 里的真实 home。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INSTALL = ROOT / "install.sh"
PS1 = ROOT / "install.ps1"
SKILL = ROOT / "SKILL.md"

POSIX = os.name == "posix" and shutil.which("bash") is not None
MISSING = "还没有安装器（v0.16 第 4 步之前）"


def _tree(root: Path) -> set[str]:
    """目录下所有相对路径（含符号链接本身，不跟进）。"""
    return {str(p.relative_to(root)) for p in root.rglob("*")}


def _run(*args: str, home: Path, stdin: str | None = None,
         cwd: Path | None = None, env_extra: dict | None = None) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items()
           if k not in {"EASYEDA_BIN", "TRACE_PYTHON", "PYTHONPATH"}}
    env.update({"HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"})
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [str(INSTALL), *args], cwd=str(cwd or ROOT), env=env,
        input=stdin, text=True, capture_output=True, timeout=120,
        stdin=None if stdin is not None else subprocess.DEVNULL,
    )


@unittest.skipUnless(POSIX, "安装器是 POSIX shell 脚本（Windows 走 install.ps1）")
class InstallerTest(unittest.TestCase):
    def setUp(self) -> None:
        if not INSTALL.exists():
            self.skipTest(MISSING)
        self.tmp = Path(tempfile.mkdtemp(prefix="trace-install-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        # 两个客户端在，一个不在：探测必须只认存在的那两个。
        (self.home / ".claude").mkdir()
        (self.home / ".codex").mkdir()

    # -- 预览 -------------------------------------------------------------

    def test_dry_run_is_pure_preview(self) -> None:
        before = _tree(self.home)
        r = _run("--dry-run", home=self.home)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertIn("预览", r.stdout)
        self.assertIn("将写入（2 处）", r.stdout)
        self.assertEqual(before, _tree(self.home), "--dry-run 必须零写入")

    def test_dry_run_does_not_prompt(self) -> None:
        # 预览不需要 --yes：它不是写操作，问"确认写入"只会让人以为写了。
        r = _run("--dry-run", home=self.home, stdin="n\n")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertNotIn("确认写入", r.stdout)

    def test_dry_run_predicts_conflict(self) -> None:
        skill = self.home / ".claude" / "skills" / "trace" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("# 用户自己的 trace skill\n", encoding="utf-8")
        before = _tree(self.home)
        r = _run("--dry-run", home=self.home)
        self.assertEqual(2, r.returncode, "预览也要如实报出会失败一处")
        self.assertIn("不覆盖", r.stdout)
        self.assertEqual(before, _tree(self.home))
        self.assertEqual("# 用户自己的 trace skill\n", skill.read_text(encoding="utf-8"))

    # -- 真装 -------------------------------------------------------------

    def test_install_links_skill_and_writes_only_skill_dirs(self) -> None:
        before = _tree(self.home)
        r = _run("--yes", home=self.home)
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        for client in (".claude", ".codex"):
            link = self.home / client / "skills" / "trace" / "SKILL.md"
            self.assertTrue(link.is_symlink(), f"{link} 应该是软链接")
            self.assertEqual(str(SKILL), os.readlink(link))
            self.assertEqual(SKILL.read_text(encoding="utf-8"),
                             link.read_text(encoding="utf-8"))
        created = _tree(self.home) - before
        self.assertEqual({
            ".claude/skills", ".claude/skills/trace", ".claude/skills/trace/SKILL.md",
            ".codex/skills", ".codex/skills/trace", ".codex/skills/trace/SKILL.md",
        }, created, "只许写 skill 目录")

    def test_install_prints_remaining_manual_steps(self) -> None:
        r = _run("--yes", home=self.home)
        self.assertEqual(0, r.returncode, r.stderr)
        for needle in ("EDA Agent Connector", "trace-panel", "允许外部交互",
                       "daemon", "不是一回事", "--uninstall"):
            self.assertIn(needle, r.stdout, f"缺人工步骤说明：{needle}")
        self.assertIn("doctor 退出码", r.stdout, "装完要跑体检并报退出码")

    def test_second_run_is_idempotent(self) -> None:
        first = _run("--yes", home=self.home)
        self.assertEqual(0, first.returncode, first.stderr)
        link = self.home / ".claude" / "skills" / "trace" / "SKILL.md"
        ino = link.lstat().st_ino
        after_first = _tree(self.home)
        second = _run("--yes", home=self.home)
        self.assertEqual(0, second.returncode, second.stderr)
        self.assertIn("已是最新（2 处）", second.stdout)
        self.assertIn("完成：写入 0 处", second.stdout)
        self.assertEqual(ino, link.lstat().st_ino, "幂等：不该重建已有的链接")
        self.assertEqual(after_first, _tree(self.home))

    def test_does_not_overwrite_user_skill(self) -> None:
        user = self.home / ".claude" / "skills" / "trace" / "SKILL.md"
        user.parent.mkdir(parents=True)
        user.write_text("# 用户自己的 trace skill\n", encoding="utf-8")
        r = _run("--yes", home=self.home)
        self.assertEqual(2, r.returncode, "有目标没装成 → 退出码 2，不假装通过")
        self.assertIn("不覆盖", r.stdout)
        self.assertIn("没有删除或覆盖任何别人的文件", r.stdout)
        self.assertEqual("# 用户自己的 trace skill\n", user.read_text(encoding="utf-8"))
        self.assertTrue((self.home / ".codex" / "skills" / "trace" / "SKILL.md").is_symlink(),
                        "一个冲突不该拦住另一个客户端")

    def test_non_interactive_without_yes_writes_nothing(self) -> None:
        before = _tree(self.home)
        r = _run(home=self.home, stdin="")
        self.assertEqual(1, r.returncode, "非交互又不 --yes：不猜，直接不写")
        self.assertIn("不猜你的意思", r.stdout)
        self.assertEqual(before, _tree(self.home))

    # -- 形态与更新 -------------------------------------------------------

    def test_copy_mode_marks_origin_and_is_idempotent(self) -> None:
        r = _run("--copy", "--yes", home=self.home)
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        skill = self.home / ".claude" / "skills" / "trace" / "SKILL.md"
        marker = self.home / ".claude" / "skills" / "trace" / ".trace-origin"
        self.assertFalse(skill.is_symlink(), "--copy 应该复制文件")
        self.assertEqual(SKILL.read_text(encoding="utf-8"), skill.read_text(encoding="utf-8"))
        self.assertEqual(str(ROOT), marker.read_text(encoding="utf-8").splitlines()[0])
        again = _run("--copy", "--yes", home=self.home)
        self.assertEqual(0, again.returncode, again.stderr)
        self.assertIn("已是最新（2 处）", again.stdout)

    def test_link_mode_replaces_our_copy(self) -> None:
        _run("--copy", "--yes", home=self.home)
        r = _run("--yes", home=self.home)
        self.assertEqual(0, r.returncode, r.stderr)
        skill = self.home / ".claude" / "skills" / "trace" / "SKILL.md"
        self.assertTrue(skill.is_symlink(), "换形态只换自己装的那份")
        self.assertFalse((self.home / ".claude" / "skills" / "trace" / ".trace-origin").exists())
        self.assertIn("（更新）", r.stdout)

    def test_relative_and_tilde_skill_dir(self) -> None:
        r = _run("--yes", "--skill-dir", "extra/skills", "--skill-dir", "~/custom/skills",
                 home=self.home, cwd=self.tmp)
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertTrue((self.tmp / "extra" / "skills" / "trace" / "SKILL.md").is_symlink())
        self.assertTrue((self.home / "custom" / "skills" / "trace" / "SKILL.md").is_symlink())

    # -- 回滚 -------------------------------------------------------------

    def test_uninstall_removes_only_ours(self) -> None:
        _run("--yes", home=self.home)
        foreign = self.home / ".claude" / "skills" / "easyeda-agent" / "SKILL.md"
        foreign.parent.mkdir(parents=True)
        foreign.write_text("# 别的 skill\n", encoding="utf-8")
        r = _run("--uninstall", "--yes", home=self.home)
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        for client in (".claude", ".codex"):
            trace = self.home / client / "skills" / "trace"
            self.assertFalse(trace.exists() or trace.is_symlink(), f"{trace} 应被移除")
            self.assertTrue((self.home / client / "skills").is_dir(),
                            "只删自己装的，客户端 skills 目录留着")
        self.assertEqual("# 别的 skill\n", foreign.read_text(encoding="utf-8"))

    def test_uninstall_keeps_user_skill(self) -> None:
        user = self.home / ".claude" / "skills" / "trace" / "SKILL.md"
        user.parent.mkdir(parents=True)
        user.write_text("# 用户自己的\n", encoding="utf-8")
        r = _run("--uninstall", "--yes", home=self.home)
        self.assertEqual(0, r.returncode, r.stdout)
        self.assertIn("保留（不删别人的东西）", r.stdout)
        self.assertEqual("# 用户自己的\n", user.read_text(encoding="utf-8"))

    def test_uninstall_dry_run_writes_nothing(self) -> None:
        _run("--yes", home=self.home)
        before = _tree(self.home)
        r = _run("--uninstall", "--dry-run", home=self.home)
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertIn("将移除 2 处", r.stdout)
        self.assertEqual(before, _tree(self.home))

    # -- 环境门禁 ---------------------------------------------------------

    def test_old_python_is_refused_before_any_write(self) -> None:
        fake = self.tmp / "fake-python3"
        fake.write_text(
            "#!/bin/sh\n"
            'case "$*" in\n'
            '  *"version_info >= (3, 9)"*) exit 1 ;;\n'
            "  *) printf '3.8.0\\n' ;;\n"
            "esac\n",
            encoding="utf-8")
        fake.chmod(0o755)
        before = _tree(self.home)
        r = _run("--yes", "--python", str(fake), home=self.home)
        self.assertEqual(3, r.returncode, r.stdout + r.stderr)
        self.assertIn("3.9+", r.stderr)
        self.assertEqual(before, _tree(self.home))

    def test_no_client_detected(self) -> None:
        empty = self.tmp / "empty-home"
        empty.mkdir()
        r = _run("--yes", home=empty)
        self.assertEqual(2, r.returncode, "没装到任何地方不算成功")
        self.assertIn("没有探测到可安装的客户端", r.stdout)
        self.assertIn("--skill-dir", r.stdout)
        self.assertIn("装完还需人工", r.stdout, "即使没目标也要说清剩下的人工步骤")
        self.assertEqual(set(), _tree(empty))

    def test_unknown_flag_is_a_usage_error(self) -> None:
        r = _run("--nope", home=self.home)
        self.assertEqual(3, r.returncode)
        self.assertIn("未知参数", r.stderr)

    def test_help_lists_flags(self) -> None:
        r = _run("--help", home=self.home)
        self.assertEqual(0, r.returncode)
        for flag in ("--dry-run", "--yes", "--uninstall", "--copy", "--skill-dir", "--python"):
            self.assertIn(flag, r.stdout)

    def test_installer_does_not_touch_repo(self) -> None:
        def repo_files() -> set[str]:
            skip = {".git", "out", "dist", ".tools", ".easyeda"}
            return {str(p.relative_to(ROOT)) for p in ROOT.rglob("*")
                    if not (set(p.relative_to(ROOT).parts) & skip)}
        before = repo_files()
        r = _run("--yes", home=self.home)
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertEqual(before, repo_files(), "安装器不该写仓库（-B 也保证不落 .pyc）")


class WindowsInstallerReviewTest(unittest.TestCase):
    """install.ps1 未在 Windows 实测：只做审阅级静态契约（12 §2 第 5 步的尺子）。"""

    @classmethod
    def setUpClass(cls) -> None:
        if not PS1.exists():
            raise unittest.SkipTest(MISSING)
        cls.text = PS1.read_text(encoding="utf-8")

    def test_header_says_untested_on_windows(self) -> None:
        self.assertIn("未在 Windows 实测", self.text)

    def test_has_same_options(self) -> None:
        for flag in ("$DryRun", "$Yes", "$Uninstall", "$Copy", "$SkillDir", "$Python"):
            self.assertIn(flag, self.text, f"install.ps1 缺参数 {flag}")

    def test_detects_same_clients(self) -> None:
        for client in (".claude", ".codex", ".dsh"):
            self.assertIn(client, self.text)

    def test_ownership_marker(self) -> None:
        self.assertIn(".trace-origin", self.text)

    def test_no_hardcoded_user_paths(self) -> None:
        for bad in ("/home/", "C:\\Users\\", "~/.local/bin"):
            self.assertNotIn(bad, self.text)


class ShellInstallerReviewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if not INSTALL.exists():
            raise unittest.SkipTest(MISSING)
        cls.text = INSTALL.read_text(encoding="utf-8")

    def test_no_hardcoded_user_paths(self) -> None:
        for bad in ("/home/", "C:\\Users\\", "~/.local/bin/easyeda"):
            self.assertNotIn(bad, self.text)

    def test_does_not_guess_home_from_passwd(self) -> None:
        # doctor 的教训：passwd 里的 home 会绕开 HOME；安装器写用户目录，更不能猜。
        for bad in ("getent", "pwd.getpwuid", "/etc/passwd"):
            self.assertNotIn(bad, self.text)
        self.assertIn("${HOME:-}", self.text, "只认 $HOME，不用 passwd 兜底")
        self.assertIn("HOME 未设置", self.text)

    def test_doctor_is_invoked_without_bytecode(self) -> None:
        self.assertIn("-B", self.text)
        self.assertIn("tracelab.cli doctor", self.text)


if __name__ == "__main__":
    unittest.main()
