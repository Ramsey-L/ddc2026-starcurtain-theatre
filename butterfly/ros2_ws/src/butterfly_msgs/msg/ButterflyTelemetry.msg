# 蝴蝶回传的遥测。原始数据为 ASCII 一行，形如 58%,0.0,0.0,0.0。
# 只有 battery_percent 有实测意义；三个姿态字段当前恒为 0，不可用于姿态判断。

# 电池百分比，0—100；未收到遥测时为 -1
int8 battery_percent
# 姿态三轴，当前恒 0
float32 roll
float32 pitch
float32 yaw
# 原始行，便于排查
string raw
# 该遥测的接收时刻
builtin_interfaces/Time stamp
