"""Persist ordinary settings; Wi-Fi passwords remain in memory."""
import json
from pathlib import Path

FILE = Path(__file__).parent / 'jarvis-settings.json'
DEFAULTS = {'model': 'qwen3:1.7b', 'voice_source': 'esp', 'use_windows_wifi': True,
            'com_port': '', 'pc_ip': '', 'ssid': '', 'output_device': None, 'input_device': None,
            'spoken_replies': True, 'tts_engine': 'kokoro', 'tts_voice': 'af_heart', 'tts_speed': 1.0,
            'stream_profile': 'VGA', 'camera_rotation': 90}


def load():
    result = DEFAULTS.copy()
    try:
        saved = json.loads(FILE.read_text(encoding='utf-8'))
        result.update({k: saved[k] for k in DEFAULTS if k in saved})
    except (OSError, ValueError, TypeError):
        pass
    if type(result['camera_rotation']) is not int or result['camera_rotation'] not in (0, 90, 180, 270):
        result['camera_rotation'] = DEFAULTS['camera_rotation']
    result['password'] = ''
    return result


def save(config):
    FILE.write_text(json.dumps({k: config[k] for k in DEFAULTS}, indent=2), encoding='utf-8')
