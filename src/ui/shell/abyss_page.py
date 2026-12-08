"""超异象狂潮页：每场打了哪个 boss、用了哪套配队、拿了多少战绩，一页看完。

移植自 ok-Etheria ``src/ui/abyss_page.py``（2026-12-07）。数据来源、筛选口径、右键加入
特殊排除的写回路径全部照原样保留：

- 数据来自任务自己写的 ``logs/battle_history.jsonl``（``DungeonTask.record_battle``
  每场结束追一行：time / boss / boss_attrs / preset / score），页面只读不写；
- 顶部三个筛选参数与「任务设定」页共用同一份 ``task.config``（键名 不打的boss名单 /
  允许的三属性组合 / 特殊排除）：``config[键] = 值`` 由框架立刻落盘
  ``configs/DungeonTask.json``，两边天然同步；
- 表格每行右键能把「boss=相性」直接写进「特殊排除」，写之前按整行去重。

外壳换成 yesEtheria 自己的：Card/Text/Button/Select、qfluentwidgets 的 TableWidget 与
PlainTextEdit（明暗两套主题都由库自己带上）。
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QPlainTextEdit,
    QTableWidgetItem,
    QWidget,
)
from qfluentwidgets import Action, ComboBox, RoundMenu, TableWidget

from src.ui.shell import actions, data, theme
from src.ui.shell.config_form import ConfigForm
from src.ui.shell.page import Page
from src.ui.shell.widgets import Button, Card, Separator, Text, hbox, vbox

logger = logging.getLogger(__name__)

# 战绩文件跟着任务的 cwd（DungeonTask.record_battle 也写 os.getcwd()/logs/）
def history_path() -> Path:
    """战绩文件：跟着当前 cwd（``DungeonTask.record_battle`` 也写 ``os.getcwd()/logs``）。"""
    return Path.cwd() / 'logs' / 'battle_history.jsonl'

TASK_NAME = '超异象狂潮'
CONF_SKIP_NAMES = '不打的boss名单'
CONF_ALLOWED_THREE = '允许的三属性组合'
CONF_EXCLUDES = '特殊排除'
CONF_FORCE = '特殊指定'
# 这两个由任务自己按默认值决定，不给面板改；「启用」是所有任务共有的开关
HIDDEN_KEYS = ('页签', '副本名称', '启用')
FORM_TITLE = '其余参数'

# 输入框空白时的灰色占位提示：不可编辑、不计入保存值，一开始输入就消失。
# 选中文字的底色：accent_soft 太接近底色看不出来，改用一眼可见的淡紫。
SELECTION_FILL = {'light': '#cfc8ee', 'dark': '#4b4470'}
SELECTION_INK = {'light': '#1f1d29', 'dark': '#f2f0fb'}


PLACEHOLDERS = {
    CONF_SKIP_NAMES: '示例：皮耶娜 莎朗',
    CONF_ALLOWED_THREE: '示例：火水草 火水暗',
    CONF_EXCLUDES: '示例：西尔维娅=火水草 玄骐=火水暗',
    CONF_FORCE: '示例：莎朗 光特谛利=火水草',
}

MAX_ROWS = 200
COLUMNS = ('完成时间', 'Boss', '配队', '得分')
SCORE_COLUMN = 3
BOSS_COLUMN = 1
PRESET_COLUMN = 2
REFRESH_MS = 3000
EMPTY_TEXT = '还没有战绩记录。任务打一场就会在这里出现一行。'

# 得分档位：每 5000 一档，20000 及以上单独一档（高在前）
SCORE_BUCKETS = (
    (20000, None, '20000 及以上'),
    (15000, 19999, '15000–19999'),
    (10000, 14999, '10000–14999'),
    (5000, 9999, '5000–9999'),
    (0, 4999, '5000 以下'),
)
ALL_ITEMS = '全部'


# --- 纯逻辑（离屏探针直接调这些） ---------------------------------------------------


def load_records(path=None, limit: int = MAX_ROWS) -> list:
    """读战绩记录，返回最新在前的列表；坏行、非 dict、没有 boss 的行一律跳过。"""
    try:
        text = Path(path or history_path()).read_text(encoding='utf-8')
    except FileNotFoundError:
        return []
    except Exception:
        logger.exception(f'读取战绩记录失败：{path}')
        return []
    items = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except Exception:
            continue
        if not isinstance(record, dict) or not str(record.get('boss') or '').strip():
            continue
        items.append(record)
    return list(reversed(items[-limit:]))


def exclude_line(record) -> str:
    """这一行该写进「特殊排除」的文本：``boss=相性``；没有名字或相性就返回空。"""
    boss = str((record or {}).get('boss') or '').strip()
    attrs = str((record or {}).get('boss_attrs') or '').strip()
    if not boss or not attrs:
        return ''
    return f'{boss}={attrs}'


def _squash(text: str) -> str:
    return ''.join(str(text or '').split())


def has_exclude(text: str, line: str) -> bool:
    """``text`` 里是否已经有一条与 ``line`` 逐字相同（忽略空白）的排除项。"""
    target = _squash(line)
    if not target:
        return False
    for raw in str(text or '').splitlines():
        item = raw.strip()
        if not item or item.startswith('#'):
            continue
        if _squash(item) == target:
            return True
    return False


def append_exclude(text: str, line: str) -> str:
    """把 ``line`` 追加成新的一行；已有则原样返回。"""
    line = str(line or '').strip()
    if not line:
        return str(text or '')
    text = str(text or '')
    if has_exclude(text, line):
        return text
    if not text.strip():
        return line + '\n'
    if not text.endswith('\n'):
        text += '\n'
    return text + line + '\n'


def _cell(value) -> str:
    if value is None:
        return ''
    return str(value)


def score_of(record):
    """记录里的得分转成整数；没有、空串或不是数字时返回 None。"""
    value = (record or {}).get('score') if isinstance(record, dict) else None
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return None


def score_bucket(score):
    """得分落在第几档（索引）；读不到返回 None，负数也不归任何档。"""
    if score is None:
        return None
    for index, (low, high, _label) in enumerate(SCORE_BUCKETS):
        if score < low:
            continue
        if high is None or score <= high:
            return index
    return None


def _choices(records, key: str) -> list:
    """某个字段出现过的取值，出现次数多的在前，同次数按名字。"""
    counts = {}
    for record in records or []:
        name = str((record or {}).get(key) or '').strip()
        if name:
            counts[name] = counts.get(name, 0) + 1
    return [name for name, _ in sorted(counts.items(), key=lambda item: (-item[1], item[0]))]


def boss_choices(records) -> list:
    return _choices(records, 'boss')


def preset_choices(records) -> list:
    return _choices(records, 'preset')


def filter_records(records, boss: str = '', preset: str = '', bucket=None) -> list:
    """三个条件是「且」；boss/preset 为空、bucket 为 None 都表示这一项不筛。"""
    boss = str(boss or '').strip()
    preset = str(preset or '').strip()
    kept = []
    for record in records or []:
        if boss and str((record or {}).get('boss') or '').strip() != boss:
            continue
        if preset and str((record or {}).get('preset') or '').strip() != preset:
            continue
        if bucket is not None and score_bucket(score_of(record)) != bucket:
            continue
        kept.append(record)
    return kept


# --- 多行参数框 ---------------------------------------------------------------------


class _TextEditor(QPlainTextEdit):
    """失焦或 Ctrl+Enter 时提交一次，避免每敲一个字就写一次配置。"""

    committed = Signal(str)

    def __init__(self, text: str = '', parent=None):
        super().__init__(parent)
        self.setPlainText(text or '')
        self.setTabChangesFocus(True)
        self.setFixedHeight(76)
        self.restyle()
        self._last = self.toPlainText()

    def restyle(self) -> None:
        """白卡上开一块浅底输入区：底色/描边/圆角都跟当前主题走。"""
        fill = theme.color('fill').name()
        edge = theme.color('line2').name()
        ink = theme.color('ink').name()
        accent = theme.color('primary').name()
        soft = SELECTION_FILL.get(theme.theme_mode(), SELECTION_FILL['light'])
        soft_ink = SELECTION_INK.get(theme.theme_mode(), SELECTION_INK['light'])
        self.setFont(theme.body_font(self.font()))
        self.setStyleSheet(
            'QPlainTextEdit {'
            f' background-color: {fill};'
            f' border: 1px solid {edge};'
            ' border-radius: 10px;'
            ' padding: 6px 8px;'
            f' color: {ink};'
            f' selection-background-color: {soft};'
            f' selection-color: {soft_ink};'
            ' }'
            ' QPlainTextEdit:focus {'
            f' border-color: {accent};'
            ' }'
            ' QPlainTextEdit QWidget#qt_scrollarea_viewport {'
            f' background-color: {fill};'
            ' }'
        )
        palette = self.palette()
        palette.setColor(QPalette.PlaceholderText, theme.color('ink3'))
        palette.setColor(QPalette.Highlight, QColor(soft))
        palette.setColor(QPalette.HighlightedText, QColor(soft_ink))
        self.setPalette(palette)

    def focusOutEvent(self, event):  # noqa: N802 - Qt 接口
        super().focusOutEvent(event)
        self.commit()

    def keyPressEvent(self, event):  # noqa: N802 - Qt 接口
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and (
            event.modifiers() & Qt.KeyboardModifier.ControlModifier
        ):
            self.commit()
            event.accept()
            return
        super().keyPressEvent(event)

    def commit(self) -> str:
        text = self.toPlainText()
        if text != self._last:
            self._last = text
            self.committed.emit(text)
        return text

    def reset(self, text: str) -> None:
        text = text or ''
        self.setPlainText(text)
        self._last = self.toPlainText()


# --- 页面 ---------------------------------------------------------------------------


class AbyssPage(Page):
    """超异象狂潮的战绩页。"""

    def __init__(self, parent=None):
        super().__init__(
            'shellAbyss',
            '超异象狂潮',
            '一场一行：哪个 boss、哪套配队、拿了多少战绩。',
            parent,
        )
        self._records: list = []
        self._rows: list = []
        self._signature = None
        self._editors: dict[str, _TextEditor] = {}
        self._boss_filter = None
        self._preset_filter = None
        self._score_filter = None
        self._empty = None
        self._count_label = None
        self._form = None
        self._form_box = None
        self._form_layout = None
        self._form_body = None
        self._form_toggle = None
        self._form_open = False
        self.table = None
        self._timer.setInterval(REFRESH_MS)
        self._build()
        self.add_action(
            Button('单独跑一次', 'secondary', 'play', on_click=self._run_once)
        )
        theme.on_theme_changed(self, self._restyle_editors)
        self._sync_editors()
        self._reload(force=True)

    # --- 构建 ---

    def _build(self) -> None:
        board = Card()
        box = vbox(board, (18, 16, 18, 18), 10)

        head = hbox(None, (0, 0, 0, 0), 10)
        head.addWidget(Text('筛选参数', 'h2'))
        head.addWidget(Text('和「任务设定」页是同一份配置，失焦即保存', 'muted'))
        head.addStretch(1)
        head.addWidget(Button('保存', 'secondary', on_click=self._save_all))
        box.addLayout(head)

        self._add_editor(box, CONF_SKIP_NAMES, '不打的boss名单', '一行一个，也可用逗号或空格隔开')
        self._add_editor(box, CONF_ALLOWED_THREE, '允许的三属性组合', '一行一个，顺序随意')
        self._add_editor(box, CONF_EXCLUDES, '特殊排除', '一行一条「boss名=相性」，表格右键可直接加')
        self._add_editor(box, CONF_FORCE, '特殊指定', '一行一条「boss名」或「boss名=相性」，命中就必打')

        # 其余配置项（页签/协战目标/超时/体力…）由 ConfigForm 按 config_type 出标准行；
        # 任务在页面构建时可能还没加载，所以先放一个空容器，refresh 时补建。
        self._form_box = QWidget(board)
        self._form_layout = vbox(self._form_box, (0, 0, 0, 0), 10)
        box.addWidget(self._form_box)

        self.body.addWidget(board)

        records = Card()
        rbox = vbox(records, (18, 16, 18, 18), 10)

        table_head = hbox(None, (0, 0, 0, 0), 10)
        table_head.addWidget(Text('战绩记录', 'h2'))
        self._count_label = Text('', 'muted')
        table_head.addWidget(self._count_label)
        table_head.addStretch(1)
        table_head.addWidget(Button('刷新', 'secondary', 'refresh-cw', on_click=self._force_reload))
        rbox.addLayout(table_head)

        filter_row = hbox(None, (0, 0, 0, 0), 8)
        self._boss_filter = self._add_filter(filter_row, 'Boss')
        self._preset_filter = self._add_filter(filter_row, '配队')
        self._score_filter = self._add_filter(filter_row, '得分')
        filter_row.addStretch(1)
        rbox.addLayout(filter_row)

        self.table = TableWidget(self)
        self.table.setColumnCount(len(COLUMNS))
        self.table.setHorizontalHeaderLabels(list(COLUMNS))
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.setMinimumHeight(300)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_menu)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(SCORE_COLUMN, QHeaderView.ResizeMode.ResizeToContents)
        rbox.addWidget(self.table)

        self._empty = Text(EMPTY_TEXT, 'muted', wrap=True)
        rbox.addWidget(self._empty)
        self.body.addWidget(records)
        self.body.addStretch(1)

    def _add_editor(self, box, key: str, title: str, hint: str) -> None:
        block = QWidget(self)
        layout = vbox(block, (0, 0, 0, 0), 4)
        caption = hbox(None, (0, 0, 0, 0), 8)
        caption.addWidget(Text(title, 'h3'))
        caption.addWidget(Text(hint, 'muted'))
        caption.addStretch(1)
        layout.addLayout(caption)
        editor = _TextEditor('', block)
        editor.setPlaceholderText(PLACEHOLDERS.get(key, ''))
        editor.committed.connect(lambda text, k=key: self._save_key(k, text))
        layout.addWidget(editor)
        self._editors[key] = editor
        box.addWidget(block)

    def _restyle_editors(self) -> None:
        """明暗切换后重刷输入框底色（控件级样式表不会自己跟着 token 变）。"""
        for editor in self._editors.values():
            editor.restyle()

    def _add_filter(self, row, caption: str):
        row.addWidget(Text(caption, 'h3'))
        combo = ComboBox(self)
        combo.setMinimumWidth(150)
        combo.addItem(ALL_ITEMS, userData=None)
        combo.currentIndexChanged.connect(self._on_filter_changed)
        row.addWidget(combo)
        return combo

    # --- 筛选 ---

    def _on_filter_changed(self, _index: int = 0) -> None:
        self._fill()

    def _fill_combo(self, combo, items) -> None:
        """重填下拉：首项固定「全部」，同名项保住已选，不触发重绘。"""
        if combo is None:
            return
        keep = combo.currentText()
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(ALL_ITEMS, userData=None)
        for label, payload in items:
            combo.addItem(str(label), userData=payload)
        index = combo.findText(keep)
        combo.setCurrentIndex(index if index >= 0 else 0)
        combo.blockSignals(False)

    def _populate_filters(self) -> None:
        """按当前记录重填三个下拉（记录变了才可能出现新的 boss / 配队）。"""
        if self._boss_filter is None:
            return
        self._fill_combo(
            self._boss_filter, [(name, name) for name in boss_choices(self._records)]
        )
        self._fill_combo(
            self._preset_filter, [(name, name) for name in preset_choices(self._records)]
        )
        self._fill_combo(
            self._score_filter,
            [(label, index) for index, (_low, _high, label) in enumerate(SCORE_BUCKETS)],
        )

    @staticmethod
    def _value_of(combo) -> str:
        if combo is None:
            return ''
        payload = combo.currentData()
        return '' if payload is None else str(payload)

    def _bucket(self):
        if self._score_filter is None:
            return None
        return self._score_filter.currentData()

    # --- 配置同步 ---

    @staticmethod
    def task():
        return data.task_by_name(TASK_NAME)

    def _config(self):
        task = self.task()
        return getattr(task, 'config', None) if task is not None else None

    def _ensure_form(self) -> None:
        """任务到位后补建「其余参数」，默认收起；任务不在就什么都不加。"""
        if self._form is not None or self._form_layout is None:
            return
        task = self.task()
        if task is None:
            return
        keys = [
            key for key in list(task.config)
            if key not in self._editors and key not in HIDDEN_KEYS
        ]
        if not keys:
            return
        form = ConfigForm(task, keys=keys)
        if form.is_empty():
            form.deleteLater()
            return

        self._form_toggle = Button(
            f'{FORM_TITLE}（{len(keys)} 项）', 'flat',
            icon_name='chevron-right', size='sm', on_click=self._toggle_form,
        )
        row = hbox(None, (0, 10, 0, 0), 10)
        row.addWidget(self._form_toggle)
        row.addStretch(1)
        row.addWidget(Text('改了马上生效', 'muted'))

        self._form_body = QWidget()
        col = vbox(self._form_body, (0, 8, 0, 0), 10)
        col.addWidget(form)
        foot = hbox(None, (0, 2, 0, 0), 12)
        foot.addWidget(Button('恢复默认', 'ghost', size='sm', on_click=form.reset))
        foot.addStretch(1)
        col.addLayout(foot)
        self._form_body.setVisible(False)

        self._form_layout.addWidget(Separator())
        self._form_layout.addLayout(row)
        self._form_layout.addWidget(self._form_body)
        self._form = form
        self._form_open = False

    def _toggle_form(self) -> None:
        self._form_open = not self._form_open
        if self._form_body is not None:
            self._form_body.setVisible(self._form_open)
        if self._form_toggle is not None:
            self._form_toggle.set_icon_name(
                'chevron-down' if self._form_open else 'chevron-right'
            )

    def _sync_editors(self) -> None:
        """把配置里的当前值灌进三个框；正在编辑（有焦点）的框不动。"""
        self._ensure_form()
        config = self._config()
        for key, editor in self._editors.items():
            if editor.hasFocus():
                continue
            if config is None:
                editor.setReadOnly(True)
                continue
            editor.setReadOnly(False)
            value = _cell(config.get(key) if hasattr(config, 'get') else None)
            if editor.toPlainText() != value:
                editor.reset(value)

    def _save_key(self, key: str, text: str) -> None:
        config = self._config()
        if config is None:
            self._say('「超异象狂潮」任务还没加载，改不了配置', 'warning')
            return
        try:
            config[key] = text
        except Exception as error:  # 校验不过时框架会抛/回绝
            logger.warning(f'保存 {key} 失败：{error}')
            self._say(f'{key} 没保存成功', 'warning')
            return
        self._say(f'{key} 已保存', 'success')

    def _save_all(self) -> None:
        saved = 0
        for key, editor in self._editors.items():
            text = editor.commit()
            config = self._config()
            if config is None:
                continue
            try:
                config[key] = text
                saved += 1
            except Exception as error:
                logger.warning(f'保存 {key} 失败：{error}')
        if not self._editors:
            return
        if saved:
            self._say('筛选参数已保存', 'success')
        else:
            self._say('「超异象狂潮」任务还没加载，改不了配置', 'warning')

    # --- 记录 ---

    def _run_once(self) -> None:
        """不入队，直接按任务自己的配置跑一次。"""
        task = data.task_by_name(TASK_NAME)
        if task is None:
            self._say('任务还没加载好，稍后再试。', 'warning')
            return
        if actions.start(task, self.window()):
            self._say('已开始：超异象狂潮', 'success')

    def refresh(self) -> None:
        self._sync_editors()
        self._reload()

    def _force_reload(self) -> None:
        self._reload(force=True)
        self._say('战绩记录已刷新', 'info')

    def _reload(self, force: bool = False) -> None:
        path = history_path()
        try:
            stat = os.stat(path)
            signature = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            signature = None
        if not force and signature == self._signature:
            return
        self._signature = signature
        self._records = load_records(path)
        self._populate_filters()
        self._fill()

    def _fill(self) -> None:
        if self.table is None:
            return
        records = filter_records(
            self._records,
            self._value_of(self._boss_filter),
            self._value_of(self._preset_filter),
            self._bucket(),
        )
        self._rows = records
        self.table.setRowCount(len(records))
        for row, record in enumerate(records):
            values = (
                _cell(record.get('time')),
                _cell(record.get('boss')),
                _cell(record.get('preset')),
                _cell(record.get('score')),
            )
            for column, text in enumerate(values):
                item = self.table.item(row, column)
                if item is None:
                    item = QTableWidgetItem(text)
                    self.table.setItem(row, column, item)
                elif item.text() != text:
                    item.setText(text)
                if column in (BOSS_COLUMN, PRESET_COLUMN):
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter
                    )
                elif column == SCORE_COLUMN:
                    item.setTextAlignment(
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
        if self._empty is not None:
            self._empty.setVisible(not records)
            self._empty.set_text(
                EMPTY_TEXT if not self._records else '当前筛选没有符合的记录，把下拉换回「全部」试试。'
            )
        if self._count_label is not None:
            total = len(self._records)
            if not total:
                self._count_label.set_text('')
            elif len(records) == total:
                self._count_label.set_text(f'最近 {total} 场')
            else:
                self._count_label.set_text(f'筛出 {len(records)} 场 / 共 {total} 场')

    # --- 右键加入特殊排除 ---

    def _record_at(self, row: int):
        """表格第 row 行对应的记录（表格里只显示筛选后的行）。"""
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def _on_menu(self, pos) -> None:
        index = self.table.indexAt(pos)
        record = self._record_at(index.row()) if index.isValid() else None
        if record is None:
            return
        line = exclude_line(record)
        menu = RoundMenu(parent=self)
        action = None
        if not line:
            action = Action('这一行没有相性记录，加不了特殊排除', menu)
            action.setEnabled(False)
            menu.addAction(action)
        else:
            label = f'加入特殊排除（{line}）'
            config = self._config()
            if config is None:
                action = Action('「超异象狂潮」任务还没加载，加不了', menu)
                action.setEnabled(False)
            elif has_exclude(config.get(CONF_EXCLUDES) or '', line):
                action = Action(f'已在特殊排除里（{line}）', menu)
                action.setEnabled(False)
            else:
                action = Action(label, menu)
                action.triggered.connect(lambda _checked=False, l=line: self.add_exclude(l))
            menu.addAction(action)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def add_exclude(self, line: str) -> bool:
        """把 ``line`` 写进「特殊排除」；已存在返回 False。"""
        line = str(line or '').strip()
        config = self._config()
        if config is None or not line:
            return False
        text = config.get(CONF_EXCLUDES) or ''
        if has_exclude(text, line):
            return False
        try:
            config[CONF_EXCLUDES] = append_exclude(text, line)
        except Exception as error:
            logger.warning(f'写入特殊排除失败：{error}')
            return False
        self._sync_editors()
        self._say(f'已加入特殊排除：{line}', 'success')
        return True

    # --- 提示 ---

    def _say(self, text: str, kind: str = 'info') -> None:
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
