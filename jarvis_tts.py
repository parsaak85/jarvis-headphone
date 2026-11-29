"""Natural local Kokoro speech with cancellable playback and explicit fallback."""
from pathlib import Path
import queue
import re
import subprocess
import threading

DIRECTORY = Path(__file__).parent / 'models' / 'kokoro'


class NaturalVoice:
    def __init__(self):
        self.engine = None

    def load(self):
        if self.engine is None:
            from kokoro_onnx import Kokoro
            model, voices = DIRECTORY/'kokoro-v1.0.onnx', DIRECTORY/'voices-v1.0.bin'
            if not model.is_file() or not voices.is_file():
                raise RuntimeError('Natural voice model is missing. Run setup_natural_voice.py.')
            self.engine = Kokoro(str(model), str(voices))
        return self.engine

    def synthesize(self, text, voice='af_heart', speed=1.0):
        return self.load().create(text, voice=voice, speed=float(speed), lang='en-us')


def speech_chunks(text, maximum=260):
    text = re.sub(r'[*_`#]', '', text).strip()
    sentences = re.split(r'(?<=[.!?])\s+', text)
    chunks, current = [], ''
    for sentence in sentences:
        words = sentence.split()
        for word in words:
            if current and len(current)+len(word)+1 > maximum:
                chunks.append(current); current = ''
            current = (current+' '+word).strip()
        if len(current) >= 100:
            chunks.append(current); current = ''
    if current:
        chunks.append(current)
    return chunks


class Speaker:
    def __init__(self, notify=None, engine='kokoro', voice='af_heart', speed=1.0):
        self.enabled = True
        self.engine, self.voice, self.speed = engine, voice, speed
        self.notify = notify or (lambda *_: None)
        self.natural = NaturalVoice()
        self._queue = queue.Queue()
        self._stopped = threading.Event()
        self._process = None
        self._stream = None
        self._generation = 0
        self._lock = threading.RLock()
        self.speaking = threading.Event()
        self._fallback_warned = False
        threading.Thread(target=self._run, daemon=True).start()

    def say(self, text, engine=None, voice=None, speed=None):
        if self.enabled and not self._stopped.is_set():
            with self._lock:
                self._queue.put((self._generation, text, engine or self.engine, voice or self.voice,
                                 self.speed if speed is None else speed))

    def _cancelled(self, generation):
        return self._stopped.is_set() or generation != self._generation or not self.enabled

    def _kokoro(self, text, generation, voice, speed):
        import sounddevice as sd
        import numpy as np
        for chunk in speech_chunks(text):
            if self._cancelled(generation):
                return
            samples, rate = self.natural.synthesize(chunk, voice, speed)
            if self._cancelled(generation):
                return
            with self._lock:
                if self._cancelled(generation):
                    return
                stream = sd.OutputStream(samplerate=rate, channels=1, dtype='float32', blocksize=1024)
                self._stream = stream
            try:
                stream.start()
                for start in range(0, len(samples), 1024):
                    if self._cancelled(generation):
                        return
                    stream.write(np.asarray(samples[start:start+1024], dtype='float32').reshape(-1, 1))
                stream.stop()
            finally:
                with self._lock:
                    if self._stream is stream:
                        self._stream = None
                stream.close()

    def _windows(self, text, generation):
        script = ("[Console]::InputEncoding=[System.Text.Encoding]::UTF8; "
                  "$t=[Console]::In.ReadToEnd(); Add-Type -AssemblyName System.Speech; "
                  "$s=New-Object System.Speech.Synthesis.SpeechSynthesizer; $s.Speak($t); $s.Dispose()")
        with self._lock:
            if self._cancelled(generation):
                return
            self._process = subprocess.Popen(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', script],
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            process = self._process
        try:
            process.communicate(text.encode('utf-8'), timeout=60)
        finally:
            if process.poll() is None:
                process.kill()
            self._process = None

    def _run(self):
        while not self._stopped.is_set():
            try:
                generation, text, engine, voice, speed = self._queue.get(timeout=.2)
            except queue.Empty:
                continue
            if self._cancelled(generation):
                continue
            self.speaking.set()
            try:
                if engine == 'windows':
                    self._windows(text, generation)
                else:
                    try:
                        self._kokoro(text, generation, voice, speed)
                    except Exception as exc:
                        if not self._cancelled(generation):
                            if not self._fallback_warned:
                                self.notify('error', f'Natural voice unavailable: {exc}. Using Windows voice for now.')
                                self._fallback_warned = True
                            self._windows(text, generation)
            except Exception as exc:
                if not self._cancelled(generation):
                    self.notify('error', f'Speech output: {exc}')
            finally:
                self.speaking.clear()

    def cancel(self):
        with self._lock:
            self._generation += 1
            while not self._queue.empty():
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    break
            if self._stream:
                try:
                    self._stream.abort()
                except Exception:
                    pass
            if self._process and self._process.poll() is None:
                self._process.terminate()

    def stop(self):
        self._stopped.set()
        self.cancel()
