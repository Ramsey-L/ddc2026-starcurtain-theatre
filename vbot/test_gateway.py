import tempfile
import threading
import time
import unittest
from pathlib import Path
from health_monitor.model import TaskManager, ValidationError, Conflict, UnknownOutcome, Cancelled, validate


class FakeRobot:
    def __init__(self):
        self.active = set()
        self.overlap = False
        self.lock = threading.Lock()

    def run(self, node, deadline, cancel):
        with self.lock:
            self.overlap |= bool(self.active)
            self.active.add(node['id'])
        try:
            cancel.wait(node['params'].get('duration_ms', 40) / 1000)
            return {'completed': True}
        finally:
            with self.lock:
                self.active.remove(node['id'])


def request(nodes=None, **extra):
    return dict(version=1, request_id='test-1', timeout_ms=2000,
                nodes=nodes or [dict(id='one', action='sleep', params={'duration_ms': 20}, after=[])], **extra)


class ValidationTests(unittest.TestCase):
    def test_cycles_and_unknown_dependencies(self):
        for after in [['missing'], ['one']]:
            with self.assertRaises(ValidationError):
                validate(request([dict(id='one', action='stand', params={}, after=after)]))

    def test_strict_types_and_values(self):
        for value in [True, 0, 120001, float('nan')]:
            obj = request()
            obj['timeout_ms'] = value
            with self.assertRaises(ValidationError):
                validate(obj)

    def test_no_shell_or_paths(self):
        for name in ['../WAVE', 'WAVE;reboot', '/etc/passwd']:
            with self.assertRaises(ValidationError):
                validate(request([dict(id='a', action='perform', params={'preset': name}, after=[])]))

    def test_unknown_fields(self):
        with self.assertRaises(ValidationError):
            validate(dict(request(), command='anything'))

    def test_units_and_defaults(self):
        obj = validate(request([dict(id='a', action='head_move', params={'pitch_rad': 0.1, 'yaw_rad': 0.2}, after=[])]))
        self.assertEqual(obj['nodes'][0]['params']['duration_ms'], 3000)


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.robot = FakeRobot()
        self.manager = TaskManager(Path(self.tmp.name), self.robot)

    def tearDown(self):
        self.manager.close()
        self.tmp.cleanup()

    def finished(self, task):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            task = self.manager.get(task['task_id'])
            if task['status'] in {'succeeded', 'failed', 'cancelled', 'unknown'}:
                return task
            time.sleep(0.01)
        self.fail('task did not finish')

    def test_idempotency_and_conflict(self):
        a, _ = self.manager.submit(request())
        b, replay = self.manager.submit(request())
        self.assertTrue(replay)
        self.assertEqual(a['task_id'], b['task_id'])
        changed = dict(request(), timeout_ms=3000)
        with self.assertRaises(Conflict):
            self.manager.submit(changed)

    def test_parallel_and_dependency_order(self):
        nodes = [dict(id='a', action='sleep', params={'duration_ms': 80}, after=[]),
                 dict(id='b', action='sleep', params={'duration_ms': 80}, after=[]),
                 dict(id='c', action='sleep', params={'duration_ms': 10}, after=['a', 'b'])]
        task, _ = self.manager.submit(request(nodes))
        result = self.finished(task)
        self.assertEqual(result['status'], 'succeeded')
        self.assertTrue(self.robot.overlap)
        states = {n['id']: n for n in result['nodes']}
        self.assertGreaterEqual(states['c']['started_at'], states['a']['finished_at'])
        self.assertGreaterEqual(states['c']['started_at'], states['b']['finished_at'])

    def test_same_resource_is_serialized(self):
        task, _ = self.manager.submit(request([
            dict(id='a', action='stand', params={}, after=[]),
            dict(id='b', action='lie_down', params={}, after=[])]))
        self.assertEqual(self.finished(task)['status'], 'succeeded')
        self.assertFalse(self.robot.overlap)

    def test_cancel_skips_successors(self):
        task, _ = self.manager.submit(request([
            dict(id='a', action='sleep', params={'duration_ms': 300}, after=[]),
            dict(id='b', action='stand', params={}, after=['a'])]))
        self.manager.cancel(task['task_id'])
        result = self.finished(task)
        self.assertEqual(result['status'], 'cancelled')
        self.assertNotEqual(result['nodes'][1]['status'], 'succeeded')

    def test_dry_run_does_not_call_robot(self):
        self.robot.run = lambda *args: self.fail('robot called')
        task, _ = self.manager.submit(request(dry_run=True))
        self.assertEqual(self.finished(task)['status'], 'succeeded')

    def test_recovery_preserves_request_identity(self):
        task, _ = self.manager.submit(request())
        self.finished(task)
        self.manager.close()
        self.manager = TaskManager(Path(self.tmp.name), self.robot)
        same, replay = self.manager.submit(request())
        self.assertTrue(replay)
        self.assertEqual(same['task_id'], task['task_id'])

    def test_failure_skips_dependent_action(self):
        def fail(*_args):
            raise RuntimeError('Rejected by robot')
        self.robot.run = fail
        task, _ = self.manager.submit(request([
            dict(id='a', action='stand', params={}, after=[]),
            dict(id='b', action='lie_down', params={}, after=['a'])]))
        result = self.finished(task)
        self.assertEqual(result['status'], 'failed')
        self.assertEqual(result['nodes'][1]['status'], 'cancelled')

    def test_unknown_result_blocks_following_execution(self):
        def unknown(*_args):
            raise UnknownOutcome('Missing report')
        self.robot.run = unknown
        task, _ = self.manager.submit(request())
        self.assertEqual(self.finished(task)['status'], 'unknown')
        with self.assertRaises(Conflict):
            self.manager.submit(dict(request(), request_id='new-request'))
        preview, _ = self.manager.submit(dict(request(dry_run=True), request_id='preview'))
        self.assertEqual(self.finished(preview)['status'], 'succeeded')

    def test_external_cancellation_skips_successors(self):
        def cancelled(*_args):
            raise Cancelled('Cancelled externally')
        self.robot.run = cancelled
        task, _ = self.manager.submit(request([
            dict(id='a', action='stand', params={}, after=[]),
            dict(id='b', action='lie_down', params={}, after=['a'])]))
        result = self.finished(task)
        self.assertEqual(result['status'], 'cancelled')
        self.assertEqual(result['nodes'][1]['status'], 'cancelled')

    def test_resolution_requires_fresh_idle_status(self):
        def unknown(*_args):
            raise UnknownOutcome('Missing report')
        self.robot.run = unknown
        task, _ = self.manager.submit(request())
        self.finished(task)
        self.robot.status = lambda: {'/locomotion/status': {'age_ms': 5000, 'motion': 0, 'posture': 2}}
        with self.assertRaises(Conflict):
            self.manager.resolve(task['task_id'], 'Reviewed')
        self.robot.status = lambda: {'/locomotion/status': {'age_ms': 20, 'motion': 0, 'posture': 2}, 'active_goals': []}
        resolved = self.manager.resolve(task['task_id'], 'Operator confirmed idle')
        self.assertEqual(resolved['status'], 'failed')
        self.assertTrue(resolved['resolution']['operator_verified_idle'])
        self.robot.run = lambda *_args: {}
        next_task, _ = self.manager.submit(dict(request(), request_id='after-review'))
        self.assertEqual(self.finished(next_task)['status'], 'succeeded')

    def test_history_expires_completed_records(self):
        task, _ = self.manager.submit(request())
        self.finished(task)
        with self.manager.lock:
            self.manager.tasks[task['task_id']]['finished_at'] = time.time() - 86401
        next_task, replay = self.manager.submit(request())
        self.assertFalse(replay)
        self.assertNotEqual(task['task_id'], next_task['task_id'])

    def test_restart_cancels_queued_and_marks_running_unknown(self):
        task, _ = self.manager.submit(request())
        self.finished(task)
        self.manager.close()
        import sqlite3, json
        with sqlite3.connect(Path(self.tmp.name) / 'tasks.sqlite3') as db:
            original = db.execute('SELECT data FROM tasks').fetchone()[0]
            value = json.loads(original)
            value.update(status='queued')
            db.execute('UPDATE tasks SET data=?', (json.dumps(value),))
        self.manager = TaskManager(Path(self.tmp.name), self.robot)
        self.assertEqual(self.manager.get(task['task_id'])['status'], 'cancelled')
        self.manager.close()
        with sqlite3.connect(Path(self.tmp.name) / 'tasks.sqlite3') as db:
            value.update(status='running')
            db.execute('UPDATE tasks SET data=?', (json.dumps(value),))
        self.manager = TaskManager(Path(self.tmp.name), self.robot)
        self.assertEqual(self.manager.get(task['task_id'])['status'], 'unknown')


if __name__ == '__main__':
    unittest.main()
