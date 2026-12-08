"""副本挑战页：按副本切换，下面铺这个副本自己能选的东西。

移植自 ok-Etheria ``src/ui/dungeon_page.py``（2026-12-07）。流程、常量（13 个 boss 的顺序、
五个副本的难度组与卡面比例）、队列文件格式、入队后写进任务配置的键名全部照原样保留；
只把外壳换成 yesEtheria 自己的原语：

- ``ok.ui.qt.kit`` 的 Card/Label/Button → ``src/ui/shell/widgets`` 的 Card/Text/Button
- 手算列数与卡宽 → ``TileGrid``（等分列宽，卡片按 ``heightForWidth`` 保持卡面比例）
- ``ok`` 的 ``start_task/stop_task/task_active`` → ``src/ui/shell/actions.start/stop``
- 入队弹框 ``QDialog`` → ``Floating``（遮罩 + 面板，和工具里其它弹窗同一副样子）

执行层仍只接了凶影追缉（GrimTask）；其余副本只做界面，点开始会提示暂未支持——
这一点和源项目一致，不假装能用。
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QSizePolicy, QWidget

from src.ui.shell import actions, data, theme
from src.ui.shell.floating import Floating
from src.ui.shell.page import Page
from src.ui.shell.widgets import (
    Button,
    Card,
    CheckBox,
    Inset,
    Segmented,
    Stepper,
    Text,
    grid_container,
    hbox,
    vbox,
)

logger = logging.getLogger(__name__)

CARD_WIDTH = 140            # 基准卡宽：一格最小这么宽，宽了就按列等分
CARD_ASPECT = 382 / 277     # 卡图高 / 宽（裁图实测）
GRID_SPACING = 16
STATE_HEIGHT = 22           # 卡面下面那行状态文字占的高度
CARD_RADIUS = 12
GAP = 5.0            # 选中描边离卡片画面的内缩量

# 选中描边不能用主题紫 #7467C4：它和淡紫底、皮肤卡的紫调糊在一起。这里换成对比更强的
# 靛蓝（已入队）与青绿（执行中），两套都按明暗主题各给一档。
SELECT_COLOURS = {'light': '#FF8A1A', 'dark': '#FFB066'}
RUN_COLOURS = {'light': '#0E7C6B', 'dark': '#4FD1BE'}


def accent_colour(running: bool) -> QColor:
    """选中框的颜色：已入队靛蓝、执行中青绿，明暗主题各一档。"""
    table = RUN_COLOURS if running else SELECT_COLOURS
    return QColor(table.get(theme.theme_mode(), table['light']))


def _with_alpha(colour: QColor, alpha: float) -> QColor:
    out = QColor(colour)
    out.setAlphaF(max(0.0, min(1.0, alpha)))
    return out
UNLIMITED = 0
DIFFICULTIES = ('噩梦', '地狱', '炼狱', '修罗')
MELTDOWN_DIFFICULTIES = ('地狱二', '地狱三', '地狱四', '炼狱')
AWAKEN_DIFFICULTIES = ('噩梦', '地狱', '炼狱')
# 与 GrimTask.CONF_DUNGEON / CONF_BOSS / CONF_DIFFICULTY 保持一致。
# 2026-12-08 起直接选 boss：「起始boss」和「指定boss@X」二级联动已废弃。
BOSS_KEY = '指定boss'
DIFFICULTY_KEY = '难度'
#: 这个页面就是副本挑战的设置页：开始执行时把这些一起写进任务配置并落盘，
#: 任务设定页那侧不再展开同名行（GrimTask 把它们标了 hidden）。
TAB_KEY = '页签'
DUNGEON_KEY = '副本名称'
CHAIN_COUNT_KEY = '连续战斗场次'
CHAIN_COUNT_MAX = 15        # 游戏连战弹框的上限（滑轨右端写死 15）

# key, boss 名称（顺序即游戏列表从左到右）
BOSSES = (
    ('yake', '亚克'),
    ('aduzhe', '暗渡者'),
    ('apate', '阿帕忒'),
    ('kululu', '库卢鲁'),
    ('feibian', '菲彼安'),
    ('huiteni', '惠特妮'),
    ('nike', '尼可娜娜'),
    ('shalang', '莎朗'),
    ('heyan', '猎焰者·赫妍'),
    ('lianyujin', '炼狱津'),
    ('keluoluo', '诡饲鸦主·柯洛罗'),
    ('herjide', '刺血大公·赫尔基德'),
    ('yeli', '巡夜星姬·夜离'),
)

DUNGEONS = (
    {
        'key': 'grim',
        'name': '凶影追缉',
        'drop': '智壳掉落',
        'task': '副本挑战',
        'mode': 'boss',                 # 选项是 boss，入队时再选难度
        'difficulties': DIFFICULTIES,
        'aspect': CARD_ASPECT,
        'options': tuple((k, n, f'{k}.png') for k, n in BOSSES),
        'hint': '点 boss 卡设难度与次数，按加入的顺序依次执行。',
    },
    {
        'key': 'meltdown',
        'name': '熔断禁区',
        'drop': '源器掉落',
        'task': '副本挑战',             # 与凶影追缉同构：卡片 → boss 卡 → 详情（左列难度）→ 连续战斗
        'mode': 'boss',                 # 也是 boss 卡，难度在弹框里改
        'difficulties': MELTDOWN_DIFFICULTIES,
        'aspect': 0.60,
        'options': (
            ('chonggou', '重构兵祸', 'melt_重构兵祸.png'),
            ('duoqi', '多琪', 'melt_多琪.png'),
            ('aoluola', '奥洛拉', 'melt_奥洛拉.png'),
            ('weisipaila', '维斯佩拉', 'melt_维斯佩拉.png'),
        ),
        'hint': '四张 boss 卡默认炼狱，点卡可改难度与次数。',
    },
    {
        'key': 'rumor',
        'name': '秘闻调查',
        'drop': '异格者经验',
        'task': '副本挑战',           # 与凶影追缉同构：卡片 → 关卡/属性/角色卡 → 详情 → 连续战斗
        'mode': 'stage',
        'difficulties': (),
        'aspect': CARD_ASPECT,
        'options': (('inv25', 'INV-25', None),),
        'hint': '没有难度可选，固定刷 INV-25。',
    },
    {
        'key': 'outpost',
        'name': '源点前哨',
        'drop': '潜能激活材料',
        'task': '副本挑战',           # 与凶影追缉同构：卡片 → 关卡/属性/角色卡 → 详情 → 连续战斗
        'mode': 'stage',
        'difficulties': (),
        'aspect': 367 / 217,
        'options': (
            ('shenli', '神狸', 'outpost_神狸.png'),
            ('yaoyi', '妖异', 'outpost_妖异.png'),
            ('xukong', '虚空', 'outpost_虚空.png'),
            ('poxu', '破序', 'outpost_破序.png'),
            ('hengding', '恒定', 'outpost_恒定.png'),
        ),
        'hint': '五张属性卡都是地狱三，点卡选次数。',
    },
    {
        'key': 'awaken',
        'name': '觉醒试炼',
        'drop': '源格觉醒材料',
        'task': '副本挑战',           # 与凶影追缉同构：卡片 → 关卡/属性/角色卡 → 详情 → 连续战斗
        'mode': 'stage',
        'difficulties': AWAKEN_DIFFICULTIES,
        'aspect': 372 / 255,
        'options': (
            ('huanxiangqianming', '幻音千明', 'awaken_huanxiangqianming.png'),
            ('dulanduo', '杜兰铎', 'awaken_dulanduo.png'),
            ('rc77', 'RC77', 'awaken_rc77.png'),
            ('xiya', '善雅', 'awaken_xiya.png'),
            ('jiancao', '缬草', 'awaken_jiancao.png'),
            ('xushouchangqi', '戌守卡奇', 'awaken_xushouchangqi.png'),
            ('daina', '黛纳', 'awaken_daina.png'),
            ('tangshe', '蝰蛇', 'awaken_tangshe.png'),
            ('diting', '谛听', 'awaken_diting.png'),
        ),
        'hint': '九张觉醒角色卡，点卡选难度与次数。',
    },
)

# 队列与图片：configs/ 跟着任务的 cwd（DungeonTask.config_path 也用 os.getcwd()），
# 图片住在本包上四层的 assets/bosses。
ROOT = Path(__file__).resolve().parents[3]
IMAGE_DIR = ROOT / 'assets' / 'bosses'

EMPTY_QUEUE = '队列是空的：点上面的卡片加入。'
# 队首启动后至少等这么久才允许判「这一项结束了」：任务挂到执行器上有几十毫秒到几秒的延迟，
# 期间 active_task() 还是 None，判早了会把刚起的那项当成已结束、立刻又起一遍
PUMP_GRACE_SECONDS = 8.0


# --- 纯逻辑（离屏探针直接调这些） ---------------------------------------------------


def dungeon_of(key: str):
    for dungeon in DUNGEONS:
        if dungeon['key'] == key:
            return dungeon
    return None


def dungeon_by_name(name: str):
    for dungeon in DUNGEONS:
        if dungeon['name'] == name:
            return dungeon
    return None


def option_of(dungeon, key: str):
    for option in (dungeon or {}).get('options') or ():
        if option[0] == key:
            return option
    return None


def count_text(count: int) -> str:
    return '无限' if not count else f'×{count}'


def chain_count_of(count) -> int:
    """队列里的次数 → 连战场次：勾「无限」(0) 按弹框上限 15 场，体力不够游戏自己停。"""
    try:
        count = int(count or 0)
    except (TypeError, ValueError):
        count = 0
    if count <= 0:
        return CHAIN_COUNT_MAX
    return max(1, min(CHAIN_COUNT_MAX, count))


def queue_path() -> Path:
    """执行队列文件：跟着当前 cwd（任务的 configs/ 也在 cwd 下）。

    每次现算而不是模块级常量——窗口的 cwd 与任务一致，但启动方式换了目录时
    用常量会读到别处的旧队列。
    """
    return Path.cwd() / 'configs' / 'dungeon_queue.json'


def load_queue(path=None) -> list:
    try:
        data_in = json.loads(Path(path or queue_path()).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return []
    except Exception:
        logger.exception('读取执行队列失败')
        return []
    if not isinstance(data_in, list):
        return []
    items = []
    for item in data_in:
        if not isinstance(item, dict):
            continue
        # 旧格式只有 boss 字段，属于凶影追缉
        key = item.get('dungeon') or ('grim' if item.get('boss') else None)
        option_key = item.get('option') or item.get('boss')
        dungeon = dungeon_of(key) if key else None
        option = option_of(dungeon, option_key) if dungeon else None
        if dungeon is None or option is None:
            continue
        items.append({
            'dungeon': key,
            'option': option_key,
            'name': item.get('name') or option[1],
            'difficulty': item.get('difficulty') or '',
            'count': int(item.get('count') or UNLIMITED),
        })
    return items


def save_queue(items: list, path=None) -> None:
    try:
        path = Path(path or queue_path())
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding='utf-8')
    except Exception:
        logger.exception('保存执行队列失败')


def find_task(name: str):
    return data.task_by_name(name)


def task_active(task) -> bool:
    """这个任务正在跑吗（源项目用 ok 的 task_active，这里按 running/current 判）。"""
    if task is None:
        return False
    if getattr(task, 'running', False):
        return True
    return data.busy() and data.current_task() is task


def active_task():
    for dungeon in DUNGEONS:
        name = dungeon.get('task')
        if not name:
            continue
        task = find_task(name)
        if task_active(task):
            return task
    return None


# --- 卡片 ---------------------------------------------------------------------------


class OptionCard(QWidget):
    """一个可选项。有整卡图就图 + 名称在上面，没有就纯文字块（难度、关卡号用这种）。

    宽度由 TileGrid 等分给出，高度按卡面比例算（``heightForWidth``），所以窗口变宽时
    卡面跟着放大、不会在右边留一条空白。选中（已入队）画主色描边，运行中画运行色。
    """

    clicked = Signal(object)

    def __init__(self, option, parent=None, aspect=CARD_ASPECT):
        super().__init__(parent)
        self.option = option
        self.aspect = aspect
        self._state_text = '未加入'
        self._tone = 'normal'
        self._running = False
        self._order = None
        self._pressed = False
        self._hot = False
        policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)
        # option = (key, 名称, 图片文件名或 None)：没有卡面素材的用纯文字块
        image_name = option[2] if len(option) > 2 else None
        source = QPixmap()
        if image_name:
            path = IMAGE_DIR / image_name
            if path.exists():
                source = QPixmap(str(path))
        self._source = source
        self._picture_cache = QPixmap()
        self._picture_key = None

    # --- 尺寸 ---

    def heightForWidth(self, width: int) -> int:
        width = max(60, int(width))
        return int(round(width * self.aspect)) + STATE_HEIGHT

    def sizeHint(self) -> QSize:
        return QSize(CARD_WIDTH, self.heightForWidth(CARD_WIDTH))

    def minimumSizeHint(self) -> QSize:
        return QSize(60, self.heightForWidth(60))

    # --- 状态 ---

    def set_state(self, text: str, tone: str, running: bool = False) -> None:
        if (text, tone, running) == (self._state_text, self._tone, self._running):
            return
        self._state_text = text
        self._tone = tone
        self._running = bool(running)
        self.update()

    def state(self) -> tuple:
        return self._state_text, self._tone, self._running

    def set_order(self, order) -> None:
        """队列序号（画在右上角）；None/0 表示没入队。"""
        order = int(order) if order else None
        if order == self._order:
            return
        self._order = order
        self.update()

    # --- 画 ---

    def _picture(self, width: int, height: int) -> QPixmap:
        """卡面按容器尺寸填充后裁成圆角；同一尺寸只算一次（滚动时不重算）。"""
        key = (width, height)
        if self._picture_key == key:
            return self._picture_cache
        ratio = max(1.0, float(self.devicePixelRatioF()))
        wide, tall = max(1, int(width * ratio)), max(1, int(height * ratio))
        out = QPixmap(wide, tall)
        out.fill(Qt.transparent)
        painter = QPainter(out)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        path = QPainterPath()
        path.addRoundedRect(0, 0, wide, tall, CARD_RADIUS * ratio, CARD_RADIUS * ratio)
        painter.setClipPath(path)
        scaled = self._source.scaled(
            wide, tall, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation
        )
        painter.drawPixmap(
            int((wide - scaled.width()) / 2), int((tall - scaled.height()) / 2), scaled
        )
        painter.end()
        out.setDevicePixelRatio(ratio)
        self._picture_cache = out
        self._picture_key = key
        return out

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        width = max(1, self.width())
        face_height = max(1, self.height() - STATE_HEIGHT)
        body = QRectF(0, 0, width, face_height)
        # 画面往里让 GAP，外面那圈留给选中描边：框在卡片外，不压画面
        face = body.adjusted(GAP, GAP, -GAP, -GAP)

        painter.setPen(Qt.NoPen)
        painter.setBrush(theme.color('well'))
        painter.drawRoundedRect(body.adjusted(0.5, 0.5, -0.5, -0.5), CARD_RADIUS, CARD_RADIUS)

        if self._source.isNull():
            font = QFont(theme.body_font(self.font()))
            font.setPixelSize(max(12, int(width / 8)))
            font.setBold(True)
            painter.setFont(font)
            painter.setPen(theme.color('ink'))
            painter.drawText(
                face.adjusted(8, 6, -8, -6),
                int(Qt.AlignCenter) | int(Qt.TextWordWrap),
                str(self.option[1]),
            )
        else:
            painter.drawPixmap(face.topLeft(), self._picture(int(face.width()), int(face.height())))

        # 已入队 / 运行中：整卡蒙色 + 双层柔光 + 粗描边 + 右上角序号，远看就能认出选中的那张
        if self._tone in ('active', 'running'):
            spot = accent_colour(self._running)
            painter.setPen(Qt.NoPen)
            painter.setBrush(_with_alpha(spot, 0.12))
            painter.drawRoundedRect(face, CARD_RADIUS - 2, CARD_RADIUS - 2)
            # 框贴卡片外沿；画面已经往里让了 GAP，中间自然就是一条白缝
            frame = body.adjusted(0.5, 0.5, -0.5, -0.5)
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(_with_alpha(spot, 0.22), 7))
            painter.drawRoundedRect(frame, CARD_RADIUS, CARD_RADIUS)
            painter.setPen(QPen(_with_alpha(spot, 0.40), 3.5))
            painter.drawRoundedRect(frame, CARD_RADIUS, CARD_RADIUS)
            painter.setPen(QPen(spot, 3.0))
            painter.drawRoundedRect(frame, CARD_RADIUS, CARD_RADIUS)
            if self._order:
                size = 26.0
                badge = QRectF(face.right() - size - 4, face.top() + 4, size, size)
                painter.setPen(Qt.NoPen)
                painter.setBrush(spot)
                painter.drawEllipse(badge)
                font = QFont(theme.body_font(self.font()))
                font.setPixelSize(13)
                font.setBold(True)
                painter.setFont(font)
                painter.setPen(theme.color('on_primary'))
                painter.drawText(badge, int(Qt.AlignCenter), str(self._order))
        elif self._hot and self.isEnabled():
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(theme.color('primary', 0.45), 1))
            painter.drawRoundedRect(face, CARD_RADIUS - 2, CARD_RADIUS - 2)

        painter.setFont(theme.body_font(self.font()))
        if self._tone in ('active', 'running'):
            painter.setPen(accent_colour(self._running))
        else:
            painter.setPen(theme.color('ink3'))
        painter.drawText(
            QRectF(0, face_height, width, STATE_HEIGHT), int(Qt.AlignCenter), self._state_text
        )

    # --- 鼠标 ---

    def enterEvent(self, event):
        self._hot = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hot = False
        self._pressed = False
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        # 自己接管左键：QWidget 默认 ignore 会把事件甩给父控件，卡片就点不动了。
        if event.button() == Qt.LeftButton:
            self._pressed = True
            self.update()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        was_pressed = self._pressed
        self._pressed = False
        self.update()
        if event.button() == Qt.LeftButton:
            # 事件可能由内部控件冒泡上来，position() 是相对那个子控件的，
            # 所以用全局坐标映射回自己身上判断，避免坐标错位导致点了没反应。
            local = self.mapFromGlobal(event.globalPosition().toPoint())
            if was_pressed and self.rect().contains(local):
                self.clicked.emit(self.option)
        super().mouseReleaseEvent(event)


# --- 入队弹框 -----------------------------------------------------------------------


class OptionDialog(Floating):
    """入队设置：凶影追缉多一档难度，其余副本只选次数。"""

    PANEL_WIDTH = 400

    def __init__(self, dungeon, option, parent=None, difficulty: str = '', count: int = UNLIMITED):
        super().__init__(parent)
        self.option = option
        self.picked = None
        column = self.column

        column.addWidget(Text(option[1], 'h2'))
        column.addWidget(Text(f'{dungeon["name"]} · {dungeon.get("drop", "")}', 'sub'))

        levels = tuple(str(name) for name in (dungeon.get('difficulties') or ()))
        self.difficulty = ''
        self._levels = None
        if levels:
            column.addWidget(Text('难度', 'h3'))
            picked = difficulty if difficulty in levels else levels[-1]
            self._levels = Segmented(list(levels), picked)
            self.difficulty = picked
            self._levels.changed.connect(self._pick_difficulty)
            column.addWidget(self._levels)

        column.addWidget(Text('次数', 'h3'))
        row = hbox(None, (0, 0, 0, 0), 10)
        self.count_box = Stepper()
        self.count_box.setRange(1, 99)
        self.count_box.setValue(count or 10)
        row.addWidget(self.count_box)
        self.unlimited_box = CheckBox('无限（打到体力耗尽）', checked=not count)
        self.unlimited_box.toggled.connect(lambda on: self.count_box.setEnabled(not on))
        row.addWidget(self.unlimited_box)
        row.addStretch(1)
        column.addLayout(row)
        self.count_box.setEnabled(bool(count))

        buttons = hbox(None, (0, 6, 0, 0), 8)
        buttons.addStretch(1)
        buttons.addWidget(Button('取消', 'secondary', on_click=self.reject))
        buttons.addWidget(Button('加入队列', 'primary', 'check', on_click=self._confirm))
        column.addLayout(buttons)

    def _pick_difficulty(self, name: str) -> None:
        self.difficulty = name

    def _confirm(self) -> None:
        count = UNLIMITED if self.unlimited_box.isChecked() else int(self.count_box.value())
        self.picked = {'difficulty': self.difficulty, 'count': count}
        self.accept()


# --- 页面 ---------------------------------------------------------------------------


class DungeonPage(Page):
    """副本挑战：页签换副本，卡片入队，队列按顺序执行。"""

    def __init__(self, parent=None):
        super().__init__(
            'shellDungeon',
            '副本挑战',
            '先选副本，再点下面的卡片设次数，按加入的顺序依次执行。',
            parent,
        )
        self.queue = load_queue()
        self.current = DUNGEONS[0]['key']
        self.cards: dict[str, OptionCard] = {}
        self.tabs = None
        self.head_label = None
        self.drop_label = None
        self.hint_label = None
        self.grid_box = None
        self.grid = None
        self.queue_box = None
        self.queue_column = None
        self.start_button = None
        # 队列自动推进：点「开始执行」后按顺序一项项跑，跑完一项（含「已达上限」被跳过）就出队下一项
        self._auto = False
        self._last_start_at = 0.0
        self._timer.setInterval(1500)
        # 队列推进不依赖页面可见性：Page 的 _timer 在 hideEvent 里会停，所以单开一个自己的节拍。
        self._pump_timer = QTimer(self)
        self._pump_timer.setInterval(1500)
        self._pump_timer.timeout.connect(self._pump_step)
        self._pump_timer.start()
        self._build()
        self.add_action(
            Button('单独跑一次', 'secondary', 'play', on_click=self._run_once)
        )
        self._build_cards()
        self._rebuild_queue()

    def keep_page_on_start(self) -> bool:
        """Starting from here keeps the page: the queue's state is what you watch."""
        return True

    # --- 构建 ---

    def _build(self) -> None:
        board = Card()
        box = vbox(board, (18, 16, 18, 18), 12)

        self.tabs = Segmented([d['name'] for d in DUNGEONS], DUNGEONS[0]['name'])
        self.tabs.changed.connect(self._select_name)
        box.addWidget(self.tabs)

        head = hbox(None, (0, 0, 0, 0), 10)
        self.head_label = Text(DUNGEONS[0]['name'], 'h2')
        self.drop_label = Text(DUNGEONS[0]['drop'], 'sub')
        head.addWidget(self.head_label)
        head.addWidget(self.drop_label)
        head.addStretch(1)
        box.addLayout(head)

        self.hint_label = Text(DUNGEONS[0]['hint'], 'muted', wrap=True)
        box.addWidget(self.hint_label)

        self.grid_box, self.grid = grid_container(CARD_WIDTH, GRID_SPACING)
        box.addWidget(self.grid_box)
        self.body.addWidget(board)

        queue_card = Card()
        qbox = vbox(queue_card, (18, 16, 18, 18), 12)

        queue_head = hbox(None, (0, 0, 0, 0), 10)
        queue_head.addWidget(Text('执行队列', 'h2'))
        queue_head.addStretch(1)
        self.start_button = Button('开始执行', 'primary', 'play', on_click=self._on_start_clicked)
        queue_head.addWidget(self.start_button)
        qbox.addLayout(queue_head)

        self.queue_box = Inset()
        self.queue_column = vbox(self.queue_box, (14, 10, 14, 10), 6)
        qbox.addWidget(self.queue_box)
        self.body.addWidget(queue_card)
        self.body.addStretch(1)

    def _build_cards(self) -> None:
        """按当前副本重建卡片；切副本时把旧卡删掉。"""
        while self.grid.count():
            item = self.grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self.cards.clear()

        dungeon = dungeon_of(self.current) or DUNGEONS[0]
        self.head_label.set_text(dungeon['name'])
        self.drop_label.set_text(dungeon['drop'])
        self.hint_label.set_text(dungeon['hint'])
        self.tabs.set_value(dungeon['name'])
        for option in dungeon.get('options') or ():
            card = OptionCard(option, self.grid_box, aspect=dungeon.get('aspect', CARD_ASPECT))
            card.clicked.connect(self._on_card_clicked)
            self.cards[option[0]] = card
            self.grid.addWidget(card)

    def _select_name(self, name: str) -> None:
        dungeon = dungeon_by_name(name)
        if dungeon is not None:
            self._select(dungeon['key'])

    def _select(self, key: str) -> None:
        if key == self.current:
            return
        self.current = key
        self._build_cards()
        self._rebuild_queue()

    # --- 队列 ---

    def _rebuild_queue(self) -> None:
        if self.queue_column is None:
            return
        while self.queue_column.count():
            item = self.queue_column.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

        if not self.queue:
            self.queue_column.addWidget(Text(EMPTY_QUEUE, 'muted', wrap=True))
            self._refresh_cards()
            return

        for index, item in enumerate(self.queue):
            dungeon = dungeon_of(item.get('dungeon')) or {}
            row = QWidget(self.queue_box)
            layout = hbox(row, (0, 2, 0, 2), 8)

            layout.addWidget(Text(f'{index + 1}', 'muted'))
            layout.addWidget(Text(item.get('name') or '?', 'h3'))
            if dungeon.get('name'):
                layout.addWidget(Text(dungeon['name'], 'sub'))
            if item.get('difficulty'):
                layout.addWidget(Text(item['difficulty'], 'sub'))
            layout.addWidget(Text(count_text(item.get('count', 0)), 'sub'))
            if not dungeon.get('task'):
                layout.addWidget(Text('暂未接入执行', 'muted'))
            else:
                layout.addWidget(Text('次数已写进连战场次', 'muted'))
            layout.addStretch(1)

            # 用内置矢量图标，别用 ↑↓× 这类字符：主题字体不带时真机上就是三个空方块
            for icon_name, tip, handler in (
                ('chevron-up', '上移', lambda _c=False, i=index: self._move(i, -1)),
                ('chevron-down', '下移', lambda _c=False, i=index: self._move(i, 1)),
                ('x', '移出队列', lambda _c=False, i=index: self._remove(i)),
            ):
                button = Button('', 'flat', icon_name, 'sm', row)
                button.setFixedSize(26, 26)
                button.setToolTip(tip)
                button.clicked.connect(handler)
                layout.addWidget(button)
            self.queue_column.addWidget(row)
        self._refresh_cards()

    def _refresh_cards(self) -> None:
        marks = {}
        for index, item in enumerate(self.queue):
            if item.get('dungeon') != self.current:
                continue
            marks[item.get('option')] = (index + 1, item)
        running = active_task() is not None
        head = self.queue[0] if self.queue else None

        for key, card in self.cards.items():
            mark = marks.get(key)
            if mark is None:
                card.set_state('未加入', 'normal')
                card.set_order(None)
                continue
            order, item = mark
            is_running = bool(running and head is item and item.get('dungeon') == self.current)
            label = '执行中' if is_running else f'队列 {order}'
            if item.get('difficulty'):
                label += f' · {item["difficulty"]}'
            card.set_state(
                f'{label} · {count_text(item.get("count", 0))}',
                'running' if is_running else 'active',
                running=is_running,
            )
            card.set_order(order)

    def _on_card_clicked(self, option) -> None:
        dungeon = dungeon_of(self.current)
        if dungeon is None:
            return
        existing = next(
            (item for item in self.queue
             if item.get('dungeon') == self.current and item.get('option') == option[0]),
            None,
        )
        dialog = OptionDialog(
            dungeon,
            option,
            self,
            difficulty=(existing or {}).get('difficulty', ''),
            count=(existing or {}).get('count', UNLIMITED),
        )
        if not dialog.exec() or not dialog.picked:
            return
        if existing is None:
            self.queue.append({
                'dungeon': self.current,
                'option': option[0],
                'name': option[1],
                **dialog.picked,
            })
        else:
            existing.update(dialog.picked)
        self._commit_queue()

    def _move(self, index: int, delta: int) -> None:
        target = index + delta
        if 0 <= target < len(self.queue):
            self.queue[index], self.queue[target] = self.queue[target], self.queue[index]
            self._commit_queue()

    def _remove(self, index: int) -> None:
        if 0 <= index < len(self.queue):
            self.queue.pop(index)
            self._commit_queue()

    def _commit_queue(self) -> None:
        save_queue(self.queue)
        self._rebuild_queue()

    # --- 执行 ---

    def _run_once(self) -> None:
        """不入队，直接按任务自己的配置跑一次。"""
        task = find_task(dungeon_of('grim')['task'])
        if task is None:
            self._say('任务还没加载好，稍后再试。', 'warning')
            return
        if actions.start(task, self.window()):
            self._say('已开始：单独跑一次', 'success')

    def _on_start_clicked(self) -> None:
        running = active_task()
        if running is not None:
            self._stop(running)
            return
        if not self.queue:
            self._say('队列是空的，先点卡片加入', 'warning')
            return
        if not self._start_head():
            return
        # 启动成功后打开自动推进：这一项跑完（正常结束、或「已达上限」被脚本跳过）就接着跑下一项
        self._auto = True
        self._last_start_at = time.time()
        self._sync_start_button()

    def _start_head(self) -> bool:
        """把队首写进任务配置并启动。启动不了返回 False（不推进队列）。"""
        head = self.queue[0]
        dungeon = dungeon_of(head.get('dungeon'))
        option = option_of(dungeon, head.get('option')) if dungeon else None
        if dungeon is None or option is None:
            self._say('队列首项已失效，先移出队列', 'warning')
            return False
        if not dungeon.get('task'):
            self._say(f'「{dungeon["name"]}」的执行层还没接，先只做了界面', 'warning')
            return False
        task = find_task(dungeon['task'])
        if task is None:
            self._say(f'没找到任务「{dungeon["task"]}」，检查 onetime_tasks 注册', 'warning')
            return False
        try:
            # 这一页就是设置页：把队列项全部写进任务配置并落盘，任务读的是同一份
            task.config[TAB_KEY] = '日常挑战'
            task.config[DUNGEON_KEY] = dungeon['name']
            task.config[BOSS_KEY] = option[1]
            if head.get('difficulty'):
                task.config[DIFFICULTY_KEY] = head['difficulty']
            task.config[CHAIN_COUNT_KEY] = chain_count_of(head.get('count'))
            task.config.save_file()
        except Exception:
            logger.exception('写入副本设置失败')
        if not actions.start(task, self.window()):
            self._say(f'「{option[1]}」启动失败，队列停在这一项', 'warning')
            return False
        suffix = f'（{head["difficulty"]}）' if head.get('difficulty') else ''
        rounds = chain_count_of(head.get('count'))
        self._say(f'已启动 {option[1]}{suffix} · 连战 {rounds} 场', 'success')
        self._last_start_at = time.time()
        return True

    def _pump_step(self) -> None:
        """每 1.5 s 看一次：这一项结束了就出队、接着起下一项。

        出队不看成功失败：脚本报错、被手动停止、或「已达上限」自行跳过，都算这一项结束，
        否则队首会一直卡着重跑、后面几项永远轮不到。
        """
        if not self._auto:
            return
        if active_task() is not None:
            return
        if not self.queue:
            self._auto = False
            return
        # 刚启动那一两秒里 active_task() 可能还没挂上，先别急着判「结束」
        if time.time() - self._last_start_at < PUMP_GRACE_SECONDS:
            return
        done = self.queue.pop(0)
        logger.info('副本队列完成一项：%s', done)
        save_queue(self.queue)
        self._rebuild_queue()
        self._refresh_cards()
        if not self.queue:
            self._auto = False
            self._say('队列跑完了', 'success')
            self._sync_start_button()
            return
        self._say(f"下一项：{self.queue[0].get('option', '')}", 'info')
        self._start_head()
        self._sync_start_button()

    def _stop(self, task) -> None:
        self._auto = False          # 手动停止就断开自动推进，别停完立刻又起下一项
        try:
            actions.stop(task)
        except Exception:
            logger.exception('停止任务失败')
        self._say('已发送停止请求，本轮收尾后结束', 'info')
        self._sync_start_button()

    def _sync_start_button(self) -> None:
        if self.start_button is None:
            return
        running = active_task() is not None
        text = '停止执行' if running else '开始执行'
        if self.start_button.text() != text:
            self.start_button.set_label(text)
            self.start_button.set_icon_name('square' if running else 'play')
            self.start_button.set_kind('danger' if running else 'primary')

    # --- 提示 ---

    def _say(self, text: str, kind: str = 'info') -> None:
        """轻提示：走主窗口那条 InfoBar（页面自己不留一行会被刷新的状态）。"""
        window = self.window()
        try:
            from qfluentwidgets import InfoBar, InfoBarPosition

            methods = {
                'success': InfoBar.success,
                'warning': InfoBar.warning,
                'error': InfoBar.error,
                'info': InfoBar.info,
            }
            methods.get(kind, InfoBar.info)(
                '', text, parent=window, position=InfoBarPosition.TOP_RIGHT, duration=2600
            )
        except Exception:
            logger.info(text)

    # --- 刷新 ---

    def refresh(self) -> None:
        self._sync_start_button()
        self._refresh_cards()
