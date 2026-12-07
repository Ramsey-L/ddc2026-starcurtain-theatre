#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
机械蝴蝶 BLE 控制器（RDK S100P 板端版本）

不依赖 bleak / pip，直接用 BlueZ 的 D-Bus 接口操作 hci0。
适配 bluez 5.64 + python3-dbus（Ubuntu 22.04 自带）。

用法：
    python3 butterfly_ble_bluez.py scan                 扫描并列出附近 BLE 设备
    python3 butterfly_ble_bluez.py test                 连接后依次试 停止/半油门/全油门
    python3 butterfly_ble_bluez.py hold --throttle 120  保持某个油门若干秒
    python3 butterfly_ble_bluez.py stop                 发停止帧
    python3 butterfly_ble_bluez.py key --name Kang_Butterfly   按键测试

协议（实测）：18 字符 ASCII + CRLF，共 20 字节
    LX LY RX RY 各 3 位（000-200），A B C D 各 1 位（0/1），E F 各 1 位
    左摇杆 Y = 油门：000 停 / 100 半油门 / 150-200 扑翼
    必须以 15-20Hz 连续发送，单帧无效
"""

import sys
import time
import argparse
import threading

import dbus
import dbus.mainloop.glib
from gi.repository import GLib

BLUEZ = "org.bluez"
ADAPTER_PATH = "/org/bluez/hci0"

# Nordic UART Service
NUS_SVC = "6e400001"
NUS_WRITE = "6e400002"   # 手机 -> 蝴蝶
NUS_NOTIFY = "6e400003"  # 蝴蝶 -> 手机

TARGET_NAME = "Kang_Butterfly"
SEND_HZ = 20


def log(msg):
    print("[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def clamp(v, lo=0, hi=200):
    return max(lo, min(hi, int(v)))


def make_frame(lx=0, ly=0, rx=0, ry=0, a=0, b=0, c=0, d=0, e=0, f=0):
    """18 字符 + CRLF = 20 字节"""
    s = "%03d%03d%03d%03d%d%d%d%d%d%d\r\n" % (
        clamp(lx), clamp(ly), clamp(rx), clamp(ry),
        1 if a else 0, 1 if b else 0, 1 if c else 0, 1 if d else 0,
        1 if e else 0, 1 if f else 0,
    )
    return s.encode("ascii")


def get_adapter(bus):
    """取第一个可用的蓝牙适配器，并确保上电"""
    om = dbus.Interface(bus.get_object(BLUEZ, "/"), "org.freedesktop.DBus.ObjectManager")
    objects = om.GetManagedObjects()
    for path, ifaces in objects.items():
        if "org.bluez.Adapter1" in ifaces:
            ad = dbus.Interface(bus.get_object(BLUEZ, path), "org.bluez.Adapter1")
            props = dbus.Interface(bus.get_object(BLUEZ, path), "org.freedesktop.DBus.Properties")
            if not bool(props.Get("org.bluez.Adapter1", "Powered")):
                log("适配器未上电，正在上电 ...")
                props.Set("org.bluez.Adapter1", "Powered", dbus.Boolean(True))
                time.sleep(1.5)
            return path, ad
    raise RuntimeError("找不到蓝牙适配器：系统里没有 hci0。"
                       "先确认 btusb 已加载且插了蓝牙模块（hciconfig -a 应有输出）")


def scan(ad, seconds=8):
    """扫描并打印发现的 BLE 设备"""
    found = {}
    om = dbus.Interface(ad.get_dbus_object(), "org.freedesktop.DBus.ObjectManager") \
        if hasattr(ad, "get_dbus_object") else None

    bus = dbus.SystemBus()
    om = dbus.Interface(bus.get_object(BLUEZ, "/"), "org.freedesktop.DBus.ObjectManager")

    def on_iface(_, ifaces):
        for path, props in ifaces.items():
            if "org.bluez.Device1" in props:
                p = props["org.bluez.Device1"]
                name = str(p.get("Name", p.get("Alias", "")))
                addr = str(p.get("Address", ""))
                rssi = p.get("RSSI", None)
                key = (addr, name)
                if key not in found:
                    found[key] = rssi
                    log("发现 %-22s %-18s RSSI=%s" % (addr, name, rssi))

    bus.add_signal_receiver(on_iface, dbus_interface="org.freedesktop.DBus.ObjectManager",
                            signal_name="InterfacesAdded")

    log("开始扫描 %d 秒 ..." % seconds)
    ad.StartDiscovery()
    try:
        time.sleep(seconds)
    finally:
        try:
            ad.StopDiscovery()
        except Exception:
            pass

    # 扫描结束后再整体列一遍（有些设备在扫描前就被缓存了）
    objects = om.GetManagedObjects()
    log("---- 当前系统已知设备 ----")
    n = 0
    for path, ifaces in objects.items():
        if "org.bluez.Device1" in ifaces:
            p = ifaces["org.bluez.Device1"]
            name = str(p.get("Name", p.get("Alias", "")))
            addr = str(p.get("Address", ""))
            conn = bool(p.get("Connected", False))
            log("  %-22s %-20s connected=%s" % (addr, name, conn))
            n += 1
    if n == 0:
        log("  （无）")
    return found


class Butterfly:
    def __init__(self, bus, dev_path):
        self.bus = bus
        self.dev_path = dev_path
        self.dev = dbus.Interface(bus.get_object(BLUEZ, dev_path), "org.bluez.Device1")
        self.props = dbus.Interface(bus.get_object(BLUEZ, dev_path),
                                    "org.freedesktop.DBus.Properties")
        self.write_char = None
        self.notify_char = None
        self.last_telemetry = None

    def connect(self, timeout=25):
        if not bool(self.props.Get("org.bluez.Device1", "Connected")):
            log("正在连接 %s ..." % self.dev_path)
            self.dev.Connect()
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if bool(self.props.Get("org.bluez.Device1", "ServicesResolved")):
                    break
            except Exception:
                pass
            time.sleep(0.3)
        else:
            log("警告：ServicesResolved 未置位，继续尝试枚举特征")
        self._resolve_chars()

    def _resolve_chars(self):
        om = dbus.Interface(self.bus.get_object(BLUEZ, "/"),
                            "org.freedesktop.DBus.ObjectManager")
        objects = om.GetManagedObjects()
        for path, ifaces in objects.items():
            if not path.startswith(self.dev_path):
                continue
            if "org.bluez.GattCharacteristic1" in ifaces:
                uuid = str(ifaces["org.bluez.GattCharacteristic1"]["UUID"]).lower()
                if uuid.startswith(NUS_WRITE):
                    self.write_char = dbus.Interface(
                        self.bus.get_object(BLUEZ, path),
                        "org.bluez.GattCharacteristic1")
                    self.write_path = path
                    log("找到写特征 %s" % path)
                elif uuid.startswith(NUS_NOTIFY):
                    self.notify_char = dbus.Interface(
                        self.bus.get_object(BLUEZ, path),
                        "org.bluez.GattCharacteristic1")
                    self.notify_path = path
                    log("找到通知特征 %s" % path)
        if self.write_char is None:
            raise RuntimeError("没找到 NUS 写特征 6e400002，设备可能不是这只蝴蝶")

    def subscribe(self):
        if self.notify_char is None:
            return
        self.bus.add_signal_receiver(
            self._on_props,
            dbus_interface="org.freedesktop.DBus.Properties",
            signal_name="PropertiesChanged",
            path=self.notify_path,
        )
        self.notify_char.StartNotify()
        log("已订阅遥测通知")

    def _on_props(self, iface, changed, invalidated):
        if "Value" not in changed:
            return
        try:
            raw = bytes(bytearray(changed["Value"]))
            text = raw.decode("utf-8", "replace").strip()
        except Exception:
            return
        self.last_telemetry = text
        log("遥测: %s" % text)

    def send(self, frame_bytes):
        self.write_char.WriteValue(
            dbus.Array(frame_bytes, signature="y"),
            dbus.Dictionary({"type": dbus.String("command")}, signature="sv"),
        )

    def stream(self, seconds, **kw):
        """以 20Hz 连续发送同一帧"""
        fb = make_frame(**kw)
        log("开始发送 %r  持续 %.1f 秒" % (fb, seconds))
        period = 1.0 / SEND_HZ
        end = time.time() + seconds
        n = 0
        while time.time() < end:
            try:
                self.send(fb)
                n += 1
            except Exception as exc:
                log("发送失败: %s" % exc)
                break
            time.sleep(period)
        log("共发送 %d 帧" % n)

    def stop_motors(self):
        self.stream(0.8, ly=0)


def find_device(bus, name=TARGET_NAME, seconds=12):
    """按名字找设备；找不到就扫描一轮"""
    om = dbus.Interface(bus.get_object(BLUEZ, "/"), "org.freedesktop.DBus.ObjectManager")

    def lookup():
        for path, ifaces in om.GetManagedObjects().items():
            if "org.bluez.Device1" in ifaces:
                p = ifaces["org.bluez.Device1"]
                n = str(p.get("Name", p.get("Alias", "")))
                if name.lower() in n.lower():
                    return path
        return None

    path = lookup()
    if path:
        log("已缓存设备: %s" % path)
        return path

    path, ad = get_adapter(bus)
    log("扫描寻找 %s ..." % name)
    ad.StartDiscovery()
    deadline = time.time() + seconds
    try:
        while time.time() < deadline:
            path = lookup()
            if path:
                log("找到: %s" % path)
                return path
            time.sleep(0.5)
    finally:
        try:
            ad.StopDiscovery()
        except Exception:
            pass
    raise RuntimeError("没找到名为 %s 的设备。确认蝴蝶已上电、没被手机 App 占用。" % name)


def main():
    ap = argparse.ArgumentParser(description="机械蝴蝶 BLE 控制（BlueZ D-Bus 版）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("scan", help="扫描附近 BLE 设备")
    sub.add_parser("test", help="连接并做三档油门测试")
    p_hold = sub.add_parser("hold", help="保持油门")
    p_hold.add_argument("--throttle", type=int, default=120)
    p_hold.add_argument("--seconds", type=float, default=5)
    sub.add_parser("stop", help="发送停止帧")
    sub.add_parser("info", help="显示适配器状态")

    args = ap.parse_args()

    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()

    if args.cmd == "info":
        try:
            path, ad = get_adapter(bus)
            props = dbus.Interface(bus.get_object(BLUEZ, path),
                                   "org.freedesktop.DBus.Properties")
            log("适配器 %s" % path)
            for k in ("Address", "Name", "Powered", "Discovering"):
                try:
                    log("  %-12s %s" % (k, props.Get("org.bluez.Adapter1", k)))
                except Exception:
                    pass
        except Exception as exc:
            log("错误: %s" % exc)
            return 1
        return 0

    if args.cmd == "scan":
        path, ad = get_adapter(bus)
        scan(ad)
        return 0

    try:
        dev_path = find_device(bus)
        bf = Butterfly(bus, dev_path)
        bf.connect()
        bf.subscribe()
        time.sleep(0.5)

        if args.cmd == "stop":
            bf.stop_motors()
        elif args.cmd == "hold":
            bf.stream(args.seconds, ly=args.throttle)
            bf.stop_motors()
        elif args.cmd == "test":
            log("== 1/3 停止 1 秒 ==")
            bf.stream(1.0, ly=0)
            log("== 2/3 半油门 2 秒 ==")
            bf.stream(2.0, ly=100)
            log("== 3/3 全油门 2 秒 ==")
            bf.stream(2.0, ly=150)
            log("== 停止 ==")
            bf.stop_motors()
            log("测试结束")
        return 0
    except Exception as exc:
        log("失败: %s" % exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
