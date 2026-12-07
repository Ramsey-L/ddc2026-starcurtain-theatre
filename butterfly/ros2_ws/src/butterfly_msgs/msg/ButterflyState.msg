# 蝴蝶控制节点对外发布的状态。
# 上层协同调度据此判断蝴蝶当前处于哪个阶段，不必等待动作完成。

# 状态机：IDLE / READY / DANCING / FAULT
string IDLE=IDLE
string READY=READY
string DANCING=DANCING
string FAULT=FAULT

string state
# 正在执行或最近一次执行的序列名，空串表示没有
string sequence
# 当前步序号，从 1 开始；无序列时为 0
uint8 step
# 当前序列总步数
uint8 total
# 故障原因，state 为 FAULT 时非空
string error
# 发布时刻
builtin_interfaces/Time stamp
