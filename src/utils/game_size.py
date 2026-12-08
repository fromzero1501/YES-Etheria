"""Game sizes the tool is built and tested for, and what happens on others.

A player on 2026-10-09 ran the game in a smaller window: the tool started
anyway (ok-script accepts any 16:9 size from 1280x720 up), the shrunken
cartridge numbers and buttons were never recognised, and 跑图 slid the
cartridge bar and clicked the map's back button for minutes on end.  Leo
(2026-10-09) chose 「提醒但照跑」, then asked for it to be solved, not only
warned about (the player's window was 1467x824).  So a run first sets the
game to 1920x1080 itself, the way 首页「游戏视窗大小」「调整」 does, and
warns only when that cannot be done (a screen smaller than 1920x1080).

A player on 2026-11-27: 「开自动会自己把窗口变成全屏，能不能窗口」.  On a
1920x1080 screen a framed 1920x1080 window does not fit above the taskbar,
so the resize takes the title bar off and the game covers the whole screen
(a maximised game window there is 1920x1009 or so, also too small).  The
size is still needed for the run, so when the run ends the window is put
back exactly as it was (``fixed_for_run``), and the notice says so.
"""

from __future__ import annotations

import atexit
import contextlib
import itertools
import json
import threading
import time
from pathlib import Path

from ok import Logger

ROOT = Path(__file__).resolve().parents[2]

logger = Logger.get_logger(__name__)

SUPPORTED_SIZES = ((1920, 1080), (2560, 1440), (3840, 2160))
# The smallest supported size: the one most screens fit, and it takes the
# least of the screen from a player who wanted a small window.
FIX_SIZE = (1920, 1080)
# The picture the tool captures follows the new window size within a frame
# or two; give it this long before the run starts.
FIX_SETTLE_SECONDS = 3.0
# A window sized by hand can be a pixel or two off.
TOLERANCE = 2
# One notice is enough while the batch's children and the scheduler's
# retries each start on the same window.
NOTIFY_GAP_SECONDS = 600.0

_last_notified = {"at": 0.0}
# A resize that failed is not tried again for each child of the same batch.
_last_failed_fix = {"at": 0.0}
# The last resize a run made: what to put back when that run ends.
_to_restore: dict = {}
_restore_ids = itertools.count(1)
# 2026-12-07: 跑前自动调整画面大小可以在「设置」里关掉；关掉后只提醒，不动窗口。
_SETTINGS_FILE = ROOT / "configs" / "game_size.json"
_AUTO_KEY = "auto_resize"
# 上一次没还回去的窗口（进程退出、最小化、被别的程序改过）：下次启动补还一次。
_PENDING_FILE = ROOT / "configs" / "game_window_pending.json"


def supported(width: int, height: int) -> bool:
    return any(
        abs(int(width) - w) <= TOLERANCE and abs(int(height) - h) <= TOLERANCE
        for w, h in SUPPORTED_SIZES
    )


def current_size(executor) -> tuple[int, int] | None:
    """The game's client size, None while no game window is known."""
    manager = getattr(executor, "device_manager", None)
    # The captured picture's size first: what every recognition works on
    # (ok's own 16:9 check reads the same).
    method = getattr(manager, "capture_method", None)
    try:
        connected = method is not None and (
            not hasattr(method, "connected") or method.connected()
        )
    except Exception:
        connected = False
    if connected:
        width = int(getattr(method, "width", 0) or 0)
        height = int(getattr(method, "height", 0) or 0)
        if width > 0 and height > 0:
            return width, height
    window = getattr(manager, "hwnd_window", None)
    if window is None or not getattr(window, "exists", False):
        return None
    width = int(getattr(window, "width", 0) or 0)
    height = int(getattr(window, "height", 0) or 0)
    if width <= 0 or height <= 0:
        return None
    return width, height


def unsupported_size(executor) -> tuple[int, int] | None:
    """The game's size when it is one the tool does not support, else None."""
    size = current_size(executor)
    if size is None or supported(*size):
        return None
    return size


def stream_hint(size: tuple[int, int]) -> str:
    """For a game that is not 16:9: a stream to a tablet or phone turns the
    PC screen into that device's shape, and the game with it (player v0.4.26
    2026-12-02: Sunshine 基地版 to an iPad, game 1296×972 = 4:3, then 跑商's
    shop back did nothing).  "" for a 16:9 size."""
    width, height = size
    if not width or not height or abs(width / height - 16 / 9) <= 0.02:
        return ""
    return (
        "画面不是 16:9：如果正在用 Sunshine、Moonlight 之类串流到 iPad 或手机，"
        "串流会把电脑屏幕改成那台设备的比例，请在串流软件里把分辨率设成 16:9"
        "（例如 1920×1080），或结束串流后再跑。"
    )


def message(size: tuple[int, int], reason: str = "") -> str:
    head = (
        f"游戏画面是 {size[0]}×{size[1]}，不是 1920×1080、2560×1440、3840×2160，"
        "很容易认不准、卡住，任务很可能失败。"
    ) + stream_hint(size)
    if "窗口模式" in reason:
        # The game's own 全屏 keeps it at the screen's size (a 16:10 screen,
        # 2026-10-12): the reason already says what to change in the game,
        # and 「改成全屏」 would be the wrong advice.
        return f"{head}没能自动调成 1920×1080：{reason}这次照常执行。"
    why = f"没能自动调成 1920×1080（{reason}）。" if reason else ""
    return (
        f"{head}{why}建议把游戏改成全屏，或在首页「游戏视窗大小」"
        "按「调整」。这次照常执行。"
    )


def fixed_message(size: tuple[int, int], covers_screen: bool = False) -> str:
    text = (
        f"游戏画面原本是 {size[0]}×{size[1]}，这个大小容易认不准，"
        "已自动调成 1920×1080"
    )
    if covers_screen:
        text += "（屏幕放不下带标题栏的 1920×1080 窗口，跑的时候会铺满屏幕）"
    return text + "，跑完会改回原来的窗口。"


def restored_message() -> str:
    return "跑完了，游戏窗口已改回原来的大小。"


def resize_to_fix(executor) -> str:
    """Set the game window to ``FIX_SIZE``; "" when done, else why not."""
    try:
        from src.ui.manual_resolution import resize_game_window
    except Exception as exc:  # pragma: no cover - Windows-only imports
        return str(exc) or type(exc).__name__
    manager = getattr(executor, "device_manager", None)
    if manager is None:
        return "没有连接游戏"
    try:
        # executor=None: this runs at the start of the run itself, before it
        # clicks anything, so the 「任务正在运行」 check does not apply.
        result = resize_game_window(manager, FIX_SIZE, executor=None)
    except Exception as exc:
        return str(exc) or type(exc).__name__
    if getattr(result, "changed", False):
        _to_restore.clear()
        _to_restore.update(
            id=next(_restore_ids),
            manager=manager,
            result=result,
            borderless=bool(getattr(result, "borderless", False)),
        )
        # 2026-12-07: 记录写在改窗口的**当下**，而不是等还不了才写——玩家提前终止、
        # 进程被杀、执行器被最小化暂停时，收尾的 finally 可能根本不跑，窗口就留在
        # 跑任务的尺寸上。有了这条，下次启动一定能补还。
        remember_pending(_to_restore)
    return ""


def put_back(entry: dict) -> str:
    """Give the window back the size and frame it had before ``entry``'s resize."""
    try:
        from src.ui.manual_resolution import restore_game_window
    except Exception as exc:  # pragma: no cover - Windows-only imports
        return str(exc) or type(exc).__name__
    try:
        return restore_game_window(entry["manager"], entry["result"])
    except Exception as exc:
        return str(exc) or type(exc).__name__


def _refresh_capture(executor) -> None:
    """The capture's size only follows the window on a new frame; nothing
    else captures before the run starts (audit #65: a resize that took was
    reported as failed and not tried again for ten minutes)."""
    method = getattr(getattr(executor, "device_manager", None), "capture_method", None)
    get_frame = getattr(method, "get_frame", None)
    if callable(get_frame):
        try:
            get_frame()
        except Exception:
            pass


def _wait_for_supported(executor, sleep, monotonic) -> bool:
    deadline = monotonic() + FIX_SETTLE_SECONDS
    while True:
        _refresh_capture(executor)
        size = current_size(executor)
        if size is not None and supported(*size):
            return True
        if monotonic() >= deadline:
            return False
        sleep(0.2)


def should_notify(now: float | None = None) -> bool:
    now = time.monotonic() if now is None else now
    if _last_notified["at"] and now - _last_notified["at"] < NOTIFY_GAP_SECONDS:
        return False
    _last_notified["at"] = now
    return True


NOTICE_KEY = "画面大小提醒"


def fix_or_warn(task, *, resize=None, sleep=time.sleep, monotonic=time.monotonic) -> bool:
    """Before a run: set an untested game size to 1920x1080, else tell the user.

    True when the game is still at an untested size; the run goes on either way.
    """
    executor = getattr(task, "executor", None)
    manager = getattr(executor, "device_manager", None)
    # 2026-12-07: 只在「本次进程里没有正在生效的固定」时才补还遗留文件。
    # resize_to_fix 改窗口的当下就会落盘（崩溃补还要用），那条记录代表的是
    # **本次运行自己的**固定，不是上次没还完的遗留；这里若无条件 recover，
    # 内层阶段一进来就会把自己这一轮刚固定的窗口还回去（窗口在全屏与原始
    # 大小之间来回抖动，见 22:46 日志）。
    if not _to_restore:
        recover_pending(manager)
    size = unsupported_size(executor)
    if size is None:
        return False
    if not auto_resize():
        text = message(size, "设置里关掉了「跑前自动调整画面大小」")
        task.info_set(NOTICE_KEY, text)
        task.log_warning(text, notify=should_notify())
        return True
    now = monotonic()
    if _last_failed_fix["at"] and now - _last_failed_fix["at"] < NOTIFY_GAP_SECONDS:
        reason = _last_failed_fix.get("reason", "")
    else:
        reason = (resize or resize_to_fix)(executor)
    if not reason:
        if _wait_for_supported(executor, sleep, monotonic):
            text = fixed_message(size, bool(_to_restore.get("borderless")))
            task.info_set(NOTICE_KEY, text)
            task.log_info(text, notify=True)
            return False
        after = current_size(executor)
        reason = f"调整后画面是 {after[0]}×{after[1]}" if after else "调整后读不到画面大小"
    if not _last_failed_fix["at"] or now - _last_failed_fix["at"] >= NOTIFY_GAP_SECONDS:
        _last_failed_fix.update(at=now, reason=reason)
    text = message(size, reason)
    task.info_set(NOTICE_KEY, text)
    task.log_warning(text, notify=should_notify())
    return True


@contextlib.contextmanager
def fixed_for_run(task, *, restore=None, **fix_kwargs):
    """``fix_or_warn`` before the run; the window put back when the run ends.

    Only the outermost run puts it back: 一键日常's children and the stages a
    task runs inside itself (伊瑟基础检查) find the size already fixed and
    leave it to the run the player actually started.  The run's end includes a
    Stop and an error.
    """
    global _RUN_DEPTH
    with _RESTORE_LOCK:
        outer = _RUN_DEPTH == 0
        _RUN_DEPTH += 1
    before = _to_restore.get("id")
    mine = None
    owner = False
    try:
        fix_or_warn(task, **fix_kwargs)
        mine = _to_restore.get("id")
        # 内层一律不还：它退出时外层还在跑，还了窗口就把整场任务留在原始大小上。
        owner = outer and mine is not None and mine != before
        yield
    finally:
        with _RESTORE_LOCK:
            _RUN_DEPTH = max(0, _RUN_DEPTH - 1)
        if owner and mine is not None and _to_restore.get("id") == mine:
            give_back_now(task, restore=restore)


def give_back_now(task, *, restore=None) -> None:
    """Put a run's resized window back now, e.g. before 做完关闭游戏 closes
    the game, so the game keeps the player's own size for its next start."""
    if not _to_restore:
        return
    entry = dict(_to_restore)
    _to_restore.clear()
    why = (restore or put_back)(entry)
    try:
        if not why:
            forget_pending()
            task.info_set(NOTICE_KEY, restored_message())
            task.log_info(restored_message())
        else:
            # 还不了（最小化、进程马上要退出、窗口被别人改过）：记下来，下次启动补还。
            remember_pending(entry)
            task.log_info(f"游戏窗口没有改回原来的大小：{why}")
    except Exception:
        pass


def _read_settings() -> dict:
    try:
        data = json.loads(_SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def auto_resize() -> bool:
    """跑前自动把画面调到 1920×1080（设置 → 跑前自动调整画面大小，默认开）。"""
    return bool(_read_settings().get(_AUTO_KEY, True))


def set_auto_resize(on: bool) -> None:
    saved = _read_settings()
    saved[_AUTO_KEY] = bool(on)
    try:
        _SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        _SETTINGS_FILE.write_text(json.dumps(saved), encoding="utf-8")
    except OSError as exc:
        logger.warning(f"game size: setting not saved ({exc})")


def _jsonable(value):
    """A window placement as JSON: tuples (of tuples) become lists, ints stay."""
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return int(value) if isinstance(value, (int, float)) else value


def _from_json(value):
    """The reverse of ``_jsonable``: lists become the tuples win32 expects."""
    if isinstance(value, list):
        return tuple(_from_json(item) for item in value)
    return value


class _PendingResult:
    """A resize remembered on disk: the fields ``restore_game_window`` reads."""

    changed = True

    def __init__(self, data: dict):
        self.hwnd = int(data.get("hwnd", 0) or 0)
        self.width = int(data.get("width", 0) or 0)
        self.height = int(data.get("height", 0) or 0)
        self.original_style = data.get("original_style")
        rect = data.get("original_rect") or ()
        self.original_rect = tuple(int(value) for value in rect) or None
        placement = data.get("original_placement")
        self.original_placement = _from_json(placement) if placement else None
        self.borderless = bool(data.get("borderless", False))


def remember_pending(entry: dict) -> None:
    """Save a resize the run could not put back, for the next start to finish."""
    result = entry.get("result")
    hwnd = int(getattr(result, "hwnd", 0) or 0)
    if not hwnd:
        return
    rect = tuple(int(value) for value in (getattr(result, "original_rect", None) or ()))
    placement = getattr(result, "original_placement", None)
    data = {
        "hwnd": hwnd,
        "width": int(getattr(result, "width", 0) or 0),
        "height": int(getattr(result, "height", 0) or 0),
        "original_style": getattr(result, "original_style", None),
        "original_rect": list(rect),
        "original_placement": _jsonable(placement) if placement else None,
        "borderless": bool(getattr(result, "borderless", False)),
    }
    try:
        _PENDING_FILE.parent.mkdir(parents=True, exist_ok=True)
        _PENDING_FILE.write_text(json.dumps(data), encoding="utf-8")
    except OSError as exc:
        logger.warning(f"game size: pending restore not saved ({exc})")


def forget_pending() -> None:
    try:
        _PENDING_FILE.unlink()
    except OSError:
        pass


def recover_pending(manager=None) -> str:
    """把上次没还回去的窗口还回去（启动时一次、开跑前一次）。

    "" when there was nothing to do or it was put back; else why it was not.
    A window that no longer exists, or that someone resized since, stops
    being retried.
    """
    try:
        data = json.loads(_PENDING_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if not isinstance(data, dict) or not data.get("hwnd"):
        forget_pending()
        return ""
    try:
        from src.ui.manual_resolution import restore_game_window
    except Exception as exc:  # pragma: no cover - Windows-only imports
        return str(exc) or type(exc).__name__
    result = _PendingResult(data)
    try:
        why = restore_game_window(manager, result)
    except Exception as exc:
        why = str(exc) or type(exc).__name__
    if why in ("没有改过窗口", "游戏窗口已经关了", "窗口大小之后又被改过"):
        # Not worth trying again: the window is gone or the player owns it now.
        forget_pending()
        return ""
    if not why:
        forget_pending()
        logger.info("the game window the last run could not put back is back")
        return ""
    logger.info(f"pending game window restore failed: {why}")
    return why


# 2026-12-07: 「软件以任何形式终止、停止、暂停，都应该解除这个全屏锁定」
# （玩家原话）。运行中的收尾只覆盖「任务正常结束」这一条路；暂停、停止、
# 关工具、退出、被最小化后的暂停都不经过 finally，所以这里另外接三处：
#   暂停 → 立刻还窗口；继续 → 还是同一个任务就重新固定；
#   正常退出（关窗口 / Esc / 退出按钮）→ atexit 还窗口；
#   崩溃、被杀 → 改窗口当下就落盘的 pending 文件，下次启动补还。

_RESTORE_LOCK = threading.RLock()
_paused_restore: dict = {"task": None, "id": None}
_hooks = {"installed": False}
# 2026-12-07: 有几个 fixed_for_run 正在生效。只有最外层（玩家点的那个任务）
# 结束时才把窗口还回去；内层阶段（伊瑟基础检查、批任务的子项）退出时不还——
# 它退出时主任务往往还没开始跑，还了就等于把整个运行期的窗口退回了原始大小。
_RUN_DEPTH = 0


def _executor():
    try:
        from ok import og
    except Exception:  # pragma: no cover - ok always importable in-app
        return None
    return getattr(og, "executor", None)


def _put_back_locked(entry: dict, reason: str) -> None:
    """还窗口；还不了就落盘，下次启动补还。调用方已持锁、已清空 _to_restore。"""
    why = put_back(entry)
    if not why:
        forget_pending()
        logger.info(f"{reason}，游戏窗口已改回原来的大小")
        return
    remember_pending(entry)
    logger.info(f"{reason}，游戏窗口没有改回原来的大小：{why}")


def on_executor_paused(paused: bool) -> None:
    """执行器暂停 → 解除窗口锁定；继续 → 重新固定（同一任务仍在跑时）。"""
    with _RESTORE_LOCK:
        if paused:
            _restore_for_pause()
        else:
            _refix_after_pause()


def _restore_for_pause() -> None:
    executor = _executor()
    task = getattr(executor, "current_task", None)
    if not _to_restore:
        _paused_restore["task"] = None
        _paused_restore["id"] = None
        return
    entry = dict(_to_restore)
    _to_restore.clear()
    _paused_restore["task"] = task
    _paused_restore["id"] = entry.get("id")
    _put_back_locked(entry, "执行器暂停")


def _refix_after_pause() -> None:
    task = _paused_restore.get("task")
    saved_id = _paused_restore.get("id")
    _paused_restore["task"] = None
    _paused_restore["id"] = None
    if task is None or saved_id is None:
        return
    if not auto_resize():
        return
    executor = _executor()
    if executor is None:
        return
    running = getattr(executor, "current_task", None)
    if running is not task or not bool(getattr(running, "enabled", False)):
        # 停止（disable 把 enabled 置 False）或换了任务：窗口交给收尾还，
        # 不要在这里又固定一次。
        return
    if _to_restore:
        return
    reason = resize_to_fix(executor)
    if reason:
        logger.info(f"继续运行，但画面没有调回 1920×1080：{reason}")
        return
    if _to_restore:
        # 收尾的 fixed_for_run 认的是它自己那次的 id；沿用同一个，任务结束时
        # 才会照常把窗口还回去。
        _to_restore["id"] = saved_id
    logger.info("继续运行，画面已重新固定")


def restore_on_exit() -> None:
    """进程退出（关窗口、Esc、退出按钮、异常结束）也把窗口还回去。"""
    with _RESTORE_LOCK:
        if not _to_restore:
            return
        entry = dict(_to_restore)
        _to_restore.clear()
        _put_back_locked(entry, "软件退出")


def install_restore_hooks() -> None:
    """接上暂停/继续/退出的还原（壳启动时调一次；重复调用无害）。"""
    if _hooks["installed"]:
        return
    _hooks["installed"] = True
    try:
        from ok.core.events import communicate
    except Exception as exc:  # pragma: no cover - ok always importable in-app
        logger.warning(f"game size: restore hooks not installed ({exc})")
    else:
        communicate.executor_paused.connect(on_executor_paused)
        try:
            communicate.quit.connect(lambda *_: restore_on_exit())
        except Exception:  # pragma: no cover - older ok without quit
            pass
    atexit.register(restore_on_exit)
