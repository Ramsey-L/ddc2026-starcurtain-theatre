from glob import glob
import os

from setuptools import setup

package_name = 'butterfly_bridge'

setup(
    name=package_name,
    version='1.0.0',
    packages=[package_name],
    data_files=[
        ('share/ament_index/resource_index/packages',
            ['resource/' + package_name]),
        ('share/' + package_name, ['package.xml']),
        (os.path.join('share', package_name, 'launch'), glob('launch/*.launch.py')),
    ],
    install_requires=['setuptools'],
    zip_safe=True,
    maintainer='member B',
    maintainer_email='member-b@example.com',
    description='把蝴蝶控制链路封装成 ROS2 节点',
    license='Proprietary',
    tests_require=['pytest'],
    entry_points={
        'console_scripts': [
            'bridge = butterfly_bridge.bridge_node:main',
        ],
    },
)
