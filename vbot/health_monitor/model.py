"""Strict task protocol and persistent single-owner scheduling."""
import copy
import hashlib
import json
import math
import re
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CATALOG = json.loads(Path(__file__).with_name('action_catalog.json').read_text(encoding='utf-8'))
TERMINAL = {'succeeded', 'failed', 'cancelled', 'unknown'}
HISTORY_SECONDS = 86400
SPECS = {
    'stand': {'resources': ['LEGS', 'HEAD'], 'params': {}},
    'lie_down': {'resources': ['LEGS', 'HEAD'], 'params': {}},
    'safe_stop': {'resources': ['LEGS', 'HEAD'], 'params': {}},
    'wake': {'resources': ['LEGS', 'HEAD'], 'params': {}},
    'sleep': {'resources': [], 'params': {'duration_ms': '1..30000 ms'}},
    'perform': {'resources': 'preset catalog', 'params': {'preset': 'catalog key'}},
    'speak': {'resources': ['AUDIO_OUT'], 'params': {'text': '1..500 characters'}},
    'play_sound': {'resources': ['AUDIO_OUT'], 'params': {'name': 'registered effect name'}},
    'head_move': {'resources': ['HEAD'], 'params': {'pitch_rad': '-0.35..0.35', 'yaw_rad': '-0.7..0.7', 'duration_ms': '100..10000'}},
    'emotion': {'resources': ['SCREEN'], 'params': {'emotion_id': 'catalog ID', 'duration_ms': '1..30000'}},
    'light': {'resources': ['LIGHT'], 'params': {'mode': 'FIXED_COLOR/GRADIENT/BREATHING/FLASHING/CIRCLE_AND_FLASH/PULSE', 'red': '0..255', 'green': '0..255', 'blue': '0..255', 'brightness': '0..255', 'duration_ms': '1..30000'}},
    'move': {'resources': ['LEGS'], 'params': {'direction': 'forward/backward/left/right', 'distance_m': '0.01..0.5'}},
    'rotate': {'resources': ['LEGS'], 'params': {'angle_rad': '-1.57..1.57, nonzero'}},
    'navigate': {'resources': ['LEGS'], 'params': {'x': '-5..5 m', 'y': '-5..5 m', 'frame': 'local/global', 'max_xvel': '0.01..0.3 m/s', 'stop_distance': '0.05..1 m'}},
}


class ValidationError(ValueError):
    pass


class Conflict(ValueError):
    pass


class UnknownOutcome(RuntimeError):
    """A submitted robot operation has no verified terminal result."""


class Cancelled(RuntimeError):
    pass


def keys(value, allowed, required=()):
    if not isinstance(value, dict) or set(value) - set(allowed) or set(required) - set(value):
        raise ValidationError('Invalid or missing fields: ' + ', '.join(required))


def number(value, low, high, integer=False):
    valid_type = type(value) is int if integer else type(value) in (int, float)
    if not valid_type or not math.isfinite(value) or not low <= value <= high:
        raise ValidationError(f'Expected {"integer" if integer else "number"} in [{low}, {high}]')
    return value


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', value):
        raise ValidationError('Identifier must be 1..64 letters, digits, dot, hyphen or underscore')
    return value


def parameters(action, p):
    schema = SPECS[action]['params']
    keys(p, schema)
    p = copy.deepcopy(p)
    if action == 'perform':
        if not isinstance(p.get('preset'), str) or p['preset'] not in CATALOG['presets']:
            raise ValidationError('Unknown preset; see GET /catalog')
        if CATALOG['presets'][p['preset']].get('parameterized'):
            raise ValidationError('Use move or rotate for parameterized movement')
    elif action == 'sleep':
        number(p.get('duration_ms'), 1, 30000, True)
    elif action in ('speak', 'play_sound'):
        key = 'text' if action == 'speak' else 'name'
        text = p.get(key)
        if not isinstance(text, str) or not 1 <= len(text.strip()) <= (500 if action == 'speak' else 64):
            raise ValidationError('Expected nonempty text/effect name')
        if action == 'play_sound' and not re.fullmatch(r'[A-Za-z0-9_-]+', text):
            raise ValidationError('Expected registered effect identifier')
    elif action == 'head_move':
        number(p.get('pitch_rad'), -.35, .35)
        number(p.get('yaw_rad'), -.7, .7)
        p.setdefault('duration_ms', 3000)
        number(p['duration_ms'], 100, 10000, True)
    elif action in ('emotion', 'light'):
        p.setdefault('duration_ms', 1500)
        number(p['duration_ms'], 1, 30000, True)
        if action == 'emotion':
            number(p.get('emotion_id'), 0, 116, True)
            if p['emotion_id'] not in CATALOG['emotion_ids']:
                raise ValidationError('Unknown emotion ID')
        else:
            if not isinstance(p.get('mode'), str) or p['mode'] not in CATALOG['light_modes']:
                raise ValidationError('Unknown light mode')
            for field, default in [('red', 0), ('green', 0), ('blue', 0), ('brightness', 100)]:
                p.setdefault(field, default)
                number(p[field], 0, 255, True)
    elif action == 'move':
        if p.get('direction') not in ('forward', 'backward', 'left', 'right'):
            raise ValidationError('Unknown movement direction')
        number(p.get('distance_m'), .01, .5)
    elif action == 'rotate':
        number(p.get('angle_rad'), -1.57, 1.57)
        if abs(p['angle_rad']) < .01:
            raise ValidationError('Rotation magnitude must be at least 0.01 rad')
    elif action == 'navigate':
        number(p.get('x'), -5, 5)
        number(p.get('y'), -5, 5)
        p.setdefault('frame', 'local')
        if p['frame'] not in ('local', 'global'):
            raise ValidationError('frame must be local or global')
        p.setdefault('max_xvel', .2)
        p.setdefault('stop_distance', .2)
        number(p['max_xvel'], .01, .3)
        number(p['stop_distance'], .05, 1)
    return p


def validate(value):
    keys(value, ('version', 'request_id', 'timeout_ms', 'nodes', 'dry_run'), ('version', 'request_id', 'timeout_ms', 'nodes'))
    if type(value['version']) is not int or value['version'] != 1:
        raise ValidationError('version must be 1')
    identifier(value['request_id'])
    number(value['timeout_ms'], 100, 120000, True)
    if type(value.get('dry_run', False)) is not bool:
        raise ValidationError('dry_run must be boolean')
    nodes = value['nodes']
    if not isinstance(nodes, list) or not 1 <= len(nodes) <= 32:
        raise ValidationError('nodes must contain 1..32 entries')
    clean, seen = [], set()
    for n in nodes:
        keys(n, ('id', 'action', 'params', 'after'), ('id', 'action', 'params', 'after'))
        name = identifier(n['id'])
        if name in seen or not isinstance(n['action'], str) or n['action'] not in SPECS:
            raise ValidationError('Duplicate node ID or unknown action')
        seen.add(name)
        if not isinstance(n['after'], list) or len(n['after']) > 32 or any(not isinstance(x, str) for x in n['after']):
            raise ValidationError('after must be an array of node IDs')
        if len(set(n['after'])) != len(n['after']):
            raise ValidationError('Duplicate dependency')
        clean.append(dict(id=name, action=n['action'], params=parameters(n['action'], n['params']), after=n['after'][:]))
    visited = set()
    while len(visited) < len(clean):
        ready = [n['id'] for n in clean if n['id'] not in visited and set(n['after']) <= visited]
        if not ready:
            raise ValidationError('Dependency cycle or missing dependency')
        visited.update(ready)
    return dict(version=1, request_id=value['request_id'], timeout_ms=value['timeout_ms'], nodes=clean, dry_run=value.get('dry_run', False))


def resources(node):
    if node['action'] == 'perform':
        return set(CATALOG['presets'][node['params']['preset']]['resources'])
    return set(SPECS[node['action']]['resources'])


class TaskManager:
    def __init__(self, directory, robot):
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = sqlite3.connect(directory / 'tasks.sqlite3', check_same_thread=False)
        self.db.execute('CREATE TABLE IF NOT EXISTS tasks (task_id TEXT PRIMARY KEY, request_id TEXT UNIQUE, hash TEXT, data TEXT)')
        self.robot = robot
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)
        self.tasks, self.fingerprints, self.cancels = {}, {}, {}
        self.stopping = False
        for task_id, request_id, fingerprint, data in self.db.execute('SELECT * FROM tasks ORDER BY rowid').fetchall():
            task = json.loads(data)
            if task['status'] == 'queued':
                task.update(status='cancelled', error='Service stopped before execution', finished_at=time.time())
                for n in task['nodes']:
                    n['status'] = 'cancelled'
            elif task['status'] not in TERMINAL:
                task['status'] = 'unknown'
                task['error'] = 'Service restarted before a verified terminal result; inspect robot and task identities'
            self.tasks[task_id] = task
            self.fingerprints[request_id] = (fingerprint, task_id)
            self._save(task)
        self.worker = threading.Thread(target=self._worker, name='task-owner', daemon=True)
        self.worker.start()

    def _save(self, task):
        fingerprint, _ = self.fingerprints[task['request_id']]
        self.db.execute('INSERT OR REPLACE INTO tasks VALUES (?,?,?,?)',
                        (task['task_id'], task['request_id'], fingerprint, json.dumps(task, ensure_ascii=False)))
        self.db.commit()

    def submit(self, value):
        value = validate(value)
        fingerprint = hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()
        with self.changed:
            for old_id, old in list(self.tasks.items()):
                if old['status'] in TERMINAL - {'unknown'} and time.time() - old.get('finished_at', old['created_at']) > HISTORY_SECONDS:
                    self.db.execute('DELETE FROM tasks WHERE task_id=?', (old_id,))
                    self.db.commit()
                    self.fingerprints.pop(old['request_id'], None)
                    self.cancels.pop(old_id, None)
                    del self.tasks[old_id]
            previous = self.fingerprints.get(value['request_id'])
            if previous:
                if previous[0] != fingerprint:
                    raise Conflict('request_id already used with different content')
                return self.get(previous[1]), True
            if self.stopping or len(self.tasks) >= 512 or sum(t['status'] not in TERMINAL for t in self.tasks.values()) >= 32:
                raise Conflict('Task storage/queue capacity reached or service shutting down')
            if any(t['status'] == 'unknown' for t in self.tasks.values()) and not value['dry_run']:
                raise Conflict('An earlier task requires operator review; GET /tasks lists its identity')
            task = dict(value, task_id=uuid.uuid4().hex, status='queued', created_at=time.time(), error=None)
            for n in task['nodes']:
                n.update(status='pending', result=None)
            self.tasks[task['task_id']] = task
            self.fingerprints[task['request_id']] = (fingerprint, task['task_id'])
            self.cancels[task['task_id']] = threading.Event()
            self._save(task)
            self.changed.notify_all()
            return self.get(task['task_id']), False

    def get(self, task_id):
        with self.lock:
            if task_id not in self.tasks:
                raise KeyError(task_id)
            return copy.deepcopy(self.tasks[task_id])

    def listing(self):
        with self.lock:
            return [dict(task_id=t['task_id'], request_id=t['request_id'], status=t['status']) for t in list(self.tasks.values())[-100:]]

    def cancel(self, task_id):
        with self.changed:
            task = self.tasks[task_id]
            if task['status'] not in TERMINAL:
                self.cancels[task_id].set()
                task['cancel_requested'] = True
                self._save(task)
            self.changed.notify_all()
            return self.get(task_id)

    def resolve(self, task_id, note):
        if not isinstance(note, str) or not 1 <= len(note.strip()) <= 500:
            raise ValidationError('Supply a 1..500 character operator review note')
        with self.changed:
            task = self.tasks[task_id]
            if task['status'] != 'unknown':
                raise Conflict('Only an unknown task needs operator resolution')
            status = self.robot.status()
            state = status.get('/locomotion/status', {})
            if status.get('active_goals') or state.get('age_ms', 99999) > 1000 or state.get('motion') != 0 or state.get('posture') not in (1, 2):
                raise Conflict('Fresh idle known posture and no local active goals required')
            task.update(status='failed', finished_at=time.time(), resolution={'operator_verified_idle': True, 'note': note, 'at': time.time()})
            for n in task['nodes']:
                if n['status'] not in TERMINAL or n['status'] == 'unknown':
                    n['status'] = 'failed'
            self._save(task)
            self.changed.notify_all()
            return self.get(task_id)

    def _worker(self):
        while True:
            with self.changed:
                if self.stopping:
                    return
                blocked = any(t['status'] == 'unknown' for t in self.tasks.values())
                task = next((t for t in self.tasks.values() if t['status'] == 'queued' and (not blocked or t['dry_run'])), None)
                if task is None:
                    self.changed.wait(.2)
                    continue
                task.update(status='running', started_at=time.time())
                self._save(task)
            try:
                self._execute(task)
            except Exception as exc:
                with self.lock:
                    task.update(status='unknown', error=f'Scheduler error: {type(exc).__name__}: {exc}', finished_at=time.time())
                    self._save(task)

    def _execute(self, task):
        stop = self.cancels[task['task_id']]
        deadline = time.monotonic() + task['timeout_ms'] / 1000
        active, failed, unknown = {}, False, False
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix='node') as pool:
            while True:
                with self.lock:
                    dirty = False
                    for future, n in list(active.items()):
                        if not future.done():
                            continue
                        del active[future]
                        dirty = True
                        try:
                            n.update(status='succeeded', result=future.result())
                        except Cancelled as exc:
                            n.update(status='cancelled', error=str(exc))
                            stop.set()
                        except Exception as exc:
                            is_unknown = isinstance(exc, UnknownOutcome)
                            n.update(status='unknown' if is_unknown else 'failed', error=str(exc))
                            unknown |= is_unknown
                            failed = True
                            task['error'] = str(exc)
                            stop.set()
                        n['finished_at'] = time.time()
                    if time.monotonic() >= deadline:
                        stop.set()
                        failed = True
                        if not task['error']:
                            task['error'] = 'Task deadline exceeded'
                            dirty = True
                    pending = [n for n in task['nodes'] if n['status'] == 'pending']
                    if stop.is_set():
                        for n in pending:
                            n['status'] = 'cancelled'
                            dirty = True
                    else:
                        done = {n['id'] for n in task['nodes'] if n['status'] == 'succeeded'}
                        busy = set().union(*(resources(n) for n in active.values())) if active else set()
                        for n in pending:
                            needed = resources(n)
                            if len(active) >= 4 or not set(n['after']) <= done or needed & busy:
                                continue
                            n.update(status='running', started_at=time.time())
                            # Persist intent before submitting any robot operation.
                            self._save(task)
                            if task['dry_run']:
                                future = pool.submit(lambda: {'preview': True})
                            else:
                                future = pool.submit(self.robot.run, copy.deepcopy(n), deadline, stop)
                            active[future] = n
                            busy |= needed
                    if dirty:
                        self._save(task)
                    if not active and all(n['status'] in TERMINAL for n in task['nodes']):
                        break
                stop.wait(.02) if not stop.is_set() else time.sleep(.02)
        with self.lock:
            task.update(status='unknown' if unknown else 'failed' if failed else 'cancelled' if stop.is_set() else 'succeeded', finished_at=time.time())
            self._save(task)
            if unknown:
                for queued in self.tasks.values():
                    if queued['status'] == 'queued':
                        queued.update(status='cancelled', error='Earlier operation needs operator review', finished_at=time.time())
                        for n in queued['nodes']:
                            n['status'] = 'cancelled'
                        self._save(queued)

    def close(self):
        with self.changed:
            if self.stopping:
                return
            self.stopping = True
            for event in self.cancels.values():
                event.set()
            for task in self.tasks.values():
                if task['status'] == 'queued':
                    task.update(status='cancelled', error='Service shutdown before execution', finished_at=time.time())
                    for n in task['nodes']:
                        n['status'] = 'cancelled'
                    self._save(task)
            self.changed.notify_all()
        self.worker.join(timeout=125)
        if self.worker.is_alive():
            raise RuntimeError('Active operation still shutting down')
        self.db.close()
