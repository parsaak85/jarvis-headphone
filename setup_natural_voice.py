"""Download Kokoro's official ONNX/voice release into this project only."""
import hashlib
import json
from pathlib import Path
from jarvis_network import internet_opener

DIRECTORY = Path(__file__).parent / 'models' / 'kokoro'
RELEASE = 'https://api.github.com/repos/thewh1teagle/kokoro-onnx/releases/tags/model-files-v1.1'
FILES = ('kokoro-v1.0.onnx', 'voices-v1.0.bin')


def main():
    DIRECTORY.mkdir(parents=True, exist_ok=True)
    opener = internet_opener()
    with opener.open(RELEASE, timeout=60) as response:
        release = json.load(response)
    assets = {asset['name']: asset for asset in release['assets']}
    for name in FILES:
        asset = assets[name]
        target = DIRECTORY / name
        if target.is_file() and target.stat().st_size == asset['size']:
            print('Already downloaded:', name, flush=True)
            continue
        partial = target.with_suffix(target.suffix + '.download')
        print(f'Downloading {name}: {asset["size"]/1000000:.1f} MB', flush=True)
        digest = hashlib.sha256()
        total, last = 0, -1
        with opener.open(asset['browser_download_url'], timeout=120) as response, partial.open('wb') as output:
            while True:
                block = response.read(1024*1024)
                if not block:
                    break
                output.write(block); digest.update(block); total += len(block)
                percent = total*100//asset['size']
                if percent//10 != last:
                    print(f'{name}: {percent}%', flush=True)
                    last = percent//10
        if total != asset['size']:
            raise RuntimeError(f'Incomplete download: {name}')
        expected = asset.get('digest')
        if expected and expected.startswith('sha256:') and digest.hexdigest() != expected[7:]:
            raise RuntimeError(f'Hash mismatch: {name}')
        partial.replace(target)
    print('Natural voice files installed:', DIRECTORY, flush=True)


if __name__ == '__main__':
    main()
