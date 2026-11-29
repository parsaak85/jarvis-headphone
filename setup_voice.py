"""Download the official small English Vosk model. Does not start recording."""
from pathlib import Path
import sys
import urllib.request
import zipfile

from jarvis_voice import MODEL_DIR

URL = 'https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip'


def main():
    if (MODEL_DIR / 'am' / 'final.mdl').is_file() and (MODEL_DIR / 'conf' / 'mfcc.conf').is_file():
        print('Wake speech model already installed.')
        return
    MODEL_DIR.parent.mkdir(parents=True, exist_ok=True)
    archive = MODEL_DIR.parent / 'wake-model.zip'
    print('Downloading English wake speech model (~40 MB) from alphacephei.com…')
    with urllib.request.urlopen(URL, timeout=30) as response, archive.open('wb') as output:
        total = 0
        while True:
            block = response.read(256 * 1024)
            if not block:
                break
            total += len(block)
            if total > 100_000_000:
                raise ValueError('Unexpected model archive size')
            output.write(block)
            print(f'\r{total // 1_000_000} MB downloaded', end='', flush=True)
    print('\nExtracting…')
    root = MODEL_DIR.parent.resolve()
    with zipfile.ZipFile(archive) as zipped:
        if sum(info.file_size for info in zipped.infolist()) > 200_000_000:
            raise ValueError('Unexpected uncompressed model size')
        for name in zipped.namelist():
            if not (root / name).resolve().is_relative_to(root):
                raise ValueError('Invalid archive path')
        zipped.extractall(root)
    if not (MODEL_DIR / 'am' / 'final.mdl').is_file():
        raise RuntimeError('Speech model extraction is incomplete.')
    print('Wake speech model ready. Nothing is listening until you enable it in the app.')


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(f'\nVoice setup failed: {exc}', file=sys.stderr)
        sys.exit(1)
