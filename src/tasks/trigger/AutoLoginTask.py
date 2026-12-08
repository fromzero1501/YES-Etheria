"""自动登录任务的旧路径入口（伊瑟）。

伊瑟化时 ``AutoLoginTask`` 搬到了 ``src.tasks.etheria``，这个包只剩空的
``__init__.py``；但 ``src/ui/shell/clone_flow.py``、``src/ui/shell/actions.py``
与 ``src/tasks/DailyBatchTask.py`` 六处仍按旧路径取它。它们都在
``try/except`` 里，取不到就静默降级 —— 桌面分身里于是没人打开游戏，任务
直接在标题画面开跑（``windows.start_exe`` 在伊瑟是 False，框架不代开游戏）。

这里只做一行转发，导出的是同一个类对象（``get_task_by_class`` 用
``isinstance`` 比较，转发不影响匹配）。删掉本文件即回到「取不到就跳过」的原状。
"""

from src.tasks.etheria.AutoLoginTask import AutoLoginTask

__all__ = ["AutoLoginTask"]
