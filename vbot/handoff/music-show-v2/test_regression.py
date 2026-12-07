"""Offline contract and localhost simulation tests; never connect to a robot."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import wave

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parents[1]))
import show_client as client
from health_monitor.http_server import Server
from health_monitor.model import Cancelled, TaskManager, validate


class SimulatedRobot:
    def __init__(self):
        self.posture = 2
        self.calls = []

    def status(self):
        return {'/locomotion/status': {'age_ms': 1, 'posture': self.posture, 'motion': 0},
                'decode_errors': {}, 'active_goals': []}

    def run(self, node, deadline, cancel):
        action = node['action']
        self.calls.append(action)
        if action == 'stand':
            self.posture = 1
        elif action == 'lie_down':
            self.posture = 2
        elif action == 'perform':
            if cancel.wait(1):
                raise Cancelled('Simulated preset cancelled')
        return {'simulated': True}


class SimulatedAudio:
    def __init__(self, fail=False):
        self.stopped, self.fail = False, fail

    def start(self):
        return time.monotonic()

    def check(self):
        if self.fail:
            raise RuntimeError('Simulated audio-device failure')

    def stop(self):
        self.stopped = True


class ContractTests(unittest.TestCase):
    def test_every_export_is_accepted_by_the_existing_receiver(self):
        for path in (ROOT / 'requests').glob('*.json'):
            request = json.loads(path.read_text())
            self.assertTrue(validate(request)['dry_run'])
        for name in ('theatre',):
            profile = client.load_profile(name)
            for i, cue in enumerate(profile['cues']):
                value = validate(client.cue_request(cue, 'test-show', i))
                self.assertFalse(value['dry_run'])
        for action in ('stand', 'lie_down'):
            validate(client.motion_request(action, 'test-' + action))

    def test_audio_and_exact_beat_grid(self):
        for name in ('theatre',):
            profile = client.load_profile(name)
            with wave.open(str(ROOT / profile['music']['file'])) as audio:
                self.assertEqual(audio.getnchannels(), 2)
                self.assertEqual(audio.getsampwidth(), 2)
                self.assertEqual(audio.getnframes() / audio.getframerate(), 204)
                self.assertNotEqual(set(audio.readframes(10000)), {0})
            grid = json.loads((ROOT / 'music' / (name + '.beats.json')).read_text())
            self.assertEqual(len(grid['beat_times_s']), profile['music']['bars'] * 4)
            self.assertEqual(grid['beat_times_s'][0], 0)
            self.assertLess(grid['beat_times_s'][-1], 204)

    def test_default_preview_has_no_network_or_audio(self):
        with patch.object(sys, 'argv', ['show_client.py']), patch.object(client, 'Api', side_effect=AssertionError('network')), patch.object(client, 'Audio', side_effect=AssertionError('audio')), contextlib.redirect_stdout(io.StringIO()) as output:
            client.main()
        self.assertFalse(json.loads(output.getvalue())['execute'])

    def test_execute_requires_explicit_motion_confirmation(self):
        with patch.object(sys, 'argv', ['show_client.py', '--execute']), contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
            client.main()
        self.assertEqual(error.exception.code, 2)

    def test_reject_credential_bearing_urls_and_bad_tokens(self):
        for url in ('ftp://host', 'http://user:pass@host', 'http://host/?key=secret', 'http://host/path'):
            with self.assertRaises(ValueError):
                client.Api(url, 'a' * 43)
        with self.assertRaises(ValueError):
            client.Api('http://localhost:9000', 'a' * 40 + '\r\nInjected: yes')

    def test_lost_admission_is_looked_up_without_resubmission(self):
        class LostReply:
            count = 0
            def post(self, path, value, **kwargs):
                self.count += 1
                raise TimeoutError('Response missing')
            def get(self, path):
                return {'tasks': [{'request_id': 'lost', 'task_id': 'a' * 32}]}
        api = LostReply()
        log = io.StringIO()
        show = client.Show(api, {}, log)
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(RuntimeError):
            show.submit(client.motion_request('stand', 'lost'))
        self.assertEqual(api.count, 1)
        self.assertEqual(show.active, 'a' * 32)
        self.assertIn('submission_outcome_unknown', log.getvalue())

    def test_expired_connection_sends_no_request_bytes(self):
        api = client.Api('http://127.0.0.1:9000', 'a' * 43)
        with patch.object(client.http.client, 'HTTPConnection') as connection, patch.object(client.time, 'monotonic', return_value=2):
            with self.assertRaises(client.SubmissionExpired):
                api.post('/tasks', {}, expires_at=1)
            connection.return_value.connect.assert_called_once()
            connection.return_value.request.assert_not_called()
            connection.return_value.close.assert_called_once()


class LocalhostTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.robot = SimulatedRobot()
        self.manager = TaskManager(Path(self.tmp.name), self.robot)
        self.token = 'test-private-token-' + 'a' * 32
        self.server = Server(('127.0.0.1', 0), self.manager, self.robot, self.token)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.api = client.Api('http://127.0.0.1:' + str(self.server.server_address[1]), self.token)
        self.log = io.StringIO()
        self.show = client.Show(self.api, client.load_profile('theatre'), self.log)
        self.show.profile['cues'] = [next(c for c in self.show.profile['cues'] if c['request']['nodes'][0]['action'] == 'perform')]
        self.show.profile['cues'][0]['at_s'] = 0

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.manager.close()
        self.tmp.cleanup()

    def test_existing_server_preflight_and_authentication(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.show.preflight()
        bad = client.Api('http://127.0.0.1:' + str(self.server.server_address[1]), 'b' * 43)
        with self.assertRaisesRegex(RuntimeError, 'HTTP 401'):
            bad.get('/status')
        self.assertEqual(self.robot.calls, [])

    def test_timed_show_skips_busy_cue_then_cancels_and_lies_down(self):
        duplicate = json.loads(json.dumps(self.show.profile['cues'][0]))
        duplicate['at_s'] = .04
        self.show.profile['cues'].insert(1, duplicate)
        audio = SimulatedAudio()
        with contextlib.redirect_stdout(io.StringIO()):
            self.show.run(audio, duration=.25)
        self.assertTrue(audio.stopped)
        self.assertIn('cue_skipped_busy', self.log.getvalue())
        self.assertIn('show_finished', self.log.getvalue())
        self.assertEqual(self.robot.calls, ['stand', 'perform', 'lie_down'])
        self.assertEqual(self.robot.posture, 2)
        self.assertNotIn(self.token, self.log.getvalue())

    def test_player_failure_stops_show_without_submitting_a_pose_fallback(self):
        audio = SimulatedAudio(fail=True)
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(RuntimeError, 'audio-device'):
            self.show.run(audio, duration=.7)
        self.assertTrue(audio.stopped)
        self.assertNotIn('lie_down', self.robot.calls)
        self.assertIn('show_interrupted', self.log.getvalue())

    def test_unknown_task_blocks_preflight(self):
        with self.manager.lock:
            self.manager.tasks['unknown-test'] = {'request_id': 'unknown-test', 'task_id': 'unknown-test', 'status': 'unknown'}
        with self.assertRaisesRegex(RuntimeError, 'review'):
            self.show.ready()
        with self.manager.lock:
            del self.manager.tasks['unknown-test']
        self.assertEqual(self.robot.calls, [])

    def test_delayed_ready_crossing_music_end_skips_motion(self):
        original = self.show.ready
        calls = 0
        def delayed():
            nonlocal calls
            calls += 1
            if calls == 3:
                time.sleep(.2)
            return original()
        self.show.ready = delayed
        with contextlib.redirect_stdout(io.StringIO()):
            self.show.run(SimulatedAudio(), duration=.12)
        self.assertEqual(self.robot.calls, ['stand', 'lie_down'])
        self.assertIn('cue_skipped_after_check', self.log.getvalue())

    def test_audio_stop_failure_still_cancels_the_active_robot_task(self):
        api = self.api
        cancels = []
        class StopFailure(SimulatedAudio):
            def check(self):
                # Fail after the first dance task has been submitted.
                if 'perform' in self_robot.calls:
                    raise RuntimeError('Original player failure')
            def stop(self):
                raise OSError('Audio stop failed')
        self_robot = self.robot
        original_post = api.post
        def record(path, value, **kwargs):
            if path.endswith('/cancel'):
                cancels.append(path)
            return original_post(path, value, **kwargs)
        with patch.object(api, 'post', side_effect=record), contextlib.redirect_stdout(io.StringIO()), self.assertRaisesRegex(RuntimeError, 'Original player failure'):
            self.show.run(StopFailure(), duration=1)
        self.assertTrue(cancels)
        self.assertNotIn('lie_down', self.robot.calls)

    def test_logging_failure_does_not_block_cancellation(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.show.submit(client.motion_request('stand', 'log-test'))
        # Let the simulated posture task complete; terminal observation must still clear it.
        class BrokenLog:
            def write(self, _value):
                raise OSError('Disk full')
        self.show.log = BrokenLog()
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaisesRegex(OSError, 'Disk full'):
            self.show.cancel()
        self.assertIsNone(self.show.active)


if __name__ == '__main__':
    unittest.main()
