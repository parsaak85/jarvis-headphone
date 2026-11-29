"""Minimal native UI: preview, log, command box, and essential controls."""
from io import BytesIO
import queue
from pathlib import Path
import threading
import time
import tkinter as tk
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

import app_config
from assistant_core import AssistantBrain
from device_session import DeviceSession
from esp_control import EspController
from feature_tools import build_tools
from jarvis_audio import AudioCapture, list_audio_devices
from jarvis_voice import VoiceListener, Speaker
from ollama_runtime import OllamaRuntime
from receiver import Receiver
from jarvis_media import MediaCapture, media_intent, rotate_frame
from jarvis_telemetry import TelemetryCSV


class JarvisApp:
    def __init__(self, host='0.0.0.0', video_port=8765, audio_port=8766, auto_connect=True):
        self.config = app_config.load()
        self.root = tk.Tk()
        self.root.title('Jarvis')
        self.root.geometry('1000x620')
        self.root.minsize(760, 460)
        self.root.protocol('WM_DELETE_WINDOW', self.close)
        self.closing = threading.Event()
        self.events = queue.Queue()
        self.requests = queue.Queue(maxsize=4)
        self.media_requests = queue.Queue(maxsize=8)
        self.cancel_events = []
        self.generation = 0
        self.current_cancel = threading.Event()
        self.busy = False
        self.llm_state = 'starting'
        self.voice_muted = False
        self.manual_voice = False
        self.voice_changing = False
        self.voice_failed = False
        self.displayed_frame = -1
        self.photo = None
        self.settings_window = None
        self.receiver = Receiver(host, video_port, audio_port)
        self.media = MediaCapture(self.receiver, self.notify)
        self.media.fps = 40 if self.config.get('stream_profile') == 'QVGA' else 30
        self.media.set_rotation(self.config['camera_rotation'])
        self.thermal_csv = TelemetryCSV(Path(__file__).parent / 'logs')
        self.temperature_peak = None
        self.temperature_data = None
        self.temperature_at = 0
        self.csv_failed = False
        self.csv_frame_count = 0
        self.received_fps = 0.0
        self.csv_at = time.monotonic()
        self.esp = EspController(self.notify)
        self.voice = VoiceListener(self.notify)
        self.speaker = Speaker(self.notify, self.config['tts_engine'], self.config['tts_voice'], self.config['tts_speed'])
        self.speaker.enabled = self.config['spoken_replies']
        self.voice.suppressed = self.speaker.speaking.is_set
        self.system = AudioCapture('system', self.notify)
        self.mic = AudioCapture('microphone', self.notify, self.voice.feed)
        self.receiver.on_audio = self.esp_audio
        self.runtime = OllamaRuntime(self.config['model'])
        self.registry = build_tools(self)
        self.brain = AssistantBrain(self.runtime, self.registry, self.notify)
        self.session = DeviceSession(self.esp, self.receiver, self.notify, self.config)
        self._build()
        self.receiver.start()
        threading.Thread(target=self._request_loop, daemon=True).start()
        threading.Thread(target=self._media_loop, daemon=True).start()
        self.log('Waiting for ESP connection. Plug in the XIAO; it will connect to Wi-Fi automatically.')
        if auto_connect:
            self.session.start()
            self.background(self.prepare_llm)
        self.root.after(100, self.tick)

    def notify(self, kind, data):
        if not self.closing.is_set():
            self.events.put((kind, data))

    def background(self, action, *args):
        def run():
            try:
                action(*args)
            except Exception as exc:
                self.notify('error', str(exc))
        threading.Thread(target=run, daemon=True).start()

    def _build(self):
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)
        bar = ttk.Frame(self.root, padding=8)
        bar.grid(row=0, column=0, sticky='ew')
        ttk.Button(bar, text='Connect / Retry', command=self.resume).pack(side='left')
        self.listen_button = ttk.Button(bar, text='Pause listening', command=self.toggle_listen)
        self.listen_button.pack(side='left', padx=6)
        ttk.Button(bar, text='Identify song', command=lambda: self.submit_text('What song is playing on my laptop?')).pack(side='left')
        ttk.Button(bar, text='Stop', command=self.stop_all).pack(side='left', padx=6)
        ttk.Button(bar, text='Settings', command=self.show_settings).pack(side='right')
        body = ttk.Panedwindow(self.root, orient='horizontal')
        body.grid(row=1, column=0, sticky='nsew', padx=8)
        preview_frame = ttk.Frame(body)
        preview_frame.rowconfigure(0, weight=1)
        preview_frame.columnconfigure(0, weight=1)
        self.preview = tk.Label(preview_frame, text='Waiting for ESP…', background='#242424',
                                foreground='white', width=20, height=5)
        self.preview.grid(row=0, column=0, sticky='nsew')
        self.log_box = ScrolledText(body, wrap='word', width=36, height=8, state='disabled',
                                   font=('Segoe UI', 10), padx=8, pady=8)
        body.add(preview_frame, weight=3)
        body.add(self.log_box, weight=2)
        media_bar = ttk.Frame(self.root, padding=(8, 4))
        media_bar.grid(row=2, column=0, sticky='ew')
        ttk.Button(media_bar, text='Photo', command=lambda: self.submit_text('Take a photo')).pack(side='left')
        self.record_button = ttk.Button(media_bar, text='Record', command=lambda: self.submit_text('Start recording'))
        self.record_button.pack(side='left', padx=6)
        ttk.Button(media_bar, text='Stop recording', command=lambda: self.submit_text('Stop recording')).pack(side='left')
        self.profile_options = {'VGA 640×480': 'VGA', 'Fast 320×240': 'QVGA'}
        self.stream_mode = tk.StringVar(value=next((name for name, profile in self.profile_options.items()
            if profile == self.config.get('stream_profile', 'VGA')), 'VGA 640×480'))
        profile_box = ttk.Combobox(media_bar, textvariable=self.stream_mode,
                                   values=list(self.profile_options), state='readonly', width=16)
        profile_box.pack(side='right')
        profile_box.bind('<<ComboboxSelected>>', self.change_profile)
        self.rotation_choice = tk.StringVar(value=f'{self.config["camera_rotation"]}°')
        rotation_box = ttk.Combobox(media_bar, textvariable=self.rotation_choice,
                                    values=('0°', '90°', '180°', '270°'), state='readonly', width=5)
        rotation_box.pack(side='right', padx=(0, 8))
        rotation_box.bind('<<ComboboxSelected>>', self.change_rotation)
        ttk.Label(media_bar, text='Rotate CW').pack(side='right', padx=(0, 4))
        self.temperature_label = ttk.Label(self.root, text='Die temperature: waiting for ESP', padding=(8, 2))
        self.temperature_label.grid(row=3, column=0, sticky='ew')
        command_bar = ttk.Frame(self.root, padding=8)
        command_bar.grid(row=4, column=0, sticky='ew')
        command_bar.columnconfigure(0, weight=1)
        self.command = ttk.Entry(command_bar)
        self.command.grid(row=0, column=0, sticky='ew')
        self.command.bind('<Return>', lambda _: self.submit())
        ttk.Button(command_bar, text='Send', command=self.submit).grid(row=0, column=1, padx=(6, 0))
        self.status = ttk.Label(self.root, text='Waiting for ESP', padding=(8, 0, 8, 8), wraplength=740)
        self.status.grid(row=5, column=0, sticky='ew')

    def log(self, text, speaker='System'):
        self.log_box.configure(state='normal')
        self.log_box.insert('end', f'{time.strftime("%H:%M:%S")} {speaker}: {text}\n')
        lines = int(self.log_box.index('end-1c').split('.')[0])
        if lines > 1500:
            self.log_box.delete('1.0', f'{lines - 1200}.0')
        self.log_box.configure(state='disabled')
        self.log_box.see('end')

    def prepare_llm(self):
        models = self.runtime.installed_models()
        if self.config['model'] not in models:
            raise RuntimeError(f'Local model {self.config["model"]} is missing. Finish installation first.')
        self.notify('llm_ready', self.config['model'])

    def change_rotation(self, event=None):
        degrees = int(self.rotation_choice.get().rstrip('°'))
        if not self.media.set_rotation(degrees):
            self.rotation_choice.set(f'{self.config["camera_rotation"]}°')
            self.log('Stop recording before changing camera rotation.')
            return
        self.config['camera_rotation'] = degrees
        app_config.save(self.config)
        self.displayed_frame = -1

    def change_profile(self, event=None):
        if self.media.active:
            self.stream_mode.set(next(name for name, value in self.profile_options.items()
                                      if value == self.config.get('stream_profile', 'VGA')))
            self.log('Stop recording before changing the camera resolution.')
            return
        profile = self.profile_options[self.stream_mode.get()]
        self.config['stream_profile'] = profile
        self.session.config = dict(self.config)
        self.media.fps = 40 if profile == 'QVGA' else 30
        app_config.save(self.config)
        if self.esp.firmware_ready:
            self.background(self.esp.set_profile, profile)
        self.log(f'Camera profile requested: {profile}. The temperature line shows the actual profile and FPS.')

    def esp_audio(self, pcm, rate):
        self.media.feed_audio(pcm, rate)
        if self.config['voice_source'] == 'esp':
            self.voice.feed(pcm, rate)

    def wake_camera(self):
        if self.esp.streaming and not self.esp.camera_active:
            self.background(self.esp.start_camera)

    def resume(self):
        self.voice_muted = self.voice_failed = False
        self.session.resume()

    def toggle_listen(self):
        self.voice_muted = not self.voice_muted
        self.voice_failed = False
        if not self.voice_muted and self.config['voice_source'] == 'laptop':
            self.manual_voice = True

    def _change_voice(self, start):
        try:
            if start:
                self.voice.start()
                if self.closing.is_set() or self.voice_muted:
                    self.voice.stop()
                    return
                if self.config['voice_source'] == 'laptop':
                    self.mic.start(self.config.get('input_device'))
                    if self.voice_muted or self.closing.is_set() or not (self.esp.streaming or self.manual_voice):
                        self.mic.stop()
                        self.voice.stop()
                self.notify('log', 'Wake listening ready. Say “Hey Jarvis, take a photo”, “start recording”, or “stop recording”.')
            else:
                self.voice.stop()
                self.mic.stop()
        except Exception as exc:
            self.voice.stop()
            self.mic.stop()
            self.notify('voice_failed', str(exc))
        finally:
            self.notify('voice_changed', '')

    def submit(self):
        text = self.command.get().strip()
        self.command.delete(0, 'end')
        self.submit_text(text)

    def submit_text(self, text):
        text = text.strip()
        if not text:
            return
        self.log(text, 'You')
        if text.lower() in ('stop', 'stop everything', 'stop all'):
            self.stop_all()
            return
        action = media_intent(text)
        if action:
            try:
                self.media_requests.put_nowait((action, self.generation))
            except queue.Full:
                self.log('Capture command queue is full. Wait for the current operation.')
            return
        cancel = threading.Event()
        try:
            self.requests.put_nowait((text[:5000], self.generation, cancel, self.config['model']))
            self.cancel_events.append(cancel)
        except queue.Full:
            self.log('The request queue is full. Wait for the current reply.')

    def _request_loop(self):
        while not self.closing.is_set():
            try:
                text, generation, cancel, model = self.requests.get(timeout=.2)
            except queue.Empty:
                continue
            try:
                if cancel.is_set():
                    continue
                self.current_cancel = cancel
                self.runtime.model = model
                self.notify('busy', (generation, True))
                answer = self.brain.ask(text, cancel)
                if answer and not cancel.is_set():
                    self.notify('answer', (generation, answer))
            except Exception as exc:
                if not cancel.is_set():
                    self.notify('error', f'Assistant: {exc}')
            finally:
                self.notify('busy', (generation, False))
                self.notify('request_done', cancel)

    def _media_loop(self):
        # Independent from LLM/song requests, so stopping a recording stays fast.
        while not self.closing.is_set():
            try:
                action, generation = self.media_requests.get(timeout=.2)
            except queue.Empty:
                continue
            if generation != self.generation:
                continue
            result = self.registry.invoke(action, {})
            if result.get('error'):
                self.notify('error', result['error'])
            elif result.get('response'):
                self.notify('answer', (generation, result['response']))

    def stop_all(self):
        self.generation += 1
        for cancel in self.cancel_events:
            cancel.set()
        self.current_cancel.set()
        self.voice_muted = True
        self.manual_voice = False
        self.speaker.cancel()
        self.session.enabled.clear()
        if hasattr(self, 'media'):
            self.media.stop_event.set()
        self.receiver.set_enabled(False)
        def stop():
            for action in (self.session.pause, self.voice.stop, self.mic.stop, self.system.stop):
                try:
                    action()
                except Exception as exc:
                    self.notify('error', f'Stop: {exc}')
            if hasattr(self, 'media'):
                try:
                    self.media.stop_recording()
                except Exception as exc:
                    self.notify('error', f'Saving recording: {exc}')
            self.notify('log', 'Stopped. Click Connect / Retry to resume.')
        self.background(stop)
        self.busy = False

    def show_settings(self):
        if self.settings_window and self.settings_window.winfo_exists():
            self.settings_window.lift()
            return
        dialog = self.settings_window = tk.Toplevel(self.root)
        dialog.title('Jarvis settings')
        dialog.transient(self.root)
        dialog.columnconfigure(1, weight=1)
        dialog.resizable(True, False)
        fields = {}
        config = self.config.copy()
        rows = [('Local model', 'model'), ('ESP COM port (blank = auto)', 'com_port'),
                ('Laptop IPv4 (blank = auto)', 'pc_ip'), ('Manual Wi-Fi SSID', 'ssid'),
                ('Manual Wi-Fi password', 'password')]
        for row, (label, key) in enumerate(rows):
            ttk.Label(dialog, text=label).grid(row=row, column=0, padx=10, pady=5, sticky='w')
            fields[key] = tk.StringVar(value=config.get(key, ''))
            ttk.Entry(dialog, textvariable=fields[key], show='•' if key == 'password' else '', width=38).grid(
                row=row, column=1, sticky='ew', padx=10, pady=5)
        use_wifi = tk.BooleanVar(value=config['use_windows_wifi'])
        spoken = tk.BooleanVar(value=config['spoken_replies'])
        ttk.Checkbutton(dialog, text='Use this laptop’s connected Wi-Fi profile', variable=use_wifi).grid(
            row=5, column=0, columnspan=2, sticky='w', padx=10, pady=5)
        ttk.Checkbutton(dialog, text='Spoken replies', variable=spoken).grid(
            row=6, column=0, columnspan=2, sticky='w', padx=10, pady=5)
        source = tk.StringVar(value='ESP microphone' if config['voice_source'] == 'esp' else 'Laptop microphone')
        ttk.Label(dialog, text='Voice input').grid(row=7, column=0, padx=10, pady=5, sticky='w')
        ttk.Combobox(dialog, textvariable=source, values=['ESP microphone', 'Laptop microphone'],
                     state='readonly').grid(row=7, column=1, padx=10, pady=5, sticky='ew')
        try:
            outputs, inputs = list_audio_devices()
        except Exception as exc:
            outputs, inputs = [], []
            self.log(f'Cannot list audio devices: {exc}')
        output_map = {'Default playback device': None, **{f'{n} [{i}]': i for i, n in outputs}}
        input_map = {'Default microphone': None, **{f'{n} [{i}]': i for i, n in inputs}}
        output = tk.StringVar(value=next((n for n, i in output_map.items() if i == config['output_device']), 'Default playback device'))
        microphone = tk.StringVar(value=next((n for n, i in input_map.items() if i == config['input_device']), 'Default microphone'))
        for row, label, variable, options in [(8, 'System playback device', output, output_map),
                                               (9, 'Laptop microphone', microphone, input_map)]:
            ttk.Label(dialog, text=label).grid(row=row, column=0, padx=10, pady=5, sticky='w')
            ttk.Combobox(dialog, textvariable=variable, values=list(options), state='readonly', width=42).grid(
                row=row, column=1, padx=10, pady=5, sticky='ew')
        tts_options = {'Heart — American female': 'af_heart', 'Bella — American female': 'af_bella',
                       'Nicole — soft American female': 'af_nicole', 'Michael — American male': 'am_michael',
                       'Windows system voice (fallback)': 'windows'}
        selected_tts = 'windows' if config['tts_engine'] == 'windows' else config['tts_voice']
        tts_choice = tk.StringVar(value=next((name for name, voice in tts_options.items() if voice == selected_tts),
                                           'Heart — American female'))
        ttk.Label(dialog, text='Speaking voice').grid(row=10, column=0, padx=10, pady=5, sticky='w')
        ttk.Combobox(dialog, textvariable=tts_choice, values=list(tts_options), state='readonly').grid(
            row=10, column=1, padx=10, pady=5, sticky='ew')
        def preview_voice():
            selected = tts_options[tts_choice.get()]
            self.speaker.cancel()
            self.speaker.say("Hi, I'm Jarvis. What would you like to work on today? You can ask a question, take a photo, or start a recording.",
                engine='windows' if selected == 'windows' else 'kokoro',
                voice='af_heart' if selected == 'windows' else selected)
        ttk.Button(dialog, text='Preview voice', command=preview_voice).grid(row=11, column=1, sticky='w', padx=10, pady=5)
        def save():
            updated = {**self.config, **{k: v.get().strip() if k != 'password' else v.get() for k, v in fields.items()}}
            updated.update(use_windows_wifi=use_wifi.get(), spoken_replies=spoken.get(),
                voice_source='esp' if source.get() == 'ESP microphone' else 'laptop',
                output_device=output_map[output.get()], input_device=input_map[microphone.get()])
            selected = tts_options[tts_choice.get()]
            updated.update(tts_engine='windows' if selected == 'windows' else 'kokoro',
                           tts_voice='af_heart' if selected == 'windows' else selected)
            if not updated['model']:
                self.log('Enter an installed Ollama model name.')
                return
            app_config.save(updated)
            self.config = updated
            self.session.config = dict(updated)
            self.speaker.enabled = spoken.get()
            self.speaker.engine, self.speaker.voice = updated['tts_engine'], updated['tts_voice']
            self.voice_failed = self.voice_muted = False
            self.background(self._restart_voice)
            self.session.resume()
            self.log('Settings saved. Wi-Fi passwords were not saved.')
            dialog.destroy()
        ttk.Button(dialog, text='Save & connect', command=save).grid(row=12, column=1, sticky='e', padx=10, pady=12)

    def _restart_voice(self):
        self.voice.stop()
        self.mic.stop()

    def tick(self):
        while True:
            try:
                kind, data = self.events.get_nowait()
            except queue.Empty:
                break
            if kind in ('log', 'status', 'error', 'song_details'):
                self.log(data)
            elif kind == 'tool':
                self.log(f'Using feature: {data}')
            elif kind == 'telemetry':
                self.temperature_data, self.temperature_at = data, time.monotonic()
                temperature = data['die_c']
                if temperature is not None:
                    self.temperature_peak = temperature if self.temperature_peak is None else max(self.temperature_peak, temperature)
                if not self.csv_failed:
                    try:
                        now = time.monotonic()
                        if now-self.csv_at >= 1:
                            self.received_fps = (self.receiver.frame_count-self.csv_frame_count)/(now-self.csv_at)
                            self.csv_frame_count, self.csv_at = self.receiver.frame_count, now
                        self.thermal_csv.append(data, self.received_fps, self.receiver.audio_bytes)
                    except OSError as exc:
                        self.csv_failed = True
                        self.log(f'Temperature CSV: {exc}')
                if data['thermal_pause'] and self.media.state in ('starting', 'recording'):
                    self.log('Thermal cooldown: saving the recording before the camera pauses.')
                    self.media.stop_event.set()
                    self.background(self.media.stop_recording)
            elif kind == 'request':
                if self.voice.active and not self.voice_muted:
                    self.wake_camera()
                    self.submit_text(data)
            elif kind == 'wake':
                if not self.voice_muted:
                    self.wake_camera()
                    self.log('Listening for your request…', 'Jarvis')
            elif kind == 'answer':
                generation, answer = data
                if generation == self.generation:
                    self.log(answer, 'Jarvis')
                    self.speaker.say(answer)
            elif kind == 'busy':
                generation, busy = data
                if generation == self.generation:
                    self.busy = busy
            elif kind == 'request_done':
                if data in self.cancel_events:
                    self.cancel_events.remove(data)
            elif kind == 'esp_state':
                self.log(f'ESP: {data}')
                if data == 'STREAMING':
                    self.voice_failed = False
            elif kind == 'llm_ready':
                self.llm_state = 'ready'
                self.log(f'Local LLM ready: {data}')
            elif kind == 'voice_changed':
                self.voice_changing = False
            elif kind == 'voice_failed':
                self.voice_failed = True
                self.log(data)
        should_listen = (not self.voice_muted and not self.voice_failed and
                         (self.esp.streaming or (self.manual_voice and self.config['voice_source'] == 'laptop')))
        if not self.voice_changing and should_listen != self.voice.active:
            self.voice_changing = True
            self.background(self._change_voice, should_listen)
        jpeg, frame_count, _, video_at, audio_at, level, error = self.receiver.snapshot()
        live = self.receiver.enabled.is_set() and time.monotonic() - video_at < 3
        if live and jpeg and frame_count != self.displayed_frame:
            try:
                from PIL import Image, ImageTk
                image = rotate_frame(Image.open(BytesIO(jpeg)), self.config['camera_rotation'])
                image.thumbnail((max(80, self.preview.winfo_width() - 4), max(60, self.preview.winfo_height() - 4)))
                self.photo = ImageTk.PhotoImage(image)
                self.preview.configure(image=self.photo, text='')
                self.displayed_frame = frame_count
            except (OSError, ImportError) as exc:
                self.log(f'Preview: {exc}')
                self.displayed_frame = frame_count
        elif not live:
            caption = 'Waiting for ESP…' if not self.esp.firmware_ready else f'ESP: {self.esp.state}'
            if self.temperature_data and self.temperature_data['thermal_pause']:
                caption = 'Camera cooling — microphone remains active'
            if not self.session.enabled.is_set():
                caption = 'Stopped'
            self.preview.configure(image='', text=caption)
            self.displayed_frame = -1
        self.listen_button.configure(text='Resume listening' if self.voice_muted else 'Pause listening')
        if self.temperature_data:
            data = self.temperature_data
            temperature = data['die_c']
            value = 'sensor error' if temperature is None else f'{temperature:.1f}°C'
            peak = '—' if self.temperature_peak is None else f'{self.temperature_peak:.1f}°C'
            governor = 'COOLDOWN' if data['thermal_pause'] else ('normal', 'warm', 'hot')[data['level']]
            age = time.monotonic()-self.temperature_at
            link = f' | Wi-Fi {data["rssi"]} dBm' if data['wifi'] and age <= 6 else ''
            if link and 'send_ms' in data and 'capture_ms' in data:
                link += f' | Send {data["send_ms"]:.0f} ms / capture {data["capture_ms"]:.0f} ms'
            self.temperature_label.configure(text=f'Die: {value} | Peak: {peak} | {governor} | '
                f'{data.get("profile", "VGA")} {self.received_fps:.1f} fps / target {data["target_fps"]}'
                + link + (' | STALE' if age > 6 else ''),
                foreground='#b02020' if age > 6 or data['thermal_pause'] else '#222222')
        self.record_button.configure(text=f'Record: {self.media.state}' if self.media.active else 'Record')
        mic_status = (f'{min(100, round(level * 100))}%' if self.receiver.enabled.is_set()
                      and time.monotonic() - audio_at < 3 else 'no audio')
        self.status.configure(text=f'ESP: {self.esp.state} | Camera: {"live" if live else "no stream"} | Mic: {mic_status} | '
            f'Wake: {"listening" if self.voice.active else "paused / waiting"} | '
            f'System audio: {"capturing" if self.system.active else "off"} | '
            f'LLM: {"thinking" if self.busy else self.llm_state}' + (f' | {error}' if error else ''))
        self.root.after(20, self.tick)

    def close(self):
        self.closing.set()
        for cancel in self.cancel_events:
            cancel.set()
        self.current_cancel.set()
        for action in (self.session.close, self.receiver.stop, self.voice.stop, self.mic.stop,
                       self.system.stop, self.media.close, self.thermal_csv.close, self.speaker.stop, self.runtime.stop):
            try:
                action()
            except Exception:
                pass
        self.root.destroy()

    def run(self):
        self.root.mainloop()
