#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""转向目视标定：看左右翅膀的上下幅度是否不对称。

转向靠两侧翅膀差动实现，所以真正管转向的轴打满时，
应该看到一侧翅膀抬得高、另一侧低。这比手上的力矩感可靠。

用法（板端）：
    python3 /root/butterfly/steer_visual.py rx
    python3 /root/butterfly/steer_visual.py lx

每段 6 秒，两端各两轮，中间回中位 2 秒做对照。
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


def banner(title, sub):
    print("\n" + "#" * 54)
    print("#  %s" % title)
    print("#  %s   %s" % (sub, time.strftime("%H:%M:%S")))
    print("#" * 54)
    sys.stdout.flush()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("axis", nargs="?", default="rx")
    ap.add_argument("--ly", type=int, default=140)
    ap.add_argument("--secs", type=float, default=6.0)
    ap.add_argument("--cycles", type=int, default=2)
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

    print("\n握住机身侧对视线，让两只翅膀都能看清。油门 %d。" % args.ly)
    print("看的是：左右翅抬起的最高点是否一样高。")
    print("5 秒后开始……")
    for i in (5, 4, 3, 2, 1):
        print("  %d" % i, end="", flush=True)
        time.sleep(1)
    print()

    try:
        for c in range(1, args.cycles + 1):
            banner("第 %d 轮 甲：%s = 0" % (c, axis.upper()),
                   "看两侧翅膀幅度是否对称")
            call(frame(axis, 0, args.ly))
            time.sleep(args.secs)

            banner("第 %d 轮 回中位 %s = 100" % (c, axis.upper()),
                   "对照：此时应基本对称")
            call(frame(axis, NEUTRAL, args.ly))
            time.sleep(2.0)

            banner("第 %d 轮 乙：%s = 200" % (c, axis.upper()),
                   "看两侧翅膀幅度是否对称")
            call(frame(axis, 200, args.ly))
            time.sleep(args.secs)

            banner("第 %d 轮 回中位 %s = 100" % (c, axis.upper()),
                   "对照：此时应基本对称")
            call(frame(axis, NEUTRAL, args.ly))
            time.sleep(2.0)
    except KeyboardInterrupt:
        print("\n已中止")
    finally:
        call("STOP")
        print("\n已发 STOP。")
        print("请回答：甲（%s=0）和乙（%s=200）两段，左右翅抬起的高度有差别吗？"
              % (axis.upper(), axis.upper()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
