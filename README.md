# Jarvis Headphone

A Windows voice assistant for a camera-equipped headphone prototype. The Seeed XIAO ESP32S3 Sense streams camera frames and microphone audio over Wi-Fi. The Windows app handles the preview, recording, speech recognition, and local AI.

## Quick start

1. **Install the Windows app.** Install 64-bit Python 3.10 or 3.11, then run `Install Jarvis.cmd`. Setup downloads the Python dependencies, Vosk English speech model, Ollama with Qwen3, and Kokoro text-to-speech files.
2. **Flash the board.** In Arduino IDE, install Espressif's ESP32 board package **3.0.0**. Open [xiao_sense_sender.ino](firmware/xiao_sense_sender/xiao_sense_sender.ino). Select **XIAO_ESP32S3**, enable **OPI PSRAM**, and use **Hardware CDC** for USB. Select the board's COM port and upload the sketch.
3. **Start Jarvis.** Keep the board connected by USB and run `Start Jarvis.cmd`. Jarvis uses the current Windows Wi-Fi profile by default to start the ESP stream. The ESP needs 2.4 GHz Wi-Fi and must be able to reach the laptop on the local network. Allow Python through Windows Firewall on your trusted network if prompted.

## Using Jarvis

- Say “Hey Jarvis, take a photo,” “Hey Jarvis, start recording,” or “Hey Jarvis, stop recording.” You can also use the buttons or type a request.
- **Rotate CW** changes the preview and saved media orientation. **VGA** gives 640×480 video, and **Fast** gives 320×240. Stop recording before changing either setting.
- “Hey Jarvis, what’s this song?” samples the selected Windows playback device for online song matching. Conversation, speech recognition, and speech synthesis run locally after setup.
- **Stop** stops streaming and listening. Photos and recordings are saved locally in `captures/`. The temperature line shows ESP die temperature, received FPS, and link diagnostics. The firmware slows or pauses camera capture as the chip heats up. Die temperature is not the surface temperature of the headphone.

## Project layout

| Location | Purpose |
| --- | --- |
| [assistant.py](assistant.py), [jarvis_app.py](jarvis_app.py) | Windows entry point and native UI |
| [device_session.py](device_session.py), [esp_control.py](esp_control.py), [receiver.py](receiver.py) | USB setup and Wi-Fi stream reception |
| [assistant_core.py](assistant_core.py), [feature_tools.py](feature_tools.py) | Request routing and assistant features |
| [jarvis_voice.py](jarvis_voice.py), [jarvis_tts.py](jarvis_tts.py), [jarvis_media.py](jarvis_media.py) | Wake word, speech, and recording |
| [firmware/](firmware/) | XIAO camera and microphone firmware |
| [tests/](tests/) | Python tests, UI smoke check, and live ESP benchmark |

The firmware identifies itself over USB as `JARVIS_SENSE_V5`. It sends length-prefixed JPEGs over TCP port 8765 and 16 kHz mono PCM over TCP port 8766. Wi-Fi credentials are passed to the ESP over USB and kept in memory.

## Verify

After installation, run `.\.venv\Scripts\python.exe -m unittest discover -s tests -v` from the repository root. The tests do not require a connected ESP. To measure the actual stream, close the desktop app and run `.\.venv\Scripts\python.exe tests\benchmark_stream.py --seconds 30 --profile VGA` with the ESP connected.
