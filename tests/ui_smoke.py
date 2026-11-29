"""Explicit native-window startup/layout check; excluded from headless discovery."""
from pathlib import Path
import json
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from assistant import JarvisApp


app = JarvisApp('127.0.0.1', 0, 0, auto_connect=False)
try:
    for width, height in [(1000, 620), (760, 460)]:
        app.root.geometry(f'{width}x{height}')
        for _ in range(3):
            app.root.update()
            time.sleep(.05)
        app.root.update_idletasks()
        for widget in (app.preview, app.command, app.status, app.log_box, app.temperature_label, app.record_button):
            parent = widget.master
            assert widget.winfo_y() + widget.winfo_height() <= parent.winfo_height(), (
                f'{widget}: bottom {widget.winfo_y() + widget.winfo_height()}, '
                f'parent height {parent.winfo_height()} at {width}x{height}')
        assert not app.system.active
        assert not app.mic.active
        assert not app.voice.active
        assert not app.receiver.enabled.is_set()
    print(json.dumps({'startup': 'passed', 'capture_without_esp': 'off', 'layout': ['1000x620', '760x460']}))
finally:
    app.close()
