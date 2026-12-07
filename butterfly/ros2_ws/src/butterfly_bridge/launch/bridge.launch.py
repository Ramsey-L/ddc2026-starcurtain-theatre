"""启动蝴蝶桥接节点。

板端两个底层服务（esp32_service 9200 / butterfly_dance 9100 的对应端口）
必须先跑起来，节点才有意义。它们由 systemd 管理：

  systemctl start esp32-service butterfly-dance
"""

from launch import LaunchDescription
from launch_ros.actions import Node


def generate_launch_description():
    return LaunchDescription([
        Node(
            package='butterfly_bridge',
            executable='bridge',
            name='butterfly_bridge',
            output='screen',
            parameters=[{
                'dance_port': 9200,
                'esp32_port': 9100,
                'state_hz': 5.0,
                'telemetry_hz': 2.0,
            }],
        ),
    ])
