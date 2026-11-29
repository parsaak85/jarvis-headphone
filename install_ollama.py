"""Install the CPU files from the official Ollama Windows archive using HTTP ranges."""
import argparse
from collections import OrderedDict
import io
import json
from pathlib import Path
import shutil
import urllib.request
import zipfile

from jarvis_network import internet_opener

DEST = Path(__file__).parent / 'tools' / 'ollama'


class RemoteZip(io.RawIOBase):
    BLOCK = 1024 * 1024

    def __init__(self, url):
        self.opener = internet_opener()
        self.url = url
        self.pos = 0
        self.cache = OrderedDict()
        request = urllib.request.Request(url, headers={'Range': 'bytes=0-0', 'User-Agent': 'Jarvis-Setup'})
        with self.opener.open(request, timeout=60) as response:
            if response.status != 206:
                raise RuntimeError('Ollama archive server does not support partial downloads.')
            self.size = int(response.headers['Content-Range'].rsplit('/', 1)[1])
            self.url = response.geturl()

    def readable(self): return True
    def seekable(self): return True
    def tell(self): return self.pos

    def seek(self, offset, whence=0):
        self.pos = offset if whence == 0 else self.pos + offset if whence == 1 else self.size + offset
        if self.pos < 0:
            raise ValueError('Negative archive offset')
        return self.pos

    def read(self, count=-1):
        if count < 0:
            count = self.size - self.pos
        end = min(self.size, self.pos + count)
        parts = []
        while self.pos < end:
            block = self.pos // self.BLOCK
            if block not in self.cache:
                start = block * self.BLOCK
                stop = min(self.size, start + self.BLOCK) - 1
                request = urllib.request.Request(self.url, headers={
                    'Range': f'bytes={start}-{stop}', 'User-Agent': 'Jarvis-Setup'})
                with self.opener.open(request, timeout=60) as response:
                    if response.status != 206:
                        raise RuntimeError('Archive range request was not honored.')
                    body = response.read(stop - start + 2)
                    if len(body) != stop - start + 1:
                        raise RuntimeError('Incomplete archive range response')
                    self.cache[block] = body
                while len(self.cache) > 8:
                    self.cache.popitem(last=False)
            data = self.cache[block]
            offset = self.pos % self.BLOCK
            take = min(end - self.pos, len(data) - offset)
            if take <= 0:
                raise RuntimeError('Invalid archive block')
            parts.append(data[offset:offset + take])
            self.pos += take
        return b''.join(parts)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--list', action='store_true')
    args = parser.parse_args()
    op = internet_opener()
    with op.open('https://api.github.com/repos/ollama/ollama/releases/latest', timeout=30) as response:
        release = json.load(response)
    asset = next(a for a in release['assets'] if a['name'] == 'ollama-windows-amd64.zip')
    print('Official Ollama release:', release['tag_name'], flush=True)
    with RemoteZip(asset['browser_download_url']) as remote, zipfile.ZipFile(remote) as archive:
        selected = []
        for info in archive.infolist():
            name = info.filename.replace('\\', '/')
            # CPU runtime only. GPU payloads account for most of the Windows archive.
            if any(part.lower().startswith(('cuda', 'vulkan', 'rocm', 'mlx')) for part in Path(name).parts):
                continue
            if name.endswith('/'):
                continue
            if name == 'ollama.exe' or name.startswith('lib/ollama/'):
                selected.append(info)
        for info in selected:
            print(f'{info.filename}: {info.file_size // 1024} KiB', flush=True)
        if args.list:
            return
        DEST.mkdir(parents=True, exist_ok=True)
        for info in selected:
            target = (DEST / info.filename).resolve()
            if not target.is_relative_to(DEST.resolve()):
                raise ValueError('Invalid archive path')
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() and target.stat().st_size == info.file_size:
                # Existing files are only reused if the ZIP CRC matches.
                import zlib
                if zlib.crc32(target.read_bytes()) & 0xffffffff == info.CRC:
                    continue
            print('Installing', info.filename, flush=True)
            temporary = target.with_suffix(target.suffix + '.partial')
            with archive.open(info) as source, temporary.open('wb') as output:
                shutil.copyfileobj(source, output, length=1024 * 1024)
            temporary.replace(target)
        (DEST / 'release.txt').write_text(release['tag_name'], encoding='utf-8')
    print('Ollama CPU runtime installed. No Windows startup entry was created.')


if __name__ == '__main__':
    main()
