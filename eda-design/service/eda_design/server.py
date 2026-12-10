"""本地 HTTP 服务：给 iframe 面板和外部工具用。

安全默认：只绑 127.0.0.1，可选 token（Authorization: Bearer）。
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import simulate, spice, xcheck
from .topologies import get as get_topology
from .units import parse

VERSION = "0.3.0"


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
    raise KeyError(topo)


class Handler(BaseHTTPRequestHandler):
    server_version = f"eda-design/{VERSION}"

    def _send(self, code: int, obj: dict) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _auth_ok(self) -> bool:
        token = os.environ.get("EDA_DESIGN_TOKEN")
        if not token:
            return True
        return self.headers.get("Authorization") == f"Bearer {token}"

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/health":
            self._send(200, {"ok": True, "service": "eda-design", "version": VERSION,
                             "topologies": ["rc_lpf", "divider"]})
            return
        self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        if not self._auth_ok():
            self._send(401, {"ok": False, "error": "unauthorized"})
            return
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length) or b"{}")
        try:
            if self.path == "/solve":
                self._send(200, {"ok": True, "result": _solve(payload)})
                return
            if self.path == "/simulate":
                res = _solve(payload)
                if payload["topo"] != "rc_lpf":
                    self._send(400, {"ok": False, "error": "simulate 目前只支持 rc_lpf"})
                    return
                sweep = simulate.ac_sweep(
                    res["R"], res["C"], res["rs_ohm"],
                    float("inf") if res["rl_ohm"] is None else res["rl_ohm"],
                    fmin=float(payload.get("fmin", 10)),
                    fmax=float(payload.get("fmax", 1e6)),
                    points=int(payload.get("points", 61)),
                )
                self._send(200, {"ok": True, "result": res, "sweep": sweep.to_dict()})
                return
            if self.path == "/xcheck":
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
                self._send(200, {"ok": True, "result": res, "xcheck": out})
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


def serve(host: str = "127.0.0.1", port: int = 8765) -> None:
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"eda-design service on http://{host}:{port}  (POST /solve /simulate, GET /health)")
    httpd.serve_forever()
