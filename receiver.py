"""Native Windows receiver for XIAO ESP32S3 Sense camera and microphone.

The board connects to two TCP ports. Video is length-prefixed JPEG; audio is
raw 16 kHz, mono, signed 16-bit little-endian PCM. Receiver.latest_jpeg and
Receiver.recent_audio() are the handoff points for later VLM/voice processing.
"""

from __future__ import annotations

import argparse
import array
from collections import deque
import math
import socket
import threading
import time

RATE = 16_000
MAX_JPEG = 2_000_000


def read_exact(conn: socket.socket, count: int) -> bytes | None:
    parts = bytearray()
    while len(parts) < count:
        block = conn.recv(count - len(parts))
        if not block:
            return None
        parts.extend(block)
    return bytes(parts)


class Receiver:
    def __init__(self, host: str = "0.0.0.0", video_port: int = 8765,
                 audio_port: int = 8766) -> None:
        self.host = host
        self.video_port = video_port
        self.audio_port = audio_port
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.enabled = threading.Event()
        self.connections: set[socket.socket] = set()
        self.on_audio = None
        self.latest_jpeg: bytes | None = None
        self.frame_count = 0
        self.audio_bytes = 0
        self.video_at = 0.0
        self.audio_at = 0.0
        self.level = 0.0
        self.audio_chunks: deque[bytes] = deque()
        self.audio_buffer_bytes = 0
        self.listen = False
        self.player = None
        self.player_error: str | None = None
        self.server_error: str | None = None
        self.threads: list[threading.Thread] = []

    def start(self) -> None:
        for port, handler in ((self.video_port, self._read_video),
                              (self.audio_port, self._read_audio)):
            thread = threading.Thread(target=self._serve, args=(port, handler),
                                      daemon=True)
            thread.start()
            self.threads.append(thread)

    def stop(self) -> None:
        self.stop_event.set()
        self.set_enabled(False)
        self.set_listen(False)

    def set_enabled(self, enabled: bool) -> None:
        if enabled:
            self.enabled.set()
            return
        self.enabled.clear()
        with self.lock:
            connections = list(self.connections)
            self.video_at = self.audio_at = self.level = 0.0
        for conn in connections:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def set_listen(self, enabled: bool) -> None:
        with self.lock:
            self.listen = enabled
        if enabled and self.player is None:
            try:
                import sounddevice as sd
                self.player = sd.RawOutputStream(
                    samplerate=RATE, channels=1, dtype="int16", blocksize=0)
                self.player.start()
                self.player_error = None
            except Exception as exc:
                with self.lock:
                    self.listen = False
                self.player_error = str(exc)
        elif not enabled and self.player is not None:
            self.player.stop()
            self.player.close()
            self.player = None

    def recent_audio(self) -> bytes:
        with self.lock:
            return b"".join(self.audio_chunks)

    def snapshot(self) -> tuple[bytes | None, int, int, float, float, float, str | None]:
        with self.lock:
            return (self.latest_jpeg, self.frame_count, self.audio_bytes,
                    self.video_at, self.audio_at, self.level, self.server_error)

    def _serve(self, port: int, handler) -> None:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
                server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                server.bind((self.host, port))
                server.listen(1)
                server.settimeout(1.0)
                while not self.stop_event.is_set():
                    try:
                        conn, _ = server.accept()
                    except socket.timeout:
                        continue
                    with conn:
                        if not self.enabled.is_set():
                            continue
                        conn.settimeout(3)
                        with self.lock:
                            self.connections.add(conn)
                        try:
                            handler(conn)
                        except (ConnectionError, OSError, ValueError):
                            pass  # An interrupted stream reconnects automatically.
                        finally:
                            with self.lock:
                                self.connections.discard(conn)
        except OSError as exc:
            with self.lock:
                self.server_error = f"Port {port}: {exc}"

    def _read_video(self, conn: socket.socket) -> None:
        while not self.stop_event.is_set() and self.enabled.is_set():
            header = read_exact(conn, 4)
            if header is None:
                return
            length = int.from_bytes(header, "big")
            if not 4 <= length <= MAX_JPEG:
                raise ValueError(f"Invalid JPEG length: {length}")
            jpeg = read_exact(conn, length)
            if jpeg is None:
                return
            with self.lock:
                self.latest_jpeg = jpeg
                self.frame_count += 1
                self.video_at = time.monotonic()

    def _read_audio(self, conn: socket.socket) -> None:
        leftover = b""
        while not self.stop_event.is_set() and self.enabled.is_set():
            block = conn.recv(4096)
            if not block:
                return
            block = leftover + block
            leftover = block[len(block) & ~1:]
            block = block[:len(block) & ~1]
            if not block:
                continue
            samples = array.array("h")
            samples.frombytes(block)
            level = math.sqrt(sum(value * value for value in samples) / len(samples)) / 32768
            with self.lock:
                self.audio_chunks.append(block)
                self.audio_buffer_bytes += len(block)
                while self.audio_buffer_bytes > RATE * 2 * 5:
                    self.audio_buffer_bytes -= len(self.audio_chunks.popleft())
                self.audio_bytes += len(block)
                self.audio_at = time.monotonic()
                self.level = level
                listen = self.listen
            if self.on_audio:
                self.on_audio(block, RATE)
            if listen and self.player is not None:
                try:
                    self.player.write(block)
                except Exception as exc:
                    self.player_error = str(exc)
                    with self.lock:
                        self.listen = False


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="0.0.0.0", help="listen address")
    parser.add_argument("--video-port", type=int, default=8765)
    parser.add_argument("--audio-port", type=int, default=8766)
    args = parser.parse_args()
    from assistant import JarvisApp
    JarvisApp(args.host, args.video_port, args.audio_port).run()


if __name__ == "__main__":
    main()
