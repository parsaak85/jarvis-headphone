"""Feature handlers. Register new tools here as the assistant grows."""
from dataclasses import asdict
import time

from assistant_core import Tool, ToolRegistry
from jarvis_songs import identify_song


def build_tools(app):
    registry = ToolRegistry()

    def identify():
        cancel = app.current_cancel
        if cancel.is_set():
            return {'cancelled': True}
        app.notify('log', 'Listening to laptop system audio for 10 seconds…')
        try:
            app.system.start(app.config.get('output_device'))
            deadline = time.monotonic() + 20
            while app.system.buffer.duration < 10:
                if cancel.wait(.1):
                    return {'cancelled': True}
                if time.monotonic() > deadline:
                    return {'error': 'No system audio arrived. Play the song on the selected playback device.'}
            wav = app.system.buffer.wav(10)
        finally:
            app.system.stop()
        if cancel.is_set():
            return {'cancelled': True}
        app.notify('log', 'Matching the song online…')
        song = identify_song(wav)
        if cancel.is_set():
            return {'cancelled': True}
        if not song:
            return {'matched': False, 'response': 'I couldn’t find a confident song match. Try a clearer section.'}
        app.notify('song_details', song.describe())
        return {'matched': True, **asdict(song), 'response': song.describe()}

    def status():
        snapshot = app.receiver.snapshot()
        return {'esp': app.esp.state, 'camera_frames': snapshot[1],
                'wake_listening': app.voice.active, 'system_audio_capture': app.system.active,
                'recording': app.media.active, 'temperature': app.esp.telemetry}

    registry.register(Tool('identify_song', 'Identify music currently playing on the laptop by capturing system playback audio '
                           'and matching its fingerprint online. Returns title, artist and available song metadata.', identify))
    registry.register(Tool('get_status', 'Read the actual current ESP connection and audio capture status.', status))
    registry.register(Tool('capture_photo', 'Take and save a photo from the current ESP camera.', app.media.capture_photo))
    registry.register(Tool('start_recording', 'Start saving ESP camera video with its microphone audio to an MP4 on the PC.',
                           app.media.start_recording))
    registry.register(Tool('stop_recording', 'Stop and save the current video recording without stopping the live stream.',
                           app.media.stop_recording))
    return registry
