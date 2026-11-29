"""USB control and temperature telemetry for the optimized continuous sender."""
import ipaddress
import threading
import time
from jarvis_telemetry import parse_telemetry


def ports():
    from serial.tools import list_ports
    return [(p.device, p.description) for p in list_ports.comports()]


class EspController:
    def __init__(self, notify):
        self.notify = notify
        self.serial = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread = None
        self.streaming = False
        self.camera_active = False
        self.firmware_ready = False
        self.state = 'DISCONNECTED'
        self.last_error = None
        self.telemetry = None
        self.telemetry_at = 0
        self._serial_buffer = b''

    def connect(self, port):
        import serial
        self.disconnect()
        self._stop.clear()
        self.serial = serial.Serial(port, 115200, timeout=.2, write_timeout=1)
        self.firmware_ready = False
        self.telemetry = None
        self.telemetry_at = 0
        self._serial_buffer = b''
        self.state = 'CHECKING'
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()
        # Wait for a USB-triggered reboot before requesting the version/status.
        time.sleep(1.5)
        self.send('STOP')
        self.send('STATUS')
        deadline = time.monotonic() + 3
        while not self.firmware_ready and time.monotonic() < deadline and not self._stop.is_set():
            time.sleep(.05)
        if not self.firmware_ready and not self._stop.is_set():
            self.state = 'UNKNOWN FIRMWARE'
            self.notify('esp_state', self.state)
            self.notify('error', 'This board has not confirmed optimized V5 firmware. '
                        'Flash the new sketch; its current running state is unknown.')

    def send(self, command):
        with self._lock:
            if not self.serial or not self.serial.is_open:
                raise RuntimeError('Connect the ESP by USB first.')
            self.serial.write((command + '\n').encode('utf-8'))

    def start(self, ssid, password, host):
        if not self.firmware_ready:
            raise RuntimeError('Manual-control firmware has not been confirmed. Flash the new sketch first.')
        if not ssid:
            raise ValueError('Enter the Wi-Fi name in ESP settings.')
        ipaddress.IPv4Address(host)
        for text in (ssid, password, host):
            if '\r' in text or '\n' in text:
                raise ValueError('Wi-Fi settings cannot contain newlines.')
        self.last_error = None
        self.send('SSID ' + ssid)
        self.send('PASSWORD ' + password)
        self.send('HOST ' + host)
        self.send('START')

    def stop_streams(self):
        if self.serial and self.serial.is_open:
            try:
                self.send('STOP')
            except Exception:
                # Stop the reader after a broken USB connection. The sender
                # deliberately has no heartbeat timeout.
                self._stop.set()
                raise
            if self.firmware_ready and self.state in ('CONNECTING', 'STREAMING'):
                self.state = 'STOPPING'
                self.notify('esp_state', self.state)
        self.streaming = False

    def start_camera(self):
        # Camera starts automatically with the stream; no wake-word gate.
        return

    def set_profile(self, profile):
        if profile not in ('VGA', 'QVGA'):
            raise ValueError('Unknown camera profile')
        if not self.firmware_ready:
            raise RuntimeError('Connect the ESP with V5 firmware first')
        self.send('PROFILE ' + profile)

    def _handle_line(self, line):
        if line == 'JARVIS_SENSE_V5':
            self.firmware_ready = True
            self.notify('status', 'Optimized continuous ESP firmware confirmed.')
        elif line.startswith('TELEMETRY '):
            try:
                data = parse_telemetry(line)
            except (ValueError, KeyError):
                self.notify('error', 'Rejected malformed ESP temperature telemetry.')
                return
            self.telemetry = data
            self.telemetry_at = time.monotonic()
            self.camera_active = data['camera']
            state = ('STREAMING' if data['wifi'] else 'CONNECTING') if data['running'] else 'STOPPED'
            self.streaming = data['running'] and data['wifi']
            if state != self.state:
                self.state = state
                self.notify('esp_state', state)
            self.notify('telemetry', data)
        elif line.startswith('STATE '):
            self.state = line[6:]
            self.streaming = self.state == 'STREAMING'
            self.notify('esp_state', self.state)
        elif line.startswith('ERROR '):
            self.last_error = line[6:]
            self.notify('error', line)
        elif line.startswith('INFO '):
            self.notify('log', line)

    def _read(self):
        try:
            while not self._stop.is_set():
                if b'\n' not in self._serial_buffer:
                    self._serial_buffer += self.serial.read(min(4096, self.serial.in_waiting or 1))
                if len(self._serial_buffer) > 16384:
                    raise ValueError('ESP serial line exceeded telemetry limit')
                if b'\n' not in self._serial_buffer:
                    continue
                raw, self._serial_buffer = self._serial_buffer.split(b'\n', 1)
                self._handle_line(raw.decode('utf-8', errors='replace').strip())
        except Exception as exc:
            if not self._stop.is_set():
                self.notify('error', f'ESP USB connection lost: {exc}')
        finally:
            self.streaming = False
            self.camera_active = False
            self.firmware_ready = False
            self.state = 'DISCONNECTED'
            self.notify('esp_state', 'DISCONNECTED')

    def disconnect(self):
        try:
            self.stop_streams()
        except Exception:
            pass
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        if self.serial:
            self.serial.close()
            self.serial = None
        self.streaming = False
        self.firmware_ready = False
        self.state = 'DISCONNECTED'
