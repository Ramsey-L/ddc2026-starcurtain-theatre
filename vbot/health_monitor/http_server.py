"""Bounded HTTP/JSON interface for the trusted robot LAN."""
import hmac
import json
import logging
import re
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from health_monitor.model import CATALOG, SPECS, Conflict, ValidationError


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValidationError('Duplicate JSON field: ' + key)
        result[key] = value
    return result


def invalid_constant(value):
    raise ValidationError('Non-finite JSON value: ' + value)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 16

    def __init__(self, address, manager, robot, token):
        self.manager, self.robot, self.token = manager, robot, token
        self.slots = threading.BoundedSemaphore(16)
        super().__init__(address, Handler)

    def process_request(self, request, address):
        if not self.slots.acquire(blocking=False):
            request.close()
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


class Handler(BaseHTTPRequestHandler):
    server_version = 'VbotGateway/1'
    protocol_version = 'HTTP/1.0'

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def log_message(self, fmt, *args):
        logging.getLogger(__name__).info('%s %s', self.client_address[0], fmt % args)

    def reply(self, status, body):
        data = json.dumps(body, ensure_ascii=False, allow_nan=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(data)

    def authorized(self):
        value = self.headers.get('Authorization', '')
        if len(value) > 512 or not hmac.compare_digest(value.encode(), ('Bearer ' + self.server.token).encode()):
            self.reply(401, {'error': {'code': 'unauthorized', 'message': 'Supply Authorization: Bearer TOKEN'}})
            return False
        return True

    def body(self):
        lengths = self.headers.get_all('Content-Length', [])
        if len(lengths) != 1 or self.headers.get('Transfer-Encoding'):
            raise ValidationError('Supply one Content-Length header')
        length = int(lengths[0])
        if not 0 < length <= 65536:
            raise ValidationError('JSON body must be 1..65536 bytes')
        if self.headers.get_content_type() != 'application/json':
            raise ValidationError('Content-Type must be application/json')
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValidationError('Incomplete body')
        return json.loads(raw.decode('utf-8'), object_pairs_hook=unique_object, parse_constant=invalid_constant)

    def do_GET(self):
        self.dispatch('GET')

    def do_POST(self):
        self.dispatch('POST')

    def dispatch(self, method):
        try:
            path = urlsplit(self.path).path
            if method == 'GET' and path == '/health':
                self.reply(200, {'service': 'vbot-command-server', 'version': 1, 'status': 'ready'})
                return
            if not self.authorized():
                return
            if method == 'GET' and path == '/catalog':
                self.reply(200, dict(version=1, application_version='V1.7.0-6', actions=SPECS, **CATALOG))
            elif method == 'GET' and path == '/status':
                self.reply(200, {'robot': self.server.robot.status(), 'tasks': self.server.manager.listing()})
            elif method == 'GET' and path == '/tasks':
                self.reply(200, {'tasks': self.server.manager.listing()})
            elif method == 'POST' and path == '/tasks':
                task, replay = self.server.manager.submit(self.body())
                self.reply(200 if replay else 202, dict(task, replay=replay))
            elif re.fullmatch(r'/tasks/[a-f0-9]{32}', path) and method == 'GET':
                self.reply(200, self.server.manager.get(path.rsplit('/', 1)[1]))
            elif re.fullmatch(r'/tasks/[a-f0-9]{32}/cancel', path) and method == 'POST':
                if self.body() != {}:
                    raise ValidationError('Cancellation body is {}')
                self.reply(202, self.server.manager.cancel(path.split('/')[2]))
            elif re.fullmatch(r'/tasks/[a-f0-9]{32}/resolve', path) and method == 'POST':
                body = self.body()
                if not isinstance(body, dict) or set(body) != {'verified_idle', 'note'} or body['verified_idle'] is not True:
                    raise ValidationError('Operator resolution requires verified_idle=true and note')
                self.reply(200, self.server.manager.resolve(path.split('/')[2], body['note']))
            else:
                self.reply(404, {'error': {'code': 'not_found', 'message': 'Unknown route'}})
        except KeyError:
            self.reply(404, {'error': {'code': 'not_found', 'message': 'Task not found'}})
        except Conflict as exc:
            self.reply(409, {'error': {'code': 'conflict', 'message': str(exc)}})
        except (ValidationError, ValueError, TypeError, UnicodeError, RecursionError, socket.timeout) as exc:
            self.reply(400, {'error': {'code': 'invalid_request', 'message': str(exc)}})
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except Exception:
            logging.getLogger(__name__).exception('HTTP request failed')
            self.reply(500, {'error': {'code': 'internal_error', 'message': 'Check the service log'}})
