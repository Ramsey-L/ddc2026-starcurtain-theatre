# 直接给四个摇杆轴赋值。取值范围 0—200，中位是 100。
# 100 是回中，0 和 200 是满偏转，不是 0 为中位。
# 持续时长 duration 为 0 表示常驻，直到下一条命令或超时归零。

uint8 NEUTRAL=100
uint8 MIN_VALUE=0
uint8 MAX_VALUE=200

uint8 lx
uint8 ly
uint8 rx
uint8 ry
# 持续秒数，0 表示常驻
float32 duration
