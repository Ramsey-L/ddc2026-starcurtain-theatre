import threading
import time
import unittest
from types import SimpleNamespace
from health_monitor.runtime import Robot
from health_monitor.model import UnknownOutcome


class Message:
    def HeartbeatSeq(self): return 5
    def Posture(self): return 2
    def Motion(self): return 0
    def CurrentAction(self): return b'QUIET_PASSIVE'


class RuntimeTests(unittest.TestCase):
    def test_latest_state_does_not_overflow_during_motion(self):
        robot = Robot.__new__(Robot)
        robot.condition = threading.Condition()
        robot.latest = {}
        robot.pending = {}
        robot.active = {}
        robot.decode_errors = {}
        receive = robot._callback('/locomotion/status', lambda _p, _o: Message())
        for _ in range(1000):
            receive(b'data', None)
        self.assertEqual(len(robot.latest), 1)
        self.assertEqual(robot._state()['posture'], 2)
        self.assertEqual(robot.decode_errors, {})

    def test_wake_accepted_but_confirmation_missing_is_unknown(self):
        robot = Robot.__new__(Robot)
        robot.condition = threading.Condition()
        robot.latest = {'/system/sm_status': ({'in_power_saving': True}, time.monotonic())}
        robot._rpc = lambda *_args: SimpleNamespace(Status=lambda: 0)
        def timeout(*_args):
            raise TimeoutError('Missing confirmation')
        robot._wait = timeout
        with self.assertRaises(UnknownOutcome):
            robot.wake(time.monotonic() + 1)


if __name__ == '__main__':
    unittest.main()
