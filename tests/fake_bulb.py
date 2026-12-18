"""A tiny in-process fake Zengge/Briturn bulb for transport tests.

It listens on 127.0.0.1 on an ephemeral port and speaks the same TCP 5577
protocol as the real bulbs: 4-byte query/power frames, 9-byte RGB/CCT frames,
14-byte query replies with a sum checksum, and no reply to write frames.
"""

from __future__ import annotations

import socket
import socketserver
import threading
import time

import briturn

FRAME_LENGTHS = {0x81: 4, 0x71: 4, 0x31: 9, 0x61: 5}
SHORT_REPLY = bytes.fromhex("813523613038000000060af90f")


def _read_exact(conn: socket.socket, count: int) -> bytes:
    buf = bytearray()
    while len(buf) < count:
        chunk = conn.recv(count - len(buf))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


class _Handler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        fake: FakeBulb = self.server.fake  # type: ignore[attr-defined]
        conn = self.request
        first = conn.recv(1)
        if not first:
            return
        length = FRAME_LENGTHS.get(first[0])
        if length is None:
            return
        rest = _read_exact(conn, length - 1)
        if len(rest) != length - 1:
            return
        reply = fake.handle_frame(first + rest)
        if reply is not None:
            try:
                conn.sendall(reply)
            except OSError:
                pass


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    block_on_close = False


class FakeBulb:
    """Stateful fake bulb.  Call start() before use and stop() in a finally."""

    def __init__(
        self,
        *,
        model: int = 0x35,
        on: bool = True,
        mode: str = "white",
        rgb: tuple[int, int, int] = (0, 0, 0),
        ww: int = 6,
        cw: int = 249,
        bad_queries: int = 0,
        bad_reply: bytes = SHORT_REPLY,
        reply_delay: float = 0.0,
    ) -> None:
        self.model = model
        self.on = on
        self.mode = mode
        self.rgb = rgb
        self.ww = ww
        self.cw = cw
        self.effect = 0x61
        self.effect_speed = 0x38
        self.bad_queries = bad_queries
        self.bad_reply = bad_reply
        self.reply_delay = reply_delay
        self.lock = threading.Lock()
        self.frames: list[bytes] = []
        self.queries = 0
        self.bad_frames = 0
        self.port: int | None = None
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> "FakeBulb":
        self._server = _Server(("127.0.0.1", 0), _Handler)
        self._server.fake = self  # type: ignore[attr-defined]
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            kwargs={"poll_interval": 0.02},
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None

    def __enter__(self) -> "FakeBulb":
        return self.start()

    def __exit__(self, *exc_info: object) -> None:
        self.stop()

    # -- protocol ----------------------------------------------------------
    def _reply_locked(self) -> bytes:
        power = briturn.POWER_ON if self.on else briturn.POWER_OFF
        flag = briturn.MODE_FLAG_RGB if self.mode == "rgb" else briturn.MODE_FLAG_WHITE
        r, g, b = self.rgb if self.mode == "rgb" else (0, 0, 0)
        ww, cw = (0, 0) if self.mode == "rgb" else (self.ww, self.cw)
        body = bytes(
            [
                0x81,
                self.model,
                power,
                self.effect,
                0x30,
                self.effect_speed,
                r,
                g,
                b,
                ww,
                0x0A,
                cw,
                flag,
            ]
        )
        return body + bytes([briturn.checksum(body)])

    def handle_frame(self, frame: bytes) -> bytes | None:
        if len(frame) < 4 or frame[-1] != briturn.checksum(frame[:-1]):
            with self.lock:
                self.bad_frames += 1
            return None

        with self.lock:
            self.frames.append(frame)
            cmd = frame[0]
            if cmd == 0x81:
                self.queries += 1
                query_number = self.queries
                bad = query_number <= self.bad_queries
                reply = self.bad_reply if bad else self._reply_locked()
                delay = self.reply_delay
            elif cmd == 0x71:
                if frame[1] == briturn.POWER_ON:
                    self.on = True
                elif frame[1] == briturn.POWER_OFF:
                    self.on = False
                reply = None
                delay = 0.0
            elif cmd == 0x31:
                flag = frame[6]
                self.effect = 0x61
                if flag == briturn.MODE_FLAG_RGB:
                    self.mode = "rgb"
                    self.rgb = (frame[1], frame[2], frame[3])
                    self.ww = 0
                    self.cw = 0
                    self.on = True
                elif flag == briturn.MODE_FLAG_WHITE:
                    self.mode = "white"
                    self.ww = frame[4]
                    self.cw = frame[5]
                    self.rgb = (0, 0, 0)
                    self.on = True
                reply = None
                delay = 0.0
            elif cmd == 0x61:
                self.mode = "rgb"
                self.effect = frame[1]
                self.effect_speed = frame[2]
                self.ww = 0
                self.cw = 0
                self.on = True
                if max(self.rgb) == 0:
                    self.rgb = (255, 255, 255)
                reply = None
                delay = 0.0
            else:
                self.bad_frames += 1
                reply = None
                delay = 0.0

        if delay:
            time.sleep(delay)
        return reply
