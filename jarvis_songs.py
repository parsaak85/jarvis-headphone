"""Song matching and metadata normalization."""
import asyncio
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import threading
from jarvis_network import internet_proxy

_ffmpeg_lock = threading.Lock()


def ensure_ffmpeg():
    with _ffmpeg_lock:
        if shutil.which('ffmpeg'):
            return
        import imageio_ffmpeg
        folder = Path(__file__).parent / 'tools' / 'ffmpeg'
        target = folder / 'ffmpeg.exe'
        folder.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            source = imageio_ffmpeg.get_ffmpeg_exe()
            try:
                os.link(source, target)
            except OSError:
                shutil.copy2(source, target)
        os.environ['PATH'] = str(folder) + os.pathsep + os.environ.get('PATH', '')


@dataclass
class Song:
    title: str
    artist: str
    album: str = ''
    released: str = ''
    genre: str = ''
    label: str = ''
    url: str = ''

    def describe(self):
        lines = [f'{self.title} — {self.artist}']
        for label, value in [('Album', self.album), ('Released', self.released),
                             ('Genre', self.genre), ('Label', self.label)]:
            if value:
                lines.append(f'{label}: {value}')
        return '\n'.join(lines)


def parse_song(result):
    track = result.get('track') or {}
    if not track.get('title'):
        return None
    metadata = {}
    for section in track.get('sections', []):
        for field in section.get('metadata', []):
            metadata[field.get('title', '').lower()] = field.get('text', '')
    return Song(track['title'], track.get('subtitle', 'Unknown artist'),
                album=metadata.get('album', ''), released=metadata.get('released', ''),
                genre=(track.get('genres') or {}).get('primary', ''),
                label=metadata.get('label', ''), url=track.get('url', ''))


def identify_song(wav):
    ensure_ffmpeg()
    try:
        from shazamio import Shazam
    except ImportError as exc:
        raise RuntimeError('Song recognition is missing. Run Install Jarvis.cmd.') from exc

    async def lookup():
        return await asyncio.wait_for(Shazam().recognize(wav, proxy=internet_proxy()), timeout=45)

    return parse_song(asyncio.run(lookup()))
