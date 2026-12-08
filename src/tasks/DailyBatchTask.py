from __future__ import annotations

import os
import subprocess
import time
from collections import ChainMap
from dataclasses import dataclass

from ok import BaseTask
from ok.task.exceptions import FinishedException, TaskDisabledException
from qfluentwidgets import FluentIcon

from src.tasks import failure_reason, problem_report, run_report
from src.tasks.etheria import one_key_order
from src.tasks.etheria.AbyssTask import AbyssTask
from src.tasks.etheria.ActivityMainTask import ActivityMainTask
from src.tasks.etheria.ArenaTask import ArenaTask
from src.tasks.etheria.AssocTask import AssocTask
from src.tasks.etheria.ChakuTask import ChakuTask
from src.tasks.etheria.DungeonTask import DungeonTask
from src.tasks.etheria.EncounterTask import EncounterTask
from src.tasks.etheria.GrimTask import GrimTask
from src.tasks.etheria.JourneyTask import JourneyTask
from src.tasks.etheria.MailTask import MailTask
from src.tasks.etheria.PassTask import PassTask
from src.tasks.etheria.PigTask import PigTask
from src.tasks.etheria.RaceCheerTask import RaceCheerTask
from src.tasks.run_history import day_start_ts
from src.tasks.task_notifications import (
    log_task_completion,
    suppress_task_completion_notifications,
)
from src.utils import game_process, game_size, keep_awake, scheduled_start

RUN_MODE_ALL = "all"
RUN_MODE_INCOMPLETE = "incomplete"
_VALID_RUN_MODES = frozenset({RUN_MODE_ALL, RUN_MODE_INCOMPLETE})
# 「执行剩余」：批任务把「本次只补做未完成部分」放进子项 config。键名沿用原版
# map_trade.phase_ledger 的常量（伊瑟脚本目前不读它，留着是为了以后要支持
# 「只补做未完成」时不必再改一处键名）。
ONLY_INCOMPLETE_KEY = "_仅补做未完成"
# 「执行剩余」等请求的 run_mode 有效期：覆盖冷启动拉起游戏到设备就绪的
# 常规耗时；超时未消费即作废，防止启动失败后的残留模式被手动点击继承。
REQUESTED_RUN_MODE_VALIDITY_SECONDS = 600.0
# 「完成日常后自动关机」的关机倒计时秒数：留出执行 shutdown /a 取消的窗口。
SHUTDOWN_COUNTDOWN_SECONDS = 60
# Leo 2026-10-20: the player may have the game closed once everything is done
# with no failure (off by default); the tool says so once after the update.
CLOSE_GAME_KEY = "完成日常后关闭游戏"
CLOSE_GAME_NOTICE_KEY = "_关闭游戏新设定提示"
# A player asked (2026-11-02, Leo 「讓他選擇」): close the game when the run
# ends even if some item failed.  The old rule stays the default.
CLOSE_GAME_WHEN_KEY = "关闭游戏时机"
CLOSE_WHEN_CLEAN = "全部成功才关"
CLOSE_WHEN_ALWAYS = "跑失败也关"
CLOSE_WHEN_OPTIONS = (CLOSE_WHEN_CLEAN, CLOSE_WHEN_ALWAYS)
# A player asked (2026-11-16, Leo forwarded it): 打开就自动跑日常 can run in
# the 桌面分身 instead of on the player's own desktop.  Shown on 首页 under the
# box; 定时启动 has its own choice (scheduled_start.Settings.in_clone).
AUTO_WHERE_KEY = "打开就跑在哪"
AUTO_WHERE_HERE = "在桌面跑"
AUTO_WHERE_CLONE = "在桌面分身跑"
AUTO_WHERE_OPTIONS = (AUTO_WHERE_HERE, AUTO_WHERE_CLONE)
# 跑完通知 (设置 page) shown once to players from before it (Leo 2026-10-22
# 「用戶引導甚麼的 都要做好」); new installs are not asked.
RUN_NOTIFY_NOTICE_KEY = "_跑完通知新设定提示"
# 定时启动 (首页) likewise (Leo 2026-10-22, release handover: 「新功能要跳窗」).
SCHEDULE_NOTICE_KEY = "_定时启动新设定提示"
# 游戏里显示执行状态 (设置) likewise (Leo 2026-10-28 「預設關閉 但是更新後要提示用戶
# 這裡可以開啟」).
STATUS_BAR_NOTICE_KEY = "_游戏状态条新设定提示"
CLOSE_GAME_NOTE = "全部做完了，照设定关闭了游戏"
CLOSE_GAME_FAILED_NOTE = "全部做完了，但游戏没能关掉，请自己关闭"
CLOSE_GAME_AFTER_FAIL_NOTE = "跑完了（有几项失败），照设定关闭了游戏"
CLOSE_GAME_AFTER_FAIL_FAILED_NOTE = "跑完了，但游戏没能关掉，请自己关闭"
# 游戏闪退或回到标题画面后最多接着跑几次（同一次开始的一键日常里）；再有就停下。
CRASH_RESTARTS_MAX = 2
# A closed game may be the player's doing (the taskbar, the window's X): this
# long to press 停止 before it is opened again (decision 9 of the 10-10 plan, its default).
REOPEN_COUNTDOWN_SECONDS = 10
CRASH_NOTE = "游戏闪退了"
CRASH_DONE_NOTE = "中断前已经做完"


def _schedule_system_shutdown(seconds: int) -> bool:
    """Schedule a Windows shutdown via System32 shutdown.exe.

    shutdown.exe 注册计划后立即退出，返回值即计划是否被系统接受；不等待
    倒计时。使用绝对路径防止安装目录内同名可执行文件顶替，并以
    CREATE_NO_WINDOW 避免在 GUI 进程里闪出控制台窗口。
    """
    command = [
        os.path.join(
            os.environ.get("SystemRoot", r"C:\Windows"),
            "System32",
            "shutdown.exe",
        ),
        "/s",
        "/t",
        str(int(seconds)),
    ]
    result = subprocess.run(
        command,
        capture_output=True,
        timeout=10,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return result.returncode == 0


# A stuck reason names the step and what it waited for (「在活动页（挑战战斗15：
# 准备快速战斗） 10 秒没走到下一步…」): longer than a 状态 tail.
FAILURE_NOTE_WHY_CHARS = 80


def failure_note(task) -> str:
    """Why a child returned False, in a few words for the summary page.

    Tasks put their last stage into 状态, mostly as "<name>失败：<why>。" or
    "<name><stage>失败。"; the task name and the generic words are dropped.
    """
    from src.tasks.BaseEtheriaTask import task_info_snapshot

    info = task_info_snapshot(task)
    text = str(info.get("状态", "") or "").strip().rstrip("。.")
    name = str(getattr(task, "name", "") or "")
    if name and text.startswith(name):
        text = text[len(name):]
    for prefix in ("失败：", "失败:", "：", ":"):
        if text.startswith(prefix):
            text = text[len(prefix):]
    text = text.strip()
    if text in {"", "失败", "结束", "完成", "中止", "启动"} or failure_reason.started_only(text, name):
        # 状态 still says only that it started (a stuck watch ended the run,
        # player v0.3.23 2026-11-17 「启动活动每日战斗，已回主页」): the reason
        # the run noted is what the summary needs.
        why = str(getattr(task, "_why", "") or "").strip().rstrip("。.")
        return why[:FAILURE_NOTE_WHY_CHARS] if why else "没有做完"
    return text[:40]


@dataclass(frozen=True)
class DailyBatchChild:
    config_key: str
    task_class: type[BaseTask]
    # 周常 in 一键日常 (Leo 2026-10-09): skipped once done this game week.
    weekly: bool = False


# 一键完成日常的子项表：类名 → 类。顺序即默认执行顺序；任务设定页拖过之后
# 以 configs/etheria_one_key_order.json 为准（见 DailyBatchTask.child_tasks）。
# 勾选也用同一个类名作键，存在本任务自己的 config 里，缺省当作勾选。
DAILY_BATCH_CHILDREN = (
    DailyBatchChild("MailTask", MailTask),
    DailyBatchChild("ChakuTask", ChakuTask),
    DailyBatchChild("PassTask", PassTask),
    DailyBatchChild("JourneyTask", JourneyTask),
    DailyBatchChild("EncounterTask", EncounterTask),
    DailyBatchChild("PigTask", PigTask),
    DailyBatchChild("AssocTask", AssocTask),
    DailyBatchChild("GrimTask", GrimTask),
    DailyBatchChild("DungeonTask", DungeonTask),
    DailyBatchChild("AbyssTask", AbyssTask),
    DailyBatchChild("RaceCheerTask", RaceCheerTask),
    DailyBatchChild("ActivityMainTask", ActivityMainTask),
    DailyBatchChild("ArenaTask", ArenaTask),
)




class ChildBatchTask(BaseTask):
    """Run selected home-to-home child tasks in a fixed safe order.

    Shared by the daily batch and any batch keeping the same contract; a
    subclass sets ``child_tasks`` so ``executor.get_task_by_class`` (an
    isinstance lookup) never confuses them.
    """

    batch_label = "一键完成日常"

    status_keys = [
        "状态",
        "运行模式",
        "当前子任务",
        "完成",
        "失败",
        "跳过",
        "Log",
        "Warning",
        "Error",
    ]
    child_tasks = DAILY_BATCH_CHILDREN

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = self.batch_label
        self.description = (
            "按顺序执行已开启的每日结算（快速狩猎和一键进行，抽抽乐、收菜、常客一起领）、公会签到、PVP、活动战斗、救赎之塔、"
            "末日之书、烂装分解、制作装备、谈心、跑商，再领任务奖励、通行证和邮件。"
        )
        self.icon = FluentIcon.COMPLETED
        self.group_name = "日常/周常"
        self.group_icon = FluentIcon.CALENDAR
        self.visible = True
        self._requested_run_mode = RUN_MODE_ALL
        self._start_after_login = False

        child_keys = [child.config_key for child in self.child_tasks]
        self.default_config.update(
            {
                "失败后继续": True,
                CLOSE_GAME_KEY: False,
                CLOSE_GAME_WHEN_KEY: CLOSE_WHEN_CLEAN,
                "完成日常后自动关机": False,
                CLOSE_GAME_NOTICE_KEY: False,
                RUN_NOTIFY_NOTICE_KEY: False,
                SCHEDULE_NOTICE_KEY: False,
                STATUS_BAR_NOTICE_KEY: False,
                # Ticked on 首页 (src/ui/shell/autorun.py, Leo 2026-10-09).
                "打开工具时自动开始": False,
                AUTO_WHERE_KEY: AUTO_WHERE_HERE,
                **{key: True for key in child_keys},
            }
        )
        self.config_description.update(
            {
                "失败后继续": (
                    "某个子任务失败时，先尝试回到主页（关闭弹窗、按返回、从地图回主页），"
                    "成功回到主页就继续执行后面的子任务；回不到主页才停止。"
                ),
                CLOSE_GAME_KEY: "一键完成日常跑完后关闭游戏。",
                CLOSE_GAME_WHEN_KEY: (
                    "全部成功才关：没有任何一项跑失败、且全部已启用子任务今日均已完成才关。"
                    "跑失败也关：跑完就关，有项目跑失败或中途出错停下也关。"
                    "关闭游戏、自动关机都照这个。"
                ),
                "完成日常后自动关机": (
                    "跑完后 60 秒倒计时自动关机，什么时候关照上面的选择："
                    "全部成功才关是没有失败且全部已启用子任务今日均已完成"
                    "（含运行前就已完成的项目）；跑失败也关是有项目失败也关机。"
                    "期间在系统命令行执行 shutdown /a 可取消。"
                ),
                "打开工具时自动开始": (
                    "打开工具几秒后自动开始，只跑今天还没做的（周常是本周）；"
                    "游戏没开会自己打开并登录。"
                ),
                **{
                    key: f"是否在{self.batch_label}中执行{key}。"
                    for key in child_keys
                },
            }
        )
        self.config_type.update(
            {
                CLOSE_GAME_WHEN_KEY: {
                    "type": "drop_down",
                    "options": list(CLOSE_WHEN_OPTIONS),
                },
                AUTO_WHERE_KEY: {
                    "type": "drop_down",
                    "options": list(AUTO_WHERE_OPTIONS),
                },
            }
        )

    def request_run_mode(self, run_mode: str, by_player: bool = False) -> None:
        """Select the next executor-driven run without persisting UI config.

        请求带有效期（覆盖启动器拉起游戏到设备就绪的常规耗时）：启动失败
        （do_start 异步失败、设备无法就绪）时 run() 不会执行、请求无法被
        消费，过期后自动作废，避免残留的「仅执行今日未完成」被之后的
        手动点击静默继承。

        ``by_player``: the player pressed 开始 (not 打开就自动跑, not the run
        after 闪退): an item that just failed runs again instead of waiting.
        """
        self._requested_run_mode = self._validate_run_mode(run_mode)
        self._requested_by_player = bool(by_player)
        self._requested_run_mode_deadline = (
            time.monotonic() + REQUESTED_RUN_MODE_VALIDITY_SECONDS
        )

    def cancel_resume(self) -> None:
        """Forget a run that was to go on after a login (闪退 or the title
        screen): Stop during the wait, or a new start by the player."""
        self._start_after_login = False
        self._scheduled_run = False
        self._requested_run_mode_deadline = 0.0
        self._resuming_after_crash = False
        self._done_before_crash = set()
        self._crash_restarts = 0

    @staticmethod
    def _validate_run_mode(run_mode: str) -> str:
        if run_mode not in _VALID_RUN_MODES:
            raise ValueError(f"unsupported daily batch run mode: {run_mode}")
        return run_mode

    def _take_run_mode(self, explicit_run_mode: str | None) -> str:
        requested = getattr(self, "_requested_run_mode", RUN_MODE_ALL)
        self._requested_run_mode = RUN_MODE_ALL
        self._started_by_player = (
            getattr(self, "_requested_by_player", False) and explicit_run_mode is None
        )
        self._requested_by_player = False
        if (
            requested != RUN_MODE_ALL
            and time.monotonic()
            > getattr(self, "_requested_run_mode_deadline", 0.0)
        ):
            requested = RUN_MODE_ALL
        return self._validate_run_mode(explicit_run_mode or requested)

    def _delay_child_schedule(
        self, schedule_store, child_name: str, ok: bool, now: float | None = None
    ) -> None:
        """ALAS 式 task_delay：子任务结束后按策略推迟 next_run 并落盘。

        两种运行模式都记录；无调度策略的子任务由账本自行忽略。
        """
        if schedule_store is None:
            return
        try:
            if now is None:
                schedule_store.delay_after_run(child_name, ok=ok)
            else:
                schedule_store.delay_after_run(child_name, ok=ok, now=now)
        except Exception as exc:  # 调度账本失败不影响子任务结果
            self.log_error(f"{self.batch_label}：记录 {child_name} 的调度时间失败。", exc)

    def _auto_login_pending(self) -> bool:
        """自动登录启用且未完成时为 True。

        执行器中 onetime 出队优先于登录 trigger，且 onetime 运行期间 trigger
        不执行：手动点开始且游戏冷启动时立即跑子任务，只会在登录页/公告页上
        把主页确认烧超时并中止整批，登录完成后也没有任何机制重新拉起批次。
        """
        try:
            from src.tasks.trigger.AutoLoginTask import AutoLoginTask
        except ImportError:  # pragma: no cover - 任务注册表缺失时的极端场景
            return False
        login_task = self.executor.get_task_by_class(AutoLoginTask)
        if login_task is None:
            return False
        if not bool(getattr(login_task, "_enabled", True)):
            return False
        return not bool(getattr(login_task, "_finished", False))

    @classmethod
    def release_after_login(cls, executor) -> bool:
        """自动登录落定后放行被门控挂起的批次；返回是否有批次被放行。"""
        batch = executor.get_task_by_class(cls)
        if batch is None or not getattr(batch, "_start_after_login", False):
            return False
        batch._start_after_login = False
        batch._enabled = True
        if getattr(batch, "_requested_run_mode", RUN_MODE_ALL) != RUN_MODE_ALL:
            # A long login (patch download) must not expire "执行剩余" into
            # a full run that repeats purchases done today.
            batch._requested_run_mode_deadline = (
                time.monotonic() + REQUESTED_RUN_MODE_VALIDITY_SECONDS
            )
        if not executor.enqueue_onetime_task(batch):
            return False
        batch.log_info(f"{cls.batch_label}：自动登录已完成，开始执行。")
        return True

    def _settle_login_in_game(self) -> bool:
        """Started on an in-game page other than home: go home and let the
        pending auto-login count as done instead of waiting for a login
        screen that never comes (live 2026-09-29, started on the event page).
        """
        try:
            from src.tasks.recovery import in_game_page, recover_to_home
            from src.tasks.trigger.AutoLoginTask import AutoLoginTask
        except ImportError:  # pragma: no cover
            return False
        login_task = self.executor.get_task_by_class(AutoLoginTask)
        if login_task is None or getattr(login_task, "_state", "") not in (
            "waiting",
            "browndustx",  # also set by a pixel-only hit on dark in-game frames
        ):
            # A confirm/update/download step already seen: let login finish.
            return False
        try:
            if not in_game_page(login_task) or not recover_to_home(login_task):
                return False
        except (TaskDisabledException, FinishedException):
            raise
        except Exception as exc:
            self.log_error(f"{self.batch_label}：检查是否已在游戏内失败。", exc)
            return False
        return login_task.finish_in_game()

    def run(self, run_mode: str | None = None):
        self.player_stepped_in = False  # left by a run stopped while paused
        if self._auto_login_pending() and not self._settle_login_in_game():
            # 门控期间不消费注入的 run_mode，放行后的正式运行再取。
            self._start_after_login = True
            self.info_set("状态", "等待自动登录完成，完成后自动开始。")
            self.log_info(f"{self.batch_label}：自动登录未完成，待登录完成后自动开始。")
            return True
        run_mode = self._take_run_mode(run_mode)
        if not getattr(self, "_resuming_after_crash", False):
            # A start by the player: the count of 闪退 restarts begins again.
            self.cancel_resume()
        elif getattr(self, "_done_before_crash_day", None) != day_start_ts():
            # 08:00 passed while it logged in again: that was yesterday's work.
            self._done_before_crash = set()
        if not getattr(self, "_resuming_after_crash", False):
            # A 定时启动 slot's own items (Leo 2026-10-29); the player's
            # ticks stay as they are.  Kept over a 闪退 restart.
            mine = self.batch_label == "一键完成日常"
            self._slot_ticks = scheduled_start.take_run_tasks() if mine else None
            # And each item's settings for this run only (镜中之战's 倍数 ...).
            self._slot_settings = scheduled_start.take_run_settings() if mine else {}
        self._run_mode = run_mode
        self._resuming_after_crash = False
        # No 「允许一键运行」 (启用) switch any more (player 2026-11-05, Leo
        # 「直接移除他」): saved off, every press ended at once with nothing
        # run and no word why.  Pressing the button is the permission.

        # Once for the whole batch: the children then find a fixed size, or a
        # notice still within its gap.  The window is put back as it was when
        # the batch ends (player 2026-11-27).
        # The 问题摘要 record of the whole batch; its children's problems go in it.
        # ok-script's display request is given back however the run ends.
        with (
            game_size.fixed_for_run(self),
            problem_report.run_scope(self),
            keep_awake.released_after(True),
        ):
            # The 跑完的结算 page reads this report; it is saved however the run
            # ends (Stop and errors included).
            self._begin_report(run_mode)
            # 定时启动 started this run (Leo 2026-10-22): its own 做完关闭游戏 /
            # 做完关机 apply too, and the report says so.
            self._scheduled_run = self.batch_label == "一键完成日常" and (
                scheduled_start.take_run_pending()
            )
            if self._scheduled_run:
                run_report.mark("scheduled", True)
            self._report_ended = run_report.ENDED_ERROR
            try:
                if self._setup_stops():
                    return False
                return self._run_children(run_mode)
            except (TaskDisabledException, FinishedException):
                self._report_ended = run_report.ENDED_STOPPED
                self._record_stopped_progress()
                raise
            except Exception:
                # The tool itself broke off (Leo 2026-11-02 「跑程式失敗」):
                # 跑失败也关 still closes the game before the error goes on.
                self._maybe_close_game_after_failures()
                self._maybe_shutdown_after_failures()
                raise
            finally:
                run_report.finish(self._report_ended)

    def _ticked(self, key: str) -> bool:
        """这次跑不跑 ``key``：定时启动给的清单优先，否则看勾选（缺省勾选）。"""
        slot = getattr(self, "_slot_ticks", None)
        if slot is not None:
            return key in slot
        return bool(self.config.get(key, True))

    def _setup_stops(self) -> bool:
        """开跑前检查：伊瑟没有对应项，直接放行。

        原版这里做两件事——账号清单读不出来就不开跑、看一眼主页颜色与繁简
        语言——都是 Etheria 的页面与账号体系。伊瑟不读那份清单、主页也没有那些
        色块，照搬只会误报，所以保留这个方法当挂点，内容留空。
        """
        return False

    def _record_stopped_progress(self) -> None:
        """Stop pressed: keep the children done so far so 继续 skips them."""
        from src.tasks.run_history import default_store

        try:
            default_store().record_stopped_batch(self)
        except Exception as exc:  # never let the record hide the Stop
            self.log_error(f"{self.batch_label}：记录停止前已完成的子任务失败。", exc)

    def _begin_report(self, run_mode: str) -> None:
        rows = []
        for child in self.child_tasks:
            if not self._ticked(child.config_key):
                continue
            task = self._child_task(child.task_class)
            rows.append((child.config_key, str(getattr(task, "name", None) or child.config_key)))
        run_report.begin(
            self.batch_label,
            "仅执行今日未完成" if run_mode == RUN_MODE_INCOMPLETE else "全部已启用子任务",
            rows,
        )

    def _run_children(self, run_mode: str) -> bool:
        only_incomplete = run_mode == RUN_MODE_INCOMPLETE
        from src.tasks import scheduler as task_scheduler
        from src.tasks.run_history import default_store

        history = (
            default_store() if only_incomplete else None
        )
        schedule_store = task_scheduler.default_store()

        completed: list[str] = []
        # Read by _restart_after_crash: what the run after the restart skips.
        self._completed_keys = completed
        done_before_crash = set(getattr(self, "_done_before_crash", None) or ())
        # 运行前就已完成而跳过的子任务：关机判定不能依赖运行结束后的
        # is_completed_today 重算，否则运行跨过 08:00（UTC+8）日界后
        # 这些记录不再算「今日」，会漏关机。
        pre_completed: list[str] = []
        failed: list[str] = []
        skipped: list[str] = []
        stop_remaining = False
        # Each child's own finish time: run_history stamps children with it,
        # not with the batch's end (a child done at 07:58 is yesterday's).
        self._child_finished: dict[str, float] = {}
        self._child_started: dict[str, float] = {}
        self._title_screen_hit = False
        self._game_crashed = False
        # 闪退 is only told when the game ran at the start: a game that was not
        # open (or a PC where this cannot be told) never counts as one.
        self._game_seen = game_process.game_running() is True

        def publish_outcome() -> None:
            # Live per-child progress feeds the run panel's segments and
            # cells during the run; the same keys are written once more with
            # the final values after the loop.
            self.info_set("完成", "、".join(completed) or "-")
            self.info_set("失败", "、".join(failed) or "-")
            self.info_set("跳过", "、".join(skipped) or "-")

        self.info_set("状态", f"{self.batch_label}启动。")
        self.info_set(
            "运行模式",
            "仅执行今日未完成" if only_incomplete else "全部已启用子任务",
        )

        for child in self.child_tasks:
            self._raise_if_stopped()
            if not self._ticked(child.config_key) or stop_remaining:
                skipped.append(child.config_key)
                publish_outcome()
                if stop_remaining:
                    run_report.row_ended(child.config_key, run_report.SKIP, self._stopped_note())
                if (
                    stop_remaining
                    and not self._resume_after_login_set()
                    and self._ticked(child.config_key)
                ):
                    # Otherwise the auto-scheduler relaunches the aborted
                    # batch 8 s later onto the same stuck screen, over and over.
                    cut_off = self._child_task(child.task_class)
                    if cut_off is not None:
                        self._delay_child_schedule(schedule_store, str(cut_off.name), False)
                continue

            task = self._child_task(child.task_class)
            if task is None:
                failed.append(child.config_key)
                publish_outcome()
                run_report.row_ended(child.config_key, run_report.FAIL, "找不到这个任务")
                stop_remaining = True
                self.log_error(f"{self.batch_label}：未找到子任务 {child.config_key}。")
                continue

            if child.config_key in done_before_crash:
                # Done before the game closed (or went to the title screen):
                # the run after the login goes on from where it was, in the
                # mode the player picked.
                skipped.append(child.config_key)
                pre_completed.append(child.config_key)
                publish_outcome()
                run_report.row_ended(child.config_key, run_report.SKIP, CRASH_DONE_NOTE)
                self.log_info(f"{self.batch_label}：{child.config_key} 中断前已做完，跳过。")
                continue

            if history is not None and self._completed_this_period(history, str(task.name)):
                skipped.append(child.config_key)
                pre_completed.append(child.config_key)
                publish_outcome()
                run_report.row_ended(child.config_key, run_report.SKIP, self.period_done_note)
                self.log_info(f"{self.batch_label}：{child.config_key} 本期已完成，跳过。")
                continue

            waiting = only_incomplete and not schedule_store.is_due(str(task.name))
            if (
                waiting
                and getattr(self, "_started_by_player", False)
                and schedule_store.last_run_ok(str(task.name)) is False
            ):
                # The failure wait keeps 打开就自动跑 and the run after a 闪退
                # off a stuck screen; a player's own 跑没跑完的 right after a
                # failure skipped the item for 5 minutes instead (Bilibili
                # 雪见璃, 2026-10-10: 「一键日常还设置了5分钟的cd」).
                waiting = False
                self.log_info(
                    f"{self.batch_label}：{child.config_key} 上次失败，"
                    "这次是你按的开始，现在就再跑一次。"
                )
            if waiting:
                remaining = schedule_store.backoff_remaining_minutes(str(task.name))
                skipped.append(child.config_key)
                publish_outcome()
                run_report.row_ended(
                    child.config_key,
                    run_report.SKIP,
                    f"上次失败，约 {remaining:.0f} 分钟后再试",
                )
                self.log_info(
                    f"{self.batch_label}：{child.config_key} 调度未到期"
                    f"（约 {remaining:.0f} 分钟后可执行），跳过。"
                )
                continue

            if self._game_closed():
                # Closed after the last child ended: nothing to run it on.
                stop_remaining = True
                self._restart_after_crash()
                skipped.append(child.config_key)
                publish_outcome()
                run_report.row_ended(child.config_key, run_report.SKIP, self._stopped_note())
                continue

            self.info_set("当前子任务", child.config_key)
            self.log_info(f"{self.batch_label}：开始 {child.config_key}。")
            self._child_started[child.config_key] = time.time()
            run_report.row_started(child.config_key)
            original_config = task.config
            try:
                # The switches on this card are authoritative for this run. Keep
                # the child task's persisted configuration unchanged while making
                # its own top-level 启用 gate transparent to the batch runner.
                # 执行剩余 also tells the child to skip its own finished parts
                # (trade phases); a full run redoes everything (user,
                # 2026-09-27: "我選擇再點一次就應該再做一次").
                # A 定时启动 slot's own settings for this item come first;
                # the item's saved settings are never written.
                own = (getattr(self, "_slot_settings", None) or {}).get(child.config_key) or {}
                overlay = {**own, ONLY_INCOMPLETE_KEY: only_incomplete}
                task.config = ChainMap(overlay, original_config or {})
                task.info_clear()
                task.done_already_note = ""
                with suppress_task_completion_notifications(task):
                    child_ok = bool(task.run())
                    self._raise_if_stopped()
                    self._child_finished[child.config_key] = time.time()
                    already = child_ok and getattr(task, "done_already_note", "")
                    if already:
                        # Done before this run (seen on screen): 跳过, and
                        # counted as done today like a skip from history.
                        skipped.append(child.config_key)
                        pre_completed.append(child.config_key)
                        publish_outcome()
                        run_report.row_ended(child.config_key, run_report.SKIP, already)
                        self.log_info(f"{self.batch_label}：{child.config_key} {already}，跳过。")
                    elif child_ok:
                        completed.append(child.config_key)
                        publish_outcome()
                        run_report.row_ended(child.config_key, run_report.DONE)
                        self.log_info(f"{self.batch_label}：{child.config_key} 完成。")
                    if child_ok:
                        # Counted for the game day (and week) it started in.
                        started = self._child_started[child.config_key]
                        self._delay_child_schedule(
                            schedule_store, str(task.name), True, now=started
                        )
                    else:
                        failed.append(child.config_key)
                        publish_outcome()
                        crashed = self._game_closed()
                        run_report.row_ended(
                            child.config_key,
                            run_report.FAIL,
                            CRASH_NOTE if crashed else failure_note(task),
                        )
                        stop_remaining = self._after_child_failed(
                            task, child, schedule_store, crashed
                        )
            except (TaskDisabledException, FinishedException):
                # Stop pressed (or the app finishing): never treat it as a
                # child failure, or 失败后继续 would recover and carry on.
                raise
            except Exception as exc:
                self._raise_if_stopped()
                self._child_finished[child.config_key] = time.time()
                failed.append(child.config_key)
                publish_outcome()
                crashed = self._game_closed()
                run_report.row_ended(
                    child.config_key, run_report.FAIL, CRASH_NOTE if crashed else "程序出错"
                )
                self.log_error(f"{self.batch_label}：{child.config_key} 异常。", exc)
                stop_remaining = self._after_child_failed(task, child, schedule_store, crashed)
            finally:
                task.config = original_config
                self.executor.reset_scene(check_enabled=False)

        self.info_set("当前子任务", "-")
        publish_outcome()
        if self._game_crashed:
            # The status says whether the game is being opened again.
            self._report_ended = run_report.ENDED_ABORTED
            # 一直闪退、不再重开时这次就结束了：跑失败也关照样关机（游戏已经没了）。
            self._maybe_shutdown_after_failures()
            return False
        if failed:
            # 中止 only when the batch really stopped early; with 失败后继续 it
            # ran to the end, and "中止" made users think it broke (2026-09-27).
            if stop_remaining:
                self.info_set("状态", f"{self.batch_label}中止。")
                self._report_ended = run_report.ENDED_ABORTED
            else:
                self.info_set("状态", f"{self.batch_label}完成（{len(failed)}项失败）。")
                self._report_ended = run_report.ENDED_FAILED
            self._maybe_close_game_after_failures()
            self._maybe_shutdown_after_failures()
            return False

        self.info_set("状态", f"{self.batch_label}完成。")
        self._report_ended = run_report.ENDED_DONE
        log_task_completion(
            self,
            f"{self.batch_label}完成：已执行 {len(completed)} 项，跳过 {len(skipped)} 项。",
        )
        self._maybe_close_game_after_daily(completed, pre_completed)
        self._maybe_shutdown_after_daily(completed, pre_completed)
        return True

    period_done_note = "今天已经做完"

    @staticmethod
    def _completed_this_period(history, task_name: str) -> bool:
        return history.is_completed_today(task_name)

    def _stopped_note(self) -> str:
        if self._game_crashed:
            if self._resume_after_login_set():
                return "游戏闪退了，重新打开后再跑"
            return "游戏一直闪退，先停下来"
        if self._title_screen_hit:
            return "游戏回到了标题画面，登录后再跑"
        if not bool(self.config.get("失败后继续", True)):
            return "前面有一项失败，设定是失败就停"
        return "前面有一项失败且回不到主页，没有跑"

    def _note_recovery(self, child: DailyBatchChild, stopped: bool) -> None:
        if self._game_crashed:
            if self._resume_after_login_set():
                run_report.add_note(child.config_key, "重新打开游戏，登录后接着跑")
            else:
                run_report.add_note(child.config_key, "游戏一直闪退，先停下来")
        elif self._title_screen_hit:
            run_report.add_note(child.config_key, "游戏回到了标题画面")
        elif stopped and bool(self.config.get("失败后继续", True)):
            run_report.add_note(child.config_key, "回不到主页，后面的停了")
        elif not stopped:
            run_report.add_note(child.config_key, "已回主页")

    def _child_task(self, task_class):
        """The registered instance of exactly ``task_class``.

        ``get_task_by_class`` is an isinstance lookup, so asking for a base
        class could return a subclass instance if the registration order
        changed; this matches the exact class first.
        """

        executor = self.executor
        for task in (
            list(getattr(executor, "onetime_tasks", None) or [])
            + list(getattr(executor, "trigger_tasks", None) or [])
        ):
            if type(task) is task_class:
                return task
        return executor.get_task_by_class(task_class)

    def _raise_if_stopped(self) -> None:
        """Honour Stop even when a child swallowed it.

        ok-script clears the executor's current task before raising
        TaskDisabledException, so a child that catches it with a broad
        ``except Exception`` leaves later sleeps unaware of the Stop; the
        batch's own flag still records it (review 2026-09-26).
        """

        if not getattr(self, "_enabled", True):
            raise TaskDisabledException()

    def _resume_after_login_set(self) -> bool:
        """This run ends early and runs again (what is left) after a login."""
        return bool(getattr(self, "_start_after_login", False)) and (
            self._title_screen_hit or self._game_crashed
        )

    def _after_child_failed(self, task, child: DailyBatchChild, schedule_store, crashed) -> bool:
        """After a child failed: True when the children after it must stop."""
        if crashed:
            stopped = True
            self._restart_after_crash()
        else:
            stopped = not self._continue_after_failure(task, child)
        if not (crashed or self._resume_after_login_set()):
            # 闪退 and the title screen are not the child's fault: no failure
            # wait, so the run after the login does it again.
            self._delay_child_schedule(schedule_store, str(task.name), False)
        self._note_recovery(child, stopped)
        return stopped

    def _game_closed(self) -> bool:
        """The game ran when this run started and is gone now (闪退)."""
        if self._game_crashed or not getattr(self, "_game_seen", False):
            return self._game_crashed
        return game_process.game_running() is False

    def _restart_after_crash(self) -> bool:
        """The game closed by itself (Leo 2026-10-09): open it again, log in,
        then go on from where it was.  True when the restart is on its way.

        At most ``CRASH_RESTARTS_MAX`` times for one start by the player
        (returns to the title screen count too); the run after the login
        comes back here if the game closes again.
        """
        self._game_crashed = True
        if not self._may_resume():
            self.info_set("状态", "游戏一直闪退，先停下来。")
            self.log_warning(
                f"{self.batch_label}：游戏又闪退了"
                f"（已重新打开 {self._crash_restarts} 次），先停下来。"
            )
            return False
        self._count_down_before_reopen()
        if not self._arm_login_after_crash():
            self.log_warning(f"{self.batch_label}：游戏闪退了，找不到自动登录，没有重新打开。")
            return False
        self._resume_after_login()
        self.info_set("状态", "游戏闪退了，重新打开游戏，登录后接着跑没做完的。")
        self.log_warning(
            f"{self.batch_label}：游戏闪退了，重新打开游戏，登录后接着跑没做完的"
            f"（第 {self._crash_restarts} 次）。"
        )
        self._open_game()
        return True

    def _count_down_before_reopen(self) -> None:
        """A closed game cannot be told from a 闪退: give 停止 a visible chance
        first.  Stop raises out of the sleep before anything is armed."""
        message = "游戏关掉了，{left} 秒后重开，按停止取消。"
        self.log_warning(message.format(left=REOPEN_COUNTDOWN_SECONDS), notify=True)
        for left in range(REOPEN_COUNTDOWN_SECONDS, 0, -1):
            self.info_set("状态", message.format(left=left))
            self.sleep(1)
            self._raise_if_stopped()

    def _may_resume(self) -> bool:
        return int(getattr(self, "_crash_restarts", 0) or 0) < CRASH_RESTARTS_MAX

    def _resume_after_login(self) -> None:
        """The game left this run (闪退, or back on the title screen), not
        the child's fault: after the login the run goes on from where it was."""
        self._crash_restarts = int(getattr(self, "_crash_restarts", 0) or 0) + 1
        self._resuming_after_crash = True
        self._start_after_login = True
        # Only what this run did this game day is skipped: one started before
        # 08:00 is yesterday's.
        today = day_start_ts()
        done = set()
        if getattr(self, "_done_before_crash_day", None) == today:
            done = set(getattr(self, "_done_before_crash", None) or ())
        started = getattr(self, "_child_started", None) or {}
        done.update(
            key
            for key in getattr(self, "_completed_keys", None) or ()
            if day_start_ts(started.get(key)) == today
        )
        self._done_before_crash = done
        self._done_before_crash_day = today
        # The mode the player picked, not 跑没跑完的: a 跑勾选的 run must not
        # skip ticked items done earlier today (live 2026-10-10).
        self.request_run_mode(getattr(self, "_run_mode", None) or RUN_MODE_INCOMPLETE)

    def _arm_login_after_crash(self) -> bool:
        """Log in after the restart, even with 自动登录游戏 off: for this
        run only, as a run on the 桌面分身 does (the setting is not saved)."""
        try:
            from src.tasks.trigger.AutoLoginTask import AutoLoginTask
        except ImportError:  # pragma: no cover
            return False
        login = self.executor.get_task_by_class(AutoLoginTask)
        if login is None:
            return False
        login._enabled = True
        reset = getattr(login, "_reset_login_state", None)
        if callable(reset):
            reset("游戏闪退后重新打开，自动登录。")
        else:
            login._finished = False
        return True

    def _open_game(self) -> None:
        """Start the game the way a start does when it is closed; the
        auto-login then logs in and lets this batch run again."""
        try:
            from ok import og

            og.app.start_controller.start(None)
        except Exception as exc:
            self.log_error(f"{self.batch_label}：重新打开游戏失败。", exc)

    def _continue_after_failure(self, task, child: DailyBatchChild) -> bool:
        """Return True when the batch may go on after ``child`` failed."""
        if not bool(self.config.get("失败后继续", True)):
            self.log_warning(f"{self.batch_label}：{child.config_key} 失败，停止后续子任务。")
            return False
        if self._recover_home(task):
            self.log_warning(
                f"{self.batch_label}：{child.config_key} 失败，已回到主页，继续后续子任务。"
            )
            return True
        if getattr(task, "_recovery_saw_title", False) and self._auto_login_pending():
            if not self._may_resume():
                self.log_warning(
                    f"{self.batch_label}：游戏又回到了标题画面"
                    f"（已接着跑 {self._crash_restarts} 次），先停下来。"
                )
                return False
            # Back on the title screen: once auto-login reaches home it
            # re-queues this batch, which goes on from where it was.
            self._title_screen_hit = True
            self._resume_after_login()
            self.log_warning(
                f"{self.batch_label}：游戏回到了标题画面，自动登录后继续执行未完成的子任务。"
            )
            return False
        self.log_warning(
            f"{self.batch_label}：{child.config_key} 失败且无法确认回到主页，停止后续子任务。"
        )
        return False

    @staticmethod
    def _recover_home(task) -> bool:
        from src.tasks.BaseEtheriaTask import BaseEtheriaTask

        if not isinstance(task, BaseEtheriaTask):
            return False
        from src.tasks.recovery import recover_to_home

        try:
            return recover_to_home(task)
        except (TaskDisabledException, FinishedException):
            raise
        except Exception as exc:
            task.log_info(f"恢复主页：出错，回不到主页：{exc!r}")
            return False

    def _all_done_today(
        self,
        completed: list[str],
        pre_completed: list[str] | tuple[str, ...],
        action: str,
    ) -> bool:
        """Every ticked child is done today (a 周常 this week); else logs why
        ``action`` is not done.  See _maybe_shutdown_after_daily for the rules."""
        enabled_children = [
            child
            for child in self.child_tasks
            if self._ticked(child.config_key)
        ]
        if not enabled_children:
            self.log_info(f"{self.batch_label}：没有已启用子任务，不执行{action}。")
            return False
        from src.tasks.run_history import default_store

        history = default_store()
        for child in enabled_children:
            if child.config_key in completed or child.config_key in pre_completed:
                continue
            task = self._child_task(child.task_class)
            name = str(getattr(task, "name", None) or child.config_key)
            if child.weekly and history.is_completed_this_week(name):
                continue
            if not history.is_completed_today(name):
                self.log_info(
                    f"{self.batch_label}：{child.config_key} 今日未完成，不执行{action}。"
                )
                return False
        return True

    def _others_in_line(self, action: str) -> bool:
        """定时启动 has another 帳號 to run right after this one (two 帳號 at
        one time): ``action`` waits for the last of them."""
        if not scheduled_start.queued:
            return False
        self.log_info(f"{self.batch_label}：定时启动后面还有别的账号要跑，先不{action}。")
        return True

    def _scheduled_option(self, name: str) -> bool:
        """定时启动's own 做完关闭游戏 / 做完关机, for the run it started."""
        if not getattr(self, "_scheduled_run", False):
            return False
        return bool(getattr(scheduled_start.load(), name, False))

    def _close_game_wanted(self) -> bool:
        return bool(self.config.get(CLOSE_GAME_KEY, False)) or self._scheduled_option(
            "close_game"
        )

    def _close_even_after_failure(self) -> bool:
        """关闭游戏时机 is 跑失败也关 (定时启动 runs use the same choice)."""
        return self.config.get(CLOSE_GAME_WHEN_KEY, CLOSE_WHEN_CLEAN) == CLOSE_WHEN_ALWAYS

    def _maybe_close_game_after_daily(
        self,
        completed: list[str],
        pre_completed: list[str] | tuple[str, ...] = (),
    ) -> None:
        """Leo 2026-10-20: close the game once everything is done.

        Only called after a run with no failed child, so together with
        _all_done_today this is 「全部完成無異常錯誤才關」.  With
        跑失败也关 the run ending is enough.
        """
        if not self._close_game_wanted():
            return
        if self._others_in_line("关闭游戏"):
            return
        if not self._close_even_after_failure() and not self._all_done_today(
            completed, pre_completed, "关闭游戏"
        ):
            return
        if self._close_game(CLOSE_GAME_FAILED_NOTE):
            self.info_set("状态", "今日日常已全部完成，已关闭游戏。")
            self.log_info(f"{self.batch_label}：{CLOSE_GAME_NOTE}。")
            run_report.set_notice(CLOSE_GAME_NOTE)

    def _maybe_close_game_after_failures(self) -> None:
        """跑失败也关: the run ended with failed items (stopped early or
        ran to the end) or the tool hit an error.  Not after a 闪退 / title screen that is reopened
        and run again, and never after the player's own Stop."""
        if not getattr(self, "config", None) or not self._close_game_wanted():
            return
        if not self._close_even_after_failure():
            self.log_info(f"{self.batch_label}：有几项失败，设定是全部成功才关，不关闭游戏。")
            return
        if self._resume_after_login_set():
            self.log_info(f"{self.batch_label}：重新登录后还要接着跑，先不关闭游戏。")
            return
        if self._others_in_line("关闭游戏"):
            return
        if self._close_game(CLOSE_GAME_AFTER_FAIL_FAILED_NOTE):
            self.info_set("状态", f"{self.batch_label}跑完了，有几项失败，已关闭游戏。")
            self.log_info(f"{self.batch_label}：{CLOSE_GAME_AFTER_FAIL_NOTE}。")
            run_report.set_notice(CLOSE_GAME_AFTER_FAIL_NOTE)

    def _close_game(self, failed_note: str) -> bool:
        # The window the run resized goes back first: the game keeps the
        # size it closes at for its next start (player 2026-11-27).
        game_size.give_back_now(self)
        try:
            closed = game_process.close_game()
        except Exception as exc:
            self.log_error(f"{self.batch_label}：关闭游戏失败。", exc)
            closed = False
        if not closed:
            self.log_warning(f"{self.batch_label}：{failed_note}。")
            run_report.set_notice(failed_note)
        return closed

    def _shutdown_wanted(self) -> bool:
        return bool(self.config.get("完成日常后自动关机", False)) or self._scheduled_option(
            "shutdown"
        )

    def _maybe_shutdown_after_daily(
        self,
        completed: list[str],
        pre_completed: list[str] | tuple[str, ...] = (),
    ) -> None:
        """全部已启用子任务今日均已完成时按配置执行倒计时关机。

        「今日已完成」= 本轮运行完成（账本记录在 task_done 时才落盘，此刻
        还查不到，故并上 ``completed``）、运行前已有今日完成记录
        （``pre_completed``，由 run() 循环即时采集）或判定时刻的历史记录；
        任一已启用子任务两者皆不满足（含调度未到期跳过）时不关机。
        没有任何已启用子任务时不关机：全称判定对空集合为真，但一次没有
        执行任何日常的成功运行不应触发关机。
        「什么时候关」选跑失败也关时，跑完就关机，和关闭游戏同一个规则。
        """
        if not self._shutdown_wanted():
            return
        if self._others_in_line("自动关机"):
            return
        if self._close_even_after_failure():
            self._shutdown_now(
                f"{self.batch_label}跑完了，{SHUTDOWN_COUNTDOWN_SECONDS} 秒后照设定自动关机。"
            )
            return
        if not self._all_done_today(completed, pre_completed, "自动关机"):
            return
        self._shutdown_now(f"今日日常已全部完成，{SHUTDOWN_COUNTDOWN_SECONDS} 秒后自动关机。")

    def _maybe_shutdown_after_failures(self) -> None:
        """A player asked (2026-11-29): with 跑失败也关 the PC is shut down
        too when some item failed, as the game is closed (they are away and
        cannot do it).  Same rules as _maybe_close_game_after_failures: not
        before a re-login that runs on, never after the player's own Stop
        (that path never gets here) nor a 闪退 that is opened again."""
        if not getattr(self, "config", None) or not self._shutdown_wanted():
            return
        if not self._close_even_after_failure():
            self.log_info(f"{self.batch_label}：有几项失败，设定是全部成功才关，不关机。")
            return
        if self._resume_after_login_set():
            self.log_info(f"{self.batch_label}：重新登录后还要接着跑，先不关机。")
            return
        if self._others_in_line("自动关机"):
            return
        self._shutdown_now(
            f"{self.batch_label}跑完了，有几项失败，{SHUTDOWN_COUNTDOWN_SECONDS} 秒后照设定自动关机。"
        )

    def _shutdown_now(self, status: str) -> None:
        try:
            scheduled = _schedule_system_shutdown(SHUTDOWN_COUNTDOWN_SECONDS)
        except (OSError, subprocess.SubprocessError) as exc:
            self.log_error(f"{self.batch_label}：自动关机调用失败。", exc)
            return
        if not scheduled:
            self.log_error(f"{self.batch_label}：系统拒绝了自动关机计划，本次关机未执行。")
            return
        self.info_set("状态", status)
        self.log_info(
            f"{self.batch_label}：{status.rstrip('。')}；取消请在命令行执行 shutdown /a。",
            notify=True,
        )


class DailyBatchTask(ChildBatchTask):
    """一键完成日常（伊瑟）：子项是 src/tasks/etheria 下的脚本。"""

    @property
    def child_tasks(self):
        """子项表，按任务设定页拖出来的顺序。

        顺序存在 configs/etheria_one_key_order.json（``one_key_order``），
        没拖过就是表里的顺序。实例上直接设过（测试、外部调用）也认那份。
        """
        children = tuple(self.__dict__.get("child_tasks", DAILY_BATCH_CHILDREN))
        order = one_key_order.load()
        if not order:
            return children
        rank = {name: index for index, name in enumerate(order)}
        head = [child for child in children if child.config_key in rank]
        tail = [child for child in children if child.config_key not in rank]
        head.sort(key=lambda child: rank[child.config_key])
        return tuple(head) + tuple(tail)

    @child_tasks.setter
    def child_tasks(self, value) -> None:
        self.__dict__["child_tasks"] = tuple(value)

    def load_config(self):
        # 勾选键是脚本类名、不是固定配置项；ok 的 Config 以 default_config 为准
        # 重建（不在默认表里的键直接丢），所以加载前先补进默认表，否则每次启动
        # 都会把勾选清空一次。值 True 与 _ticked() 里 config.get(key, True) 一致。
        defaults = getattr(self, "default_config", None)
        if isinstance(defaults, dict):
            for child in DAILY_BATCH_CHILDREN:
                defaults.setdefault(child.config_key, True)
        own = _read_json(_config_file(self.__class__.__name__))
        super().load_config()
        if own and CLOSE_GAME_KEY not in own:
            # 老玩家第一次见到「关闭游戏」时提示一次；新装的玩家不弹。
            self.config[CLOSE_GAME_NOTICE_KEY] = True
        if own and RUN_NOTIFY_NOTICE_KEY not in own:
            self.config[RUN_NOTIFY_NOTICE_KEY] = True
        if own and SCHEDULE_NOTICE_KEY not in own:
            self.config[SCHEDULE_NOTICE_KEY] = True
        if own and STATUS_BAR_NOTICE_KEY not in own:
            self.config[STATUS_BAR_NOTICE_KEY] = True


def _config_file(name: str):
    from pathlib import Path

    from ok.util.config import Config
    from ok.util.file import get_relative_path

    return Path(get_relative_path(Config.config_folder, f"{name}.json"))


def _read_json(path) -> dict:
    import json

    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}
