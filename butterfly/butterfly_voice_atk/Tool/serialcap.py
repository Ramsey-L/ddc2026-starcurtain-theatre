#!/usr/bin/env python3
"""Capture the controller serial log; optionally send timed commands.

Usage:
  python -I Tool/serialcap.py COM1923 30            # capture 30 s
  python -I Tool/serialcap.py COM1923 30 6:r 15:s   # send 'r' at t=6s, 's' at 15s

Output is echoed to stdout (and mirrored to a temp file).
"""
import sys
import time
import serial


def main():
    port = sys.argv[1]
    secs = float(sys.argv[2])
    schedule = []
    for c in sys.argv[3:]:
        t, s = c.split(":", 1)
        schedule.append((float(t), s))

    ser = serial.Serial()
    ser.port = port
    ser.baudrate = 115200
    ser.timeout = 0.1
    # Keep DTR/RTS deasserted at open: the CH343 auto-reset circuit
    # otherwise reboots the controller on every connect.
    ser.dtr = False
    ser.rts = False
    ser.open()
    start = time.time()
    sent = 0
    try:
        while time.time() - start < secs:
            now = time.time() - start
            while sent < len(schedule) and now >= schedule[sent][0]:
                ser.write((schedule[sent][1] + "\n").encode())
                print(">>> [sent %r]" % schedule[sent][1])
                sent += 1
            data = ser.read(8192)
            if data:
                sys.stdout.write(data.decode("utf-8", "replace"))
                sys.stdout.flush()
    finally:
        ser.close()


if __name__ == "__main__":
    main()
