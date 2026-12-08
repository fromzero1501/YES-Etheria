"""Each run's own log lines, kept in the run they were written in.

The 任务日志 page has one requirement that decides the whole design: two tasks
must never share one block of text.  Matching the text afterwards ("the line
after a 开始 belongs to the next task") puts a line under the wrong task as
soon as a task prints nothing for a while or a helper module logs in between,
so a line is stamped with the run that was open when it was written:

* a run opens when ``ok`` makes a task the current task and closes when it
  stops being it;
* inside 一键完成日常 one block opens per item, taken from the report the
  batch fills while it runs, so its 13 items are 13 blocks instead of one
  long stream;
* lines written outside any run (startup, update check, window resize) are
  dropped — this page is about what the tasks did.

A finished run is written to ``logs/task_log/<day>/`` and the page lists the
last week of those files, so a restart does not empty the page.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from ok import Logger
from ok.core.events import communicate
from PySide6.QtCore import QObject, QTimer

logger = Logger.get_logger(__name__)

# A run keeps this many lines per block; older ones go (the file keeps them).
MAX_RUNS = 20
MAX_LINES = 2000
# How often the open run is checked (a run that stopped is closed and saved).
TICK_MS = 700
KEEP_DAYS = 7
FOLDER = "task_log"

# Run end states (the page maps them to words and colours).
RUN = "run"
DONE = "done"
STOPPED = "stopped"
FAILED = "failed"

RUN_WORDS = {RUN: "运行中", DONE: "完成", STOPPED: "已停止", FAILED: "有报错"}


@dataclass
class Block:
    """One stretch of one run: the task itself (``name == ""``) or one item
    of 一键完成日常 (``name`` = the item's name)."""

    name: str = ""
    started: float = 0.0
    lines: list = field(default_factory=list)


@dataclass
class Run:
    seq: int
    name: str
    started: float
    task: object | None = None
    ended: str = RUN
    finished: float | None = None
    blocks: list = field(default_factory=list)

    @property
    def lines(self) -> int:
        return sum(len(block.lines) for block in self.blocks)

    @property
    def closed(self) -> bool:
        return self.finished is not None


@dataclass
class SavedRun:
    """A run file from an earlier session (or an earlier run today)."""

    path: str
    name: str
    started: str
    finished: str
    ended: str
    lines: int


def split_message(message: str) -> tuple[str, str]:
    """``DungeonTask:left_click …`` -> ``("DungeonTask", "left_click …")``.

    ``Logger.info`` prefixes every message with the module name, so a line
    can say which module printed it without another field in the record.
    """
    head, sep, rest = message.partition(":")
    if sep and head and " " not in head and len(head) <= 32:
        return head, rest
    return "", message


def current_task():
    """The task ``ok`` is running now (None between runs)."""
    try:
        from ok import og

        executor = getattr(og, "executor", None)
        return getattr(executor, "current_task", None)
    except Exception:
        return None


def _is_trigger(task) -> bool:
    """自动登录游戏 is made the current task every second for its check."""
    try:
        from ok import og

        triggers = getattr(getattr(og, "executor", None), "trigger_tasks", None) or ()
        return any(task is each for each in triggers)
    except Exception:
        return False


def _child_now() -> str:
    """The 一键完成日常 item running now (its display name), or "".

    Read from the report the batch fills while it runs — the same pointer the
    今日报表 page follows.  Read without the copy ``run_report.active()``
    makes: this is called for every log line.
    """
    try:
        from src.tasks import run_report

        active = getattr(run_report, "_active", None)
        if not isinstance(active, dict):
            return ""
        key = active.get("current")
        if not key:
            return ""
        for row in active.get("rows") or ():
            if isinstance(row, dict) and row.get("key") == key:
                return str(row.get("name") or key)
        return str(key)
    except Exception:
        return ""


def _log_folder() -> Path:
    from src.ui.log_folder import log_folder_path

    return log_folder_path() / FOLDER


def _safe_name(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\s]+', "_", str(name or "task")).strip("_")
    return cleaned[:40] or "task"


def _clock(ts: float | None) -> str:
    if not ts:
        return "-"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


SESSION_FILES: set[str] = set()


def _write(run: Run) -> None:
    day = datetime.fromtimestamp(run.started).strftime("%Y-%m-%d")
    stamp = datetime.fromtimestamp(run.started).strftime("%H%M%S")
    folder = _log_folder() / day
    try:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{stamp}_{_safe_name(run.name)}.log"
        out = [
            f"# 任务：{run.name}",
            f"# 开始：{_clock(run.started)}",
            f"# 结束：{_clock(run.finished)}",
            f"# 结果：{RUN_WORDS.get(run.ended, run.ended)}",
            f"# 行数：{run.lines}",
        ]
        for block in run.blocks:
            if block.name:
                out.append(f"[子项] {block.name}")
            for when, level, module, text in block.lines:
                head = f"{module}: " if module else ""
                out.append(
                    f"{datetime.fromtimestamp(when).strftime('%H:%M:%S.%f')[:-3]} "
                    f"{level:<7} {head}{text}"
                )
        path.write_text("\n".join(out) + "\n", encoding="utf-8")
        SESSION_FILES.add(str(path))
    except OSError as exc:
        logger.warning(f"task log file not written: {exc}")


class _Sink(logging.Handler):
    """A read-only listener on the ``ok`` logger (the file log is untouched)."""

    def __init__(self, owner: "RunLogs"):
        super().__init__(logging.INFO)
        self._owner = owner
        self.setFormatter(logging.Formatter("%(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self._owner.capture(record.created, record.levelno, record.getMessage())
        except Exception:  # a broken listener must never break a run
            pass


class RunLogs(QObject):
    """Collects the runs' lines; one instance lives as long as the window."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._lock = threading.RLock()
        self._runs: list[Run] = []
        self._open: Run | None = None
        self._seq = 0
        self._sink: _Sink | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(TICK_MS)
        self._timer.timeout.connect(self._tick)

    # ------------------------------------------------------------- lifecycle

    def begin(self) -> None:
        if self._sink is None:
            sink = _Sink(self)
            logging.getLogger("ok").addHandler(sink)
            self._sink = sink
        communicate.notification.connect(self._on_notification)
        communicate.task_done.connect(self._on_task_done)
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
        communicate.notification.disconnect(self._on_notification)
        communicate.task_done.disconnect(self._on_task_done)
        if self._sink is not None:
            logging.getLogger("ok").removeHandler(self._sink)
            self._sink = None
        with self._lock:
            if self._open is not None:
                self._close(self._open)

    # -------------------------------------------------------------- capture

    def capture(self, when: float, level: int, message: str) -> None:
        if level < logging.INFO:
            return
        module, text = split_message(message)
        with self._lock:
            task = current_task()
            run = self._open
            if run is not None and run.task is not task:
                # The previous run is over (a stop or error path that never
                # said so): close it here, or this line lands in it.
                self._close(run)
                run = None
            if run is None:
                run = self._open_run(task)
            if run is None:
                return
            block = self._block_for(run)
            block.lines.append((when, logging.getLevelName(level), module, text))
            if len(block.lines) > MAX_LINES:
                del block.lines[: len(block.lines) - MAX_LINES]

    def _open_run(self, task=None) -> Run | None:
        if task is None:
            task = current_task()
        if task is None or _is_trigger(task):
            return None
        self._seq += 1
        run = Run(
            seq=self._seq,
            name=str(getattr(task, "name", "") or type(task).__name__),
            started=time.time(),
            task=task,
            blocks=[Block()],
        )
        if self._open is not None:
            # A task that never said it stopped (an error path): close it here
            # rather than let the new run's lines join it.
            self._close(self._open)
        self._runs.append(run)
        if len(self._runs) > MAX_RUNS:
            del self._runs[: len(self._runs) - MAX_RUNS]
        self._open = run
        return run

    def _block_for(self, run: Run) -> Block:
        name = _child_now()
        last = run.blocks[-1] if run.blocks else None
        if last is not None and last.name == name:
            return last
        block = Block(name=name, started=time.time())
        run.blocks.append(block)
        return block

    # ---------------------------------------------------------------- watch

    def _tick(self) -> None:
        try:
            self._advance()
        except Exception as exc:  # never let the watchdog close the window
            logger.error("task log watch failed", exc)

    def _advance(self) -> None:
        with self._lock:
            run = self._open
            if run is None:
                self._open_run()
                return
            task = run.task
            alive = (
                task is not None
                and bool(getattr(task, "running", False))
                and current_task() is task
            )
            if not alive:
                self._close(run)

    def _close(self, run: Run) -> None:
        if run.finished is None:
            # The last line it printed is when it really stopped; the tick or
            # the next run's first line can be a few seconds later.
            stamps = [block.lines[-1][0] for block in run.blocks if block.lines]
            run.finished = max(stamps) if stamps else time.time()
            if run.finished < run.started:
                run.finished = time.time()
            if run.ended == RUN:
                run.ended = self._end_state(run)
        if self._open is run:
            self._open = None
        if run.name and run.lines:
            _write(run)

    @staticmethod
    def _end_state(run: Run) -> str:
        for block in run.blocks:
            for line in block.lines:
                if line[1] in ("ERROR", "CRITICAL"):
                    return FAILED
        return DONE

    # --------------------------------------------------------------- events

    def _on_notification(self, *args, **kwargs) -> None:
        """ok says 'Stopped' when the player stops a run."""
        message = args[0] if args else kwargs.get("message")
        name = args[1] if len(args) > 1 else kwargs.get("task_name")
        error = args[2] if len(args) > 2 else kwargs.get("error", False)
        with self._lock:
            run = self._open
            if run is None:
                return
            if name and str(name) != run.name:
                return
            if str(message) == "Stopped":
                if run.ended in (RUN, DONE):
                    run.ended = STOPPED
            elif error:
                run.ended = FAILED

    def _on_task_done(self, *args, **kwargs) -> None:
        task = args[0] if args else kwargs.get("task")
        with self._lock:
            run = self._open
            if run is not None and run.task is task:
                self._close(run)

    # --------------------------------------------------------------- readers

    def runs(self) -> list[Run]:
        """The runs kept in memory, oldest first (live objects: read only)."""
        with self._lock:
            return list(self._runs)


_logs: RunLogs | None = None


def start(window) -> RunLogs | None:
    """Listen to the ``ok`` logger for the life of this window."""
    global _logs
    if _logs is not None:
        return _logs
    try:
        logs = RunLogs(window)
        logs.begin()
    except Exception as exc:
        logger.error("task log could not start", exc)
        return None
    window._etheria_task_log = logs
    _logs = logs
    return logs


def runs() -> list[Run]:
    return _logs.runs() if _logs is not None else []


_saved_cache: tuple[float, list[SavedRun]] | None = None


def saved_runs(days: int = KEEP_DAYS) -> list[SavedRun]:
    """Run files of the last ``days`` days (newest first), 5 s cached."""
    global _saved_cache
    now = time.time()
    if _saved_cache is not None and now - _saved_cache[0] < 5.0:
        return _saved_cache[1]
    found: list[SavedRun] = []
    root = _log_folder()
    try:
        folders = sorted(root.glob("*"), reverse=True)[:days]
    except OSError:
        folders = []
    for folder in folders:
        if not folder.is_dir():
            continue
        try:
            files = sorted(folder.glob("*.log"), reverse=True)
        except OSError:
            continue
        for path in files:
            if str(path) in SESSION_FILES:
                continue
            item = _read_head(path)
            if item is not None:
                found.append(item)
    found.sort(key=lambda item: item.started, reverse=True)
    _saved_cache = (now, found)
    return found


def _read_head(path: Path) -> SavedRun | None:
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            head = [handle.readline().strip() for _ in range(5)]
    except OSError:
        return None
    fields = {}
    for line in head:
        if line.startswith("# ") and "：" in line:
            key, _, value = line[2:].partition("：")
            fields[key.strip()] = value.strip()
    name = fields.get("任务", "")
    if not name:
        return None
    try:
        lines = int(fields.get("行数", "0") or 0)
    except ValueError:
        lines = 0
    return SavedRun(
        path=str(path),
        name=name,
        started=fields.get("开始", ""),
        finished=fields.get("结束", ""),
        ended=fields.get("结果", ""),
        lines=lines,
    )


def read_saved(path: str) -> list[str]:
    """The lines of a run file (the 5 header lines are dropped)."""
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        logger.warning(f"task log file not read: {exc}")
        return []
    return [line for line in lines[5:] if line][: MAX_LINES * 8]
