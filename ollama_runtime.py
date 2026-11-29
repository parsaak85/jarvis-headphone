"""Portable Ollama lifecycle and local HTTP API. No cloud or API key."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request

from jarvis_network import internet_proxy, local_opener

ROOT = Path(__file__).parent
DEFAULT_MODEL = 'qwen3:1.7b'


class OllamaRuntime:
    def __init__(self, model=DEFAULT_MODEL):
        self.model = model
        self.url = 'http://127.0.0.1:11434'
        self.opener = local_opener()
        self.process = None
        self._log = None
        self._lock = threading.Lock()
        self.closed = threading.Event()

    def request(self, path, data=None, timeout=120):
        request = urllib.request.Request(self.url + path,
                    data=json.dumps(data).encode() if data is not None else None,
                    headers={'Content-Type': 'application/json'})
        try:
            with self.opener.open(request, timeout=timeout) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise RuntimeError(f'Ollama model {self.model} is not installed. Run Install Jarvis.cmd.') from exc
            raise RuntimeError(f'Ollama returned HTTP {exc.code}') from exc

    def ensure_server(self):
        with self._lock:
            if self.closed.is_set():
                raise RuntimeError('Assistant is shutting down.')
            try:
                self.request('/api/version', timeout=2)
                return
            except (OSError, RuntimeError):
                pass
            executable = ROOT / 'tools' / 'ollama' / 'ollama.exe'
            if not executable.is_file():
                found = shutil.which('ollama')
                if not found:
                    raise RuntimeError('Ollama is not installed. Run Install Jarvis.cmd.')
                executable = Path(found)
            env = os.environ.copy()
            env['OLLAMA_HOST'] = '127.0.0.1:11434'
            env['OLLAMA_MODELS'] = str(ROOT / 'models' / 'ollama')
            env['NO_PROXY'] = '127.0.0.1,localhost,::1'
            env['OLLAMA_KEEP_ALIVE'] = '5m'
            env['OLLAMA_MAX_LOADED_MODELS'] = '1'
            if internet_proxy():
                env['HTTPS_PROXY'] = internet_proxy()
            self._log = (ROOT / 'ollama.log').open('ab')
            self.process = subprocess.Popen([str(executable), 'serve'], env=env,
                stdout=self._log, stderr=self._log,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            for _ in range(100):
                if self.closed.wait(.1):
                    raise RuntimeError('Assistant is shutting down.')
                if self.process.poll() is not None:
                    raise RuntimeError('Ollama exited. See ollama.log.')
                try:
                    self.request('/api/version', timeout=1)
                    return
                except (OSError, RuntimeError):
                    pass
            raise RuntimeError('Ollama did not become ready. See ollama.log.')

    def chat(self, messages, tools):
        self.ensure_server()
        return self.request('/api/chat', {'model': self.model, 'messages': messages,
            'tools': tools, 'stream': False, 'think': False,
            'options': {'temperature': .2, 'num_ctx': 4096, 'num_predict': 320}}, timeout=180)

    def plan(self, messages, tools):
        self.ensure_server()
        names = [tool['function']['name'] for tool in tools]
        schema = {'type': 'object', 'properties': {
            'action': {'type': 'string', 'enum': ['respond', *names]},
            'arguments': {'type': 'object'}, 'reply': {'type': 'string'}},
            'required': ['action', 'arguments', 'reply'], 'additionalProperties': False}
        instruction = ('Decide how Jarvis should handle the user request. Return the JSON schema below. '
            'Choose a registered action when its capability is needed. The tool performs the action; you do not need '
            'to hear audio yourself. A request asking what song/music is currently playing MUST choose identify_song. '
            'For ordinary conversation choose respond and put the actual helpful answer in reply. '
            'For an action use its arguments object and leave reply empty. Do not tell the user to call tools. '
            'Available features: ' + json.dumps(tools) + '\nOutput schema: ' + json.dumps(schema))
        result = self.request('/api/chat', {'model': self.model, 'stream': False, 'think': False,
            'messages': [*messages[:1], {'role': 'system', 'content': instruction}, *messages[1:]],
            'format': schema, 'options': {'temperature': 0, 'num_ctx': 4096, 'num_predict': 350}}, timeout=180)
        return json.loads(result['message']['content'])

    def installed_models(self):
        self.ensure_server()
        return [m['name'] for m in self.request('/api/tags').get('models', [])]

    def pull(self, notify=print):
        self.ensure_server()
        request = urllib.request.Request(self.url + '/api/pull',
            data=json.dumps({'model': self.model, 'stream': True}).encode(),
            headers={'Content-Type': 'application/json'})
        last = ''
        with self.opener.open(request, timeout=300) as response:
            for line in response:
                item = json.loads(line)
                if item.get('error'):
                    raise RuntimeError(item['error'])
                total, completed = item.get('total', 0), item.get('completed', 0)
                status = item.get('status', '')
                if total:
                    status += f' {completed * 100 // total}%'
                if status != last:
                    notify(status)
                    last = status

    def stop(self):
        self.closed.set()
        with self._lock:
            if self.process is not None and self.process.poll() is None:
                # Only the process tree created by this runtime is stopped.
                subprocess.run(['taskkill', '/PID', str(self.process.pid), '/T', '/F'],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), timeout=10)
                self.process.wait(timeout=5)
            if self._log:
                self._log.close()
                self._log = None


if __name__ == '__main__':
    runtime = OllamaRuntime()
    try:
        if runtime.model not in runtime.installed_models():
            runtime.pull(lambda message: print(message, flush=True))
        print('Local model installed:', runtime.model)
    finally:
        runtime.stop()
