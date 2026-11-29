import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from jarvis_tts import Speaker, speech_chunks


class SpeechTests(unittest.TestCase):
    def test_stop_during_synthesis_does_not_play_late_audio(self):
        import numpy as np
        entered, release = threading.Event(), threading.Event()
        def synthesize(*_):
            entered.set()
            release.wait(2)
            return np.zeros(2400, dtype='float32'), 24000
        speaker = Speaker()
        speaker.natural = SimpleNamespace(synthesize=synthesize)
        try:
            with patch('sounddevice.OutputStream') as output:
                speaker.say('This test sentence must not play after Stop.')
                self.assertTrue(entered.wait(2))
                speaker.cancel()
                release.set()
                deadline = time.monotonic()+2
                while speaker.speaking.is_set() and time.monotonic()<deadline:
                    time.sleep(.01)
                output.assert_not_called()
        finally:
            release.set()
            speaker.stop()

    def test_chunking_preserves_words(self):
        text = ' '.join(['Here is a normal conversational reply.']*30)
        chunks = speech_chunks(text)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk)<=260 for chunk in chunks))
        self.assertEqual(' '.join(chunks), text)


if __name__ == '__main__':
    unittest.main()
