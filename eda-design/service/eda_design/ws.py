"""最小 WebSocket 服务端（RFC 6455），只用标准库。

为什么自己写：``eda-design serve`` 的依赖原则是"标准库 + 可选 PIL/ngspice"，
不引入 ``websockets`` 之类的第三方包；面板与服务的通道又要求"一条长连接、
服务端可推送"。所以这里只实现协议的最小子集：

- 握手（``Sec-WebSocket-Accept``）；
- 文本帧收发（含分片）、ping/pong、close；
- 客户端帧必须带掩码（按 RFC，服务端帧不掩码）；
- 单帧上限 1 MiB，超限以 1009 关闭——面板传的是 JSON，不该有这么大。

不实现：二进制应用协议、扩展（permessage-deflate）、子协议协商。
这些都不需要；缺了反而少一层"谈成了但没实现"的风险。
"""

from __future__ import annotations

import base64
import hashlib
import socket
import struct
from typing import Callable

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

OP_CONT = 0x0
OP_TEXT = 0x1
OP_BINARY = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA

MAX_PAYLOAD = 1 << 20  # 1 MiB

CLOSE_NORMAL = 1000
CLOSE_TOO_BIG = 1009
CLOSE_PROTOCOL = 1002


class WSError(Exception):
    """协议错误：调用方应当关闭连接，而不是继续读。"""


def accept_key(key: str) -> str:
    """``Sec-WebSocket-Key`` → ``Sec-WebSocket-Accept``。"""
    digest = hashlib.sha1((key + GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def encode_frame(opcode: int, payload: bytes = b"", fin: bool = True) -> bytes:
    """服务端 → 客户端的帧（不掩码）。"""
    if not 0 <= opcode <= 0xF:
        raise WSError(f"非法 opcode: {opcode}")
    if len(payload) > MAX_PAYLOAD:
        raise WSError("帧超过上限")
    b0 = (0x80 if fin else 0x00) | opcode
    n = len(payload)
    if n < 126:
        head = struct.pack("!BB", b0, n)
    elif n < (1 << 16):
        head = struct.pack("!BBH", b0, 126, n)
    else:
        head = struct.pack("!BBQ", b0, 127, n)
    return head + payload


def close_payload(code: int = CLOSE_NORMAL, reason: str = "") -> bytes:
    body = struct.pack("!H", code) + reason.encode("utf-8")[:100]
    return body


class FrameReader:
    """从 ``read(n)`` 读取精确字节的帧解析器（可单测，不依赖 socket）。"""

    def __init__(self, read: Callable[[int], bytes], max_payload: int = MAX_PAYLOAD,
                 require_mask: bool = True):
        self._read = read
        self.max_payload = max_payload
        self.require_mask = require_mask

    def _exact(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self._read(n - len(buf))
            if not chunk:
                raise EOFError("连接已关闭")
            buf += chunk
        return buf

    def read(self) -> tuple[bool, int, bytes]:
        """返回 ``(fin, opcode, payload)``；分片由调用方拼。"""
        b0, b1 = self._exact(2)
        fin = bool(b0 & 0x80)
        opcode = b0 & 0x0F
        masked = bool(b1 & 0x80)
        length = b1 & 0x7F
        if length == 126:
            (length,) = struct.unpack("!H", self._exact(2))
        elif length == 127:
            (length,) = struct.unpack("!Q", self._exact(8))
        if length > self.max_payload:
            raise WSError(f"帧长 {length} 超过上限 {self.max_payload}")
        if self.require_mask and not masked:
            # 客户端必须掩码；不掩码的帧只能是协议错误（浏览器不会这样发）
            raise WSError("客户端帧未加掩码")
        if not masked:  # 服务端帧：没有掩码键
            return fin, opcode, self._exact(length)
        key = self._exact(4)
        data = bytearray(self._exact(length))
        for i in range(length):
            data[i] ^= key[i % 4]
        payload = bytes(data)

        return fin, opcode, payload


def unmask(data: bytes, key: bytes) -> bytes:
    """独立出来的掩码函数，便于测试与复用。"""
    return bytes(b ^ key[i % 4] for i, b in enumerate(data))


def decode_client_frame(raw: bytes) -> tuple[bool, int, bytes]:
    """把一整个（已收到的）客户端帧解成 ``(fin, opcode, payload)``。

    只给测试与调试用；服务端走 :class:`FrameReader`（流式）。
    """
    if len(raw) < 2:
        raise WSError("帧太短")
    b0, b1 = raw[0], raw[1]
    fin = bool(b0 & 0x80)
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    length = b1 & 0x7F
    pos = 2
    if length == 126:
        (length,) = struct.unpack("!H", raw[pos:pos + 2])
        pos += 2
    elif length == 127:
        (length,) = struct.unpack("!Q", raw[pos:pos + 8])
        pos += 8
    if not masked:
        raise WSError("客户端帧未加掩码")
    key = raw[pos:pos + 4]
    pos += 4
    if len(raw) < pos + length:
        raise WSError("帧不完整")
    return fin, opcode, unmask(raw[pos:pos + length], key)


def encode_client_frame(opcode: int, payload: bytes = b"", fin: bool = True,
                        mask: bytes = b"\x01\x02\x03\x04") -> bytes:
    """测试用：按客户端规则编码（带掩码）。"""
    masked = unmask(payload, mask)
    b0 = (0x80 if fin else 0x00) | opcode
    n = len(payload)
    if n < 126:
        head = struct.pack("!BB", b0, 0x80 | n)
    elif n < (1 << 16):
        head = struct.pack("!BBH", b0, 0x80 | 126, n)
    else:
        head = struct.pack("!BBQ", b0, 0x80 | 127, n)
    return head + mask + masked


class Connection:
    """一条已完成握手的连接：收发文本、回 pong、关闭。"""

    def __init__(self, sock: socket.socket,
                 reader: FrameReader | None = None):
        self.sock = sock
        self.sock.settimeout(600.0)
        self.reader = reader or FrameReader(sock.recv)

    def send_text(self, text: str) -> None:
        self.sock.sendall(encode_frame(OP_TEXT, text.encode("utf-8")))

    def send_pong(self, payload: bytes) -> None:
        self.sock.sendall(encode_frame(OP_PONG, payload))

    def close(self, code: int = CLOSE_NORMAL, reason: str = "") -> None:
        try:
            self.sock.sendall(encode_frame(OP_CLOSE, close_payload(code, reason)))
        except OSError:
            pass
        finally:
            try:
                self.sock.close()
            except OSError:
                pass

    def serve_forever(self, on_text: Callable[[str], str | None]) -> None:
        """读帧 → 回调 → 回文本；ping 自动回 pong，close 自动结束。

        ``on_text`` 返回 ``None`` 表示不回包（用于已自行推送的场景）。
        回调抛异常时回一条 ``{"type":"error"}``，不让一个坏请求打死连接。
        """
        pending: list[bytes] = []
        pending_op: int | None = None
        while True:
            try:
                fin, opcode, payload = self.reader.read()
            except EOFError:
                return
            except (WSError, struct.error):
                self.close(CLOSE_PROTOCOL, "protocol error")
                return
            if opcode == OP_PING:
                self.send_pong(payload)
                continue
            if opcode == OP_PONG:
                continue
            if opcode == OP_CLOSE:
                self.close(CLOSE_NORMAL)
                return
            if opcode == OP_CONT:
                if pending_op is None:
                    self.close(CLOSE_PROTOCOL, "unexpected continuation")
                    return
                pending.append(payload)
                if sum(len(p) for p in pending) > MAX_PAYLOAD:
                    self.close(CLOSE_TOO_BIG, "too big")
                    return
                if not fin:
                    continue
                opcode = pending_op
                payload = b"".join(pending)
                pending.clear()
                pending_op = None
            elif opcode in (OP_TEXT, OP_BINARY):
                if not fin:  # 首片：记住类型，等续帧
                    pending_op = opcode
                    pending = [payload]
                    continue
            else:
                self.close(CLOSE_PROTOCOL, f"unsupported opcode {opcode}")
                return
            data = payload
            if len(data) > MAX_PAYLOAD:
                self.close(CLOSE_TOO_BIG, "too big")
                return
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                self.close(CLOSE_PROTOCOL, "invalid utf-8")
                return
            try:
                reply = on_text(text)
            except Exception as exc:  # noqa: BLE001 —— 一条坏消息不该断连接
                import json
                reply = json.dumps({"type": "error",
                                    "error": f"{type(exc).__name__}: {exc}"},
                                   ensure_ascii=False)
            if reply is not None:
                self.send_text(reply)
