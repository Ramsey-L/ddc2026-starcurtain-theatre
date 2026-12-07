import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from health_monitor.http_server import Server
from health_monitor.model import TaskManager
from test_gateway import FakeRobot, request


class HTTPTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.robot = FakeRobot()
        self.robot.status = lambda: {'test': True}
        self.manager = TaskManager(Path(self.tmp.name), self.robot)
        self.server = Server(('127.0.0.1', 0), self.manager, self.robot, 'a' * 43)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.manager.close()
        self.tmp.cleanup()

    def call(self, method, path, body=None, auth=True):
        headers = {'Content-Type': 'application/json'}
        if auth:
            headers['Authorization'] = 'Bearer ' + 'a' * 43
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        connection.request(method, path, body, headers)
        reply = connection.getresponse()
        result = reply.status, json.loads(reply.read())
        connection.close()
        return result

    def test_auth_and_public_health(self):
        self.assertEqual(self.call('GET', '/health', auth=False)[0], 200)
        self.assertEqual(self.call('GET', '/status', auth=False)[0], 401)
        self.assertEqual(self.call('GET', '/status')[0], 200)

    def test_request_query_and_replay(self):
        status, task = self.call('POST', '/tasks', json.dumps(request()))
        self.assertEqual(status, 202)
        self.assertEqual(self.call('GET', '/tasks/' + task['task_id'])[0], 200)
        status, replay = self.call('POST', '/tasks', json.dumps(request()))
        self.assertEqual(status, 200)
        self.assertEqual(task['task_id'], replay['task_id'])
        self.assertTrue(replay['replay'])

    def test_invalid_body_and_duplicate_fields(self):
        for body in ['{"version":1,"version":1}', '{', 'NaN', json.dumps(dict(request(), nodes=[]))]:
            self.assertEqual(self.call('POST', '/tasks', body)[0], 400)

    def test_big_body_and_unknown_routes(self):
        self.assertEqual(self.call('POST', '/tasks', ' ' * 65537)[0], 400)
        self.assertEqual(self.call('GET', '/tasks/' + '0' * 32)[0], 404)
        self.assertEqual(self.call('POST', '/shell', '{}')[0], 404)

    def test_catalog_and_cancel(self):
        code, catalog = self.call('GET', '/catalog')
        self.assertEqual(code, 200)
        self.assertEqual(len(catalog['presets']), 94)
        _, task = self.call('POST', '/tasks', json.dumps(request()))
        self.assertEqual(self.call('POST', '/tasks/' + task['task_id'] + '/cancel', '{}')[0], 202)


if __name__ == '__main__':
    unittest.main()
