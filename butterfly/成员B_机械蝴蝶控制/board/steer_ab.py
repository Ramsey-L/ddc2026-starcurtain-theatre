#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""转向 A/B 交替标定：两端快速来回切，靠对比感受偏转方向。

单端保持时，机身自身的扇翅颤动会盖过偏转，手感不明显。
改成每 3 秒在两端之间切换、来回 3 轮，拽的方向就突出了。

用法（板端）：
    python3 /root/butterfly/steer_ab.py lx
    python3 /root/butterfly/steer_ab.py rx
    python3 /root/butterfly/steer_ab.py ry

参数：--ly 油门，默认 150；--secs 每段秒数，默认 3；--cycles 轮数，默认 3。
"""

import argparse
import socket
import sys
import time

ESP32_PORT = 9100
NEUTRAL = 100


def call(cmd, wait=2.0):
    s = socket.socket()
    s.settimeout(wait)
    try:
        s.connect(("127.0.0.1", ESP32_PORT))
        s.sendall((cmd + "\n").encode())
        try:
            return s.recv(4096).decode("utf-8", "replace").strip()
        except socket.timeout:
            return ""
    finally:
        s.close()


def frame(axis, value, ly):
    lx = rx = ry = NEUTRAL
    if axis == "lx":
        lx = value
    elif axis == "rx":
        rx = value
    elif axis == "ry":
        ry = value
    return "CTRL %d %d %d %d 0" % (lx, ly, rx, ry)


def banner(msg):
    line = "=" * 52
    print("\n%s\n  %s\n  %s\n%s" % (line, msg, time.strftime("%H:%M:%S"), line))
    sys.stdout.flush()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("axis", nargs="?", default="lx")
    ap.add_argument("--ly", type=int, default=150)
    ap.add_argument("--secs", type=float, default=3.0)
    ap.add_argument("--cycles", type=int, default=3)
    args = ap.parse_args()

    axis = args.axis.lower()
    if axis not in ("lx", "rx", "ry"):
        print("轴只能是 lx / rx / ry")
        return 2

    h = call("health", 3.0)
    print("链路：%s" % h)
    if not h.startswith("alive"):
        print("遥测没在走，先别测。")
        return 3

    print("\n握住机身，别捏翅膀。油门 %d，每段 %.0f 秒，来回 %d 轮。"
          % (args.ly, args.secs, args.cycles))
    print("重点不是看它往哪边歪，而是感受每次切换时手上被拽的方向。")
    print("5 秒后开始……")
    for i in (5, 4, 3, 2, 1):
        print("  %d" % i, end="", flush=True)
        time.sleep(1)
    print()

    try:
        for c in range(1, args.cycles + 1):
            banner("第 %d 轮  %s=0    （一端）" % (c, axis.upper()))
            call(frame(axis, 0, args.ly))
            time.sleep(args.secs)

            banner("第 %d 轮  %s=100  中位" % (c, axis.upper()))
            call(frame(axis, NEUTRAL, args.ly))
            time.sleep(1.0)

            banner("第 %d 轮  %s=200   （另一端）" % (c, axis.upper()))
            call(frame(axis, 200, args.ly))
            time.sleep(args.secs)

            banner("第 %d 轮  %s=100  中位" % (c, axis.upper()))
            call(frame(axis, NEUTRAL, args.ly))
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("\n已中止")
    finally:
        call("STOP")
        print("\n已发 STOP。")
        print("请回答：%s=0 和 %s=200 两段，机身被拽的方向一样还是相反？"
              % (axis.upper(), axis.upper()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
