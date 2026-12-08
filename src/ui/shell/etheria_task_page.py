"""任务设定：沿用 Etheria 原来的左右结构，只把列表内容换成伊瑟脚本。

列表、详情卡、「加入一键日常」开关、今天/上次用时/最近 7 天统计全部沿用
task_page.TaskPage 原有实现；这一页只换数据源（items），并加上拖拽排序。

一键日常由 src/tasks/etheria/EtheriaDailyBatchTask.py 执行：勾选键是脚本的类名，
页面上的开关直接写进那个任务的 config；执行顺序写进 configs/etheria_one_key_order.json
（见 src/tasks/etheria/one_key_order.py），批任务和这一页读的是同一份顺序。

拖拽只在「一键运行」区里生效：下面「不在一键运行里」那些是没勾选的，不参与顺序。
行本身不改（TaskRow 仍是宿主那一套画法），只多一个 DragRow 负责起拖，
落点由这一页的事件过滤器算，提示线是绝对定位的一条 2px 小条，不进布局。
"""

from PySide6.QtCore import QEvent, QMimeData, QPoint, Qt
from PySide6.QtGui import QDrag
from PySide6.QtWidgets import QWidget

from src.tasks.etheria import one_key_order
from src.ui.shell import task_page as _host
from src.ui.shell import theme
from src.ui.shell.data import CHILD_META, onetime_tasks, task_by_name
from src.ui.shell.task_page import TaskPage, TaskRow, _Item

#: 参数住在自己页上的两个伊瑟任务：这一页只留一张「去那边设定」的卡片，
#: 不再展开 ConfigForm（2026-12-08 用户要求「配置项移到各自的页」）。
_host.OWN_PAGES.update(
    {
        "GrimTask": ("dungeon", "副本挑战", "打哪个 boss、打几次、什么难度都在那里设定"),
        "DungeonTask": (
            "abyss",
            "超异象狂潮",
            "排除哪些 boss、允许哪些属性组合、特殊排除都在那里设定",
        ),
    }
)

#: 只有这个包里的任务算伊瑟脚本；Etheria 那批留在注册表里也不上这一页。
PREFIX = "src.tasks.etheria."

#: 一键日常那个任务的名字（config.onetime_tasks 里的显示名）。
BATCH_NAME = "一键完成日常"

#: 批任务自己不上列表（它在页头按钮里）。
SKIP_CLASSES = ("EtheriaDailyBatchTask",)

#: 拖拽用的私有 mime：只认这一页自己发出来的拖动。
TASK_MIME = "application/x-etheria-task"

#: 按住移动这么多像素才算拖，否则当成点击选中。
DRAG_THRESHOLD = 6

#: 只放不属于正式脚本的测试任务；正式脚本的图标/色调统一取自 data.CHILD_META，
#: 首页「今日任务」和这一页因此永远是同一套。
LOOKS = {
    "SampleTask": ("flask-conical", "plain"),
    "ScrollProbeTask": ("eye", "plain"),
}

DEFAULT_LOOK = ("mail", "claim")


def etheria_tasks() -> list:
    """注册表里属于 src.tasks.etheria 的任务对象，按保存的顺序排。"""
    found = []
    for task in onetime_tasks():
        module = type(task).__module__ or ""
        if module.startswith(PREFIX) and type(task).__name__ not in SKIP_CLASSES:
            found.append(task)
    return one_key_order.apply(found)


def looks(task) -> tuple:
    """图标与色调只认一处：data.CHILD_META（键是类名）。"""
    key = type(task).__name__
    meta = CHILD_META.get(key)
    if meta is not None:
        return meta[1], meta[2]
    return LOOKS.get(key, DEFAULT_LOOK)


class DragRow(TaskRow):
    """宿主那一行原样用，只多一件事：按住拖动时把自己交给拖放。"""

    def __init__(self, key: str, icon_name: str, kind: str, name: str, on_click, parent=None):
        super().__init__(key, icon_name, kind, name, on_click, parent)
        self._press = None

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._press = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._press is None or not (event.buttons() & Qt.LeftButton):
            return super().mouseMoveEvent(event)
        moved = (event.position().toPoint() - self._press).manhattanLength()
        if moved < DRAG_THRESHOLD:
            return super().mouseMoveEvent(event)
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(TASK_MIME, self.key.encode("utf-8"))
        drag.setMimeData(mime)
        drag.setPixmap(self.grab())
        drag.setHotSpot(self._press)
        self._press = None
        drag.exec(Qt.DropAction.MoveAction)

    def mouseReleaseEvent(self, event):
        self._press = None
        super().mouseReleaseEvent(event)


class EtheriaTaskPage(TaskPage):
    """左列表 / 右详情，和原任务设定页同一套控件，只是数据来自伊瑟脚本。"""

    interval = 1500

    def __init__(self, object_name: str, title: str, navigate=None):
        super().__init__(object_name, title, batch_name=BATCH_NAME, navigate=navigate)
        self.list_card.setAcceptDrops(True)
        self.list_card.installEventFilter(self)
        self._guide = QWidget(self.list_card)
        self._guide.setFixedHeight(2)
        self._guide.setStyleSheet(f"background: {theme.color('primary').name()}; border-radius: 1px;")
        self._guide.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._guide.hide()

    def items(self) -> list:
        batch = task_by_name(BATCH_NAME)
        config = getattr(batch, "config", None) or {}
        items = []
        for task in etheria_tasks():
            icon, kind = looks(task)
            key = type(task).__name__
            name = str(getattr(task, "name", "") or key)
            items.append(_Item(key, task, name, icon, kind, bool(config.get(key, True))))
        return items

    # ---------------------------------------------------------------- 排序

    def _add_row(self, item: _Item) -> None:
        """勾选中的行可拖，下面「不在一键运行里」的不可拖。"""
        if item.included is False:
            row = TaskRow(item.key, item.icon, item.kind, item.name, self.select)
        else:
            row = DragRow(item.key, item.icon, item.kind, item.name, self.select)
        self.list_layout.addWidget(row)
        self._rows[item.key] = row

    def _order_keys(self) -> list:
        """当前「一键运行」区里的类名，按屏幕上的先后。"""
        return [item.key for item in self.items() if item.included is not False]

    def _row_spans(self, skip: str | None = None) -> list:
        """「一键运行」区里每一行的 (key, 在 list_card 里的 top, 高度)，顺序就是屏幕顺序。

        下面「不在一键运行里」那组是没勾选的，不参与排序，也不算落点。
        """
        allowed = set(self._order_keys())
        spans = []
        for index in range(self.list_layout.count()):
            widget = self.list_layout.itemAt(index).widget()
            if not isinstance(widget, TaskRow) or widget.key == skip:
                continue
            if widget.key not in allowed:
                continue
            top = widget.mapTo(self.list_card, QPoint(0, 0)).y()
            spans.append((widget.key, top, widget.height()))
        return spans

    def _index_at(self, y: float, skip: str) -> int:
        index = 0
        for _key, top, height in self._row_spans(skip):
            if y > top + height / 2.0:
                index += 1
        return index

    def _guide_y(self, index: int, skip: str) -> int | None:
        spans = self._row_spans(skip)
        if not spans:
            return None
        if index <= 0:
            return max(2, spans[0][1] - 3)
        if index >= len(spans):
            _key, top, height = spans[-1]
            return top + height + 1
        return spans[index][1] - 3

    def _show_guide(self, index: int, skip: str) -> None:
        y = self._guide_y(index, skip)
        if y is None:
            self._guide.hide()
            return
        self._guide.setGeometry(10, y, max(1, self.list_card.width() - 20), 2)
        self._guide.raise_()
        self._guide.show()

    def _drop_at(self, y: float, key: str) -> None:
        keys = [name for name in self._order_keys() if name != key]
        index = max(0, min(len(keys), self._index_at(y, key)))
        keys.insert(index, key)
        one_key_order.save(keys)
        self._guide.hide()
        self._row_keys = []  # 顺序变了，让 refresh 重建列表
        self.refresh()

    def eventFilter(self, obj, event) -> bool:
        # 父类 Page 自己也会装事件过滤器，构造期就会调到这里，那时 list_card 还没建。
        if obj is getattr(self, "list_card", None) and hasattr(self, "_guide"):
            kind = event.type()
            if kind in (QEvent.Type.DragEnter, QEvent.Type.DragMove):
                data = event.mimeData()
                if data.hasFormat(TASK_MIME):
                    key = bytes(data.data(TASK_MIME)).decode("utf-8", "ignore")
                    if key in self._order_keys():
                        event.setDropAction(Qt.DropAction.MoveAction)
                        event.accept()
                        self._show_guide(self._index_at(event.position().y(), key), key)
                        return True
            elif kind == QEvent.Type.DragLeave:
                self._guide.hide()
            elif kind == QEvent.Type.Drop:
                data = event.mimeData()
                if data.hasFormat(TASK_MIME):
                    key = bytes(data.data(TASK_MIME)).decode("utf-8", "ignore")
                    if key in self._order_keys():
                        event.setDropAction(Qt.DropAction.MoveAction)
                        event.accept()
                        self._drop_at(event.position().y(), key)
                        return True
        return super().eventFilter(obj, event)
