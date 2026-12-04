"""第五人格「加页手记」自动化 —— 核心层。

分层（对应 L0-L3 验证阶梯）：
  capture  采集层   MuMu IPC 直读（4.65ms/帧）/ adb 降级
  vision   感知层   HSV 分割 · 条状检测 · 模板匹配
  input    控制层   IPC 单指 / minitouch 多指，统一接口
  humanize 降险层   贝塞尔轨迹 · 时间抖动 · 疲劳曲线 · 失误率
  state    决策层   分层状态机骨架
"""

__version__ = "0.1.0"
