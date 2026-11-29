"""Local JPEG photos and MP4 recordings with ESP microphone audio."""
from datetime import datetime
from io import BytesIO
from PIL import Image
from pathlib import Path
import queue
import re
import shutil
import subprocess
import threading
import time
import wave


def rotate_frame(image, degrees):
    if not degrees:
        return image
    return image.transpose({90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180,
                            270: Image.Transpose.ROTATE_90}[degrees])


def media_intent(text):
    """Fast paths for exact capture commands, including while the LLM is busy."""
    text = re.sub(r'[^a-z\s]', '', text.lower()).strip()
    text = re.sub(r'^(?:hey\s+)?jarvis\s+', '', text)
    text = re.sub(r'^please\s+|\s+please$', '', text).strip()
    if re.fullmatch(r'(?:start|begin) (?:recording(?: (?:a )?video)?|(?:a )?video recording)|record(?: (?:a )?video)?', text):
        return 'start_recording'
    if re.fullmatch(r'(?:stop|end|finish) (?:the )?(?:recording(?: (?:the )?video)?|(?:video|camera) recording)', text):
        return 'stop_recording'
    if re.fullmatch(r'(?:take|capture|snap)(?: (?:a|the))? (?:photo|picture|photograph)|capture photo|snapshot', text):
        return 'capture_photo'
    return None


class MediaCapture:
    def __init__(self, receiver, notify, directory=None):
        self.receiver, self.notify = receiver, notify
        self.directory = Path(directory) if directory else Path(__file__).parent / 'captures'
        self.lock = threading.Lock()
        self.state = 'idle'
        self.thread = None
        self.stop_event = threading.Event()
        self.ready = threading.Event()
        self.audio = queue.Queue(maxsize=200)
        self.path = None
        self.error = None
        self.started = 0
        self.closed = False
        self.fps = 30
        self.rotation = 0

    def set_rotation(self, degrees):
        with self.lock:
            if self.state != 'idle':
                return False
            self.rotation = degrees
            return True

    @property
    def active(self):
        with self.lock:
            return self.state in ('starting', 'recording', 'finalizing')

    def _frame(self):
        jpeg, _, _, video_at, audio_at, _, _ = self.receiver.snapshot()
        if not self.receiver.enabled.is_set() or not jpeg or time.monotonic()-video_at > 3:
            raise RuntimeError('No fresh ESP camera frame. Connect the ESP and wait for the preview.')
        return jpeg, video_at, audio_at

    def _name(self, prefix, suffix):
        self.directory.mkdir(parents=True, exist_ok=True)
        return self.directory / (datetime.now().strftime(prefix + '-%Y%m%d-%H%M%S-%f') + suffix)

    def capture_photo(self):
        if self.closed:
            raise RuntimeError('Jarvis is closing')
        jpeg, _, _ = self._frame()
        with Image.open(BytesIO(jpeg)) as image:
            rotation = self.rotation
            if rotation:
                output = BytesIO()
                rotate_frame(image, rotation).save(output, 'JPEG', quality=95, subsampling=0)
                jpeg = output.getvalue()
            else:
                image.verify()
        path = self._name('photo', '.jpg')
        with path.open('xb') as output:
            output.write(jpeg)
        self.notify('log', f'Photo saved: {path}')
        return {'response': 'Photo saved.', 'path': str(path)}

    def feed_audio(self, pcm, rate=16000):
        with self.lock:
            accepting = self.state in ('starting', 'recording') and not self.stop_event.is_set()
        if accepting and rate == 16000:
            try:
                self.audio.put_nowait((bytes(pcm), time.monotonic()))
            except queue.Full:
                self.error = 'Recording stopped because the audio writer could not keep up.'
                self.stop_event.set()

    def start_recording(self):
        jpeg, _, audio_at = self._frame()
        if time.monotonic()-audio_at > 3:
            raise RuntimeError('No fresh ESP microphone audio for recording')
        with self.lock:
            if self.closed:
                raise RuntimeError('Jarvis is closing')
            if self.state != 'idle':
                return {'response': 'A recording is already running or being saved.'}
            self.state = 'starting'
            self.path = self._name('video', '.mp4')
            self.error = None
            self.stop_event.clear()
            self.ready.clear()
            self.audio = queue.Queue(maxsize=200)
            self.started = time.monotonic()
            self.thread = threading.Thread(target=self._run, args=(jpeg, self.rotation), daemon=True)
            self.thread.start()
        if not self.ready.wait(10):
            self.stop_event.set()
            raise RuntimeError('Video encoder did not start in time')
        if self.error:
            raise RuntimeError(self.error)
        return {'response': 'Recording started.'}

    def _run(self, first_jpeg, rotation):
        import imageio_ffmpeg
        work = self.directory / ('.recording-' + self.path.stem)
        writer = wav = None
        success = False
        frames, sample_cursor = 0, 0
        fps, rate = self.fps, 16000
        try:
            work.mkdir()
            initial = rotate_frame(Image.open(BytesIO(first_jpeg)), rotation).convert('RGB')
            size = initial.size
            writer = imageio_ffmpeg.write_frames(str(work / 'video.mp4'), size, fps=fps,
                codec='libx264', pix_fmt_in='rgb24', pix_fmt_out='yuv420p',
                macro_block_size=2, ffmpeg_log_level='error',
                output_params=['-preset', 'veryfast', '-crf', '23'])
            writer.send(None)
            wav = wave.open(str(work / 'audio.wav'), 'wb')
            wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(rate)
            writer.send(initial.tobytes())
            frames = 1
            with self.lock:
                self.state = 'recording'
            self.ready.set()
            while not self.stop_event.is_set():
                while True:
                    try:
                        pcm, arrival = self.audio.get_nowait()
                    except queue.Empty:
                        break
                    count = len(pcm)//2
                    target = max(0, round((arrival-self.started)*rate)-count)
                    # First packet alignment and genuine network gaps get silence;
                    # normal packet jitter does not trim or stretch microphone PCM.
                    if sample_cursor == 0 or target-sample_cursor > rate//3:
                        gap = max(0, target-sample_cursor)
                        wav.writeframesraw(bytes(gap*2))
                        sample_cursor += gap
                    wav.writeframesraw(pcm[:count*2])
                    sample_cursor += count
                now = time.monotonic()
                jpeg, _, _, video_at, audio_at, _, _ = self.receiver.snapshot()
                if not self.receiver.enabled.is_set() or now-video_at > 3 or now-audio_at > 3:
                    self.notify('log', 'Recording ended because the ESP camera/microphone stream stopped.')
                    self.stop_event.set()
                    break
                due = max(1, int((now-self.started)*fps)+1)
                if frames < due:
                    image = rotate_frame(Image.open(BytesIO(jpeg or first_jpeg)), rotation).convert('RGB')
                    if image.size != size:
                        image = image.resize(size)
                    pixels = image.tobytes()
                    # Repeat the latest frame on the PC to preserve real elapsed
                    # time when source FPS changes with thermal throttling.
                    while frames < due:
                        writer.send(pixels)
                        frames += 1
                self.stop_event.wait(max(.001, self.started+frames/fps-time.monotonic()))
            with self.lock:
                self.state = 'finalizing'
            # Drain microphone packets already received before Stop.
            while not self.audio.empty():
                pcm, _ = self.audio.get_nowait()
                wav.writeframesraw(pcm[:len(pcm)//2*2]); sample_cursor += len(pcm)//2
            duration = max(1, frames)/fps
            if sample_cursor < round(duration*rate):
                wav.writeframesraw(bytes((round(duration*rate)-sample_cursor)*2))
            wav.close(); wav = None
            writer.close(); writer = None
            if not frames:
                raise RuntimeError('No camera frames were encoded')
            partial = work / 'completed.mp4'
            result = subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), '-hide_banner', '-loglevel', 'error',
                '-i', str(work/'video.mp4'), '-i', str(work/'audio.wav'), '-c:v', 'copy',
                '-c:a', 'aac', '-t', str(duration), '-movflags', '+faststart', str(partial)],
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=60,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            if result.returncode:
                raise RuntimeError('Recording mux failed: ' + result.stderr.decode(errors='replace')[-500:])
            partial.replace(self.path)
            success = True
            self.notify('log', f'Recording saved: {self.path}')
        except Exception as exc:
            self.error = str(exc)
            self.notify('error', f'Recording: {exc}. Temporary data, if any, is in {work}')
        finally:
            if wav:
                try:
                    wav.close()
                except OSError as exc:
                    self.error = self.error or str(exc)
            if writer:
                try:
                    writer.close()
                except Exception:
                    pass
            if success:
                # Only the unique, generated directory for this recording.
                try:
                    if work.resolve().parent != self.directory.resolve() or not work.name.startswith('.recording-'):
                        raise OSError('Unexpected recording cleanup path')
                    shutil.rmtree(work)
                except OSError as exc:
                    self.notify('error', f'Recording saved, but temporary-file cleanup failed: {exc}')
            with self.lock:
                self.state = 'idle'
            self.ready.set()

    def stop_recording(self):
        with self.lock:
            thread, state = self.thread, self.state
            self.stop_event.set()
        if state == 'idle':
            return {'response': 'There is no recording running.'}
        if thread and thread is not threading.current_thread():
            thread.join(timeout=70)
        if thread and thread.is_alive():
            raise RuntimeError('Recording is still being saved; check the log shortly')
        if self.error:
            raise RuntimeError(self.error)
        return {'response': 'Recording saved.', 'path': str(self.path)}

    def close(self):
        self.closed = True
        return self.stop_recording()
