"""Read-only lookups shared by the new pages: tasks, run records, progress.

Nothing here writes a file: the map progress is read through a store whose
``save`` does nothing, so opening a page can never change what a run sees.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

from ok import Logger

from src.ui.shell.widgets import t, tf

logger = Logger.get_logger(__name__)

ASSET_DIR = Path(__file__).resolve().parents[3] / "assets" / "ui"

# 一键日常：入口是 src/tasks/etheria/EtheriaDailyBatchTask.py（名字不变），编排逻辑
# 沿用 src/tasks/DailyBatchTask.py 里的原版批任务，只把子项换成伊瑟脚本；
# 首页大按钮 / 定时启动 / 打开就自动跑都按这个名字找。
DAILY_BATCH = "一键完成日常"
WEEKLY_BATCH = "一键完成周常"

# Batch config key -> (short name, icon, kind).  Order follows the batch.
# The kind (theme.KINDS) tints the icon in 深色.
CHILD_META = {
    "每日结算": ("每日结算", "calendar-check", "claim"),
    "公会、小屋、酒馆": ("公会签到", "house", "claim"),
    "领取常客圣石": ("常客圣石", "gem", "claim"),
    "快速狩猎": ("快速狩猎和一键进行", "crosshair", "fight"),
    "免费抽抽乐": ("抽抽乐", "gift", "claim"),
    "爛装强化分解": ("烂装分解", "recycle", "grow"),
    "每日精炼一次": ("每日精炼", "sparkles", "grow"),
    "自动PVP": ("镜中之战", "swords", "fight"),
    "广场女神像": ("广场女神像", "landmark", "grow"),
    "跑商": ("每日跑商", "coins", "trade"),
    "每周跑图": ("每周跑图", "map", "map"),
    "活动每日战斗": ("活动战斗", "zap", "fight"),
    "救赎之塔": ("救赎之塔", "castle", "fight"),
    "亲密度谈心": ("亲密度谈心", "message-circle-heart", "grow"),
    "领取任务奖励": ("任务奖励", "list-checks", "claim"),
    "领取通行证": ("通行证", "ticket", "claim"),
    "领取邮件": ("邮件", "mail", "claim"),
    "领取活动奖励": ("活动奖励", "star", "claim"),
    "制作装备": ("制作装备", "hammer", "week"),
    "末日之书": ("末日之书", "book-open", "week"),
    "领取人气投票": ("人气投票", "heart", "claim"),
    # 伊瑟脚本（2026-12-07）：键是类名，与勾选键同源；图标取自 assets/ui/icons。
    "MailTask": ("邮件", "mail", "claim"),
    "ChakuTask": ("小恰", "hand", "grow"),
    "PassTask": ("通行证", "ticket", "claim"),
    "JourneyTask": ("纪行", "scroll-text", "grow"),
    "EncounterTask": ("拼图", "image", "grow"),
    "PigTask": ("金猪", "coins", "claim"),
    "AssocTask": ("协会", "users-round", "grow"),
    "GrimTask": ("副本", "shield", "fight"),
    "DungeonTask": ("超异象", "flame", "fight"),
    "AbyssTask": ("虚境", "map-pin", "map"),
    "RaceCheerTask": ("助威", "thumbs-up", "fight"),
    "ActivityMainTask": ("活动", "calendar-range", "grow"),
    "ArenaTask": ("竞技场", "swords", "fight"),
}
# Task display name -> (icon, kind) for tasks outside the batches.
TASK_ICONS = {
    "回到主页": ("undo-2", "plain"),
    "自动登录游戏": ("log-in", "plain"),
}


def og():
    from ok import og as _og

    return _og


def executor():
    return getattr(og(), "executor", None)


def onetime_tasks() -> list:
    return list(getattr(executor(), "onetime_tasks", None) or [])


def trigger_tasks() -> list:
    return list(getattr(executor(), "trigger_tasks", None) or [])


def task_by_name(name: str):
    for task in onetime_tasks() + trigger_tasks():
        if str(getattr(task, "name", "")) == name:
            return task
    return None


def task_by_class_name(class_name: str):
    for task in onetime_tasks() + trigger_tasks():
        if type(task).__name__ == class_name:
            return task
    return None


def current_task():
    return getattr(executor(), "current_task", None)


def busy() -> bool:
    """A run is going: a task the player (or a batch) started.

    The trigger tasks (自动登录游戏) are not runs: the executor makes each one
    the current task for its check every second.  Live 4K 2026-10-10 with the
    game on a menu: the login check never found a login screen, kept
    waiting, and every 开始 for 2 minutes was refused with "自动登录游戏 is
    running".  A started task runs after that check; a batch still waits for
    a login that is really going on (DailyBatchTask._auto_login_pending).
    """
    task = current_task()
    return task is not None and not any(task is each for each in trigger_tasks())


# ---------------------------------------------------------------- accounts


def _tick_keys(batch) -> list[str]:
    return [child.config_key for child in getattr(batch, "child_tasks", ()) or ()]


def switch_account(account_id: str) -> bool:
    """Make another game account current (GitHub issue #4): its records and
    its own 一键日常 ticks come in, the old account's ticks are kept."""
    from src.utils import accounts, task_settings

    if busy():
        return False
    batch = task_by_name(DAILY_BATCH)
    tasks = onetime_tasks() + trigger_tasks()
    old_id = accounts.current_id()
    config = getattr(batch, "config", None)
    try:
        # 1) 旧账号这一轮的改动先落进它自己的文件
        task_settings.flush(tasks)
        # 2) 勾选留一份镜像，给「定时页看别的账号勾了什么」用
        if config is not None:
            accounts.remember_ticks(
                old_id, {key: bool(config.get(key, True)) for key in _tick_keys(batch)}
            )
        # 3) 只换「当前账号」
        if not accounts.switch(account_id, None, ()):
            return False
        # 4) 每个任务的设置指向新账号的文件并读回来
        task_settings.apply(accounts.current_id(), tasks)
    except Exception as exc:  # noqa: BLE001 - 任何异常都不能留下半套设置
        logger.error(f"switch account failed: {exc}")
        try:
            accounts.switch(old_id, None, ())
        except (accounts.AccountError, OSError):
            pass
        return False
    return True


def add_account():
    """A new account starting with the current account's ticks."""
    from src.utils import accounts

    batch = task_by_name(DAILY_BATCH)
    config = getattr(batch, "config", None) or {}
    ticks = {key: bool(config.get(key, True)) for key in _tick_keys(batch)}
    try:
        return accounts.add("", ticks)
    except (accounts.AccountError, OSError) as exc:
        logger.error(f"add account failed: {exc}")
        return None


def waiting_for_login() -> bool:
    """一键日常 is queued behind the auto-login (game opening or logging in)."""
    return any(getattr(task, "_start_after_login", False) for task in onetime_tasks())


def tr(text: str) -> str:
    app = getattr(og(), "app", None)
    try:
        return app.tr(text) if app is not None else text
    except Exception:
        return text


@dataclass
class Child:
    key: str  # config key in the batch
    task: object | None
    name: str  # the task's own display name
    short: str
    icon: str
    kind: str  # theme.KINDS
    included: bool  # switched on in the batch
    weekly: bool = False  # a 周常: done once a game week (Leo 2026-10-09)
    parts: tuple = ()  # the items of a card that stands for several (每日结算)


# 每日结算 card (Leo 2026-12-03 「抽抽樂 快速狩獵 公會酒館 這三個設定和卡片可以
# 結合成 每日結算」, 「還有任務獎勵也是」; 常客圣石 is a row of the same game page):
# on 首页, 任务设定 and the 一键日常 window these items are one card with one
# tick, its settings one under the other.  Each item keeps its own run
# record and place in 一键日常: the card is first (Leo 「每日結算先好了」), only
# 任务奖励 waits for the end so every mission of the run is claimed.
SETTLE_KEY = "每日结算"
# No 免费抽抽乐: 快速狩猎's 一键进行 does it (Leo 12-03 「抽抽樂也可以移除了」).
# Leo 2026-12-03 「裡面的 公會酒館 常客 已經可以都拿掉了」: 一键进行 does them.
SETTLE_PARTS = ("快速狩猎", "领取任务奖励")
SETTLE_AT = "快速狩猎"  # the card sits where it starts


def batch_children(batch) -> list[Child]:
    if batch is None:
        return []
    children = []
    config = getattr(batch, "config", {}) or {}
    for child in getattr(batch, "child_tasks", ()) or ():
        task = None
        for candidate in onetime_tasks():
            if type(candidate) is child.task_class:
                task = candidate
                break
        over = getattr(task, "event_over", None)
        if callable(over):
            try:
                if over():
                    continue  # a time-limited item whose event ended (人气投票)
            except Exception:
                pass
        name = str(getattr(task, "name", None) or child.config_key)
        short, icon, kind = CHILD_META.get(child.config_key, (name, "circle-dashed", "plain"))
        children.append(
            Child(
                child.config_key,
                task,
                name,
                short,
                icon,
                kind,
                bool(config.get(child.config_key, True)),
                bool(getattr(child, "weekly", False)),
            )
        )
    return children


def batch_cards(batch) -> list[Child]:
    """The batch as the player sees it: the 每日结算 items as one card."""
    return cards_of(batch_children(batch))


def cards_of(children) -> list:
    """``children`` (data.Child) with the 每日结算 items made one card."""
    children = list(children)
    parts = tuple(child for child in children if child.key in SETTLE_PARTS)
    if not parts:
        return children
    short, icon, kind = CHILD_META[SETTLE_KEY]
    card = Child(
        SETTLE_KEY,
        None,
        SETTLE_KEY,
        short,
        icon,
        kind,
        any(bool(getattr(part, "included", True)) for part in parts),
        False,
        parts,
    )
    at = SETTLE_AT if any(part.key == SETTLE_AT for part in parts) else parts[-1].key
    cards = []
    for child in children:
        if child.key == at:
            cards.append(card)
        elif child.key not in SETTLE_PARTS:
            cards.append(child)
    return cards


def card_parts(child: Child) -> tuple:
    """The items a card stands for: its parts, or itself."""
    return getattr(child, "parts", ()) or (child,)


def live_parts(child: Child) -> tuple:
    """The parts that count for done: all of them (no own switch, Leo
    2026-12-03 「沒有全開 就不能點一鍵了」)."""
    return card_parts(child)


def card_keys(key: str) -> tuple:
    """Batch config keys behind a card key."""
    return SETTLE_PARTS if key == SETTLE_KEY else (key,)


def expand_ticks(ticks: dict) -> dict:
    """Card ticks -> batch config ticks (每日结算 -> each of its items)."""
    out = {}
    for key, on in ticks.items():
        for each in card_keys(key):
            out[each] = bool(on)
    return out


def count_cards(keys) -> int:
    """How many cards a list of batch keys makes (每日结算's items count once)."""
    keys = list(keys or ())
    settle = any(key in SETTLE_PARTS for key in keys)
    return len([key for key in keys if key not in SETTLE_PARTS]) + int(settle)


def card_on(child: Child, keys) -> bool:
    """A card is in ``keys`` when any item behind it is."""
    keys = set(keys or ())
    return any(part.key in keys for part in card_parts(child))


def set_included(batch, key: str, on: bool) -> None:
    """Tick a card in the batch: every item behind it."""
    if batch is None:
        return
    for each in card_keys(key):
        batch.config[each] = bool(on)


def sync_weekly_ticks(batch) -> None:
    """Untick the 周常 done this week, tick last week's again (src.tasks.weekly_ticks)."""
    if batch is None or not hasattr(batch, "_sync_weekly_ticks"):
        return
    try:
        from src.tasks.run_history import default_store

        batch._sync_weekly_ticks(default_store())
    except Exception as exc:
        logger.warning(f"weekly ticks: sync failed ({exc})")


def child_done(child: Child) -> bool:
    """Done today, or for a 周常 done this game week; a card when all its
    ticked items are."""
    if child.parts:
        return all(child_done(part) for part in live_parts(child))
    return done_this_week(child.name) if child.weekly else done_today(child.name)


def child_record(child: Child) -> dict | None:
    """The last run of an item; of a card, its ticked items' runs together
    (latest finish, time added up, ok when all were)."""
    if not child.parts:
        return last_run(child.name)
    records = [last_run(part.name) for part in live_parts(child)]
    records = [record for record in records if record and record.get("finished")]
    if not records:
        return None
    durations = [r.get("duration") for r in records if isinstance(r.get("duration"), (int, float))]
    return {
        "finished": max(r["finished"] for r in records),
        "duration": sum(durations) if durations else None,
        "ok": all(bool(r.get("ok")) for r in records),
    }


def child_names(child: Child) -> list[str]:
    """Run-record names behind a card."""
    return [part.name for part in live_parts(child)]


def child_recent_days(child: Child) -> list:
    """Last 7 game days of an item; of a card: done when every ticked item was,
    not done when any ran, nothing when none ran."""
    if not child.parts:
        return recent_days(child.name)
    rows = [recent_days(part.name) for part in live_parts(child)]
    days = []
    for day in zip(*rows):
        if all(value is True for value in day):
            days.append(True)
        elif any(value is not None for value in day):
            days.append(False)
        else:
            days.append(None)
    return days


def task_look(task) -> tuple[str, str]:
    """(icon, kind) of any task."""
    name = str(getattr(task, "name", ""))
    if name in TASK_ICONS:
        return TASK_ICONS[name]
    for batch_name in (DAILY_BATCH, WEEKLY_BATCH):
        for child in batch_children(task_by_name(batch_name)):
            if child.task is task:
                return child.icon, child.kind
    return "circle-dashed", "plain"


# ---------------------------------------------------------------- run records


def history():
    from src.tasks.run_history import default_store

    return default_store()


def done_today(name: str) -> bool:
    try:
        return history().is_completed_today(name)
    except Exception:
        return False


def done_this_week(name: str) -> bool:
    try:
        return history().is_completed_this_week(name)
    except Exception:
        return False


def last_run(name: str) -> dict | None:
    try:
        return history().last_run(name)
    except Exception:
        return None


def _local(ts: float) -> datetime:
    """A moment on the player's PC clock (their own time zone)."""
    return datetime.fromtimestamp(ts).astimezone()


def clock_text(ts: float | None) -> str:
    if not ts:
        return ""
    return _local(ts).strftime("%H:%M")


def day_text(ts: float | None) -> str:
    """'今天' / '昨天' / '10月5日' for a finished time (game days)."""
    if not ts:
        return ""
    from src.tasks.run_history import day_start_ts

    today = day_start_ts()
    if ts >= today:
        return "今天"
    if ts >= today - 86400:
        return "昨天"
    moment = _local(ts)
    return tf("{month}月{day}日", month=moment.month, day=moment.day)


def recent_days(name: str) -> list:
    try:
        return history().recent_days(name)
    except Exception:
        return [None] * 7


def estimate_seconds(names) -> float | None:
    """Sum of the last run times; None when nothing has been timed yet."""
    total = 0.0
    known = False
    for name in names:
        record = last_run(name) or {}
        duration = record.get("duration")
        if isinstance(duration, (int, float)) and duration > 0:
            total += duration
            known = True
    return total if known else None


def _day_word(moment: datetime, template_today: str, template_tomorrow: str, **values) -> str:
    """Pick 今天/明天 by the player's own calendar day, not the game's."""
    days = (moment.date() - _local(time.time()).date()).days
    return tf(template_today if days <= 0 else template_tomorrow, **values)


def next_refresh_text() -> str:
    """Next daily reset on the player's clock: before it 今天, after it 明天.

    The reset is 08:00 UTC+8; in Taiwan at 01:00 that is still 今天 08:00.
    """
    from src.tasks.run_history import day_start_ts

    moment = _local(day_start_ts() + 86400)
    return _day_word(moment, "今天 {time}", "明天 {time}", time=moment.strftime("%H:%M"))


def daily_reset_clock() -> str:
    """The daily reset (08:00 UTC+8) as the player's local time."""
    from src.tasks.run_history import day_start_ts

    return _local(day_start_ts()).strftime("%H:%M")


def weekly_reset_parts() -> dict:
    """The weekly reset (Monday 08:00 UTC+8) as the player's weekday and time."""
    from src.tasks.run_history import week_start_ts

    moment = _local(week_start_ts() + 7 * 86400)
    return {"weekday": t(WEEKDAYS[moment.weekday()]), "time": moment.strftime("%H:%M")}


WEEKDAYS = "一二三四五六日"


def today_title() -> str:
    now = _local(time.time())
    return tf(
        "{month}月{day}日 周{weekday}",
        month=now.month,
        day=now.day,
        weekday=t(WEEKDAYS[now.weekday()]),
    )


# ---------------------------------------------------------------- pictures


# ---------------------------------------------------------------- game window


def game_window() -> dict:
    """{'connected', 'title', 'size'} for the sidebar footer."""
    manager = getattr(og(), "device_manager", None)
    result = {"connected": False, "title": "", "size": ""}
    if manager is None:
        return result
    try:
        window = getattr(manager, "hwnd_window", None)
        capture = getattr(manager, "capture_method", None)
        if window is not None and getattr(window, "exists", False):
            result["connected"] = capture is not None
            result["title"] = str(getattr(window, "title", "") or "")
            width, height = (
                int(getattr(window, "width", 0) or 0),
                int(getattr(window, "height", 0) or 0),
            )
            if width and height:
                result["size"] = f"{width}×{height}"
    except Exception:
        pass
    return result
