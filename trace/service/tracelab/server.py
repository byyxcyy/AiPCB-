"""本地 HTTP / WebSocket 服务：给 iframe 面板和外部工具用。

安全默认（ADR-020）：
- 只绑 127.0.0.1；
- 数据端点要 ``Authorization: Bearer <token>``（或面板的 ``?token=``）；
- 静态资源只从 ``panel/`` 目录读，路径越界一律 404；
- 浏览器能拿到的只有"读 + 算"，没有任何写画布的通道。

两条通道分工：
- ``POST /api/*``：一次性请求（含慢操作的 SPICE 对拍）；
- ``WS /ws``：面板的常驻通道，改一个输入就发一条 ``update``，服务端算完回
  ``state``。用 WS 而不是轮询，是为了"改参数 → 曲线"之间没有固定轮询间隔。
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import __version__, panel, simulate, spice, ws, xcheck
from .topologies import REGISTRY, get as get_topology
from .units import parse

VERSION = __version__
PANEL_DIR = Path(__file__).resolve().parents[2] / "panel"

_MIME = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
}

# 内嵌面板的文档 origin 是编辑器的 https 源（blob 继承），从那里访问本机服务需要 CORS。
# 只放行 EasyEDA 的官方编辑器源；额外源用 TRACE_ALLOW_ORIGINS 覆盖/追加。
_DEFAULT_ALLOWED_ORIGINS = ("https://pro.lceda.cn", "https://pro.easyeda.com")


def _allowed_origins() -> set[str]:
    origins = set(_DEFAULT_ALLOWED_ORIGINS)
    # 旧名 EDA_DESIGN_ALLOW_ORIGINS 仍接受：改名不打断已有脚本（ADR-029）
    raw = (os.environ.get("TRACE_ALLOW_ORIGINS")
           or os.environ.get("EDA_DESIGN_ALLOW_ORIGINS", ""))
    for item in raw.split(","):
        item = item.strip()
        if item:
            origins.add(item)
    return origins


_CSP = ("default-src 'self'; "
        "connect-src 'self' ws: wss:; "
        "img-src 'self' data:; "
        "style-src 'self' 'unsafe-inline'; "
        "script-src 'self'; "
        "base-uri 'none'; frame-ancestors *")


def _num(value, default=None):
    if value is None or value == "":
        if default is None:
            raise ValueError("缺少参数")
        return default
    return parse(str(value))


def _ohm(value, default=math.inf):
    if value is None or value == "" or str(value).lower() == "inf":
        return default
    return parse(str(value))


def _solve(payload: dict) -> dict:
    topo = payload["topo"]
    mod = get_topology(topo)
    if topo == "rc_lpf":
        res = mod.solve(
            fc=_num(payload["fc"]),
            rs=_num(payload.get("rs"), 0.0),
            rl=_ohm(payload.get("rl")),
            c_series=payload.get("c_series", "E12"),
            r_series=payload.get("r_series", "E96"),
        )
        return res.to_dict()
    if topo == "divider":
        res = mod.solve(
            vin=_num(payload["vin"]), vout=_num(payload["vout"]),
            r_total=_num(payload["r_total"]) if payload.get("r_total") else None,
            i_ma=_num(payload["i_ma"]) if payload.get("i_ma") else None,
            rl=_ohm(payload.get("rl")),
        )
        return res.to_dict()
    if topo == "ldo_stability":
        from .ldo import DEFAULT_ESR_FREQ_HZ, analyze
        result, _ = analyze(
            part=str(payload["part"]),
            vin=_num(payload["vin"]),
            iout=_num(payload["iout"]),
            ta=_num(payload["ta"]),
            cout_part=payload.get("cout_part") or None,
            esr_freq_hz=_num(payload.get("esr_freq"), DEFAULT_ESR_FREQ_HZ),
            esr_freq_explicit=bool(payload.get("esr_freq")))
        return result
    if topo == "sallen_key":
        res = mod.solve(
            fc=_num(payload["fc"]),
            q=_num(payload["q"]),
            rs=_num(payload.get("rs"), 0.0),
            rl=_ohm(payload.get("rl")),
            vout_pk=_num(payload["vout_pk"]) if payload.get("vout_pk") else None,
            c_series=payload.get("c_series", "E12"),
            r_series=payload.get("r_series", "E96"),
        )
        return res.to_dict()
    raise KeyError(topo)


def _xcheck(payload: dict) -> dict:
    res = _solve(payload)
    with tempfile.TemporaryDirectory(prefix="eda-xcheck-") as td:
        if payload["topo"] == "rc_lpf":
            out = xcheck.run_rc_lpf(
                res["R"], res["C"], res["rs_ohm"],
                float("inf") if res["rl_ohm"] is None else res["rl_ohm"],
                fmin=float(payload.get("fmin", 10)),
                fmax=float(payload.get("fmax", 1e6)),
                ppd=int(payload.get("ppd", 10)),
                esl=float(payload.get("esl", 0)),
                do_tran=not payload.get("no_tran", False),
                workdir=Path(td))
        else:
            out = xcheck.run_divider(
                res["vin"], res["R1"], res["R2"],
                float("inf") if res["rl_ohm"] is None else res["rl_ohm"],
                res["vout_actual"], workdir=Path(td))
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = f"trace/{VERSION}"
    protocol_version = "HTTP/1.1"

    # ---- 基础响应 ----
    def _cors_origin(self) -> str | None:
        origin = self.headers.get("Origin")
        return origin if origin and origin in _allowed_origins() else None

    def _send(self, code: int, obj: dict, extra: dict | None = None,
              cors: str = "origin") -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if cors == "*":
            self.send_header("Access-Control-Allow-Origin", "*")
        else:
            origin = self._cors_origin()
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path) -> None:
        try:
            data = path.read_bytes()
        except OSError:
            self._send(404, {"ok": False, "error": "not found"})
            return
        self.send_response(200)
        self.send_header("Content-Type",
                         _MIME.get(path.suffix.lower(), "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", _CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def _auth_ok(self, query: dict | None = None) -> bool:
        token = os.environ.get("TRACE_TOKEN") or os.environ.get("EDA_DESIGN_TOKEN")
        if not token:
            return True
        if self.headers.get("Authorization") == f"Bearer {token}":
            return True
        # 浏览器无法给 WebSocket 设 header：iframe 用 ?token= 传（仅本机）
        if query is not None:
            return (query.get("token") or [""])[0] == token
        return False

    def handle_one_request(self) -> None:
        # 面板每改一次输入就发一条请求；客户端取消/断开是常态，
        # 不该把半条请求的 traceback 打到服务端日志里。
        try:
            super().handle_one_request()
        except (ConnectionResetError, BrokenPipeError):
            self.close_connection = True

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        if os.environ.get("TRACE_DEBUG") or os.environ.get("EDA_DESIGN_DEBUG"):
            super().log_message(fmt, *args)

    # ---- GET ----
    def do_GET(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        query = parse_qs(url.query)
        if url.path in ("/panel", "/panel/"):
            self._send_file(PANEL_DIR / "index.html")
            return
        if url.path.startswith("/panel/"):
            rel = url.path[len("/panel/"):]
            target = (PANEL_DIR / rel).resolve()
            try:
                target.relative_to(PANEL_DIR.resolve())
            except ValueError:
                self._send(404, {"ok": False, "error": "not found"})
                return
            if target.is_file():
                self._send_file(target)
            else:
                self._send(404, {"ok": False, "error": "not found"})
            return
        if url.path == "/api/catalog":
            if not self._auth_ok():
                self._send(401, {"ok": False, "error": "unauthorized"})
                return
            self._send(200, panel.catalog_endpoint())
            return
        if url.path == "/health":
            # 只读元数据，允许任意源：扩展入口要用它做版本门禁
            self._send(200, {"ok": True, "service": "trace", "version": VERSION,
                             "topologies": sorted(REGISTRY),
                             "panel": "/panel/", "ws": "/ws"}, cors="*")
            return
        if url.path == "/ws":
            self._ws(query)
            return
        self._send(404, {"ok": False, "error": "not found"})

    def do_OPTIONS(self) -> None:  # noqa: N802
        """CORS 预检：内嵌面板从 editor origin POST /api/xcheck（JSON）。"""
        origin = self._cors_origin()
        self.send_response(204)
        if origin:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
            self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ---- POST ----
    def do_POST(self) -> None:  # noqa: N802
        url = urlparse(self.path)
        if not self._auth_ok(parse_qs(url.query)):
            self._send(401, {"ok": False, "error": "unauthorized"})
            return
        length = int(self.headers.get("Content-Length", "0"))
        if length > 1 << 20:
            self._send(413, {"ok": False, "error": "payload too large"})
            return
        raw = self.rfile.read(length) if length else b"{}"
        try:
            payload = json.loads(raw or b"{}")
        except json.JSONDecodeError:
            self._send(400, {"ok": False, "error": "invalid json"})
            return
        try:
            if url.path == "/solve":
                self._send(200, {"ok": True, "result": _solve(payload)})
                return
            if url.path == "/simulate":
                res = _solve(payload)
                rl_sim = (float("inf") if res["rl_ohm"] is None
                          else res["rl_ohm"])
                if payload["topo"] == "rc_lpf":
                    sweep = simulate.ac_sweep(
                        res["R"], res["C"], res["rs_ohm"], rl_sim,
                        fmin=float(payload.get("fmin", 10)),
                        fmax=float(payload.get("fmax", 1e6)),
                        points=int(payload.get("points", 61)),
                    )
                elif payload["topo"] == "sallen_key":
                    sweep = simulate.ac_sweep_sk(
                        res["R1"], res["R2"], res["C1"], res["C2"],
                        res["rs_ohm"], rl_sim,
                        fmin=float(payload.get("fmin", 10)),
                        fmax=float(payload.get("fmax", 1e6)),
                        points=int(payload.get("points", 61)),
                    )
                else:
                    self._send(400, {"ok": False,
                                     "error": "HTTP /simulate 支持 rc_lpf / sallen_key"})
                    return
                self._send(200, {"ok": True, "result": res, "sweep": sweep.to_dict()})
                return
            if url.path == "/xcheck":
                self._send(200, {"ok": True, "result": _solve(payload),
                                 "xcheck": _xcheck(payload)})
                return
            if url.path == "/api/analyze":
                self._send(200, panel.analyze(payload))
                return
            if url.path == "/api/catalog":
                self._send(200, panel.catalog_endpoint())
                return
            if url.path == "/api/xcheck":
                self._send(200, panel.run_xcheck(payload))
                return
            if url.path == "/api/bench":
                self._send(200, {"ok": True,
                                 **panel.bench(payload, int(payload.get("n", 20)))})
                return
        except spice.SpiceMissing as exc:
            self._send(503, {"ok": False, "error": str(exc)})
            return
        except spice.SpiceError as exc:
            self._send(500, {"ok": False, "error": f"SPICE: {exc}"})
            return
        except Exception as exc:  # noqa: BLE001
            self._send(400, {"ok": False, "error": f"{type(exc).__name__}: {exc}"})
            return
        self._send(404, {"ok": False, "error": "not found"})

    # ---- WebSocket ----
    def _ws(self, query: dict) -> None:
        if not self._auth_ok(query):
            self._send(401, {"ok": False, "error": "unauthorized"})
            return
        if (self.headers.get("Upgrade") or "").lower() != "websocket":
            self._send(400, {"ok": False, "error": "expected websocket upgrade"})
            return
        key = self.headers.get("Sec-WebSocket-Key")
        if not key:
            self._send(400, {"ok": False, "error": "missing Sec-WebSocket-Key"})
            return
        self.wfile.write(
            ("HTTP/1.1 101 Switching Protocols\r\n"
             "Upgrade: websocket\r\n"
             "Connection: Upgrade\r\n"
             f"Sec-WebSocket-Accept: {ws.accept_key(key)}\r\n\r\n").encode("ascii"))
        self.wfile.flush()
        self.close_connection = True
        conn = ws.Connection(self.connection)

        def on_text(text: str) -> str | None:
            try:
                msg = json.loads(text)
            except json.JSONDecodeError:
                return json.dumps({"type": "error", "error": "invalid json"},
                                  ensure_ascii=False)
            kind = msg.get("type")
            mid = msg.get("id")
            if kind == "ping":
                return json.dumps({"type": "pong", "id": mid, "t": time.time()})
            if kind in ("update", "analyze"):
                payload = msg.get("payload") or {}
                state = panel.analyze(payload)
                return json.dumps({"type": "state", "id": mid, "state": state},
                                  ensure_ascii=False)
            if kind == "hello":
                return json.dumps({"type": "hello", "version": VERSION,
                                   "topologies": sorted(REGISTRY)},
                                  ensure_ascii=False)
            return json.dumps({"type": "error", "id": mid,
                               "error": f"unknown type: {kind!r}"},
                              ensure_ascii=False)

        try:
            conn.serve_forever(on_text)
        except OSError:
            pass
        except Exception:  # noqa: BLE001 —— 单条连接出错不应拖垮服务
            conn.close(1011, "internal error")


def serve(host: str = "127.0.0.1", port: int = 8765) -> None:
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"trace service on http://{host}:{port}")
    print(f"  面板: http://{host}:{port}/panel/")
    print(f"  WS:   ws://{host}:{port}/ws     （POST /api/analyze 等价）")
    httpd.serve_forever()
