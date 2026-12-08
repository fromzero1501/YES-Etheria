"""一键完成日常（伊瑟）：子项是 src/tasks/etheria 下的脚本。

编排逻辑整个在原版批任务里（``src/tasks/DailyBatchTask.py``）——开跑与结束时的
报表、完成/失败/跳过三个列表、停止传染、失败后继续、跑完关游戏与关机、闪退
重开、定时启动槽位，一样都没重写。这里只做伊瑟侧的三件事：子项表、执行顺序、
勾选键的兜底，其余全部继承。
"""

from src.tasks.DailyBatchTask import (
    DAILY_BATCH_CHILDREN,
    DailyBatchChild,
    DailyBatchTask,
)

#: 兼容旧引用：子项表就是原版那张，只是条目换成了伊瑟脚本。
ETHERIA_BATCH_CHILDREN = DAILY_BATCH_CHILDREN
BatchChild = DailyBatchChild


class EtheriaDailyBatchTask(DailyBatchTask):
    """名字与 Etheria 那版一致，子项换成伊瑟脚本。"""

    batch_label = "一键完成日常"
    name = "一键完成日常"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "一键完成日常"
        self.description = "按任务设定里的顺序，把勾选过的伊瑟脚本跑一遍；没勾的跳过"
        # 界面采样（SampleTask）注册在同一个包下，会出现在任务设定页可以单跑，
        # 但它不是日常项：它不在 DAILY_BATCH_CHILDREN 里，一键日常本来就不会跑它。
        # 这里补一条「不在一键运行里」，否则页面按 config.get(key, True) 会把它算进
        # 「一键运行会照左边的顺序跑 N 项」，那个 N 就比实际多一项。
        self.default_config["SampleTask"] = False
