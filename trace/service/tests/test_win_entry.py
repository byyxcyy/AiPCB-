"""v0.16 第 5 步：Windows 入口的机械验收。

12 §2 第 5 步的尺子：本机没有 Windows，只做**审阅级**验收——能机械检查的全部
钉住，验不了的（真机行为）在文档与这里都写明"未在 Windows 实测"，不写成"已验证"。

三块：

1. `bin/trace.cmd` 的字节与契约：CRLF、纯 ASCII（防 cmd.exe 代码页乱码）、
   `%~dp0` 解析仓库根、`%*` 转发参数、退出码原样返回、失败一律 exit 3。
2. 平台差异层 `tracelab.exe`：PATHEXT 展开（`easyeda` → `easyeda.cmd`）与
   `.cmd`/`.bat` 走 `cmd /c`——这两件在 Linux 上是空操作，在 Windows 上不做就是
   "装了却报未安装 / 找到了却跑不起来"。
3. 文档里写的兜底入口（`python -m tracelab.cli`）与 `bin/trace.cmd` 同源：
   同一份 `tracelab.cli`，在这里能真跑（真机行为仍待实测）。
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from functools import partial
from pathlib import Path
from unittest import mock

from tracelab import __version__, canvas, exe, spice

ROOT = Path(__file__).resolve().parents[2]
CMD = ROOT / "bin" / "trace.cmd"
POSIX_LAUNCHER = ROOT / "bin" / "trace"
SKILL = ROOT / "SKILL.md"
PS1 = ROOT / "install.ps1"

ABS_WINDOWS = re.compile(r"(?i)[a-z]:\\(?:users|program files|windows)\b")
ABS_POSIX = re.compile(r"(?<![\w.-])/(?:home|Users|usr|opt|tmp|var|etc)/")


class LauncherFileTest(unittest.TestCase):
    """`bin/trace.cmd` 是 Windows 上的唯一短入口，它的字节本身就是契约。"""

    @classmethod
    def setUpClass(cls) -> None:
        if not CMD.exists():
            raise unittest.SkipTest(f"没有 {CMD.name}（v0.16 第 5 步前）")
        cls.raw = CMD.read_bytes()
        cls.text = cls.raw.decode("ascii")          # 非 ASCII 会在这里就失败

    def test_crlf_only(self) -> None:
        # cmd.exe 能读 LF，但 `goto` 标签与行尾注释在 LF 下行为不稳；一次写对。
        self.assertNotIn(b"\n", self.raw.replace(b"\r\n", b""),
                         "批处理必须是 CRLF（出现裸 LF）")

    def test_ascii_only(self) -> None:
        self.assertTrue(all(b < 128 for b in self.raw),
                        "cmd.exe 按控制台代码页解码批处理：非 ASCII 会变乱码")

    def test_first_line_disables_echo(self) -> None:
        self.assertEqual("@echo off", self.text.splitlines()[0])

    def test_resolves_repo_relative_to_the_script(self) -> None:
        self.assertIn('set "ROOT=%~dp0.."', self.text, "不许按 cwd 猜仓库")
        self.assertIn('set "SERVICE=%ROOT%\\service"', self.text)
        self.assertIn("for %%I in", self.text, "要把 .. 规整成全路径再进 PYTHONPATH")

    def test_same_module_as_posix_launcher(self) -> None:
        self.assertIn("-m tracelab.cli", self.text)
        self.assertIn("tracelab.cli", POSIX_LAUNCHER.read_text(encoding="utf-8"))
        self.assertIn("PYTHONPATH", self.text)

    def test_forwards_arguments_and_exit_code(self) -> None:
        self.assertIn("tracelab.cli %*", self.text, "参数要原样转发（含引号与空格）")
        self.assertIn("set \"RC=%ERRORLEVEL%\"", self.text)
        self.assertIn("endlocal & exit /b %RC%", self.text,
                      "退出码 0/2/3 是 CLI 契约，不能在这里吞掉")

    def test_utf8_mode_for_redirected_output(self) -> None:
        # 报告里有 ✓/✗ 这类非 GBK 字符：重定向到文件时 cp936 会 UnicodeEncodeError。
        self.assertIn('set "PYTHONUTF8=1"', self.text)

    def test_python_candidates_in_documented_order(self) -> None:
        order = ['if defined TRACE_PYTHON goto :try_env',
                 'py -3 -c "%GATE%"',
                 'python -c "%GATE%"',
                 'python3 -c "%GATE%"']
        positions = [self.text.find(needle) for needle in order]
        self.assertTrue(all(p >= 0 for p in positions), positions)
        self.assertEqual(sorted(positions), positions,
                         "探测顺序：TRACE_PYTHON → py -3 → python → python3")

    def test_version_gate_is_executed_not_parsed(self) -> None:
        self.assertIn("sys.version_info >= (3, 9)", self.text)
        self.assertNotRegex(self.text, r"for /f .*python --version",
                            "解析版本串会被 Store 别名之类的桩绕过；要真跑一次")

    def test_every_exit_is_zero_or_three(self) -> None:
        codes = re.findall(r"exit /b (\S+)", self.text)
        self.assertTrue(codes)
        self.assertEqual({"3", "%RC%"}, set(codes),
                         "环境问题 = 3（工具不可用），CLI 的退出码原样透传")

    def test_no_absolute_paths(self) -> None:
        for pattern in (ABS_WINDOWS, ABS_POSIX):
            self.assertIsNone(pattern.search(self.text), "入口不许写死机器上的路径")

    def test_gitattributes_forces_crlf(self) -> None:
        # autocrlf 或编辑器可能把 .cmd 改成 LF；行尾在仓库层钉死，不靠自觉。
        attrs = ROOT.parent / ".gitattributes"
        if not attrs.exists():
            self.skipTest("没有 .gitattributes")
        self.assertRegex(attrs.read_text(encoding="utf-8"),
                         r"(?m)^\*\.cmd\s+text\s+eol=crlf$")

    def test_says_untested(self) -> None:
        self.assertIn("NOT VERIFIED", self.text)
        self.assertIn("review-level", self.text)


class ExeVariantsTest(unittest.TestCase):
    """PATHEXT 展开：Windows 上 `easyeda` 常是 `easyeda.cmd`，`is_file()` 不会替你补。"""

    def test_posix_never_expands(self) -> None:
        self.assertEqual([Path("easyeda")], exe.variants("easyeda", windows=False))

    def test_windows_expands_in_pathext_order(self) -> None:
        got = exe.variants("easyeda", windows=True, pathext=".COM;.EXE;.BAT;.CMD")
        self.assertEqual([Path("easyeda"), Path("easyeda.COM"), Path("easyeda.EXE"),
                          Path("easyeda.BAT"), Path("easyeda.CMD")], got)

    def test_existing_extension_is_left_alone(self) -> None:
        self.assertEqual([Path("easyeda.cmd")],
                         exe.variants("easyeda.cmd", windows=True, pathext=".EXE"))

    def test_empty_entries_and_missing_dots_tolerated(self) -> None:
        got = exe.variants("easyeda", windows=True, pathext=";CMD;;.EXE;")
        self.assertEqual([Path("easyeda"), Path("easyeda.CMD"), Path("easyeda.EXE")], got)

    def test_resolve_easyeda_uses_variants(self) -> None:
        # 在 Linux 上把 variants 钉成 Windows 语义：验证 resolve 的候选循环会补扩展名。
        with tempfile.TemporaryDirectory() as d:
            cmd = Path(d) / "easyeda.cmd"
            cmd.write_text("@echo off\n", encoding="utf-8")
            cmd.chmod(0o755)          # POSIX 上 X_OK 才为真；Windows 只看存在
            win_variants = partial(exe.variants, windows=True, pathext=".cmd")
            with mock.patch.dict(os.environ, {"EASYEDA_BIN": ""}), \
                    mock.patch.object(canvas.shutil, "which", lambda _: None), \
                    mock.patch.object(canvas, "_exe_variants", win_variants), \
                    mock.patch.object(canvas, "_candidates",
                                      lambda: [(Path(d) / "easyeda", "~/.local/bin")]):
                self.assertEqual((str(cmd), "~/.local/bin"), canvas.resolve_easyeda())

    def test_explicit_easyeda_bin_may_omit_extension(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            cmd = Path(d) / "easyeda.cmd"
            cmd.write_text("@echo off\n", encoding="utf-8")
            cmd.chmod(0o755)          # POSIX 上 X_OK 才为真；Windows 只看存在
            win_variants = partial(exe.variants, windows=True, pathext=".cmd")
            with mock.patch.dict(os.environ, {"EASYEDA_BIN": str(Path(d) / "easyeda")}), \
                    mock.patch.object(canvas, "_exe_variants", win_variants):
                self.assertEqual((str(cmd), "环境变量 EASYEDA_BIN"),
                                 canvas.resolve_easyeda())


class ArgvTest(unittest.TestCase):
    """`.cmd`/`.bat` 不能直接 CreateProcess（WinError 193），要经 cmd /c。"""

    def test_windows_batch_is_wrapped(self) -> None:
        self.assertEqual(["cmd", "/c", r"C:\tools\easyeda.cmd", "sch", "read"],
                         exe.argv(r"C:\tools\easyeda.cmd", ["sch", "read"], windows=True))

    def test_case_insensitive_suffix(self) -> None:
        self.assertEqual(["cmd", "/c", r"C:\tools\EASYEDA.CMD", "x"],
                         exe.argv(r"C:\tools\EASYEDA.CMD", ["x"], windows=True))

    def test_exe_is_not_wrapped(self) -> None:
        self.assertEqual([r"C:\tools\easyeda.exe", "sch", "read"],
                         exe.argv(r"C:\tools\easyeda.exe", ["sch", "read"], windows=True))

    def test_posix_is_not_wrapped(self) -> None:
        self.assertEqual(["/usr/bin/easyeda", "sch", "read"],
                         exe.argv("/usr/bin/easyeda", ["sch", "read"], windows=False))
        # 名字里带 .bat 的 POSIX 文件也不该被套 cmd /c
        self.assertEqual(["./x.bat"], exe.argv("./x.bat", [], windows=False))

    def test_args_are_stringified_in_order(self) -> None:
        self.assertEqual(["easyeda", "-b", "7"], exe.argv("easyeda", ["-b", "7"], windows=False))

    def test_run_easyeda_wraps_through_cmd(self) -> None:
        seen: list[list[str]] = []

        def fake_run(argv, **kwargs):
            seen.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, "{}", "")

        win_argv = partial(exe.argv, windows=True)
        with mock.patch.object(canvas, "binary", lambda: r"C:\tools\easyeda.cmd"), \
                mock.patch.object(canvas, "_argv", win_argv), \
                mock.patch.object(canvas.subprocess, "run", fake_run):
            canvas.run_easyeda(["sch", "read"])
        self.assertEqual([["cmd", "/c", r"C:\tools\easyeda.cmd", "sch", "read"]], seen)

    def test_ngspice_lookup_shares_the_same_helper(self) -> None:
        # 同一个 helper：ngspice 在 Windows 上是 ngspice.exe，省略扩展名同样要补。
        self.assertIs(spice._exe_variants, exe.variants)


class DocumentedEntrypointsTest(unittest.TestCase):
    """文档写的兜底入口必须与批处理同源，并且在这里真的能跑。"""

    def _run_cli(self, *args: str) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONPATH"] = str(ROOT / "service")
        env["PYTHONUTF8"] = "1"
        return subprocess.run([sys.executable, "-m", "tracelab.cli", *args],
                              cwd=str(ROOT), env=env, text=True,
                              capture_output=True, timeout=120)

    def test_python_dash_m_entry_works(self) -> None:
        r = self._run_cli("--version")
        self.assertEqual(0, r.returncode, r.stderr)
        self.assertEqual(f"trace {__version__}", r.stdout.strip())

    def test_fallback_entry_keeps_exit_code_contract(self) -> None:
        r = self._run_cli("solve", "--topo", "rc_lpf", "--fc", "1k", "--rs", "100",
                          "--rl", "1M", "--json")
        self.assertEqual(0, r.returncode, r.stderr)
        r = self._run_cli("nope")
        self.assertEqual(2, r.returncode, "argparse 用法错误仍是 2")

    def test_skill_documents_the_windows_entry(self) -> None:
        if not SKILL.exists():
            self.skipTest("没有 SKILL.md")
        text = SKILL.read_text(encoding="utf-8")
        self.assertIn("bin\\trace.cmd", text, "skill 要给 Windows 的入口，否则照抄 ./bin/trace 会失败")
        self.assertIn("python -m tracelab.cli", text, "兜底入口要写出来（等同批处理做的事）")
        self.assertIn("未在 Windows 实测", text, "没有机器就不写已验证（12 §2 第 5 步）")

    def test_ps1_is_utf8_with_bom(self) -> None:
        # Windows PowerShell 5.1 对无 BOM 的 .ps1 按 ANSI 解码：中文会变乱码。
        # 加 BOM 只修解码，不代表已在真机跑过（下方 test_installer_* 仍只做静态契约）。
        if not PS1.exists():
            self.skipTest("没有 install.ps1")
        self.assertEqual(b"\xef\xbb\xbf", PS1.read_bytes()[:3])

    def test_installer_points_at_the_windows_entry(self) -> None:
        if not PS1.exists():
            self.skipTest("没有 install.ps1")
        text = PS1.read_bytes().decode("utf-8-sig")
        self.assertIn("bin\\trace.cmd", text)
        self.assertIn("未在 Windows 实测", text, "ps1 头部的未实测声明不能被删掉")


if __name__ == "__main__":
    unittest.main()
