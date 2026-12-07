#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""板端帧源：把 20 字节控制帧以 TCP 流发出，供电脑中继转发到 BLE。

这是最终版 butterfly_ble_bluez.py 的「帧生成」部分，只把 BLE 发送换成 TCP。
USB 蓝牙适配器到货后换成板端 BlueZ 直发即可，make_frame() 完全一致。

协议（一条 TCP 连接，双向）：
    电脑 -> 板子   按行文本命令
        hold <ly> <秒>   油门 ly（000-200）持续指定秒数
        stop             立即停
        ping             回一行 pong
    板子 -> 电脑   20 字节定长帧流，20Hz，以 \\r\\n 结尾

用法：
    python3 butterfly_frame_server.py [--port 9000] [--hz 20]
"""

import argparse
import socket
import sys
import threading
import time

DEFAULT_PORT = 9000
DEFAULT_HZ = 20


def clamp(v, lo=0, hi=200):
    return max(lo, min(hi, int(v)))


def make_frame(lx=0, ly=0, rx=0, ry=0, a=0, b=0, c=0, d=0, e=0, f=0):
    """20 字节：LX(3) LY(3) RX(3) RY(3) A..D(4) E..F(2) + CRLF"""
    return ("%03d%03d%03d%03d%d%d%d%d%d%d\r\n"
            % (clamp(lx), clamp(ly), clamp(rx), clamp(ry),
               int(a), int(b), int(c), int(d), int(e), int(f))).encode("ascii")


class FrameState(object):
    def __init__(self):
        self._lock = threading.Lock()
        self._ly = 0
        self._until = 0.0

    def hold(self, ly, seconds):
        with self._lock:
            self._ly = clamp(ly)
            self._until = time.time() + float(seconds)

    def stop(self):
        with self._lock:
            self._ly = 0
            self._until = 0.0

    def current_ly(self):
        with self._lock:
            if self._until and time.time() >= self._until:
                self._ly = 0
                self._until = 0.0
            return self._ly


def log(msg):
    sys.stdout.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))
    sys.stdout.flush()


def sender_loop(conn, state, hz, stop_flag):
    period = 1.0 / float(hz)
    next_t = time.time()
    n = 0
    while not stop_flag.is_set():
        try:
            conn.sendall(make_frame(ly=state.current_ly()))
            n += 1
        except OSError:
            break
        next_t += period
        delay = next_t - time.time()
        if delay > 0:
            time.sleep(delay)
        else:
            next_t = time.time()
    log("发送线程结束，共发 %d 帧" % n)


def handle_client(conn, addr, hz):
    log("电脑已接入 %s:%d" % addr)
    state = FrameState()
    stop_flag = threading.Event()
    tx = threading.Thread(target=sender_loop, args=(conn, state, hz, stop_flag))
    tx.daemon = True
    tx.start()

    buf = b""
    try:
        while True:
            data = conn.recv(4096)
            if not data:
                break
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                cmd = line.decode("utf-8", "replace").strip()
                if not cmd:
                    continue
                parts = cmd.split()
                op = parts[0].lower()
                if op == "hold" and len(parts) >= 3:
                    ly, secs = int(parts[1]), float(parts[2])
                    state.hold(ly, secs)
                    log("hold ly=%d %gs" % (clamp(ly), secs))
                elif op == "stop":
                    state.stop()
                    log("stop")
                elif op == "ping":
                    conn.sendall(b"pong\n")
                    log("ping")
                else:
                    log("未知命令: %s" % cmd)
    except OSError as exc:
        log("连接异常: %s" % exc)
    finally:
        stop_flag.set()
        time.sleep(0.1)
        state.stop()
        try:
            conn.close()
        except OSError:
            pass
        log("连接关闭")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--hz", type=int, default=DEFAULT_HZ)
    ap.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args()

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind((args.host, args.port))
    srv.listen(1)
    log("帧源已启动 %s:%d，%dHz，等待电脑接入" % (args.host, args.port, args.hz))

    try:
        while True:
            conn, addr = srv.accept()
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            handle_client(conn, addr, args.hz)
    except KeyboardInterrupt:
        log("收到中断，退出")
    finally:
        srv.close()


if __name__ == "__main__":
    main()
