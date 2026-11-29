import json
from types import SimpleNamespace
import threading
import time
import unittest
from unittest.mock import patch

from assistant_core import AssistantBrain, Tool, ToolRegistry
from device_session import DeviceSession


class BrainTest(unittest.TestCase):
    def test_tool_result_is_returned_to_model(self):
        registry = ToolRegistry()
        registry.register(Tool('identify_song', 'Identify live music', lambda: {
            'matched': True, 'title': 'Actual title', 'artist': 'Actual artist'}))
        seen = []
        def plan(messages, tools):
            seen.append(list(messages))
            return {'action': 'identify_song', 'arguments': {}, 'reply': ''}
        def chat(messages, tools):
            seen.append(list(messages))
            result = json.loads(messages[-1]['content'].split('values: ', 1)[1])
            return {'message': {'role': 'assistant', 'content': result['title'] + ' by ' + result['artist']}}
        brain = AssistantBrain(SimpleNamespace(chat=chat, plan=plan), registry, lambda *_: None)
        self.assertEqual(brain.ask('Can you find what is playing?'), 'Actual title by Actual artist')
        self.assertEqual(seen[1][-1]['role'], 'user')
        self.assertIn('Actual title', seen[1][-1]['content'])

    def test_feature_reply_is_not_rewritten_or_invented(self):
        registry = ToolRegistry()
        registry.register(Tool('identify_song', 'Music', lambda: {'response': 'Exact title — Exact artist'}))
        runtime = SimpleNamespace(plan=lambda *_: {'action': 'identify_song', 'arguments': {}, 'reply': ''})
        brain = AssistantBrain(runtime, registry, lambda *_: None)
        self.assertEqual(brain.ask('What is playing?'), 'Exact title — Exact artist')

    def test_unknown_tools_or_extra_arguments_cannot_execute(self):
        registry = ToolRegistry()
        calls = []
        registry.register(Tool('known', 'A known capability', lambda: calls.append(True)))
        self.assertIn('error', registry.invoke('run_shell', {'command': 'anything'}))
        self.assertIn('error', registry.invoke('known', {'unexpected': True}))
        self.assertEqual(calls, [])


class SessionTest(unittest.TestCase):
    def test_detected_esp_gets_wifi_and_starts_without_button(self):
        started = threading.Event()
        logs = []
        esp = SimpleNamespace(state='DISCONNECTED', firmware_ready=False, last_error=None)
        def connect(port):
            esp.firmware_ready = True
            esp.state = 'IDLE'
        def start(ssid, password, host):
            self.assertEqual((ssid, password, host), ('network', 'private-key', '192.168.1.2'))
            esp.state = 'STREAMING'
            started.set()
        esp.connect = connect
        esp.start = start
        esp.stop_streams = lambda: None
        esp.disconnect = lambda: None
        enabled = []
        receiver = SimpleNamespace(set_enabled=enabled.append)
        session = DeviceSession(esp, receiver, lambda kind, data: logs.append(str(data)),
                                {'use_windows_wifi': True})
        with patch('device_session.find_xiao', return_value='COM8'), \
             patch('device_session.current_wifi', return_value=SimpleNamespace(
                 ssid='network', password='private-key', ipv4='192.168.1.2')), \
             patch('device_session.local_ip', return_value='172.18.0.1') as vpn_route:
            try:
                session.start()
                self.assertTrue(started.wait(2))
                self.assertIn(True, enabled)
                self.assertNotIn('private-key', ' '.join(logs))
                vpn_route.assert_not_called()
            finally:
                session.close()
