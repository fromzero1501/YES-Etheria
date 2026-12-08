"""任务日志: every run of a task, each in its own block.

What keeps two tasks apart is the run the line was written in (see
``src/ui/task_log.py``), not where a blank line happened to land: one card is
one run, and inside 一键完成日常 each item gets its own heading.  A card shows
the run's last lines; the whole run is in ``logs/task_log/``.
"""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QFrame, QPlainTextEdit, QWidget

from src.ui import task_log
from src.ui.shell import theme
from src.ui.shell.page import Page, pill
from src.ui.shell.widgets import (
    Button,
    Card,
    StateIcon,
    Text,
    clear_layout,
    empty_state,
    fmt_duration,
    hbox,
    t,
    vbox,
)

VIEW_HEIGHT = 300
# A body shows this many of the run's last lines (the file keeps every one).
SHOWN = 600

STATE = {
    task_log.RUN: "run",
    task_log.DONE: "done",
    task_log.STOPPED: "skip",
    task_log.FAILED: "fail",
}
TONE = {
    task_log.RUN: "run",
    task_log.DONE: "ok",
    task_log.STOPPED: "warn",
    task_log.FAILED: "bad",
}
# A saved run's state is the word written into its file.
SAVED_STATE = {"完成": "done", "已停止": "skip", "有报错": "fail", "运行中": "run"}


def _clock_text(stamp: str) -> str:
    """'2026-12-08 15:07:22' -> '15:07:22' (the date is in the day heading)."""
    parts = str(stamp or "").split(" ")
    return parts[-1] if parts else ""


def _level_colour(level: str):
    if level in ("ERROR", "CRITICAL"):
        return theme.color("bad")
    if level == "WARNING":
        return theme.color("warn")
    return theme.color("ink2")


class TaskLogPage(Page):
    """The runs kept in memory (this session) and the saved ones behind them."""

    interval = 1500

    def __init__(self, parent=None):
        super().__init__(
            "shellTaskLog",
            t("任务日志"),
            t("每个任务单独一段；一键完成日常里的每一项也各自分开，不会连在一起"),
        )
        self.add_action(
            Button(t("打开日志文件夹"), "secondary", "folder-open", on_click=self._open_folder)
        )
        self._list = vbox(None, (0, 0, 0, 0), 14)
        self.body.addLayout(self._list)
        self.body.addStretch(1)

        self._expanded: set[str] = set()
        self._collapsed: set[str] = set()
        self._bodies: dict[str, QPlainTextEdit] = {}
        self._cursors: dict[str, tuple[int, int]] = {}
        self._shown: dict[str, int] = {}
        self._signature = None

    # ------------------------------------------------------------- styling

    def apply_style(self) -> None:
        super().apply_style()
        self.setStyleSheet(
            theme.style_sheet()
            + f'QPlainTextEdit#taskLogView {{ background: {theme.color("inset").name()};'
            f' color: {theme.color("ink2").name()};'
            f' border: 1px solid {theme.color("line").name()};'
            f" border-radius: 8px; padding: 8px; font-size: 12px; }}"
        )
        # The colours already written into the bodies belong to the old theme:
        # rebuild them on the next tick.
        self._signature = None

    # ------------------------------------------------------------ refresh

    def refresh(self) -> None:
        live = task_log.runs()
        saved = task_log.saved_runs()
        signature = (
            tuple(run.seq for run in live),
            tuple(
                (len(run.blocks), len(run.blocks[-1].lines) if run.blocks else 0, run.ended)
                for run in live
            ),
            tuple(item.path for item in saved),
        )
        if signature != self._signature:
            self._signature = signature
            self._rebuild(live, saved)
        else:
            self._follow(live)

    def _rebuild(self, live, saved) -> None:
        clear_layout(self._list)
        self._bodies.clear()
        self._cursors.clear()
        self._shown.clear()
        if not live and not saved:
            card = Card(self)
            empty_state(
                card,
                "scroll-text",
                t("还没有跑过任务"),
                t("跑一个任务后，它的日志会单独出现在这里；不同任务之间不会连在一起。"),
            )
            self._list.addWidget(card)
            return
        if live and not self._expanded and not self._collapsed:
            # The run that just went (or is going) is the one to look at.
            self._expanded.add(self._key(live[-1]))
        for run in reversed(live):
            self._list.addWidget(self._live_card(run))
        for item in saved:
            self._list.addWidget(self._saved_card(item))

    # ------------------------------------------------------------- cards

    @staticmethod
    def _key(run) -> str:
        return f"live:{run.seq}"

    @staticmethod
    def _file_key(item) -> str:
        return f"file:{item.path}"

    def _head(self, box, state: str, title: str, tone: str | None, word: str) -> None:
        head = hbox(None, (0, 0, 0, 0), 10)
        head.addWidget(StateIcon(state, 16))
        head.addWidget(Text(title, "card_title"), 1)
        head.addWidget(pill(t(word), tone))
        box.addLayout(head)

    def _live_card(self, run) -> Card:
        key = self._key(run)
        card = Card()
        box = vbox(card, (16, 12, 16, 12), 8)
        self._head(
            box,
            STATE.get(run.ended, "wait"),
            run.name,
            TONE.get(run.ended),
            task_log.RUN_WORDS.get(run.ended, ""),
        )

        meta = hbox(None, (0, 0, 0, 0), 10)
        parts = [datetime.fromtimestamp(run.started).strftime("%m/%d %H:%M:%S.%f")[:-3]]
        if run.finished is not None:
            parts.append(t("用时") + " " + fmt_duration(max(0.0, run.finished - run.started)))
        else:
            parts.append(t("进行中"))
        parts.append(f"{run.lines} 行")
        if len(run.blocks) > 1:
            parts.append(f"{len(run.blocks)} 段")
        meta.addWidget(Text(" · ".join(parts), "muted", elide=True), 1)
        meta.addWidget(
            Button(
                t("收起") if self._is_open(run) else t("详情"),
                "ghost",
                size="sm",
                on_click=lambda _k=key: self._toggle(_k),
            )
        )
        box.addLayout(meta)

        holder = QWidget(card)
        holder_box = vbox(holder, (0, 0, 0, 0), 6)
        box.addWidget(holder)
        if self._is_open(run):
            view = self._make_view(holder)
            holder_box.addWidget(view)
            self._render(view, run.blocks)
            self._bodies[key] = view
            self._cursors[key] = self._cursor_of(run)
        return card

    def _saved_card(self, item) -> Card:
        key = self._file_key(item)
        card = Card()
        box = vbox(card, (16, 12, 16, 12), 8)
        state = SAVED_STATE.get(item.ended, "wait")
        tone = {"done": "ok", "skip": "warn", "fail": "bad", "run": "run"}.get(state)
        self._head(box, state, item.name, tone, item.ended or "")

        meta = hbox(None, (0, 0, 0, 0), 10)
        parts = [
            f"{_clock_text(item.started)} – {_clock_text(item.finished)}",
            f"{item.lines} 行",
        ]
        meta.addWidget(Text(" · ".join(parts), "muted", elide=True), 1)
        meta.addWidget(
            Button(
                t("收起") if key in self._expanded else t("详情"),
                "ghost",
                size="sm",
                on_click=lambda _k=key: self._toggle(_k),
            )
        )
        box.addLayout(meta)

        holder = QWidget(card)
        holder_box = vbox(holder, (0, 0, 0, 0), 6)
        box.addWidget(holder)
        if key in self._expanded:
            view = self._make_view(holder)
            holder_box.addWidget(view)
            self._render_saved(view, task_log.read_saved(item.path))
            self._bodies[key] = view
        return card

    # -------------------------------------------------------------- bodies

    def _make_view(self, parent) -> QPlainTextEdit:
        view = QPlainTextEdit(parent)
        view.setObjectName("taskLogView")
        view.setReadOnly(True)
        view.setUndoRedoEnabled(False)
        view.setFrameShape(QFrame.NoFrame)
        view.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        view.setMaximumBlockCount(task_log.MAX_LINES + 80)
        view.setFixedHeight(VIEW_HEIGHT)
        view.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        return view

    def _render(self, view: QPlainTextEdit, blocks) -> None:
        view.clear()
        total = sum(len(block.lines) for block in blocks)
        omitted = max(0, total - SHOWN)
        if omitted:
            self._append(
                view,
                t("…前面 {n} 行省略，完整内容在日志文件夹里…").replace("{n}", str(omitted)),
                theme.color("ink3"),
            )
        skip = omitted
        for block in blocks:
            if block.name and skip < len(block.lines):
                self._append(view, f"── {block.name} ──", theme.color("ink"), bold=True)
            for entry in block.lines:
                if skip > 0:
                    skip -= 1
                    continue
                self._append_entry(view, entry)
        # keep the newest line in sight
        bar = view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _render_saved(self, view: QPlainTextEdit, lines) -> None:
        view.clear()
        shown = lines[-SHOWN:]
        if len(lines) > len(shown):
            self._append(
                view,
                t("…前面 {n} 行省略，完整内容在日志文件夹里…").replace(
                    "{n}", str(len(lines) - len(shown))
                ),
                theme.color("ink3"),
            )
        for line in shown:
            if line.startswith("[子项]"):
                self._append(view, line, theme.color("ink"), bold=True)
            else:
                colour = theme.color("ink2")
                if " ERROR " in f" {line} " or " CRITICAL " in f" {line} ":
                    colour = theme.color("bad")
                elif " WARNING " in f" {line} ":
                    colour = theme.color("warn")
                self._append(view, line, colour)

    @staticmethod
    def _append(view: QPlainTextEdit, text: str, colour, bold: bool = False) -> None:
        cursor = QTextCursor(view.document())
        cursor.movePosition(QTextCursor.End)
        fmt = QTextCharFormat()
        fmt.setForeground(QBrush(colour))
        if bold:
            fmt.setFontWeight(700)
        cursor.insertText(text + "\n", fmt)

    def _append_entry(self, view: QPlainTextEdit, entry) -> None:
        when, level, module, text = entry
        clock = datetime.fromtimestamp(when).strftime("%H:%M:%S.%f")[:-3]
        body = f"{clock}  {level:<7} {module + ': ' if module else ''}{text}"
        self._append(view, body, _level_colour(level))

    # ------------------------------------------------------------ following

    @staticmethod
    def _cursor_of(run) -> tuple[int, int]:
        if not run.blocks:
            return (0, 0)
        return (len(run.blocks), len(run.blocks[-1].lines))

    def _follow(self, live) -> None:
        """Add what a running card gained since the last tick (no rebuild)."""
        for run in live:
            key = self._key(run)
            view = self._bodies.get(key)
            if view is None:
                continue
            old = self._cursors.get(key)
            now = self._cursor_of(run)
            if old is None or now == old:
                self._cursors[key] = now
                continue
            if now[0] != old[0] or self._shown.get(key, 0) + (now[1] - old[1]) > SHOWN:
                # A new item opened (or the body is full): draw it again.
                self._render(view, run.blocks)
                self._shown[key] = min(sum(len(b.lines) for b in run.blocks), SHOWN)
            else:
                block = run.blocks[-1]
                if block.name and old[1] == 0:
                    self._append(view, f"── {block.name} ──", theme.color("ink"), bold=True)
                for entry in block.lines[old[1]:]:
                    self._append_entry(view, entry)
                self._shown[key] = self._shown.get(key, 0) + (now[1] - old[1])
            self._cursors[key] = now
            bar = view.verticalScrollBar()
            bar.setValue(bar.maximum())

    def _is_open(self, run) -> bool:
        # A run still going is open unless the user folded it away themselves,
        # so a task that starts while you are watching shows up unfolded.
        key = self._key(run)
        if key in self._collapsed:
            return False
        if run.finished is None:
            return True
        return key in self._expanded

    def _toggle(self, key: str) -> None:
        if key in self._expanded or (key not in self._collapsed and key.startswith("live:")):
            self._expanded.discard(key)
            self._collapsed.add(key)
        else:
            self._collapsed.discard(key)
            self._expanded.add(key)
        self._signature = None
        self.refresh()

    # -------------------------------------------------------------- actions

    def _open_folder(self) -> None:
        try:
            from src.ui import log_folder

            log_folder.open_log_folder()
        except Exception as exc:
            from ok import Logger

            Logger.get_logger(__name__).warning(f"log folder could not open: {exc}")
