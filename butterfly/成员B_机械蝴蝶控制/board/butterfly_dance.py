#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""动作序列与状态机。

在 esp32_service 之上叠加一层：状态机 + 动作序列执行器 + TCP 控制口。
esp32_service 负责"链路活着"，本模块负责"演什么"。

状态机:
    IDLE     未连接或已归零，可接受新序列
    READY    链路已连通，等待开始指令
    DANCING  正在执行动作序列
    FAULT    遥测超时或写入异常，需要重连

用法:
    python3 butterfly_dance.py --port 9200
    python3 butterfly_dance.py --seq demo --once
"""

import argparse
import json
import os
import socket
import sys
import threading
import time

SERVICE_HOST = "127.0.0.1"
SERVICE_PORT = 9100

# 状态
IDLE = "IDLE"
READY = "READY"
DANCING = "DANCING"
FAULT = "FAULT"

# 遥测超时阈值（秒）
TELEM_TIMEOUT = 6.0
# 每条控制指令的有效期（秒）。动作序列会持续刷新，
# 一旦刷新中断，ESP32 到期自动把四个轴归零。
CTRL_TTL = 3
# 摇杆中位。协议取值范围 000—200，中位是 100，不是 0。
# 0 是满偏转：把未指定的轴留成 0，等于每一帧都在打满舵。
NEUTRAL = 100
# 状态机轮询周期
TICK = 0.1


def log(msg):
    sys.stdout.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))
    sys.stdout.flush()


# ---------------------------------------------------------------- 链路客户端
class Link:
    """与 esp32_service 的 TCP 接口通信。

    保持一条长连接：动作序列每 60—80 毫秒就要发一帧，
    每次重建 TCP 会显著拖慢节拍。
    """

    def __init__(self, host=SERVICE_HOST, port=SERVICE_PORT, timeout=8.0):
        self.host = host
        self.port = port
        self.timeout = timeout
        self._lock = threading.Lock()
        self._sock = None
        self._buf = b""
        self._last = ""
        # 上一条命令是否超时未收到回包。超时的应答会晚到并留在 socket 里，
        # 下一条命令必须先把这些残留丢掉，否则会把别人的应答当自己的。
        self._dirty = False

    # ---------- 连接管理 ----------
    def _connect(self, wait):
        if self._sock is not None:
            return True
        try:
            self._sock = socket.create_connection((self.host, self.port), timeout=wait)
            self._sock.settimeout(wait)
            self._buf = b""
            self._dirty = False
            return True
        except OSError:
            self._sock = None
            return False

    def _drop(self):
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock = None
        self._buf = b""
        self._dirty = False

    def _drain(self):
        """丢掉 socket 里所有还没读走的数据。

        上一条命令超时后，它的回包可能晚到，会串到下一条命令上：
        health 读到的是 connect 的残留回包，对不上就永远判 stale。
        """
        self._buf = b""
        try:
            self._sock.settimeout(0.05)
            while True:
                chunk = self._sock.recv(4096)
                if not chunk:
                    break
        except (socket.timeout, OSError):
            pass

    # ---------- 收发 ----------
    def cmd(self, text, wait=None):
        """发一条命令，返回收到的行列表。"""
        wait = self.timeout if wait is None else wait
        with self._lock:
            if not self._connect(wait):
                return ["ERR 服务不可达"]
            try:
                # 只有上一条命令超时过才清理。超时的回包会晚到并留在 socket 里，
                # 不丢掉就会被下一条命令当成自己的应答。平时不做，免得每条
                # 命令都白等 50 毫秒，把 20Hz 的控制节拍拖垮。
                if self._dirty:
                    self._drain()
                    self._dirty = False
                self._sock.settimeout(wait)
                self._sock.sendall((text + "\n").encode("utf-8"))
                deadline = time.time() + wait
                while time.time() < deadline:
                    # 服务端一条命令回一行，收到换行即可返回
                    if b"\n" in self._buf:
                        line, self._buf = self._buf.split(b"\n", 1)
                        out = [line.decode("utf-8", "replace")]
                        # STATUS 等命令可能多行，把已到达的余量一并取走
                        while b"\n" in self._buf:
                            more, self._buf = self._buf.split(b"\n", 1)
                            out.append(more.decode("utf-8", "replace"))
                        return [l for l in out if l.strip()]
                    try:
                        chunk = self._sock.recv(4096)
                    except socket.timeout:
                        break
                    except OSError:
                        self._drop()
                        return ["ERR 连接中断"]
                    if not chunk:
                        self._drop()
                        return ["ERR 连接已关闭"]
                    self._buf += chunk
                # 一条应答都没收到：命令可能还在路上，回包随时会到，
                # 标脏让下一条命令先把这些残留清掉。
                self._dirty = True
                return []
            except OSError as exc:
                self._drop()
                return ["ERR %s" % exc]

    def health(self):
        """返回 (alive, 遥测文本)。"""
        for line in self.cmd("health", wait=3.0):
            if line.startswith("alive"):
                return True, line[5:].strip()
            if line.startswith("stale"):
                return False, line[5:].strip()
        return False, ""

    def alive_within(self, seconds=10.0, step=1.0):
        """给链路一段恢复时间再判定死活。

        蝴蝶的 MicroPython 应用循环会偶发停发遥测，随后由 esp32_service
        的看门狗重连恢复。单次 health 读到 stale 就中断整段表演太脆。
        """
        end = time.time() + seconds
        while True:
            alive, telem = self.health()
            if alive:
                return True, telem
            left = end - time.time()
            if left <= 0:
                return False, telem
            _sleep(min(step, left))

    def ensure(self):
        for line in self.cmd("connect", wait=25.0):
            if line.startswith("OK"):
                return True
        return False

    def ctrl(self, lx, ly, rx, ry, secs=CTRL_TTL):
        # 一律带有效期：动作序列进程若中途崩溃，ESP32 到期自动归零，
        # 不会出现蝴蝶一直扇翅停不下来的情况。
        text = "CTRL %d %d %d %d" % (lx, ly, rx, ry)
        if secs:
            text += " %d" % secs
        self._last = "CTRL"
        out = self.cmd(text, wait=1.5)
        # 链路一断就立刻抛，不能让爬升的每一步都干等超时
        if out and out[0].startswith("ERR"):
            raise LinkDown(out[0])
        return out

    def stop(self):
        # 序列末尾动作可能已经归零，连发两次 STOP 没有意义
        if self._last == "stop":
            return []
        self._last = "stop"
        return self.cmd("stop", wait=3.0)


# ---------------------------------------------------------------- 动作原语
class Aborted(Exception):
    """序列被 abort 打断。"""


class LinkDown(Exception):
    """控制命令发不出去，链路已断。"""


# 中止标志放在模块级：动作原语里的 sleep 必须能被立刻打断，
# 否则 abort 要等当前这一步（可能好几秒）走完才生效。
_ABORT = threading.Event()


def _sleep(seconds):
    """可中断睡眠，被 abort 时立刻抛 Aborted。"""
    end = time.time() + seconds
    while True:
        if _ABORT.is_set():
            raise Aborted()
        left = end - time.time()
        if left <= 0:
            return
        time.sleep(min(0.05, left))


def _ramp(link, target_ly, seconds, lx=NEUTRAL, rx=NEUTRAL, ry=NEUTRAL, steps=12):
    """油门从 0 线性爬到目标值。"""
    step_time = float(seconds) / steps
    for k in range(1, steps + 1):
        ly = int(round(target_ly * k / float(steps)))
        link.ctrl(lx, ly, rx, ry)
        _sleep(step_time)


def _dwell(link, seconds, lx, ly, rx=NEUTRAL, ry=NEUTRAL):
    """保持某个四轴姿态一段时间，期间按有效期一半的节奏刷新。"""
    end = time.time() + seconds
    while True:
        link.ctrl(lx, ly, rx, ry)
        left = end - time.time()
        if left <= 0:
            return
        _sleep(min(left, CTRL_TTL / 2.0))


def _hold(link, ly, seconds, lx=NEUTRAL, rx=NEUTRAL, ry=NEUTRAL):
    """保持一个姿态。有效期只有几秒，所以要保持期间反复刷新。"""
    end = time.time() + seconds
    while True:
        link.ctrl(lx, ly, rx, ry)
        left = end - time.time()
        if left <= 0:
            return
        _sleep(min(left, CTRL_TTL / 2.0))


def _brake(link, from_ly, seconds=1.0):
    """把油门从当前值平滑收到 0。"""
    steps = 8
    for k in range(steps, -1, -1):
        link.ctrl(NEUTRAL, int(round(from_ly * k / float(steps))), NEUTRAL, NEUTRAL)
        _sleep(seconds / (steps + 1))


# ---------------------------------------------------------------- 动作序列
def seq_takeoff(link, p):
    """起飞：油门爬到巡航值并保持。"""
    ly = int(p.get("ly", 150))
    _ramp(link, ly, 0.8)
    _hold(link, ly, float(p.get("secs", 4.0)))
    _brake(link, ly)


def seq_flap(link, p):
    """定油门扇翅。"""
    ly = int(p.get("ly", 150))
    _ramp(link, ly, 0.6)
    _hold(link, ly, float(p.get("secs", 4.0)))
    _brake(link, ly)


def seq_pulse(link, p):
    """脉冲：高低油门交替，做起伏感。"""
    hi = int(p.get("hi", 180))
    lo = int(p.get("lo", 110))
    cycles = int(p.get("cycles", 4))
    each = float(p.get("each", 0.6))
    _ramp(link, lo, 0.6)
    for _ in range(cycles):
        _hold(link, hi, each)
        _hold(link, lo, each)
    _brake(link, lo)


def seq_turn(link, p):
    """转向：先起转，再压偏，最后回中。"""
    ly = int(p.get("ly", 150))
    direction = str(p.get("direction", "left")).lower()
    amount = int(p.get("amount", 60))
    secs = float(p.get("secs", 2.0))
    # LX 小于 100 与大于 100 分别对应左右，具体方向由标定确定
    lx = max(0, NEUTRAL - amount) if direction == "left" else min(200, NEUTRAL + amount)
    _ramp(link, ly, 0.8)
    _dwell(link, secs, lx, ly)
    _dwell(link, 0.5, NEUTRAL, ly)
    _brake(link, ly)


def seq_sway(link, p):
    """左右摆动：油门保持，LX 在两侧交替。"""
    ly = int(p.get("ly", 150))
    amount = int(p.get("amount", 50))
    cycles = int(p.get("cycles", 3))
    each = float(p.get("each", 1.0))
    _ramp(link, ly, 0.8)
    for _ in range(cycles):
        _dwell(link, each, max(0, NEUTRAL - amount), ly)
        _dwell(link, each, min(200, NEUTRAL + amount), ly)
    _dwell(link, 0.4, NEUTRAL, ly)
    _brake(link, ly)


def _smooth(u):
    """smoothstep。两头慢、中间快，比线性更像自然挥翅的加减速。"""
    if u <= 0.0:
        return 0.0
    if u >= 1.0:
        return 1.0
    return u * u * (3.0 - 2.0 * u)


def _sample_track(points, t):
    """在关键帧之间取 t 时刻的 (ly, rx)。"""
    if t <= points[0][0]:
        return points[0][1], points[0][2]
    if t >= points[-1][0]:
        return points[-1][1], points[-1][2]
    for k in range(len(points) - 1):
        t0, ly0, rx0 = points[k]
        t1, ly1, rx1 = points[k + 1]
        if t0 <= t <= t1:
            span = t1 - t0
            u = 0.0 if span <= 0 else (t - t0) / span
            s = _smooth(u)
            return ly0 + (ly1 - ly0) * s, rx0 + (rx1 - rx0) * s
    return points[-1][1], points[-1][2]


def seq_track(link, p):
    """按关键帧连续播放一段动作。

    takeoff / flap / pulse 这几种都是「保持某个油门若干秒」，步与步之间是跳变，
    飞起来是一顿一顿的。track 换成关键帧插值：给出若干 (时间, 油门, 转向)
    目标点，中间每一帧都算出来，20 Hz 连续下发，动作才是顺的。

    points 用 [[秒, 油门, 转向], ...]，时间从本步开始算，必须递增。
    """
    raw = p.get("points") or []
    if len(raw) < 2:
        raise ValueError("track 至少需要两个关键帧")

    points = []
    for item in raw:
        t = float(item[0])
        ly = min(200.0, max(0.0, float(item[1])))
        rx = min(200.0, max(0.0, float(item[2]))) if len(item) > 2 else float(NEUTRAL)
        points.append((t, ly, rx))
    for k in range(1, len(points)):
        if points[k][0] <= points[k - 1][0]:
            raise ValueError("track 关键帧时间必须递增")

    period = float(p.get("step", 0.05))
    total = points[-1][0]
    start = time.time()
    while True:
        elapsed = time.time() - start
        if elapsed >= total:
            break
        ly, rx = _sample_track(points, elapsed)
        link.ctrl(NEUTRAL, int(round(ly)), int(round(rx)), NEUTRAL)
        _sleep(period)
    # 停在末帧上再刷一次，避免最后一个周期刚好差一点没发出去
    link.ctrl(NEUTRAL, int(round(points[-1][1])), int(round(points[-1][2])), NEUTRAL)


def seq_stop(link, p):
    link.stop()


ACTIONS = {
    "takeoff": seq_takeoff,
    "flap": seq_flap,
    "pulse": seq_pulse,
    "turn": seq_turn,
    "sway": seq_sway,
    "track": seq_track,
    "stop": seq_stop,
}

# 预置序列
#
# demo / short 是最早的步进式序列，保留作对照，不删。
#
# 演出用的 entrance / duet / show 全部改成 track（关键帧插值）：
# 步进式序列每一步是「保持某个油门 N 秒」，步与步之间直接跳变，
# 飞起来是一顿一顿的。track 在关键帧之间做 smoothstep 插值、按 20 Hz 下发，
# 油门和转向都是连续变化的，看起来才像在飞而不是在按开关。
#
# 写 track 的三条约束：
#   1. 首尾都用 100（油门中位），这样单独调用时不会突然起跳、结束后能停翅。
#   2. 相邻关键帧的油门差除以时间，不要超过每秒 20，否则会被机械延迟吃掉。
#   3. 转向（第三列）要在油门 140 以上才有效果，低油门写转向等于没写。
#
# 转向方向尚未标定：第三列 126 / 76 只表示「偏一侧」，具体往左还是往右
# 现场还无法区分。方向定死之前，演出只依赖油门起伏，转向当点缀用。
SEQUENCES = {
    "demo": [
        {"name": "takeoff", "ly": 150, "secs": 4},
        {"name": "pulse", "hi": 180, "lo": 110, "cycles": 4, "each": 0.6},
        {"name": "flap", "ly": 130, "secs": 3},
        {"name": "pulse", "hi": 200, "lo": 140, "cycles": 3, "each": 0.5},
        {"name": "stop"},
    ],
    "short": [
        {"name": "flap", "ly": 150, "secs": 3},
        {"name": "stop"},
    ],
    # 出场：缓缓加油起飞，平飞一段，再缓缓收油落下。约 15 秒。
    "entrance": [
        {"name": "track", "points": [
            [0.0, 100, 100],
            [2.0, 140, 100],
            [4.0, 152, 100],
            [9.0, 158, 100],
            [12.5, 118, 100],
            [15.0, 100, 100],
        ]},
        {"name": "stop"},
    ],
    # 协同舞蹈：油门做两起两落，中间夹两次转向。约 28 秒。
    "duet": [
        {"name": "track", "points": [
            [0.0, 100, 100],
            [3.0, 148, 100],
            [8.0, 166, 100],
            [11.0, 150, 124],
            [14.0, 158, 100],
            [18.0, 146, 76],
            [21.0, 160, 100],
            [25.0, 122, 100],
            [28.0, 100, 100],
        ]},
        {"name": "stop"},
    ],
    # 整场：按表演脚本的五个阶段连成一段，约 96 秒。
    #   0—4    待机（不扇）
    #   4—14   启动，缓缓爬升
    #   14—32  蝴蝶出场，稳定在巡航高度
    #   32—78  协同舞蹈，油门起伏夹转向
    #   78—92  收尾，缓缓下降
    #   92—96  待机复位
    "show": [
        {"name": "track", "points": [
            [0.0, 100, 100],
            [4.0, 100, 100],
            [8.0, 148, 100],
            [14.0, 156, 100],
            [20.0, 168, 100],
            [26.0, 150, 100],
            [32.0, 160, 100],
            [38.0, 144, 126],
            [44.0, 162, 100],
            [50.0, 148, 76],
            [56.0, 166, 100],
            [62.0, 140, 100],
            [68.0, 158, 100],
            [74.0, 146, 100],
            [80.0, 118, 100],
            [86.0, 106, 100],
            [92.0, 100, 100],
            [96.0, 100, 100],
        ]},
        {"name": "stop"},
    ],
    # 盘旋：长时间平飞，油门小幅起伏，用来等机械狗和灯光走完自己的段落。
    "hover": [
        {"name": "track", "points": [
            [0.0, 100, 100],
            [3.0, 150, 100],
            [8.0, 160, 100],
            [13.0, 150, 100],
            [18.0, 162, 100],
            [23.0, 148, 100],
            [26.0, 120, 100],
            [28.0, 100, 100],
        ]},
        {"name": "stop"},
    ],
}


# ---------------------------------------------------------------- 状态机
class Machine:
    def __init__(self, link, sequences=None):
        self.link = link
        self.sequences = sequences or SEQUENCES
        self.state = IDLE
        self.seq_name = None
        self.step = 0
        self.total = 0
        self.last_error = ""
        self._lock = threading.Lock()
        self._run = None
        self._stop_flag = threading.Event()
        # 序列是否在跑。监护线程靠它避让，不能只看 state：
        # 序列线程刚起、还没把 state 改成 DANCING 时，监护线程会把
        # READY 写进去，状态就被抢掉了。
        self._busy = False

    # ---------- 状态迁移 ----------
    def _set(self, new, reason=""):
        if new == self.state:
            return
        log("状态 %s -> %s%s" % (self.state, new, ("（%s）" % reason) if reason else ""))
        self.state = new
        if new == FAULT and reason:
            self.last_error = reason

    def snapshot(self):
        return {
            "state": self.state,
            "seq": self.seq_name,
            "step": self.step,
            "total": self.total,
            "error": self.last_error,
        }

    # ---------- 序列执行 ----------
    def start(self, name):
        if name not in self.sequences:
            return False, "未知序列：%s" % name
        if self._busy:
            return False, "正在执行 %s" % self.seq_name
        self.seq_name = name
        self.step = 0
        self.total = len(self.sequences[name])
        self._stop_flag.clear()
        _ABORT.clear()
        # 先同步占位再起线程，避免监护线程在空档里改写状态
        self._busy = True
        self._set(DANCING, "序列开始")
        self._run = threading.Thread(target=self._run_seq, args=(name,))
        self._run.daemon = True
        self._run.start()
        return True, "开始序列 %s（%d 步）" % (name, self.total)

    def _run_seq(self, name):
        steps = self.sequences[name]
        try:
            for idx, step in enumerate(steps):
                if self._stop_flag.is_set():
                    log("序列被中止")
                    break
                self.step = idx + 1
                action = str(step.get("name", "")).lower()
                fn = ACTIONS.get(action)
                if fn is None:
                    raise ValueError("未知动作：%s" % action)
                log("步骤 %d/%d  %s" % (idx + 1, self.total, action))
                fn(self.link, step)
                # 每步之后确认链路还活着。遥测偶发停顿十几秒后能自行恢复，
                # 所以给一段宽限时间，真的等不回来才判故障。
                alive, telem = self.link.alive_within(12.0)
                if not alive:
                    raise RuntimeError("遥测超时，链路中断")
            self._set(READY, "序列结束")
        except Aborted:
            log("序列被中止")
            self._set(READY, "序列中止")
        except Exception as exc:  # noqa: BLE001
            log("序列异常：%s" % exc)
            try:
                self.link.stop()
            except Exception:  # noqa: BLE001
                pass
            self._set(FAULT, str(exc))
        finally:
            try:
                self.link.stop()
            except Exception:  # noqa: BLE001
                pass
            self.seq_name = None
            self.step = 0
            self._busy = False

    def abort(self):
        self._stop_flag.set()
        _ABORT.set()
        try:
            self.link.stop()
        except Exception:  # noqa: BLE001
            pass
        # 等序列线程真的退出再返回，否则操作员紧接着查状态会看到
        # 还是 DANCING，容易以为没停、重复按中止。
        end = time.time() + 2.0
        while self._busy and time.time() < end:
            time.sleep(0.02)
        return True, "已中止"

    # ---------- 监护 ----------
    def supervise(self):
        """后台线程：把链路状态映射到 IDLE / READY / FAULT。"""
        while True:
            try:
                if not self._busy:
                    alive, telem = self.link.health()
                    if alive:
                        if self.state in (IDLE, FAULT):
                            self._set(READY, "链路正常")
                    else:
                        # 只报状态，不自己重连。重连由 esp32_service 的看门狗负责：
                        # 它要断开重连才能救回挂死的蝴蝶应用循环，而断开重连期间
                        # 遥测必然中断。放在这里做，等于自己把好链路打断，
                        # 下一次 health 又读到 stale，再触发一次重连，无限自激。
                        if self.state != FAULT:
                            self._set(FAULT, "遥测超时")
            except Exception as exc:  # noqa: BLE001
                log("监护异常：%s" % exc)
            time.sleep(3.0)


# ---------------------------------------------------------------- TCP 控制口
def handle(conn, machine):
    try:
        f = conn.makefile("rwb")
        conn.settimeout(60.0)
        while True:
            line = f.readline()
            if not line:
                break
            cmd = line.decode("utf-8", "replace").strip()
            if not cmd:
                continue
            op = cmd.split()[0].lower()
            if op == "ping":
                reply = "pong"
            elif op == "state":
                reply = json.dumps(machine.snapshot(), ensure_ascii=False)
            elif op == "start":
                parts = cmd.split()
                name = parts[1] if len(parts) > 1 else "demo"
                ok, msg = machine.start(name)
                reply = ("OK " if ok else "ERR ") + msg
            elif op == "abort":
                ok, msg = machine.abort()
                reply = ("OK " if ok else "ERR ") + msg
            elif op == "list":
                reply = "SEQ " + " ".join(sorted(machine.sequences))
            elif op == "health":
                alive, telem = machine.link.health()
                reply = ("alive " if alive else "stale ") + (telem or "-")
            else:
                reply = "ERR 未知命令：%s" % op
            f.write((reply + "\n").encode("utf-8"))
            f.flush()
    except Exception as exc:  # noqa: BLE001
        log("连接异常：%s" % exc)
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001
            pass


def serve(machine, port):
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", port))
    srv.listen(4)
    log("动作控制接口已启动 127.0.0.1:%d" % port)
    while True:
        conn, _ = srv.accept()
        t = threading.Thread(target=handle, args=(conn, machine))
        t.daemon = True
        t.start()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9200)
    ap.add_argument("--service", type=int, default=SERVICE_PORT)
    ap.add_argument("--seq", default=None, help="启动后立即执行的序列名")
    ap.add_argument("--once", action="store_true", help="执行完序列后退出")
    args = ap.parse_args()

    link = Link(port=args.service)
    machine = Machine(link)

    # 这里不做主动连接。esp32_service 启动时已经连过，之后由它的看门狗
    # 负责恢复。dance 只读 health 判断死活，避免把本来正常的链路打断。
    alive, telem = link.health()
    log("链路状态：%s" % ("alive " + telem if alive else "stale"))

    t = threading.Thread(target=machine.supervise)
    t.daemon = True
    t.start()

    if args.seq:
        ok, msg = machine.start(args.seq)
        log(("OK " if ok else "ERR ") + msg)
        if args.once:
            time.sleep(1.0)
            while machine.state == DANCING:
                time.sleep(0.5)
            log("结束状态：%s" % machine.state)
            return 0 if machine.state != FAULT else 3

    serve(machine, args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
