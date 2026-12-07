"""Device-local Aorta adapter; no SDK import during preview or unit tests."""
import contextlib
import importlib
import importlib.metadata
import logging
import os
import threading
import time
import uuid

from health_monitor.model import CATALOG, Cancelled, UnknownOutcome

LOG = logging.getLogger(__name__)


def text(value):
    return value.decode('utf-8', 'replace') if isinstance(value, bytes) else value or ''


def generated(name, **fields):
    cls = getattr(importlib.import_module('aorta.services.rcp.' + name), name + 'T')
    return cls(**fields)


def enum(name, member):
    return getattr(getattr(importlib.import_module('aorta.services.rcp.' + name), name), member)


class Robot:
    def __init__(self):
        import pwd
        if pwd.getpwuid(os.geteuid()).pw_name != 'vbot':
            raise RuntimeError('Execute in the robot vbot account')
        expected = '/opt/vita/aorta/edu/edu_session.json5'
        if os.environ.get('ZENOH_SESSION_CONFIG_URI') != expected:
            raise RuntimeError('Set the official device session configuration')
        for package, version in [('aorta-sdk', '2026.11.15'), ('aorta-msgs', '2026.11.15'), ('vbot-edu-msgs', '2026.11.18')]:
            if importlib.metadata.version(package) != version:
                raise RuntimeError('SDK version mismatch: ' + package)
        self.sdk = importlib.import_module('aorta')
        self.condition = threading.Condition(threading.RLock())
        self.latest, self.pending, self.active = {}, {}, {}
        self.decode_errors = {}
        self.stack = contextlib.ExitStack()
        try:
            self.node = self.stack.enter_context(self.sdk.Node('edu_bridge'))
            streams = [('/locomotion/status', 'locomotion.LocomotionStatus', 'LocomotionStatus'),
                       ('/system/sm_status', 'sm.SmStatus', 'SmStatus'),
                       ('/ota_version', 'aorta.topic.system_monitor.OtaVersion', 'OtaVersion'),
                       ('/bms_state', 'bms.BmsState', 'BmsState'),
                       ('/locomotion/body/task_report', 'aorta.topic.task.TaskReport', 'TaskReport'),
                       ('/locomotion/action_report', 'locomotion.ActionReport', 'ActionReport')]
            for route, module, name in streams:
                decoder = getattr(importlib.import_module(module), name).GetRootAs
                self.stack.enter_context(self.node.create_subscriber(
                    route, self._callback(route, decoder), options=self.sdk.SubscriberOptions(receive_depth=64)))
            self._wait(lambda: '/ota_version' in self.latest and '/locomotion/status' in self.latest, time.monotonic() + 10)
            if self.latest['/ota_version'][0]['version'].split('~')[0] != 'V1.7.0-6':
                raise RuntimeError('Robot application must be V1.7.0-6')
        except BaseException:
            self.stack.close()
            raise

    def _callback(self, route, decoder):
        def receive(payload, _context):
            try:
                if len(payload) > 1024 * 1024:
                    raise ValueError('Sample exceeds limit')
                m = decoder(payload, 0)
                if route == '/locomotion/status':
                    value = dict(heartbeat_seq=m.HeartbeatSeq(), posture=m.Posture(), motion=m.Motion(), current_action=text(m.CurrentAction()))
                elif route == '/system/sm_status':
                    value = dict(state=text(m.StateName()), in_power_saving=m.InPowerSaving())
                elif route == '/ota_version':
                    value = dict(version=text(m.Version()))
                elif route == '/bms_state':
                    value = dict(soc_percent=m.SocPercent())
                else:
                    req_id = text(m.ReqId())
                    with self.condition:
                        if req_id in self.pending:
                            values = self.pending[req_id]
                            if len(values) >= 64:
                                values[:] = [UnknownOutcome('Report buffer overflow: ' + req_id)]
                            else:
                                values.append((route, bytes(payload)))
                            self.condition.notify_all()
                    return
                with self.condition:
                    # Telemetry uses a latest-value slot; waiting for a task report
                    # never accumulates stale 10 Hz state samples in a queue.
                    self.latest[route] = (value, time.monotonic())
                    self.decode_errors.pop(route, None)
                    self.condition.notify_all()
            except Exception as exc:
                with self.condition:
                    self.latest.pop(route, None)
                    self.decode_errors[route] = type(exc).__name__ + ': ' + str(exc)
                    self.condition.notify_all()
                LOG.exception('Decoding failed for %s', route)
        return receive

    def _wait(self, predicate, deadline):
        with self.condition:
            while not predicate():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('State/report deadline expired')
                self.condition.wait(min(.2, remaining))

    def status(self):
        with self.condition:
            result = {k: dict(value, age_ms=round((time.monotonic() - stamp) * 1000)) for k, (value, stamp) in self.latest.items()}
            result['decode_errors'] = self.decode_errors.copy()
            result['active_goals'] = list(self.active.values())
            return result

    def _state(self):
        with self.condition:
            sample = self.latest.get('/locomotion/status')
            if sample is None or time.monotonic() - sample[1] > 1:
                raise RuntimeError('Fresh locomotion state required')
            return sample[0].copy()

    def _rpc(self, route, meta_name, response_name, fill, deadline, cancel=None):
        meta = importlib.import_module(meta_name)
        cls = getattr(importlib.import_module(response_name), response_name.rsplit('.', 1)[-1])
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('Deadline before submission')
        options = self.sdk.ClientOptions(timeout_ms=max(1, int(min(remaining, 25) * 1000)), enforce_single_provider=True, allow_retry=False)
        with self.node.create_client_typed(route, cls.GetRootAs, request_schema_meta=meta, options=options) as client:
            if cancel is not None and cancel.is_set():
                raise Cancelled('Cancelled before service submission')
            if time.monotonic() >= deadline:
                raise TimeoutError('Deadline before service submission')
            return client.call(lambda builder, header: fill(meta, builder, header)).decode()

    def wake(self, deadline):
        with self.condition:
            sm = self.latest.get('/system/sm_status')
        if sm is None or time.monotonic() - sm[1] > 3:
            raise RuntimeError('Fresh system state required')
        if not sm[0]['in_power_saving']:
            return {'already_awake': True}

        def fill(meta, b, header):
            meta.PowerSavingEnableRequestStart(b)
            meta.PowerSavingEnableRequestAddAortaHeader(b, header)
            meta.PowerSavingEnableRequestAddData(b, False)
            return meta.PowerSavingEnableRequestEnd(b)

        try:
            response = self._rpc('/system/power_saving/enable', 'power_saving_enable_schema_meta',
                                 'aorta.services.system.PowerSavingEnableResponse', fill, deadline)
        except Exception as exc:
            raise UnknownOutcome('Wake submission outcome unknown: ' + str(exc)) from exc
        if response.Status() != 0:
            raise RuntimeError('Wake rejected: ' + text(response.Message()))
        try:
            self._wait(lambda: self.latest.get('/system/sm_status', ({}, 0))[0].get('in_power_saving') is False, deadline)
        except Exception as exc:
            raise UnknownOutcome('Wake accepted; final system state unknown: ' + str(exc)) from exc
        return {'awake': True}

    def _posture(self, action, deadline, cancel):
        if action == 'stand':
            self.wake(deadline)
        if cancel.is_set():
            raise Cancelled('Cancelled before posture submission')
        first = self._state()
        self._wait(lambda: self._state()['heartbeat_seq'] > first['heartbeat_seq'], deadline)
        current = self._state()
        if current['motion'] != 0 or current['posture'] not in (1, 2):
            raise RuntimeError('An idle known posture is required')
        if action == 'stand' and current['posture'] == 1 and current['current_action'] == 'RL_TROT':
            return {'already_standing': True}
        req_id = 'gateway-' + uuid.uuid4().hex
        LOG.info('Robot request %s action=%s', req_id, action)
        with self.condition:
            self.pending[req_id] = []
        submitted = False
        try:
            def fill(meta, b, header):
                identifier = b.CreateString(req_id)
                if action == 'stand':
                    from aorta.services.locomotion import TractionUserParam as traction
                    traction.TractionUserParamStart(b)
                    traction.TractionUserParamAddIsUserParam(b, False)
                    param = traction.TractionUserParamEnd(b)
                    meta.SetRunModeRequestStart(b)
                    meta.SetRunModeRequestAddAortaHeader(b, header)
                    meta.SetRunModeRequestAddTargetState(b, 1)
                    meta.SetRunModeRequestAddMode(b, 0)
                    meta.SetRunModeRequestAddReqId(b, identifier)
                    meta.SetRunModeRequestAddTractionUserParam(b, param)
                    return meta.SetRunModeRequestEnd(b)
                meta.LowlevelActionRequestStart(b)
                meta.LowlevelActionRequestAddAortaHeader(b, header)
                meta.LowlevelActionRequestAddTargetState(b, 1)
                meta.LowlevelActionRequestAddMode(b, 4 if action == 'lie_down' else 3)
                meta.LowlevelActionRequestAddReqId(b, identifier)
                return meta.LowlevelActionRequestEnd(b)

            submitted = True
            response = self._rpc('/locomotion/set_run_mode' if action == 'stand' else '/locomotion/lowlevel_action',
                                 'set_run_mode_schema_meta' if action == 'stand' else 'lowlevel_action_schema_meta',
                                 'aorta.services.locomotion.SetRunModeResponse' if action == 'stand' else 'aorta.services.locomotion.LowlevelActionResponse', fill, deadline, cancel)
            if response.Status() != 0 or response.ErrorCode() != 0:
                submitted = False
                raise RuntimeError(f'Action rejected {response.Status()}/{response.ErrorCode()}: {text(response.Message())}')
            while True:
                self._wait(lambda: bool(self.pending[req_id]), deadline)
                with self.condition:
                    record = self.pending[req_id].pop(0)
                if isinstance(record, Exception):
                    raise record
                route, payload = record
                if action == 'stand':
                    if route != '/locomotion/body/task_report':
                        continue
                    from aorta.topic.task.TaskReport import TaskReport
                    from aorta.topic.task.TaskReportKind import TaskReportKind
                    from aorta.topic.task.TaskResultPayload import TaskResultPayload
                    from aorta.topic.task.LocomotionTaskResult import LocomotionTaskResult
                    from aorta.topic.task.LocomotionTaskStage import LocomotionTaskStage
                    report = TaskReport.GetRootAs(payload, 0)
                    if report.Kind() != TaskReportKind.TERMINAL or report.ResultType() != TaskResultPayload.LocomotionTaskResult:
                        continue
                    table = report.Result()
                    context = LocomotionTaskResult()
                    context.Init(table.Bytes, table.Pos)
                    if context.Stage() != LocomotionTaskStage.EXECUTE:
                        continue
                    if report.Status() != 0:
                        submitted = False
                        raise RuntimeError('Stand task failed: ' + text(report.Reason()))
                else:
                    if route != '/locomotion/action_report':
                        continue
                    from locomotion.ActionReport import ActionReport
                    report = ActionReport.GetRootAs(payload, 0)
                    if report.ActionFamily() != 0:
                        continue
                    if report.TerminalStatus() != 0 or report.ErrorCode() != 0:
                        submitted = False
                        raise RuntimeError('Body action failed: ' + text(report.Reason()))
                break
            if action in ('stand', 'lie_down'):
                last = current['heartbeat_seq']
                matching = 0
                while matching < 3:
                    self._wait(lambda: self._state()['heartbeat_seq'] > last, deadline)
                    state = self._state()
                    last = state['heartbeat_seq']
                    target = state['motion'] == 0 and state['posture'] == (1 if action == 'stand' else 2)
                    if action == 'stand':
                        target &= state['current_action'] == 'RL_TROT'
                    matching = matching + 1 if target else 0
            return {'request_id': req_id, 'verified': True, 'state': self._state()}
        except Cancelled:
            raise
        except Exception as exc:
            if submitted:
                raise UnknownOutcome(f'{req_id}: {exc}') from exc
            raise
        finally:
            with self.condition:
                self.pending.pop(req_id, None)

    def _goal(self, action, p, timeout_ms):
        from aorta.action.rcp.ExecuteTaskGoal import ExecuteTaskGoalT
        if action == 'perform':
            preset = generated('DagPresetRef', relativePath=CATALOG['presets'][p['preset']]['path'], templateArgs=[])
            return ExecuteTaskGoalT(source='vbot-command-server', inputType=enum('DagInput', 'DagPresetRef'), input=preset)
        name, fields, resource = '', {}, ''
        if action in ('speak', 'play_sound'):
            name, resource = 'SpeakCommand', 'AUDIO_OUT'
            fields = dict(method=enum('SpeakMethod', 'HUMAN_VOICE' if action == 'speak' else 'MACHINE_LANGUAGE'))
            fields.update(humanLanguageText=p['text']) if action == 'speak' else fields.update(machineLanguageName=p['name'])
        elif action == 'head_move':
            name, resource = 'HeadCommand', 'HEAD'
            fields = dict(method=enum('HeadMethod', 'ANGLE_CONTROL'), targetAngles=[p['pitch_rad'], p['yaw_rad']], durationMs=p['duration_ms'])
        elif action == 'emotion':
            name, resource = 'EmotionCommand', 'SCREEN'
            fields = dict(method=enum('EmotionMethod', 'BLINK_ONCE' if p['emotion_id'] == 0 else 'UNSPECIFIED'), emotionId=p['emotion_id'], durationMs=-1, layer=enum('DisplayLayer', 'INTERACTION'))
        elif action == 'light':
            name, resource = 'LightCommand', 'LIGHT'
            fields = dict(method=enum('LightMethod', p['mode']), red=p['red'], green=p['green'], blue=p['blue'], brightness=p['brightness'], layer=enum('DisplayLayer', 'INTERACTION'))
        elif action == 'move':
            name, resource = 'BaseActionCommand', 'LEGS'
            fields = dict(method=enum('BaseActionMethod', 'MOVE_' + p['direction'].upper()), distanceM=p['distance_m'])
        elif action == 'rotate':
            name, resource = 'BaseActionCommand', 'LEGS'
            fields = dict(method=enum('BaseActionMethod', 'ROTATE'), angleRad=p['angle_rad'])
        elif action == 'navigate':
            name, resource = 'VlnSessionCommand', 'LEGS'
            fields = dict(method=enum('VlnSessionMethod', 'NAV_TO_POINT'), x=p['x'], y=p['y'], frame=p['frame'], maxXvel=p['max_xvel'], stopDistance=p['stop_distance'])
        else:
            raise ValueError('Unsupported action')
        holding = action in ('emotion', 'light')
        nodes = [generated('DagNode', id='effect', commandType=enum('NodeCommand', name), command=generated(name, **fields), lifecycle=enum('NodeLifecycle', 'DAEMON' if holding else 'NORMAL'), executionTimeoutMs=timeout_ms)]
        if holding:
            nodes += [generated('DagNode', id='hold', dependencies=['effect'], commandType=enum('NodeCommand', 'SleepCommand'), command=generated('SleepCommand', durationMs=p['duration_ms']), lifecycle=enum('NodeLifecycle', 'NORMAL'), executionTimeoutMs=timeout_ms),
                      generated('DagNode', id='release', dependencies=['hold'], commandType=enum('NodeCommand', 'BarrierCommand'), command=generated('BarrierCommand'), lifecycle=enum('NodeLifecycle', 'BARRIER'), executionTimeoutMs=timeout_ms)]
        graph = generated('DagSpec', taskId='gateway-' + uuid.uuid4().hex, skipBatchPreCheck=False, nodes=nodes, requiredResources=[enum('ResourceId', resource)])
        return ExecuteTaskGoalT(source='vbot-command-server', inputType=enum('DagInput', 'DagSpec'), input=graph)

    def _rcp(self, action, p, deadline, cancel):
        from aorta.action.rcp.ExecuteTaskGoal import ExecuteTaskGoalT
        from aorta.action.rcp.ExecuteTaskResult import ExecuteTaskResultT
        from aorta.action.rcp.ExecuteTaskFeedbackData import ExecuteTaskFeedbackDataT
        codec = self.sdk.FlatbuffersActionCodec(goal=ExecuteTaskGoalT, result=ExecuteTaskResultT, feedback=ExecuteTaskFeedbackDataT)
        goal = self._goal(action, p, max(1, int((deadline - time.monotonic()) * 1000)))
        with self.node.create_action_client('/rcp/execute_task', codec, options=self.sdk.ActionClientOptions(control_timeout_ms=3000, info_timeout_ms=3000)) as client:
            info = client.info()
            if info is None or not info.supports_cancel:
                raise RuntimeError('Cancellable RCP provider required')
            payload = codec.serialize(goal)
            if cancel.is_set():
                raise Cancelled('Cancelled before RCP submission')
            if time.monotonic() >= deadline:
                raise TimeoutError('Deadline before RCP submission')
            goal_id = uuid.uuid4().hex
            with self.condition:
                self.active[goal_id] = dict(goal_id=goal_id, action=action, stage='submitting')
            complete, handle = False, None
            try:
                if cancel.is_set():
                    raise Cancelled('Cancelled before RCP submission')
                if time.monotonic() >= deadline:
                    raise TimeoutError('Deadline before RCP submission')
                try:
                    handle = client.send_goal_with_id(goal_id, payload)
                except Exception as exc:
                    raise UnknownOutcome('RCP admission unknown: ' + goal_id + ': ' + str(exc)) from exc
                cancelled = False
                while True:
                    if cancel.is_set() and not cancelled:
                        reply = handle.cancel()
                        cancelled = True
                        LOG.info('Cancel goal=%s accepted=%s', goal_id, reply.accepted)
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError('RCP result deadline expired')
                    try:
                        result = handle.wait_result(timeout=min(.2, remaining))
                        complete = True
                        break
                    except self.sdk.TimeoutError:
                        pass
                data = ExecuteTaskResultT.InitFromPackedBuf(result.result, 0) if result.result else None
                if result.status == self.sdk.ActionStatus.CANCELED:
                    raise Cancelled('RCP goal cancelled: ' + goal_id)
                if result.status != self.sdk.ActionStatus.SUCCEEDED or data is None or data.errorCategory != 0:
                    raise RuntimeError('RCP goal failed: ' + goal_id + ': ' + text(result.message))
                return dict(goal_id=goal_id, status=result.status.name, duration_ms=data.durationMs)
            except Exception:
                if handle is not None and not complete:
                    try:
                        handle.cancel()
                        terminal = handle.wait_result(timeout=3)
                        LOG.info('Cleanup goal=%s terminal=%s', goal_id, terminal.status.name)
                    except Exception as cleanup:
                        raise UnknownOutcome('RCP cleanup unknown: ' + goal_id + ': ' + str(cleanup)) from cleanup
                raise
            finally:
                with self.condition:
                    self.active.pop(goal_id, None)

    def run(self, node, deadline, cancel):
        if cancel.is_set():
            raise Cancelled('Cancelled before execution')
        action, p = node['action'], node['params']
        if action == 'sleep':
            duration = p['duration_ms'] / 1000
            remaining = deadline - time.monotonic()
            if cancel.wait(max(0, min(duration, remaining))):
                raise Cancelled('Wait cancelled')
            if duration > remaining:
                raise TimeoutError('Wait deadline exceeded')
            return {'waited_ms': p['duration_ms']}
        if action == 'wake':
            return self.wake(deadline)
        self._state()
        if action in ('stand', 'lie_down', 'safe_stop'):
            # A submitted direct operation is observed to its bounded terminal
            # state even after cancellation; later task nodes are then skipped.
            return self._posture(action, deadline, cancel)
        return self._rcp(action, p, deadline, cancel)

    def close(self):
        self.stack.close()
