from io import BytesIO
import struct
import threading
import unittest
import wave
from types import SimpleNamespace

from esp_control import EspController
from jarvis_audio import AudioBuffer
from jarvis_songs import parse_song
from jarvis_voice import WakeRouter
from assistant import JarvisApp


class WakeTest(unittest.TestCase):
    def test_wake_required_and_followup_expires(self):
        router = WakeRouter()
        self.assertIsNone(router.accept('what is this song', now=1))
        self.assertEqual(router.accept('hey jarvis what is this song', now=2), ('request', 'what is this song'))
        self.assertIsNone(router.accept('what song', now=3))
        self.assertEqual(router.accept('hey jarvis', now=4), ('wake', ''))
        self.assertEqual(router.accept('what is playing', now=6), ('request', 'what is playing'))
        router.accept('jarvis', now=10)
        self.assertIsNone(router.accept('what is this song', now=19))
        self.assertIsNone(router.accept('notjarvis song', now=20))

    def test_arbitrary_requests_are_preserved_without_song_keywords(self):
        router = WakeRouter()
        self.assertEqual(router.accept('hey Jarvis explain why the sky is blue', now=1),
                         ('request', 'explain why the sky is blue'))
        router.accept('hey jarvis', now=2)
        self.assertEqual(router.accept('Help me plan my day', now=3), ('request', 'Help me plan my day'))


class AudioTest(unittest.TestCase):
    def test_rolling_stereo_wav_preserves_latest_complete_frames(self):
        buffer = AudioBuffer(seconds=1)
        buffer.reset(10, 2)
        original = struct.pack('<40h', *range(40))
        buffer.append(original[:32])
        buffer.append(original[32:])
        self.assertEqual(buffer.duration, 1)
        with wave.open(BytesIO(buffer.wav()), 'rb') as wav:
            self.assertEqual((wav.getnchannels(), wav.getframerate(), wav.getnframes()), (2, 10, 10))
            self.assertEqual(wav.readframes(10), original[-40:])


class SongTest(unittest.TestCase):
    def test_metadata_and_no_match(self):
        self.assertIsNone(parse_song({'matches': []}))
        song = parse_song({'track': {
            'title': 'Example', 'subtitle': 'Artist', 'genres': {'primary': 'Pop'},
            'url': 'https://www.shazam.com/track/example',
            'sections': [{'type': 'SONG', 'metadata': [{'title': 'Album', 'text': 'Record'},
                                                    {'title': 'Released', 'text': '2020'}]}]}})
        self.assertEqual(song.album, 'Record')
        self.assertEqual(song.released, '2020')
        self.assertIn('Example — Artist', song.describe())


class EspControlTest(unittest.TestCase):
    def test_requires_confirmed_firmware_and_rejects_serial_injection(self):
        controller = EspController(lambda *_: None)
        with self.assertRaises(RuntimeError):
            controller.start('wifi', 'secret', '192.168.1.10')
        controller.firmware_ready = True
        sent = []
        controller.send = sent.append
        with self.assertRaises(ValueError):
            controller.start('wifi\nSTART', 'secret', '192.168.1.10')
        self.assertEqual(sent, [])
        controller.start('wifi', 'secret', '192.168.1.10')
        self.assertEqual(sent, ['SSID wifi', 'PASSWORD secret', 'HOST 192.168.1.10', 'START'])

    def test_stop_everything_still_stops_audio_if_usb_stop_fails(self):
        app = JarvisApp.__new__(JarvisApp)
        calls = []
        app.generation = 0
        app.cancel_events = []
        app.current_cancel = threading.Event()
        app.speaker = SimpleNamespace(cancel=lambda: calls.append('speaker'))
        app.receiver = SimpleNamespace(set_enabled=lambda enabled: calls.append(('receiver', enabled)))
        def fail_usb():
            raise OSError('USB unplugged')
        app.session = SimpleNamespace(enabled=threading.Event(), pause=fail_usb)
        app.voice = SimpleNamespace(stop=lambda: calls.append('voice'))
        app.mic = SimpleNamespace(stop=lambda: calls.append('mic'))
        app.system = SimpleNamespace(stop=lambda: calls.append('system'))
        app.background = lambda action: action()
        app.notify = lambda *_: None
        app.stop_all()
        self.assertIn(('receiver', False), calls)
        self.assertEqual(calls[-3:], ['voice', 'mic', 'system'])

    def test_failed_stop_also_disables_keepalives(self):
        controller = EspController(lambda *_: None)
        controller.serial = SimpleNamespace(is_open=True)
        def fail_send(_):
            raise OSError('Serial write failed')
        controller.send = fail_send
        with self.assertRaises(OSError):
            controller.stop_streams()
        self.assertTrue(controller._stop.is_set())


if __name__ == '__main__':
    unittest.main()
