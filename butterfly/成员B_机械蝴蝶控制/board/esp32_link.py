#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""S100P 板端：通过 USB 串口向 ESP32 下发命令并读取回包。

ESP32 的 CH340 插在板子 USB-A 口上，枚举为 /dev/ttyUSB0。

用法：
    python3 esp32_link.py ping
    python3 esp32_link.py ver
    python3 esp32_link.py status
    python3 esp32_link.py connect
    python3 esp32_link.py hold 150 5
    python3 esp32_link.py stop
    python3 esp32_link.py raw "SCAN"
    python3 esp32_link.py monitor 10
"""

import argparse
import sys
import time

import serial

DEFAULT_PORT = "/dev/ttyUSB0"
DEFAULT_BAUD = 115200


def open_port(port, baud):
    ser = serial.Serial(port, baud, timeout=0.2)
    # CH340 刚打开时会有残留字节，先空转清掉，否则第一条命令会被拼上乱码
    time.sleep(0.2)
    ser.reset_input_buffer()
    ser.reset_output_buffer()
    time.sleep(0.1)
    ser.reset_input_buffer()
    return ser


def send(ser, text):
    ser.write((text + "\n").encode("ascii"))
    ser.flush()


def read_lines(ser, seconds, quiet_filter=None):
    """读取 seconds 秒，返回收到的行列表。"""
    lines = []
    deadline = time.time() + seconds
    buf = b""
    while time.time() < deadline:
        chunk = ser.read(256)
        if not chunk:
            continue
        buf += chunk
        while b"\n" in buf:
            raw, buf = buf.split(b"\n", 1)
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            if quiet_filter and line.startswith(quiet_filter):
                continue
            lines.append(line)
    return lines

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action")
    ap.add_argument("args", nargs="*")
    ap.add_argument("--port", default=DEFAULT_PORT)
    ap.add_argument("--baud", type=int, default=DEFAULT_BAUD)
    ap.add_argument("--wait", type=float, default=None)
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="打印全部遥测行（默认只保留第一条）")
    args = ap.parse_args()

    act = args.action.lower()

    if act == "monitor":
        secs = float(args.args[0]) if args.args else 10.0
        ser = open_port(args.port, args.baud)
        print("监听 %s %d 秒 ..." % (args.port, secs))
        for line in read_lines(ser, secs):
            print(line)
        ser.close()
        return 0

    if act == "ping":
        cmd, wait = "PING", 2.0
    elif act == "ver":
        cmd, wait = "VER", 2.0
    elif act == "status":
        cmd, wait = "STATUS", 2.0
    elif act == "connect":
        mac = args.args[0] if args.args else "90:da:72:94:59:1a"
        cmd, wait = "CONNECT " + mac, 12.0
    elif act == "disconnect":
        cmd, wait = "DISCONNECT", 3.0
    elif act == "scan":
        secs = args.args[0] if args.args else "8"
        cmd, wait = "SCAN " + secs, float(secs) + 3.0
    elif act == "hold":
        ly = args.args[0] if args.args else "150"
        secs = args.args[1] if len(args.args) > 1 else "5"
        cmd, wait = "HOLD %s %s" % (ly, secs), float(secs) + 3.0
    elif act == "stop":
        cmd, wait = "STOP", 2.0
    elif act == "raw":
        cmd, wait = " ".join(args.args), 5.0
    else:
        print("未知动作: %s" % act, file=sys.stderr)
        return 2

    if args.wait is not None:
        wait = args.wait

    ser = open_port(args.port, args.baud)
    print(">>> %s" % cmd)
    send(ser, cmd)
    got = read_lines(ser, wait)
    if args.verbose:
        for line in got:
            print(line)
    else:
        # 默认隐藏 10Hz 遥测刷屏，只保留第一条做存活指示
        first_telem = None
        for line in got:
            if line.startswith("TELEM"):
                if first_telem is None:
                    first_telem = line
                continue
            print(line)
        if first_telem:
            n = sum(1 for l in got if l.startswith("TELEM"))
            print("%s  (共 %d 条遥测)" % (first_telem, n))
    ser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
