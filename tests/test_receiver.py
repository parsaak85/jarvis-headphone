import socket
import time
import unittest

from receiver import Receiver


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def connect(port):
    for _ in range(50):
        try:
            return socket.create_connection(("127.0.0.1", port), timeout=1)
        except ConnectionRefusedError:
            time.sleep(0.02)
    raise AssertionError(f"receiver did not listen on {port}")


class ReceiverTransportTest(unittest.TestCase):
    def test_disabled_by_default_and_stop_closes_active_stream(self):
        video_port, audio_port = free_port(), free_port()
        receiver = Receiver('127.0.0.1', video_port, audio_port)
        self.assertFalse(receiver.enabled.is_set())
        receiver.start()
        try:
            with connect(video_port) as video:
                self.assertEqual(video.recv(1), b'')
            receiver.set_enabled(True)
            with connect(video_port) as video:
                video.sendall(b'\x00\x00')
                deadline = time.monotonic() + 1
                while not receiver.connections and time.monotonic() < deadline:
                    time.sleep(.01)
                receiver.set_enabled(False)
                self.assertEqual(video.recv(1), b'')
        finally:
            receiver.stop()

    def test_fragmented_frames_audio_and_reconnect(self):
        video_port, audio_port = free_port(), free_port()
        receiver = Receiver("127.0.0.1", video_port, audio_port)
        receiver.set_enabled(True)
        receiver.start()
        try:
            jpeg = b"\xff\xd8fake-jpeg\xff\xd9"
            packet = len(jpeg).to_bytes(4, "big") + jpeg
            with connect(video_port) as video:
                for part in (packet[:2], packet[2:5], packet[5:]):
                    video.sendall(part)
            with connect(audio_port) as audio:
                audio.sendall(b"\x01")
                audio.sendall(b"\x00\xff\x7f")
            with connect(video_port) as video:
                video.sendall(packet)
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                image, frames, audio_bytes, *_ = receiver.snapshot()
                if frames == 2 and audio_bytes == 4:
                    break
                time.sleep(0.01)
            self.assertEqual(image, jpeg)
            self.assertEqual(frames, 2)
            self.assertEqual(audio_bytes, 4)
            self.assertEqual(receiver.recent_audio(), b"\x01\x00\xff\x7f")
        finally:
            receiver.stop()


if __name__ == "__main__":
    unittest.main()
