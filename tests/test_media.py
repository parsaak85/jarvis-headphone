import audioop
from io import BytesIO
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest

from PIL import Image
from esp_control import EspController
from jarvis_media import MediaCapture, media_intent
from jarvis_voice import WakeRouter


class MediaTests(unittest.TestCase):
    def test_camera_profile_requires_current_firmware_and_known_resolution(self):
        esp = EspController(lambda *_: None)
        sent = []
        esp.send = sent.append
        with self.assertRaises(RuntimeError):
            esp.set_profile('QVGA')
        esp._handle_line('JARVIS_SENSE_V5')
        esp.set_profile('QVGA')
        esp.set_profile('VGA')
        with self.assertRaises(ValueError):
            esp.set_profile('UXGA')
        self.assertEqual(sent, ['PROFILE QVGA', 'PROFILE VGA'])

    def test_capture_commands_require_wake_in_voice_router(self):
        router = WakeRouter()
        self.assertIsNone(router.accept('start recording', now=1))
        for phrase, expected in [('hey jarvis start recording', 'start_recording'),
                                 ('hey jarvis take a photo', 'capture_photo'),
                                 ('hey jarvis stop recording', 'stop_recording')]:
            event = router.accept(phrase, now=2)
            self.assertEqual(media_intent(event[1]), expected)
        self.assertIsNone(media_intent('explain how video recording works'))
        self.assertIsNone(media_intent('do not start recording'))

    def test_fresh_photo_and_stale_frame_rejection(self):
        with tempfile.TemporaryDirectory() as directory:
            data = BytesIO(); Image.new('RGB', (64, 48), 'red').save(data, 'JPEG')
            receiver = SimpleNamespace(enabled=threading.Event())
            receiver.enabled.set()
            receiver.snapshot = lambda: (data.getvalue(), 1, 0, time.monotonic(), time.monotonic(), 0, None)
            media = MediaCapture(receiver, lambda *_: None, directory)
            path = Path(media.capture_photo()['path'])
            with Image.open(path) as image:
                self.assertEqual(image.size, (64, 48))
            self.assertTrue(media.set_rotation(90))
            with Image.open(media.capture_photo()['path']) as image:
                self.assertEqual(image.size, (48, 64))
            receiver.snapshot = lambda: (data.getvalue(), 1, 0, time.monotonic()-10, 0, 0, None)
            with self.assertRaises(RuntimeError):
                media.capture_photo()
            media.close()

    def test_mp4_preserves_elapsed_time_and_contains_real_audio_samples(self):
        import imageio_ffmpeg
        with tempfile.TemporaryDirectory() as directory:
            data = BytesIO(); Image.new('RGB', (64, 48), 'blue').save(data, 'JPEG')
            receiver = SimpleNamespace(enabled=threading.Event())
            receiver.enabled.set()
            receiver.snapshot = lambda: (data.getvalue(), 1, 0, time.monotonic(), time.monotonic(), 0, None)
            media = MediaCapture(receiver, lambda *_: None, directory)
            self.assertTrue(media.set_rotation(90))
            start = time.monotonic()
            try:
                self.assertIn('started', media.start_recording()['response'])
                self.assertFalse(media.set_rotation(180))
                for _ in range(12):
                    media.feed_audio(b'\x00\x10\x00\xf0'*800)
                    time.sleep(.1)
                result = media.stop_recording()
                elapsed = time.monotonic()-start
                path = Path(result['path'])
                self.assertTrue(path.is_file())
                video = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), '-v', 'error', '-i', str(path),
                    '-map', '0:v:0', '-frames:v', '1', '-f', 'image2pipe', '-c:v', 'png', 'pipe:1'],
                    capture_output=True, check=True)
                with Image.open(BytesIO(video.stdout)) as image:
                    self.assertEqual(image.size, (48, 64))
                decoded = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), '-v', 'error', '-i', str(path),
                    '-vn', '-f', 's16le', '-acodec', 'pcm_s16le', '-ac', '1', '-ar', '16000', 'pipe:1'],
                    capture_output=True, check=True)
                self.assertGreater(audioop.rms(decoded.stdout, 2), 100)
                duration = len(decoded.stdout)/32000
                self.assertLess(abs(duration-elapsed), .5)
                self.assertFalse(any(p.name.startswith('.recording-') for p in Path(directory).iterdir()))
                self.assertFalse(media.active)
                self.assertIn('no recording', media.stop_recording()['response'])
            finally:
                media.close()

    def test_v5_temperature_controls_stream_and_camera_state(self):
        events = []
        esp = EspController(lambda *event: events.append(event))
        esp._handle_line('JARVIS_SENSE_V3')
        self.assertFalse(esp.firmware_ready)
        esp._handle_line('JARVIS_SENSE_V4')
        self.assertFalse(esp.firmware_ready)
        esp._handle_line('JARVIS_SENSE_V5')
        self.assertTrue(esp.firmware_ready)
        data = dict(die_c=48.2, uptime_ms=2000, running=True, wifi=True, camera=True,
                    mic=True, level=0, thermal_pause=False, target_fps=10, quality=20,
                    rssi=-30, heap=200000, frames=20, audio_bytes=64000)
        esp._handle_line('TELEMETRY ' + json.dumps(data))
        self.assertTrue(esp.streaming)
        self.assertTrue(esp.camera_active)
        self.assertEqual(esp.telemetry['die_c'], 48.2)
        self.assertEqual(events[-1], ('telemetry', data))


if __name__ == '__main__':
    unittest.main()
