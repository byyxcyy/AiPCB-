"""v0.8（.eext）回归测试：打包契约、只读边界、版本门禁。

这一层不依赖 EasyEDA：宿主行为（openIFrame 的路径解析、File 索引）用
安装器代码的约定来约束，门禁逻辑用 Node 起一个假宿主来跑真实入口脚本。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from tracelab import __version__, eext

NODE = shutil.which("node")


class EextPackagingTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.out = Path(self._tmp.name)
        self.result = eext.build(self.out)
        self.zip_path = Path(self.result["path"])

    def tearDown(self):
        self._tmp.cleanup()

    def _manifest(self) -> dict:
        with zipfile.ZipFile(self.zip_path) as zf:
            return json.loads(zf.read("extension.json"))

    def _entry(self) -> str:
        with zipfile.ZipFile(self.zip_path) as zf:
            return zf.read("dist/index.js").decode("utf-8")

    def test_package_is_a_zip_with_exactly_three_files(self):
        with zipfile.ZipFile(self.zip_path) as zf:
            self.assertEqual(sorted(zf.namelist()),
                             ["dist/index.js", "extension.json", "iframe/panel.html"])
        self.assertEqual(self.result["entries"],
                         ["dist/index.js", "extension.json", "iframe/panel.html"])

    def test_artifact_name_and_release_copy(self):
        self.assertEqual(self.zip_path.name, f"trace-panel-{__version__}.eext")
        # releases/ 里的包必须与当前源码构建逐字节一致：防止提交了过期二进制
        released = (Path(__file__).resolve().parents[2] / "releases"
                    / f"trace-panel-{__version__}.eext")
        self.assertTrue(released.exists(), f"缺少发布物: {released}")
        self.assertEqual(hashlib.sha256(released.read_bytes()).hexdigest(),
                         self.result["sha256"])

    def test_manifest_version_and_entry_match_package(self):
        manifest = self._manifest()
        self.assertEqual(manifest["version"], __version__)
        self.assertEqual(manifest["entry"], "./dist/index.js")
        self.assertEqual(manifest["name"], "trace-panel")
        self.assertNotIn("builtin", manifest["uuid"])
        self.assertNotIn(eext.PLACEHOLDER, json.dumps(manifest, ensure_ascii=False))

    def test_entry_script_has_version_injected(self):
        js = self._entry()
        self.assertIn(f'var VERSION = "{__version__}";', js)
        self.assertNotIn(eext.PLACEHOLDER, js)

    def test_panel_page_is_self_contained(self):
        # 宿主的 iframe 页是 blob（同源）；跨源 iframe 在本机宿主里不绘制，
        # 所以面板必须内联进扩展页，不能靠 <iframe src=http://…> 或跳转。
        with zipfile.ZipFile(self.zip_path) as zf:
            html = zf.read("iframe/panel.html").decode("utf-8")
        self.assertIn('window.__TRACE_BASE__ = "http://127.0.0.1:8765";', html)
        self.assertNotIn("location.replace", html)
        self.assertNotRegex(html, r"(?i)<script[^>]+src=")
        self.assertNotRegex(html, r"(?i)<link[^>]+rel=[\"']stylesheet")
        # 内联进来的 panel.js / panel.css 特征（防止模板占位没替换）
        self.assertIn("fetch(api('/api/catalog')", html)
        self.assertIn("new WebSocket(wsUrl())", html)
        # v0.12：SK 的三栏也必须在包内页里（内联的是同一份 panel/ 前端）
        self.assertIn('data-topo="sallen_key"', html)
        self.assertIn('id="form-sk"', html)
        self.assertIn('sk-opamp-part', html)
        self.assertIn("--accent: #2f6fed", html)
        self.assertIn(f'id="ver">v{__version__}<', html)

    def test_menu_register_fns_are_exported(self):
        manifest = self._manifest()
        js = self._entry()
        fns = [item["registerFn"] for tops in manifest["headerMenus"].values()
               for top in tops for item in top["menuItems"]]
        self.assertEqual(sorted(set(fns)), ["about", "checkService", "openPanel"])
        for fn in fns:
            self.assertIn(f"function {fn}(", js)
            self.assertIn(f"{fn}: {fn}", js)
        for env in ("schematic", "pcb"):
            self.assertIn(env, manifest["headerMenus"])

    def test_entry_has_no_write_namespaces(self):
        # 构建器自己的检查 + 这里再从产物上验一遍（防止有人放宽白名单）
        eext._check_readonly(self._entry())
        for write_ns in ("sch_", "pcb_", "dmt_", "sys_FileSystem", "sys_WebSocket"):
            self.assertNotIn(f"eda.{write_ns}", eext._strip_js_comments(self._entry()))

    def test_readonly_check_rejects_write_calls_but_ignores_comments(self):
        with self.assertRaises(eext.EextError):
            eext._check_readonly("var x = eda.sch_Apply();")
        eext._check_readonly("// 不调 eda.sch/pcb 写接口\nvar x = 1;")  # 注释不算调用

    def test_build_is_byte_deterministic(self):
        again = eext.build(self.out)
        self.assertEqual(again["sha256"], self.result["sha256"])
        self.assertEqual(again["bytes"], self.result["bytes"])
        self.assertEqual(hashlib.sha256(self.zip_path.read_bytes()).hexdigest(),
                         self.result["sha256"])

    def test_zip_entries_are_relative_and_flat(self):
        with zipfile.ZipFile(self.zip_path) as zf:
            for info in zf.infolist():
                self.assertFalse(info.filename.startswith("/"))
                self.assertNotIn("..", info.filename.split("/"))
                self.assertNotEqual(info.filename, "")

    def test_zip_metadata_is_fixed(self):
        with zipfile.ZipFile(self.zip_path) as zf:
            for info in zf.infolist():
                self.assertEqual(info.date_time, (1980, 1, 1, 0, 0, 0))
                self.assertEqual(info.external_attr, 0o644 << 16)

    def test_uuid_survives_rebuilds(self):
        # 升级必须替换同一个扩展：uuid 变了会在管理器里留下两份
        first = self._manifest()["uuid"]
        eext.build(self.out)
        self.assertEqual(self._manifest()["uuid"], first)
        self.assertRegex(first, r"^[0-9a-f]{32}$")


@unittest.skipUnless(NODE, "需要 node 才能跑入口脚本")
class EextGateTest(unittest.TestCase):
    """用假宿主在 Node 里执行打包后的入口脚本，验证门禁行为。"""

    HARNESS = r"""
const fs = require("fs"), vm = require("vm");
const [artifact, extVersion] = process.argv.slice(2);
const src = fs.readFileSync(artifact, "utf8");
const calls = [];

function host(opts) {
  return {
    sys_ClientUrl: { request: async () => {
      if (opts.error) throw new Error(opts.error);
      return { ok: opts.status !== 500, status: opts.status || 200,
               text: async () => JSON.stringify(opts.health) };
    }},
    sys_IFrame: {
      isIFrameAlreadyExist: async () => false,
      closeIFrame: async () => true,
      openIFrame: async (...a) => {
        if (opts.openThrows) throw new Error("iframe file missing");
        calls.push(["openIFrame", ...a]); return true;
      },
    },
    sys_Dialog: { showInformationMessage: (c, t) => calls.push(["dialog", t, String(c)]) },
    sys_Message: { showToastMessage: (m) => calls.push(["toast", String(m)]) },
    sys_Environment: { getEditorCurrentVersion: () => "4.1.128" },
  };
}

function load(opts) {
  calls.length = 0;
  const ctx = { eda: host(opts), console, setTimeout, clearTimeout, Promise, JSON,
                parseInt, isNaN, String, Number, Array, Object, Error };
  vm.createContext(ctx);
  vm.runInContext(src + "\n;globalThis.__exp = edaEsbuildExportName;", ctx);
  return ctx.__exp;
}

function health(version) {
  return { ok: true, service: "trace", version, topologies: ["rc_lpf", "divider"] };
}

(async () => {
  const out = {};
  const snap = () => JSON.parse(JSON.stringify(calls));
  let exp = load({ error: "external interaction disabled" });
  await exp.openPanel();
  out.unreachable = { calls: snap() };

  exp = load({ health: health(extVersion) });
  await exp.openPanel();
  out.match = { calls: snap() };

  exp = load({ health: health("9.9.9") });
  await exp.openPanel();
  out.serviceNewer = { calls: snap() };

  exp = load({ health: health("0.0.1") });
  await exp.openPanel();
  out.extensionNewer = { calls: snap() };

  exp = load({ health: health(extVersion) });
  await exp.checkService();
  out.check = { calls: snap() };

  exp = load({ health: health(extVersion), openThrows: true });
  await exp.openPanel();
  out.openThrows = { calls: snap() };

  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        out = Path(self._tmp.name)
        self.result = eext.build(out)
        self.zip_path = Path(self.result["path"])
        self.js_path = out / "index.js"
        with zipfile.ZipFile(self.zip_path) as zf:
            self.js_path.write_bytes(zf.read("dist/index.js"))
        self.harness = out / "harness.js"
        self.harness.write_text(self.HARNESS, encoding="utf-8")
        self.version = self.result["version"]

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self) -> dict:
        proc = subprocess.run(
            [NODE, str(self.harness), str(self.js_path), self.version],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_service_down_blocks_and_explains(self):
        out = self._run()
        calls = out["unreachable"]["calls"]
        self.assertEqual([c[0] for c in calls], ["dialog"])
        self.assertIn("serve --port 8765", calls[0][2])
        self.assertIn("允许外部交互", calls[0][2])

    def test_matching_version_opens_iframe_with_package_html(self):
        out = self._run()
        calls = out["match"]["calls"]
        self.assertEqual(calls[0][0], "openIFrame")
        self.assertEqual(calls[0][1], "/iframe/panel.html")  # 扩展包内路径，不是远程 URL
        self.assertEqual(calls[0][2:5], [1180, 760, "trace-panel"])

    def test_newer_service_says_rebuild_extension(self):
        out = self._run()
        text = out["serviceNewer"]["calls"][0][2]
        self.assertIn("服务比扩展新", text)
        self.assertIn("eext", text)
        self.assertNotIn("openIFrame", [c[0] for c in out["serviceNewer"]["calls"]])

    def test_newer_extension_says_restart_service(self):
        out = self._run()
        text = out["extensionNewer"]["calls"][0][2]
        self.assertIn("扩展比服务新", text)
        self.assertIn("serve --port 8765", text)

    def test_iframe_open_failure_is_reported_not_silent(self):
        out = self._run()
        calls = out["openThrows"]["calls"]
        self.assertEqual([c[0] for c in calls], ["dialog"])
        self.assertIn("打开面板窗口失败", calls[0][2])
        self.assertIn("iframe/panel.html", calls[0][2])

    def test_check_service_reports_both_versions(self):
        out = self._run()
        text = out["check"]["calls"][0][2]
        self.assertIn(f"扩展版本：{self.version}", text)
        self.assertIn(f"服务版本：{self.version}", text)
        self.assertIn("一致", text)


if __name__ == "__main__":
    unittest.main()
