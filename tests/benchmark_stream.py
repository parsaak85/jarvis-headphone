"""Explicit real ESP A/V FPS and temperature measurement; no media saved."""
import argparse
import io
from pathlib import Path
import queue
import sys
import time
from PIL import Image
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app_config
from device_session import DeviceSession
from esp_control import EspController
from jarvis_telemetry import TelemetryCSV
from receiver import Receiver


def main(seconds, profile='VGA'):
    receiver = Receiver()
    events = queue.Queue()
    def notify(kind, value):
        if kind == 'telemetry':
            events.put(value)
        else:
            print(kind, value, flush=True)
    esp = EspController(notify)
    session = DeviceSession(esp, receiver, notify, dict(app_config.load(), stream_profile=profile))
    csv = TelemetryCSV(Path(__file__).resolve().parents[1]/'logs')
    receiver.start(); session.start()
    started = previous_at = time.monotonic()
    deadline = started + 50 + seconds
    begin = None
    frames0 = audio0 = last_frames = 0
    fps = 0
    temperatures, rates = [], []
    try:
        while time.monotonic()<deadline:
            try:
                data = events.get(timeout=.5)
            except queue.Empty:
                continue
            now = time.monotonic()
            if now-previous_at >= 1:
                fps = (receiver.frame_count-last_frames)/(now-previous_at)
                last_frames, previous_at = receiver.frame_count, now
            csv.append(data, fps, receiver.audio_bytes)
            if begin is None and receiver.frame_count>=15 and receiver.audio_bytes>=32000:
                begin, frames0, audio0 = now, receiver.frame_count, receiver.audio_bytes
            if begin:
                rates.append(fps)
                if data['die_c'] is not None:
                    temperatures.append(data['die_c'])
                print(f"Measured {fps:.1f} fps; die {data['die_c']} C; target {data['target_fps']}; "
                      f"thermal level {data['level']}; capture/send ms "
                      f"{data.get('capture_ms')}/{data.get('send_ms')}", flush=True)
                if now-begin>=seconds:
                    break
        assert begin is not None and rates and temperatures, 'No live stream/temperature'
        elapsed = time.monotonic()-begin
        average = (receiver.frame_count-frames0)/elapsed
        audio_rate = (receiver.audio_bytes-audio0)/elapsed/1000
        assert time.monotonic()-receiver.video_at<3 and time.monotonic()-receiver.audio_at<3, 'Stream stalled'
        size = Image.open(io.BytesIO(receiver.snapshot()[0])).size
        assert size == ((320, 240) if profile == 'QVGA' else (640, 480)), size
        print(f'PROFILE: {profile}, verified JPEG dimensions {size}', flush=True)
        print(f'RESULT: {average:.2f} average fps; {audio_rate:.1f} kB/s microphone; '
              f'die {min(temperatures):.1f}..{max(temperatures):.1f} C over {elapsed:.1f}s.', flush=True)
        print('CSV:', csv.path, flush=True)
    finally:
        session.close(); receiver.stop(); csv.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--seconds', type=int, default=60)
    parser.add_argument('--profile', choices=['VGA', 'QVGA'], default='VGA')
    args = parser.parse_args()
    main(args.seconds, args.profile)
