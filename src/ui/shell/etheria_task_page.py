"""任务设定：沿用 BD2 原来的左右结构，只把列表内容换成伊瑟脚本。

原来这一页是「一键完成日常」下面的 BD2 子任务，左侧 312px 的顺序列表 + 右侧详情卡。
伊瑟只有一个版本、也不跑 BD2 的日常，所以改成列出 src.tasks.etheria 下注册过的脚本：
版面、行控件、详情卡、今天/上次用时/最近 7 天统计全部沿用 task_page.TaskPage，
这里只提供数据（items）与副标题，不另造布局（2026-12-07 用户：不要改 UI）。
"""

from src.ui.shell.data import onetime_tasks
from src.ui.shell.task_page import TaskPage, _Item

#: 只有这个包里的任务算伊瑟脚本；BD2 那 30 条留在注册表里但不上这一页。
PREFIX = "src.tasks.etheria."

#: 类名 -> (图标, 色块种类)，种类取自 theme.KINDS。
LOOKS = {
    "MailTask": ("mail", "claim"),
    "ChakuTask": ("chef-hat", "claim"),
    "PassTask": ("ticket", "claim"),
    "JourneyTask": ("scroll-text", "claim"),
    "DungeonTask": ("swords", "fight"),
    "ArenaTask": ("crosshair", "fight"),
    "AssocTask": ("users-round", "claim"),
    "EncounterTask": ("zap", "fight"),
    "PigTask": ("hammer", "grow"),
    "RaceCheerTask": ("star", "week"),
    "AbyssTask": ("flame", "fight"),
    "GrimTask": ("skull", "fight"),
    "ActivityMainTask": ("calendar-check", "claim"),
    "SampleTask": ("flask-conical", "plain"),
    "ScrollProbeTask": ("eye", "plain"),
}

DEFAULT_LOOK = ("mail", "claim")


def etheria_tasks() -> list:
    """注册表里属于 src.tasks.etheria 的任务对象（保持注册顺序）。"""
    found = []
    for task in onetime_tasks():
        module = type(task).__module__ or ""
        if module.startswith(PREFIX):
            found.append(task)
    return found


def looks(task) -> tuple:
    return LOOKS.get(type(task).__name__, DEFAULT_LOOK)


class EtheriaTaskPage(TaskPage):
    """左列表 / 右详情，和原任务设定页同一套控件，只是数据来自伊瑟脚本。"""

    interval = 1500

    def __init__(self, object_name: str, title: str, navigate=None):
        # batch_name=None：不挂「一键完成日常」，页头也就没有那个按钮与排序标题。
        super().__init__(object_name, title, batch_name=None, navigate=navigate)

    def items(self) -> list:
        items = []
        for task in etheria_tasks():
            icon, kind = looks(task)
            name = str(getattr(task, "name", "") or type(task).__name__)
            items.append(_Item(name, task, name, icon, kind, None, None))
        return items

    def refresh(self) -> None:
        super().refresh()
        count = len(self._row_keys)
        self.set_sub(f"伊瑟脚本 {count} 个 · 点一行看说明，跑一次只跑这一个")
