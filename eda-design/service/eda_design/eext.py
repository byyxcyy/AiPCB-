"""把 eext/ 源码打成一个最小 EasyEDA Pro 扩展包（.eext）。

约定（与宿主加载器一致，见 05-工具链与EDA协同 / 06-仿真与浮窗）：

- 包内只有三个文件：``extension.json`` / ``dist/index.js`` / ``iframe/panel.html``；
- 面板前端**内联**进 iframe/panel.html（同源）：本机宿主不绘制跨源 iframe，
  把 http://127.0.0.1:8765/panel/ 直接嵌进去只会得到一块空白；内联后 UI 由扩展页渲染，
  数据仍走服务（WS + CORS 的 /api/*）；
- 入口是普通脚本（宿主按 ``edaEsbuildExportName.<registerFn>`` 调用），不是 ESM；
- 版本号从 ``__version__`` 注入清单与入口脚本，两边必须同版；
- 构建是确定的：同样的源码 → 同样的字节 → 同一个 sha256（便于核对"装的是哪一版"）。
"""

from __future__ import annotations

import hashlib
import json
import re
import zipfile
from pathlib import Path

from . import __version__

ROOT = Path(__file__).resolve().parents[2]  # eda-design/
SRC_DIR = ROOT / "eext"
TEMPLATE = SRC_DIR / "extension.json.tmpl"
ENTRY_SRC = SRC_DIR / "src" / "index.js"
PANEL_DIR = ROOT / "panel"
DEFAULT_OUT = ROOT / "dist"

# 包内路径必须与 openIFrame("/iframe/index.html") 的写法对得上：
# 宿主会把开头的 "./" 与 "/" 去掉再查文件索引（ui.js o3s），所以 zip 里不带前导斜杠。
ENTRY_PATH = "dist/index.js"
PANEL_PATH = "iframe/panel.html"
MANIFEST_PATH = "extension.json"

UUID_RE = re.compile(r"^[0-9a-f]{32}$")
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
PLACEHOLDER = "{{VERSION}}"

# 扩展只允许这些 eda.* 命名空间：只读 + 开窗 + 对话框。
# 出现写接口（sch_*/pcb_* 的写动作、sch apply 等）构建直接失败。
ALLOWED_NS = {
    "sys_ClientUrl",
    "sys_Dialog",
    "sys_Environment",
    "sys_IFrame",
    "sys_Message",
}


class EextError(RuntimeError):
    """扩展包不符合约定时抛出（构建期失败，不产出半成品）。"""


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:  # pragma: no cover - 源码缺失是环境问题
        raise EextError(f"缺少扩展源码: {path}") from exc


def _render(text: str, version: str, *, where: str) -> str:
    if text.count(PLACEHOLDER) != 1:
        raise EextError(f"{where} 必须恰好包含一个版本占位符 {PLACEHOLDER}")
    return text.replace(PLACEHOLDER, version)


def _check_manifest(manifest: dict, js: str) -> None:
    required = ("name", "uuid", "displayName", "description", "version",
                "publisher", "entry")
    missing = [k for k in required if not manifest.get(k)]
    if missing:
        raise EextError(f"extension.json 缺字段: {', '.join(missing)}")

    uuid = str(manifest["uuid"])
    if not UUID_RE.match(uuid) or uuid == "0" * 32 or uuid.startswith("builtin"):
        raise EextError(f"uuid 不符合宿主规则（32 位小写十六进制、非 builtin）: {uuid}")
    if manifest["entry"] != "./" + ENTRY_PATH:
        raise EextError(f"entry 必须是 ./{ENTRY_PATH}，实际 {manifest['entry']!r}")
    if not VERSION_RE.match(str(manifest["version"])):
        raise EextError(f"version 必须是 x.y.z: {manifest['version']!r}")

    menus = manifest.get("headerMenus") or {}
    if not menus:
        raise EextError("extension.json 没有 headerMenus：扩展将没有入口")
    register_fns = []
    for env, tops in menus.items():
        if not isinstance(tops, list):
            raise EextError(f"headerMenus.{env} 必须是数组")
        for top in tops:
            if not top.get("menuItems"):
                raise EextError(f"headerMenus.{env} 的 {top.get('id')} 没有 menuItems")
            register_fns.extend(item["registerFn"] for item in top["menuItems"])
    if not register_fns:
        raise EextError("headerMenus 里没有任何 registerFn")

    for fn in register_fns:
        if not re.search(rf"function\s+{re.escape(fn)}\s*\(", js):
            raise EextError(f"菜单 registerFn={fn} 在入口脚本里找不到同名函数")
        if not re.search(rf"\b{re.escape(fn)}\s*:\s*{re.escape(fn)}\b", js):
            raise EextError(f"入口脚本没有把 {fn} 导出到 edaEsbuildExportName")


def _strip_js_comments(src: str) -> str:
    """去掉 // 与 /* */ 注释（跳过字符串），避免注释里的 "eda.sch/pcb" 误判。"""
    out: list[str] = []
    i, n = 0, len(src)
    quote = ""
    while i < n:
        ch = src[i]
        if quote:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(src[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in ('"', "'", "`"):
            quote = ch
            out.append(ch)
            i += 1
            continue
        if src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _check_readonly(js: str) -> None:
    used = set(re.findall(r"\beda\.([A-Za-z0-9_]+)", _strip_js_comments(js)))
    stray = sorted(ns for ns in used if ns not in ALLOWED_NS)
    if stray:
        raise EextError(
            "入口脚本调用了只读边界之外的 eda.* 命名空间: " + ", ".join(stray)
        )


def _panel_page(version: str) -> str:
    """把 panel/ 的三件前端内联成一个自包含页面。

    宿主的 iframe 页面是 blob（同源），跨源 iframe 在本机 Electron 里不绘制；
    所以面板 UI 必须跟扩展页同源。数据仍来自本机服务（绝对 URL + CORS）。
    """
    html = _read(PANEL_DIR / "index.html")
    css = _read(PANEL_DIR / "panel.css")
    js = _read(PANEL_DIR / "panel.js")

    shim = (
        "<script>"
        'window.__EDA_DESIGN_BASE__ = "http://127.0.0.1:8765";'
        "</script>"
    )

    html, n_css = re.subn(
        r'<link[^>]+href="panel\.css"[^>]*>', lambda _m: f"<style>\n{css}\n</style>", html
    )
    if n_css != 1:
        raise EextError("panel/index.html 里必须恰好有一处 panel.css 引用")
    html, n_js = re.subn(
        r'<script[^>]+src="panel\.js"[^>]*></script>',
        lambda _m: shim + f"\n<script>\n{js}\n</script>",
        html,
    )
    if n_js != 1:
        raise EextError("panel/index.html 里必须恰好有一处 panel.js 引用")

    if re.search(r'(?:src|href)="(?:/|\./)', html):
        raise EextError("panel.html 里仍有未内联的本地引用（src/href 以 / 或 ./ 开头）")
    if "http://127.0.0.1:8765" not in html:
        raise EextError("panel.html 缺少服务地址（__EDA_DESIGN_BASE__）")
    html = re.sub(r'(<span class="ver" id="ver">)v[0-9.]+', rf"\g<1>v{version}", html)
    return html


def _zip_bytes(files: dict[str, bytes]) -> bytes:
    """确定性地打包：固定时间戳/权限/顺序，同样的输入得到同样的字节。"""
    import io

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED,
                         compresslevel=9) as zf:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3  # unix，external_attr 才有效
            info.external_attr = 0o644 << 16
            zf.writestr(info, files[name])
    return buffer.getvalue()


def build(out_dir: Path | str | None = None, *, version: str | None = None) -> dict:
    """生成 .eext，返回 {path, bytes, sha256, entries, version}。"""
    version = version or __version__
    if not VERSION_RE.match(version):
        raise EextError(f"版本号必须是 x.y.z: {version!r}")

    manifest_text = _render(_read(TEMPLATE), version, where="extension.json.tmpl")
    try:
        manifest = json.loads(manifest_text)
    except json.JSONDecodeError as exc:
        raise EextError(f"extension.json 不是合法 JSON: {exc}") from exc

    js = _render(_read(ENTRY_SRC), version, where="src/index.js")
    panel_html = _panel_page(version)

    _check_manifest(manifest, js)
    _check_readonly(js)

    files = {
        MANIFEST_PATH: (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        .encode("utf-8"),
        ENTRY_PATH: js.encode("utf-8"),
        PANEL_PATH: panel_html.encode("utf-8"),
    }
    payload = _zip_bytes(files)

    target_dir = Path(out_dir) if out_dir is not None else DEFAULT_OUT
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / f"eda-design-panel-{version}.eext"
    path.write_bytes(payload)

    return {
        "path": str(path),
        "bytes": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "entries": sorted(files),
        "version": version,
    }
