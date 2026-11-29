"""Validated temperature telemetry and metadata-only CSV export."""
import csv
from datetime import datetime
import json
import math
from pathlib import Path

FIELDS = ('time', 'die_c', 'uptime_ms', 'running', 'wifi', 'camera', 'mic', 'level',
          'thermal_pause', 'target_fps', 'quality', 'rssi', 'heap', 'frames', 'audio_bytes',
          'pc_fps', 'pc_audio_bytes', 'profile', 'capture_ms', 'send_ms')


def parse_telemetry(line):
    if not line.startswith('TELEMETRY '):
        return None
    data = json.loads(line[10:])
    if not isinstance(data, dict):
        raise ValueError('Telemetry must be an object')
    for key in ('running', 'wifi', 'camera', 'mic', 'thermal_pause'):
        if type(data.get(key)) is not bool:
            raise ValueError(f'Invalid {key}')
    for key in ('uptime_ms', 'level', 'target_fps', 'quality', 'rssi', 'heap', 'frames', 'audio_bytes'):
        if type(data.get(key)) is not int:
            raise ValueError(f'Invalid {key}')
    if data['level'] not in (0, 1, 2):
        raise ValueError('Invalid governor level')
    if 'profile' in data and data['profile'] not in ('VGA', 'QVGA'):
        raise ValueError('Invalid camera profile')
    for key in ('capture_ms', 'send_ms'):
        if key in data and (type(data[key]) not in (int, float)
                            or not math.isfinite(data[key]) or data[key] < 0):
            raise ValueError(f'Invalid {key}')
    temperature = data.get('die_c')
    if temperature is not None and (type(temperature) not in (int, float)
                                  or not math.isfinite(temperature) or not 0 <= temperature <= 125):
        raise ValueError('Invalid die temperature')
    return {key: data[key] for key in FIELDS if key in data}


class TelemetryCSV:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.file = None
        self.path = None

    def append(self, telemetry, pc_fps, pc_audio_bytes):
        if self.file is None:
            self.directory.mkdir(parents=True, exist_ok=True)
            self.path = self.directory / datetime.now().strftime('thermal-%Y%m%d-%H%M%S-%f.csv')
            self.file = self.path.open('x', newline='', encoding='utf-8')
            self.writer = csv.DictWriter(self.file, fieldnames=FIELDS, extrasaction='ignore')
            self.writer.writeheader()
        row = dict(telemetry, time=datetime.now().astimezone().isoformat(timespec='seconds'),
                   pc_fps=round(pc_fps, 2), pc_audio_bytes=pc_audio_bytes)
        self.writer.writerow(row)
        self.file.flush()

    def close(self):
        if self.file:
            self.file.close()
            self.file = None
