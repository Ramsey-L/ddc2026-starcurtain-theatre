#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""转向标定：手里握住蝴蝶，给油扇翅，分别打左满/中位/右满，靠手感判断偏转方向。

用法（板端）：
    python3 /root/butterfly/steer_calib.py            # 默认测 LX
    python3 /root/butterfly/steer_calib.py rx         # 测 RX
    python3 /root/butterfly/steer_calib.py ry         # 测 RY

流程（全程 ly=120 保持扇翅，力度不大，手握安全）：
    中位 100   4 秒   基准感受
    LX=0       6 秒   一端
    中位 100   4 秒   回正
    LX=200     6 秒   另一端
    停止

每段开始会打印醒目提示和板端时间，方便对照观察结果。
"""

import socket
import sys
import time

ESP32_PORT = 9100
LY = 120
NEUTRAL = 100


def call(cmd, wait=2.0):
    """给 esp32_service 发一条命令，读一行回包。"""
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


def health():
    return call("health", 3.0)


def banner(msg):
    line = "=" * 52
    print("\n%s\n  %s\n  %s\n%s" % (line, msg, time.strftime("%H:%M:%S"), line))
    sys.stdout.flush()


def seg(label, axis_value, secs):
    lx = rx = ry = NEUTRAL
    if axis_value is not None:
        axis, val = axis_value
        if axis == "lx":
            lx = val
        elif axis == "rx":
            rx = val
        else:
            ry = val
    cmd = "CTRL %d %d %d %d %d" % (lx, LY, rx, ry, int(secs))
    banner("%s   lx=%d ly=%d rx=%d ry=%d   持续 %d 秒" % (label, lx, LY, rx, ry, secs))
    call(cmd)
    t0 = time.time()
    while time.time() - t0 < secs:
        time.sleep(0.3)
    print("  --- %s 结束 ---" % label)
    sys.stdout.flush()


def main():
    axis = (sys.argv[1] if len(sys.argv) > 1 else "lx").lower()
    if axis not in ("lx", "rx", "ry"):
        print("参数只能是 lx / rx / ry")
        return 2

    h = health()
    print("链路：%s" % h)
    if not h.startswith("alive"):
        print("遥测没在走，先别测。检查 ESP32 串口和蝴蝶电池。")
        return 3

    print("\n准备好握住蝴蝶机身（别捏翅膀），按 Ctrl+C 可随时中止。")
    print("5 秒后开始……")
    for i in (5, 4, 3, 2, 1):
        print("  %d" % i, end="", flush=True)
        time.sleep(1)
    print()

    try:
        seg("A 基准 中位", None, 4)
        seg("B 一端 = 0", (axis, 0), 6)
        seg("C 回正 中位", None, 4)
        seg("D 另一端 = 200", (axis, 200), 6)
        seg("E 停", ("lx", 0), 1)
    except KeyboardInterrupt:
        print("\n已中止")
    finally:
        call("STOP")
        print("\n已发 STOP，电机停转。")
        print("请回答：B 段（%s=0）机身往哪边扭？D 段（%s=200）往哪边扭？" % (axis, axis))
    return 0


if __name__ == "__main__":
    sys.exit(main())
