"""Local wake/transcription and the public natural-speech output interface."""
from __future__ import annotations

import json
from pathlib import Path
import queue
import re
import subprocess
import threading
import time


MODEL_DIR = Path(__file__).parent / 'models' / 'vosk-model-small-en-us-0.15'


def song_intent(text):
    words = set(re.findall(r'[a-z]+', text.lower()))
    return bool(words & {'song', 'music', 'track', 'playing'})


class WakeRouter:
    def __init__(self):
        self.armed_until = 0.0

    def accept(self, text, now=None):
        now = time.monotonic() if now is None else now
        text = text.strip()
        wake = re.search(r'\b(?:hey\s+)?jarvis\b', text, re.IGNORECASE)
        if wake:
            self.armed_until = now + 8
            request = text[wake.end():].strip(' ,.!?:;-')
            if request:
                self.armed_until = 0
                return ('request', request)
            return ('wake', '')
        if now < self.armed_until and text:
            self.armed_until = 0
            return ('request', text)
        return None


class VoiceListener:
    def __init__(self, notify):
        self.notify = notify
        self.active = False
        self._queue = queue.Queue(maxsize=60)
        self._stop = threading.Event()
        self._thread = None
        self._model = None
        self.suppressed = lambda: False

    def feed(self, pcm, rate=16000):
        if self.active and not self.suppressed():
            try:
                self._queue.put_nowait((pcm, rate))
            except queue.Full:
                pass

    def start(self):
        if self.active:
            return
        if not (MODEL_DIR / 'am' / 'final.mdl').is_file():
            raise RuntimeError('Wake model is not installed. Run Install Jarvis.cmd to download it.')
        try:
            import vosk
        except ImportError as exc:
            raise RuntimeError('Vosk is missing. Run Install Jarvis.cmd.') from exc
        if self._model is None:
            self._model = vosk.Model(str(MODEL_DIR))
        self._stop.clear()
        self.active = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        from vosk import KaldiRecognizer
        recognizer = KaldiRecognizer(self._model, 16000)
        router = WakeRouter()
        conversion_state = None
        previous_rate = None
        try:
            while not self._stop.is_set():
                try:
                    pcm, rate = self._queue.get(timeout=.2)
                except queue.Empty:
                    continue
                if rate != 16000:
                    import audioop
                    if previous_rate != rate:
                        conversion_state = None
                    pcm, conversion_state = audioop.ratecv(pcm, 2, 1, rate, 16000, conversion_state)
                    previous_rate = rate
                if recognizer.AcceptWaveform(pcm):
                    text = json.loads(recognizer.Result()).get('text', '')
                    if text:
                        action = router.accept(text)
                        if action:
                            self.notify(*action)
        except Exception as exc:
            self.notify('error', f'Wake listening stopped: {exc}')
        finally:
            self.active = False

    def stop(self):
        self.active = False
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        while not self._queue.empty():
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break


from jarvis_tts import Speaker  # Backward-compatible public import.
