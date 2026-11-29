"""Windows playback/microphone capture. Nothing starts on import."""
from __future__ import annotations

from collections import deque
from io import BytesIO
import math
import struct
import threading
import wave


class AudioBuffer:
    def __init__(self, seconds=15):
        self.seconds = seconds
        self.rate = 16000
        self.channels = 1
        self.lock = threading.Lock()
        self.chunks = deque()
        self.size = 0
        self.level = 0.0

    def reset(self, rate, channels):
        with self.lock:
            self.rate, self.channels = rate, channels
            self.chunks.clear()
            self.size = 0
            self.level = 0.0

    def append(self, pcm):
        if not pcm:
            return
        # Sample a subset for the UI meter; preserve the complete PCM for recognition.
        values = [x[0] for x in struct.iter_unpack('<h', pcm)][::16]
        level = math.sqrt(sum(x*x for x in values) / max(1, len(values))) / 32768
        with self.lock:
            self.chunks.append(pcm)
            self.size += len(pcm)
            limit = int(self.seconds * self.rate * self.channels * 2)
            while self.size > limit and self.chunks:
                excess = self.size - limit
                first = self.chunks.popleft()
                remove = min(excess, len(first))
                self.size -= remove
                if remove < len(first):
                    self.chunks.appendleft(first[remove:])
            self.level = level

    @property
    def duration(self):
        with self.lock:
            return self.size / (self.rate * self.channels * 2)

    def wav(self, seconds=10):
        with self.lock:
            data = b''.join(self.chunks)[-int(seconds * self.rate * self.channels * 2):]
            rate, channels = self.rate, self.channels
        if not data:
            raise RuntimeError('No audio captured yet. Play music on the selected output device.')
        out = BytesIO()
        with wave.open(out, 'wb') as wav:
            wav.setnchannels(channels)
            wav.setsampwidth(2)
            wav.setframerate(rate)
            wav.writeframes(data)
        return out.getvalue()


def list_audio_devices():
    import pyaudiowpatch as pa
    with pa.PyAudio() as p:
        outputs = [(int(d['index']), d['name']) for d in p.get_loopback_device_info_generator()]
        inputs = [(int(d['index']), d['name']) for d in p.get_device_info_generator()
                  if d['maxInputChannels'] > 0 and not d.get('isLoopbackDevice', False)]
    return outputs, inputs


class AudioCapture:
    """One capture device, opened explicitly by Start. System audio uses WASAPI loopback."""
    def __init__(self, kind, notify, on_pcm=None):
        self.kind = kind
        self.notify = notify
        self.on_pcm = on_pcm
        self.buffer = AudioBuffer()
        self.active = False
        self.device_name = ''
        self._p = None
        self._stream = None
        self._lock = threading.RLock()

    def start(self, device_index=None):
        with self._lock:
            if self.active:
                return
            try:
                import pyaudiowpatch as pa
            except ImportError as exc:
                raise RuntimeError('Audio package missing. Run Install Jarvis.cmd first.') from exc
            self._p = pa.PyAudio()
            try:
                if device_index is not None:
                    device = self._p.get_device_info_by_index(device_index)
                elif self.kind == 'system':
                    device = self._p.get_default_wasapi_loopback()
                else:
                    device = self._p.get_default_input_device_info()
                if self.kind == 'system' and not device.get('isLoopbackDevice'):
                    raise RuntimeError('Choose a WASAPI loopback playback device.')
                rate = int(device['defaultSampleRate'])
                channels = int(device['maxInputChannels']) if self.kind == 'system' else 1
                if channels < 1:
                    raise RuntimeError('This device has no capture channels.')
                self.buffer.reset(rate, channels)
                self.device_name = device['name']

                def callback(data, frames, timing, status):
                    self.buffer.append(data)
                    if self.on_pcm:
                        self.on_pcm(data, rate)
                    return (None, pa.paContinue)

                self._stream = self._p.open(
                    format=pa.paInt16, channels=channels, rate=rate, input=True,
                    input_device_index=int(device['index']), frames_per_buffer=1024,
                    stream_callback=callback)
                self.active = True
            except Exception:
                self._cleanup()
                raise
        self.notify('status', f'{self.kind.capitalize()} audio ON: {self.device_name}')

    def _cleanup(self):
        if self._stream is not None:
            try:
                self._stream.stop_stream()
            finally:
                self._stream.close()
                self._stream = None
        if self._p is not None:
            self._p.terminate()
            self._p = None
        self.active = False

    def stop(self):
        with self._lock:
            self._cleanup()
        self.buffer.reset(16000, 1)
