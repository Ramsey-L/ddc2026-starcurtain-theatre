#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""S100P 板端常驻服务：保持 ESP32 在线，并对外提供 TCP 控制接口。

启动后自动：
    1. 打开 /dev/ttyUSB0，等待 ESP32 应答 PING
    2. 发 CONNECT 连上蝴蝶，并确认遥测在流动
    3. 后台每 2 秒轮询一次 STATUS，维护遥测时间戳
    4. 接受 TCP 文本命令（127.0.0.1:9100）

TCP 命令（每行一条）：
    ping                 -> pong
    health               -> alive|stale <最近一条遥测>
    status               -> 返回 ESP32 STATUS 原始行
    telemetry            -> 返回最近一条遥测
    connect              -> 强制重连蝴蝶
    hold <ly> <秒>       -> 油门
    stop                 -> 归零
    <其它>               -> 原样转给 ESP32

用法：
    python3 esp32_service.py [--port 9100] [--dev /dev/ttyUSB0]
"""

import argparse
import glob
import os
import socket
import sys
import threading
import time

import serial

DEFAULT_PORT = 9100
DEFAULT_DEV = "auto"
DEFAULT_BAUD = 115200
MAC = "90:da:72:94:59:1a"

_lock = threading.Lock()
_ser = None
_dev = DEFAULT_DEV
_baud = DEFAULT_BAUD
_last_telem = ""
_last_telem_ts = 0.0
_connected = False


def log(msg):
    sys.stdout.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))
    sys.stdout.flush()


def open_port(dev, baud):
    ser = serial.Serial(dev, baud, timeout=0.2)
    # CH340 刚打开时会有残留字节，先空转清掉，否则第一条命令会被拼上乱码
    time.sleep(0.2)
    ser.reset_input_buffer()
    ser.reset_output_buffer()
    time.sleep(0.1)
    ser.reset_input_buffer()
    return ser


def _consume(lines):
    """从读到的行里更新全局状态。"""
    global _last_telem, _last_telem_ts, _connected
    for line in lines:
        if line.startswith("TELEM"):
            _last_telem = line[6:].strip()
            _last_telem_ts = time.time()
        elif line.startswith("STAT"):
            _connected = "connected=1" in line


def _try_open(dev, baud):
    """打开一个串口并发 PING 握手，能收到 pong 才算可用。"""
    try:
        ser = serial.Serial(dev, baud, timeout=0.2)
    except Exception:
        return None
    try:
        time.sleep(0.2)
        ser.reset_input_buffer()
        ser.reset_output_buffer()
        time.sleep(0.1)
        ser.reset_input_buffer()
        ser.write(b"PING\n")
        ser.flush()
        deadline = time.time() + 2.0
        buf = b""
        while time.time() < deadline:
            chunk = ser.read(256)
            if chunk:
                buf += chunk
                if b"pong" in buf.lower():
                    return ser
        ser.close()
    except Exception:
        try:
            ser.close()
        except Exception:
            pass
    return None


def _candidates(prefer=None):
    """列出待探测的串口，先给首选，再按平台枚举。"""
    cands = []
    if prefer:
        cands.append(prefer)
    if os.name == "nt":
        # Windows 下 CH340 的 COM 号会变，不能写死。逐个枚举再靠 PING 认人。
        found = []
        try:
            from serial.tools import list_ports
            found = [item.device for item in list_ports.comports()]
        except Exception:
            found = []
        cands.extend(found)
        if not found:
            # 枚举不到任何串口时才退回猜号，否则会把 COM1..20 全探一遍，白等十几秒。
            cands.extend("COM%d" % i for i in range(1, 21))
    else:
        for pat in ("/dev/ttyUSB*", "/dev/ttyACM*"):
            cands.extend(sorted(glob.glob(pat)))
    return cands


def open_any(baud, prefer=None):
    """按顺序找一个能应答 PING 的串口，返回 (设备名, 串口对象)。

    ESP32 的 CH340 会重新枚举：插拔一次、或者 USB 控制器复位一次，
    /dev/ttyUSB0 就变成 ttyUSB1。写死设备名在现场会直接失联，
    所以每次打开都重新探测，认人（能应答 PING）不认名字。
    """
    seen = set()
    for dev in _candidates(prefer):
        if dev in seen:
            continue
        seen.add(dev)
        ser = _try_open(dev, baud)
        if ser is not None:
            return dev, ser
    return None, None


def _reopen_locked():
    """重开串口。调用方必须已持有 _lock，否则会死锁。"""
    global _ser, _dev
    if _ser is not None:
        try:
            _ser.close()
        except Exception:
            pass
        _ser = None
    dev, ser = open_any(_baud, prefer=_dev)
    if ser is None:
        return False
    _dev = dev
    _ser = ser
    log("串口重新打开 %s" % dev)
    return True


def send(text, wait=1.0):
    """发一条命令到 ESP32，返回收到的所有行。"""
    with _lock:
        if _ser is None and not _reopen_locked():
            return []
        try:
            _ser.write((text + "\n").encode("ascii"))
            _ser.flush()
        except Exception as exc:
            # 串口设备重新枚举后，旧句柄写进去就是 EIO。这里重开一次再试。
            log("串口写入失败: %s，尝试重开" % exc)
            if not _reopen_locked():
                return []
            try:
                _ser.write((text + "\n").encode("ascii"))
                _ser.flush()
            except Exception as exc2:
                log("重开后再写仍失败: %s" % exc2)
                return []
        lines = []
        deadline = time.time() + wait
        buf = b""
        while time.time() < deadline:
            try:
                chunk = _ser.read(256)
            except Exception as exc:
                log("串口读取失败: %s，尝试重开" % exc)
                if not _reopen_locked():
                    break
                continue
            if not chunk:
                continue
            buf += chunk
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                line = raw.decode("utf-8", "replace").strip()
                if line:
                    lines.append(line)
        _consume(lines)
        return lines


def send_nowait(text):
    """只写不读，用于 20Hz 控制帧。"""
    with _lock:
        _ser.write((text + "\n").encode("ascii"))
        _ser.flush()


def telemetry_alive(seconds=6.0):
    """遥测是否在最近 seconds 秒内更新过。

    蝴蝶的 MicroPython 应用循环会挂死：协议栈仍在、能连上、能写帧，
    但既不发遥测也不执行动作。只有遥测在流动才说明链路真的活着。
    """
    return _last_telem_ts > 0 and (time.time() - _last_telem_ts) < seconds


def wait_esp32(tries=30):
    """等 ESP32 起来并应答 PING。"""
    for i in range(tries):
        try:
            r = send("PING", wait=0.6)
            if any("PONG" in l for l in r):
                log("ESP32 在线（第 %d 次尝试）" % (i + 1))
                return True
        except Exception as exc:
            log("PING 异常: %s" % exc)
        time.sleep(1.0)
    return False


def ensure_connected(force=False):
    """确保 ESP32 连上蝴蝶，且遥测真的在流动。"""
    global _connected
    if not force and telemetry_alive():
        log("蝴蝶在线（遥测流动中）")
        return True

    send("STATUS", wait=0.8)
    if _connected and telemetry_alive(6.0):
        log("蝴蝶在线（遥测流动中）")
        return True

    if _connected:
        log("已连接但遥测不动，断开重连")
        send("DISCONNECT", wait=1.0)
        time.sleep(1.0)
        _connected = False

    log("尝试连接蝴蝶 ...")
    # 这里故意不带 MAC。固件收到 "CONNECT <地址>" 时是把字符串拼成
    # BLEAddress 去连，类型按 public 处理；而带地址失败、先扫后连成功，
    # 说明蝴蝶的地址类型不是 public，只有扫描拿到的地址对象才带着正确类型。
    # 代价是每次多花 10 秒扫描，但 10 秒换一个必然连上，值。
    r = send("CONNECT", wait=20.0)
    # CONNECT 成功的标志是固件回 "OK 已连接，开始 20Hz 发送"，
    # 这行不是 STAT 前缀，所以要单独认。
    if any("已连接" in l for l in r):
        _connected = True
    if not _connected:
        log("蝴蝶连接失败")
        return False

    # 连上后等遥测，6 秒内没包就判定应用层已挂
    deadline = time.time() + 6.0
    while time.time() < deadline:
        if telemetry_alive(2.5):
            log("蝴蝶连接成功，遥测流动")
            return True
        time.sleep(1.0)
    log("蝴蝶已连接但遥测无响应：需给蝴蝶断电重开")
    return False


def poll_loop():
    """每 2 秒发一次 STATUS，维持遥测时间戳，同时发现断链。"""
    while True:
        time.sleep(2.0)
        try:
            send("STATUS", wait=0.8)
        except Exception as exc:
            log("轮询异常: %s" % exc)
            time.sleep(1.0)


def watchdog_loop():
    """每 30 秒检查遥测，断了就重连。

    蝴蝶的 MicroPython 应用循环挂死后只能靠给蝴蝶断电重开恢复。
    这里保持重试，断电重开后服务会自动接上，不需要人工干预。
    """
    time.sleep(20.0)
    while True:
        try:
            if not telemetry_alive(20.0):
                log("遥测中断，尝试自动重连")
                ensure_connected(force=True)
        except Exception as exc:
            log("看门狗异常: %s" % exc)
        time.sleep(30.0)


def handle_client(conn, addr):
    log("客户端接入 %s:%d" % addr)
    buf = b""
    try:
        while True:
            data = conn.recv(4096)
            if not data:
                break
            buf += data
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                cmd = raw.decode("utf-8", "replace").strip()
                if not cmd:
                    continue
                op = cmd.split()[0].lower()
                if op == "ping":
                    conn.sendall(b"pong\n")
                    continue
                if op == "health":
                    msg = "alive " if telemetry_alive() else "stale "
                    conn.sendall((msg + (_last_telem or "-") + "\n").encode("utf-8"))
                    continue
                if op == "telemetry":
                    conn.sendall(((_last_telem or "-") + "\n").encode("utf-8"))
                    continue
                if op == "connect":
                    # 默认非破坏性：链路好就直接回 OK，不动它。
                    # 强制断开重连要走 reconnect，因为断开重连期间遥测必然中断，
                    # 不能当成随手可用的操作。
                    ok = ensure_connected(force=False)
                    conn.sendall(b"OK\n" if ok else b"ERR\n")
                    continue
                if op == "reconnect":
                    ok = ensure_connected(force=True)
                    conn.sendall(b"OK\n" if ok else b"ERR\n")
                    continue
                if op == "status":
                    for line in send("STATUS", wait=0.8):
                        if line.startswith("STAT"):
                            conn.sendall((line + "\n").encode("utf-8"))
                    continue
                # 控制类命令是 20Hz 持续流的"改目标值"，不需要等回包：
                # 写完立刻回 OK，否则每条命令的等待会把动作序列的节拍拖垮。
                if op in ("ctrl", "hold", "stop", "raw"):
                    send_nowait(cmd.upper())
                    conn.sendall(b"OK\n")
                    continue
                out = send(cmd.upper(), wait=1.5)
                for line in out:
                    if line.startswith("TELEM"):
                        continue
                    conn.sendall((line + "\n").encode("utf-8"))
    except OSError as exc:
        log("客户端异常: %s" % exc)
    finally:
        try:
            conn.close()
        except OSError:
            pass
        log("客户端断开")


def main():
    global _ser, _dev, _baud
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--dev", default=DEFAULT_DEV,
                    help="首选串口。留空或写 auto 则自动探测 /dev/ttyUSB*")
    ap.add_argument("--baud", type=int, default=DEFAULT_BAUD)
    args = ap.parse_args()

    _baud = args.baud
    prefer = None if str(args.dev).lower() in ("", "auto", "none") else args.dev

    while True:
        dev, ser = open_any(args.baud, prefer=prefer)
        if ser is not None:
            _dev = dev
            _ser = ser
            log("串口已打开 %s" % dev)
            break
        log("没有能应答的串口，3 秒后重试")
        time.sleep(3.0)

    if not wait_esp32():
        log("ESP32 无应答，仍继续启动服务")

    ensure_connected()

    t = threading.Thread(target=poll_loop)
    t.daemon = True
    t.start()

    w = threading.Thread(target=watchdog_loop)
    w.daemon = True
    w.start()

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", args.port))
    srv.listen(4)
    log("控制接口已启动 127.0.0.1:%d" % args.port)

    try:
        while True:
            conn, addr = srv.accept()
            th = threading.Thread(target=handle_client, args=(conn, addr))
            th.daemon = True
            th.start()
    except KeyboardInterrupt:
        log("收到中断，退出")
    finally:
        srv.close()
        if _ser:
            _ser.close()


if __name__ == "__main__":
    main()
