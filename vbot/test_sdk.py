"""Pure FlatBuffers encoding checks; ARM native library is never loaded."""
import pathlib
import sys
import tempfile
import unittest
import zipfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock


class SDKEncodingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        assets = pathlib.Path('/workspace/artifacts/v1.7-reference/artifacts/edu-sdk-2026.11.18')
        for wheel in assets.glob('*.whl'):
            with zipfile.ZipFile(wheel) as archive:
                archive.extractall(cls.tmp.name)
        sys.path.insert(0, cls.tmp.name)

    @classmethod
    def tearDownClass(cls):
        sys.path.remove(cls.tmp.name)
        cls.tmp.cleanup()

    def test_all_rcp_payloads(self):
        import aorta
        from health_monitor.runtime import Robot
        from health_monitor.model import validate
        from aorta.action.rcp.ExecuteTaskGoal import ExecuteTaskGoalT
        from aorta.action.rcp.ExecuteTaskResult import ExecuteTaskResultT
        from aorta.action.rcp.ExecuteTaskFeedbackData import ExecuteTaskFeedbackDataT
        codec = aorta.FlatbuffersActionCodec(goal=ExecuteTaskGoalT, result=ExecuteTaskResultT, feedback=ExecuteTaskFeedbackDataT)
        robot = Robot.__new__(Robot)
        cases = {'perform': {'preset': 'WAVE'}, 'speak': {'text': 'hello'},
                 'play_sound': {'name': 'confirm'}, 'head_move': {'pitch_rad': 0.0, 'yaw_rad': 0.0},
                 'emotion': {'emotion_id': 19}, 'light': {'mode': 'BREATHING', 'blue': 80},
                 'move': {'direction': 'forward', 'distance_m': .1}, 'rotate': {'angle_rad': .2},
                 'navigate': {'x': 1.0, 'y': 0.0}}
        for action, params in cases.items():
            with self.subTest(action=action):
                n = validate({'version': 1, 'request_id': 'codec', 'timeout_ms': 30000,
                              'nodes': [{'id': 'n', 'action': action, 'params': params, 'after': []}]})['nodes'][0]
                payload = codec.serialize(robot._goal(action, n['params'], 30000))
                self.assertGreater(len(payload), 0)
                decoded = ExecuteTaskGoalT.InitFromPackedBuf(payload, 0)
                self.assertEqual(decoded.source, b'vbot-command-server')

    def test_rcp_checks_cancel_and_deadline_after_info(self):
        import aorta
        from health_monitor.runtime import Robot
        from health_monitor.model import Cancelled, UnknownOutcome
        for reason in ('cancel', 'deadline', 'admission_timeout'):
            with self.subTest(reason=reason):
                robot = Robot.__new__(Robot)
                robot.sdk = aorta
                robot.condition = threading.Condition()
                robot.active = {}
                cancel = threading.Event()
                client = MagicMock()
                def info():
                    if reason == 'cancel':
                        cancel.set()
                    if reason == 'deadline':
                        time.sleep(.02)
                    return SimpleNamespace(supports_cancel=True)
                client.info.side_effect = info
                client.send_goal_with_id.side_effect = TimeoutError('Admission reply missing')
                robot.node = MagicMock()
                robot.node.create_action_client.return_value.__enter__.return_value = client
                expected = Cancelled if reason == 'cancel' else TimeoutError if reason == 'deadline' else UnknownOutcome
                with self.assertRaises(expected):
                    robot._rcp('perform', {'preset': 'WAVE'}, time.monotonic() + (.005 if reason == 'deadline' else 1), cancel)
                self.assertEqual(client.send_goal_with_id.call_count, int(reason == 'admission_timeout'))
                self.assertEqual(robot.active, {})


if __name__ == '__main__':
    unittest.main()
