"""Wait for the XIAO, configure Wi-Fi over USB, then start sensor streaming."""
import socket
import threading
import time

from windows_wifi import current_wifi


def local_ip():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.connect(('192.0.2.1', 9))
        return sock.getsockname()[0]


def find_xiao(preferred=''):
    from serial.tools import list_ports
    found = list(list_ports.comports())
    if preferred:
        return preferred if any(p.device == preferred for p in found) else None
    # Hardware CDC uses Espressif's fixed USB identity rather than Seeed's.
    # No settings are sent until EspController confirms our firmware handshake.
    candidates = [p.device for p in found
                  if (p.vid == 0x2886 and p.pid in (0x8056, 0x0056))
                  or (p.vid == 0x303A and p.pid == 0x1001)]
    if len(candidates) > 1:
        raise RuntimeError('More than one XIAO is connected. Select a COM port in Settings.')
    return candidates[0] if candidates else None


class DeviceSession:
    def __init__(self, esp, receiver, notify, config):
        self.esp, self.receiver, self.notify = esp, receiver, notify
        self.config = dict(config)
        self.enabled = threading.Event()
        self.enabled.set()
        self.closing = threading.Event()
        self.lock = threading.Lock()
        self.blocked_port = None
        self.last_start = 0
        self.thread = None

    def start(self):
        self.thread = threading.Thread(target=self._watch, daemon=True)
        self.thread.start()

    def resume(self):
        self.blocked_port = None
        self.esp.last_error = None
        self.enabled.set()
        self.notify('log', 'Waiting for ESP connection…')

    def pause(self):
        self.enabled.clear()
        with self.lock:
            self.receiver.set_enabled(False)
            self.esp.stop_streams()

    def _watch(self):
        present = None
        while not self.closing.is_set():
            try:
                if not self.enabled.is_set():
                    self.closing.wait(.4)
                    continue
                config = self.config.copy()
                port = find_xiao(config.get('com_port', ''))
                if port != present:
                    self.blocked_port = None
                    self.esp.last_error = None
                    present = port
                    if not port:
                        with self.lock:
                            self.esp.disconnect()
                            self.receiver.set_enabled(False)
                        self.notify('log', 'Waiting for ESP connection…')
                if not port or port == self.blocked_port:
                    self.closing.wait(1)
                    continue
                if self.esp.state in ('CONNECTING', 'STREAMING', 'STOPPING'):
                    self.closing.wait(.4)
                    continue
                if self.esp.last_error:
                    raise RuntimeError(self.esp.last_error)
                if time.monotonic() - self.last_start < 3:
                    self.closing.wait(.4)
                    continue
                with self.lock:
                    if not self.enabled.is_set() or self.closing.is_set():
                        continue
                    if not self.esp.firmware_ready:
                        self.notify('log', f'ESP detected on {port}; checking firmware…')
                        self.esp.connect(port)
                        if not self.esp.firmware_ready:
                            self.esp.disconnect()
                            raise RuntimeError('ESP needs the updated Jarvis firmware. See README.md.')
                    if not self.enabled.is_set() or self.closing.is_set():
                        continue
                    if config.get('use_windows_wifi', True):
                        profile = current_wifi()
                        ssid, password = profile.ssid, profile.password
                    else:
                        ssid, password = config.get('ssid', ''), config.get('password', '')
                    host = config.get('pc_ip') or (getattr(profile, 'ipv4', '')
                            if config.get('use_windows_wifi', True) else '') or local_ip()
                    if not self.enabled.is_set() or self.closing.is_set():
                        continue
                    self.receiver.set_enabled(True)
                    if hasattr(self.esp, 'set_profile'):
                        self.esp.set_profile(config.get('stream_profile', 'VGA'))
                    self.notify('log', 'Configuring ESP Wi-Fi and starting optimized camera + microphone streams.')
                    self.esp.start(ssid, password, host)
                    self.last_start = time.monotonic()
            except Exception as exc:
                self.receiver.set_enabled(False)
                self.blocked_port = present
                self.notify('error', f'ESP setup: {exc} Fix settings, then click Connect / Retry.')
            self.closing.wait(.4)

    def close(self):
        self.enabled.clear()
        self.closing.set()
        with self.lock:
            self.receiver.set_enabled(False)
            self.esp.disconnect()
        if self.thread:
            self.thread.join(timeout=2)
