"""把蝴蝶控制链路封装成 ROS2 节点。

节点本身不直接操作串口，也不直接操作蓝牙。它复用板端已经跑着的两个本地服务：

  127.0.0.1:9200   butterfly_dance.py   动作序列状态机
  127.0.0.1:9100   esp32_service.py     ESP32 串口代理

这样 ROS2 层出问题不会影响底层控制，底层控制也不会因为 ROS2 重启而中断。

对外接口：

  话题  /butterfly/state       butterfly_msgs/ButterflyState      5 Hz
  话题  /butterfly/telemetry   butterfly_msgs/ButterflyTelemetry  2 Hz
  话题  /butterfly/cmd         butterfly_msgs/ButterflyCommand    订阅，直接下发四轴
  服务  /butterfly/dance       butterfly_msgs/Dance                立即返回，序列后台跑
  服务  /butterfly/abort       butterfly_msgs/Abort                立即归零
  服务  /butterfly/connect     std_srvs/Trigger                    重连蝴蝶

两个服务都在毫秒级返回，动作执行发生在 butterfly_dance 的线程里，
所以调用方不会因为蝴蝶扇翅而被阻塞。
"""

import json
import re
import socket
import threading

import rclpy
from rclpy.callback_groups import ReentrantCallbackGroup
from rclpy.executors import MultiThreadedExecutor
from rclpy.node import Node
from std_srvs.srv import Trigger

from builtin_interfaces.msg import Time
from butterfly_msgs.msg import ButterflyCommand, ButterflyState, ButterflyTelemetry
from butterfly_msgs.srv import Abort, Dance

TELEM_RE = re.compile(r'^\s*(-?\d+)\s*%?\s*,\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*$')


class TcpClient:
    """到本地服务的一次性短连接调用。

    每次都新建连接，不保持长连接。本地回环开销可以忽略，
    换来的是底层服务重启后不需要在节点里做重连逻辑。
    """

    def __init__(self, port, timeout=2.0):
        self.port = port
        self.timeout = timeout

    def call(self, command, timeout=None):
        timeout = self.timeout if timeout is None else timeout
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        try:
            sock.connect(('127.0.0.1', self.port))
            sock.sendall((command + '\n').encode('utf-8'))
            chunks = []
            while True:
                try:
                    data = sock.recv(4096)
                except socket.timeout:
                    break
                if not data:
                    break
                chunks.append(data)
                # 底层服务是逐行回复的，收到换行就认为这一条答完了
                if b'\n' in data:
                    break
            return b''.join(chunks).decode('utf-8', 'replace').strip()
        except OSError as exc:
            return 'ERR %s' % exc
        finally:
            sock.close()


class BridgeNode(Node):

    def __init__(self):
        super().__init__('butterfly_bridge')

        self.declare_parameter('dance_port', 9200)
        self.declare_parameter('esp32_port', 9100)
        self.declare_parameter('state_hz', 5.0)
        self.declare_parameter('telemetry_hz', 2.0)

        dance_port = self.get_parameter('dance_port').value
        esp32_port = self.get_parameter('esp32_port').value
        state_hz = float(self.get_parameter('state_hz').value)
        telemetry_hz = float(self.get_parameter('telemetry_hz').value)

        self.dance = TcpClient(dance_port, timeout=2.0)
        self.esp32 = TcpClient(esp32_port, timeout=2.0)

        self._stop = threading.Event()
        self._last_raw = None

        group = ReentrantCallbackGroup()

        self.pub_state = self.create_publisher(ButterflyState, '/butterfly/state', 10)
        self.pub_telem = self.create_publisher(ButterflyTelemetry, '/butterfly/telemetry', 10)

        self.create_subscription(
            ButterflyCommand, '/butterfly/cmd', self.on_command, 10,
            callback_group=group)

        self.create_service(Dance, '/butterfly/dance', self.on_dance, callback_group=group)
        self.create_service(Abort, '/butterfly/abort', self.on_abort, callback_group=group)
        self.create_service(Trigger, '/butterfly/connect', self.on_connect, callback_group=group)

        self._threads = [
            threading.Thread(target=self.state_loop, args=(state_hz,), daemon=True),
            threading.Thread(target=self.telem_loop, args=(telemetry_hz,), daemon=True),
        ]
        for thread in self._threads:
            thread.start()

        self.get_logger().info(
            '蝴蝶桥接节点已启动：dance=%d esp32=%d' % (dance_port, esp32_port))

    # ---------- 工具 ----------

    def _stamp(self):
        now = self.get_clock().now().to_msg()
        return now

    def _publish_state(self, payload):
        msg = ButterflyState()
        msg.stamp = self._stamp()
        state = str(payload.get('state') or ButterflyState.IDLE)
        # 只接受四个合法状态，其他一律按 FAULT 处理，避免上层拿到脏值
        if state not in (ButterflyState.IDLE, ButterflyState.READY,
                         ButterflyState.DANCING, ButterflyState.FAULT):
            state = ButterflyState.FAULT
        msg.state = state
        msg.sequence = str(payload.get('seq') or '')
        msg.step = int(payload.get('step') or 0)
        msg.total = int(payload.get('total') or 0)
        msg.error = str(payload.get('error') or '')
        self.pub_state.publish(msg)

    # ---------- 后台轮询 ----------

    def state_loop(self, hz):
        period = 1.0 / max(hz, 0.5)
        while not self._stop.is_set():
            raw = self.dance.call('state', timeout=1.0)
            if raw and not raw.startswith('ERR'):
                try:
                    self._publish_state(json.loads(raw))
                except ValueError:
                    self.get_logger().warn('状态行无法解析：%s' % raw[:120])
            else:
                # 序列服务没起来时也要发布，让上层看到 FAULT 而不是话题消失
                self._publish_state({'state': ButterflyState.FAULT, 'error': '序列服务不可达'})
            self._stop.wait(period)

    def telem_loop(self, hz):
        period = 1.0 / max(hz, 0.2)
        while not self._stop.is_set():
            raw = self.esp32.call('telemetry', timeout=1.0)
            # 按固定周期发布，不做变化去重。话题是 volatile 的，
            # 只在变化时发会让后加入的订阅者一直收不到数据。
            if raw and not raw.startswith('ERR'):
                self._last_raw = raw
                self._publish_telem(raw)
            self._stop.wait(period)

    def _publish_telem(self, raw):
        msg = ButterflyTelemetry()
        msg.stamp = self._stamp()
        msg.raw = raw
        msg.battery_percent = -1
        match = TELEM_RE.match(raw)
        if match:
            try:
                battery = int(match.group(1))
                # 只接受 0—100，越界说明这一行不是遥测
                if 0 <= battery <= 100:
                    msg.battery_percent = battery
                msg.roll = float(match.group(2))
                msg.pitch = float(match.group(3))
                msg.yaw = float(match.group(4))
            except ValueError:
                pass
        self.pub_telem.publish(msg)

    # ---------- 回调 ----------

    def on_command(self, msg):
        lx = min(200, max(0, int(msg.lx)))
        ly = min(200, max(0, int(msg.ly)))
        rx = min(200, max(0, int(msg.rx)))
        ry = min(200, max(0, int(msg.ry)))
        duration = float(msg.duration)
        if duration > 0:
            command = 'CTRL %d %d %d %d %.2f' % (lx, ly, rx, ry, duration)
        else:
            command = 'CTRL %d %d %d %d' % (lx, ly, rx, ry)
        reply = self.esp32.call(command, timeout=1.0)
        if reply.startswith('ERR'):
            self.get_logger().warn('下发失败：%s -> %s' % (command, reply))

    def on_dance(self, request, response):
        name = (request.sequence or '').strip()
        if not name:
            response.accepted = False
            response.message = '序列名不能为空'
            return response

        if request.preempt:
            self.dance.call('abort', timeout=2.0)

        # 关键：这里只发一条 start，不等序列跑完。
        # butterfly_dance 收到后立刻返回 OK，动作在它自己的线程里执行。
        reply = self.dance.call('start %s' % name, timeout=2.0)
        ok = reply.startswith('OK')
        response.accepted = ok
        response.message = reply or '无响应'
        if ok:
            self.get_logger().info('已受理序列 %s' % name)
        else:
            self.get_logger().warn('序列 %s 未受理：%s' % (name, reply))
        return response

    def on_abort(self, request, response):
        reply = self.dance.call('abort', timeout=3.0)
        ok = reply.startswith('OK')
        response.stopped = ok
        response.message = reply or '无响应'
        return response

    def on_connect(self, request, response):
        reply = self.esp32.call('connect', timeout=15.0)
        ok = reply.startswith('OK')
        response.success = ok
        response.message = reply or '无响应'
        return response

    def destroy_node(self):
        self._stop.set()
        for thread in self._threads:
            thread.join(timeout=2.0)
        super().destroy_node()


def main(args=None):
    rclpy.init(args=args)
    node = BridgeNode()
    executor = MultiThreadedExecutor(num_threads=4)
    executor.add_node(node)
    try:
        executor.spin()
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == '__main__':
    main()
