from qfluentwidgets import FluentIcon

from src.tasks.BaseEtheriaTask import BaseEtheriaTask


class EtheriaOneTimeTask(BaseEtheriaTask):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "伊瑟基础检查"
        self.description = "检查伊瑟项目基础结构。"
        self.icon = FluentIcon.SYNC
        self.group_name = "测试"
        self.group_icon = FluentIcon.BOOK_SHELF
        self.visible = True

    def run(self):
        self.info_set("状态", "伊瑟基础检查任务已就绪。")
        self.log_completion("伊瑟基础检查已执行。")
        return True
