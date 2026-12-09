"""竞技场：主城 → 竞技之域 → 竞技场 → 选对手 → 确认快捷战斗为开 → 战斗 → 胜负分支 → 打满场次回主城。

移植自 ok-Etheria ``src/tasks/ArenaTask.py``（951 行）。链路与坐标来自界面采样，全部按 0–1 相对值：
  主城底栏「竞技之域」→ 落地页三张卡点「竞技场」
  → 竞技场页右下「挑战」→ 选对手页（5 张对手卡）
  → 点对手卡 → 浮层「防守阵容」里的「挑战」→ 战斗准备页
  → 确认「快捷战斗」为开 → 右下「战斗」→ 结算（战斗胜利 / 战斗失败）
  → 点空白回选对手页 → 输了点右下「刷新」换对手

用户口径（2026-12-04）：
  1) 对手固定选第二个；
  2) 次数按场算（胜负都记一场，打满即停）；
  3) 失败后刷新对手，成功不需要刷新；刷新剩余 0 次时直接选现有对手；
  4) 打满后返回主页。
"""

from __future__ import annotations

import re
import time

import numpy as np

from ok import CannotFindException, TaskDisabledException

from src.tasks.EtheriaOneTimeTask import EtheriaOneTimeTask
from src.tasks.etheria.common import EtheriaTaskMixin
from src.tasks.etheria.pages import (  # noqa: F401  (PAGE_* 供调用方与日志复用)
    PAGE_ARENA_LOBBY,
    PAGE_ARENA_PARK,
    PAGE_BATTLE,
    PAGE_BATTLE_PREP,
    PAGE_MAIN,
    PAGE_OPPONENT_LIST,
    PAGE_RESULT,
    PAGES,
    RESULT_TITLE_AREA,
    PageLayer,
)

CONF_ROUNDS = "挑战场次"
CONF_OPPONENT = "对手序号"
CONF_TIMEOUT = "单场超时(秒)"

# ---------------- 坐标（0–1 相对值） ----------------
# 「进入竞技之域 / 左上返回 / 竞技场卡」这几个落点已经收进 pages.py 的出口表，
# 这里只留本任务自己用的业务坐标。

# 竞技场页右下「挑战」
ARENA_CHALLENGE = (0.880, 0.860)

# 选对手页：5 张对手卡的中心（x），行中心 y
OPPONENT_X = (0.152, 0.336, 0.516, 0.695, 0.877)
OPPONENT_Y = 0.514

# 对手卡浮层（防守阵容 + 券 ×1 + 挑战按钮）
POPUP_AREA = (0.40, 0.26, 0.66, 0.80)
POPUP_CHALLENGE = (0.518, 0.732)

# 点卡后等浮层的窗口：这么长时间没出现，就再点一次同一张卡（最多 POPUP_RETRY 次）
POPUP_WAIT = 3.0
POPUP_RETRY = 1

# 前台物理点击开关（用户 2026-12-06 要求：「这里的点击卡片改为前台点击」）
CARD_FOREGROUND_CLICK = True
CARD_CLICK_MOVE = False

# 选对手页右下「刷新 x/5」
REFRESH_BTN = (0.874, 0.933)
REFRESH_AREA = (0.78, 0.88, 1.0, 1.0)
REFRESH_RE = re.compile(r"(\d+)\s*[/|]\s*(\d+)")

# 战斗准备页：右下「战斗」按钮 + 「快捷战斗」分段开关（关 | 开）
BATTLE_BTN = (0.890, 0.850)
BATTLE_AREA = (0.82, 0.78, 1.0, 1.0)
SWITCH_OFF_X = 0.672
SWITCH_ON_X = 0.737
SWITCH_Y = (0.703, 0.690)
SWITCH_AREA = (0.62, 0.66, 0.80, 0.75)

# 对手卡「胜利积分」标签行：点卡前在这里实测卡位
OPPONENT_LABEL_AREA = (0.0, 0.17, 1.0, 0.32)

# 点「战斗」后确认真的进了战斗
BATTLE_RETRY = 3
BATTLE_CONFIRM_WAIT = 8.0
BATTLE_HUD_TEXTS = ("X100", "自动")

# 结算页点空白返回
RESULT_BLANK = (0.55, 0.72)

# ---------------- 判据文案 ----------------

LIST_HINT = "请选择挑战对手"
PREP_TEXTS = ("快捷战斗", "可上阵人数")
# 准备页「当前阵容配装与预设阵容不一致，需要使用上次的预设阵容配装进行战斗吗?」
# 这个框只在点过「战斗」之后才弹，页面上「确定」也只在这一处：
# 判据就用这一个词 + 按钮小区域（约 30 ms），不再整帧读屏拼问句片段（约 1.1 s）。
LOADOUT_CONFIRM_TEXT = "确定"
LOADOUT_CONFIRM_AREA = (0.5682, 0.5734, 0.6452, 0.6557)
LOADOUT_CLICK_MAX = 2      # 「确定」最多点两次：被吞一枪补一枪
LOADOUT_GONE_WAIT = 3.0    # 点完等这个框消失的上限

WIN_TEXTS = ("战斗胜利", "获得奖励")
LOSE_TEXTS = ("战斗失败",)
RESULT_TEXTS = WIN_TEXTS + LOSE_TEXTS
UPGRADE_TEXTS = ("段位提升", "UPGRADE")
UPGRADE_MAX_DISMISS = 3
RESULT_DISMISS_MAX = 4

# ---------------- 竞技场奖励（大厅底栏「奖励」） ----------------
REWARD_ENTRY_BTN = (0.258, 0.816)
REWARD_ENTRY_TEXT = "奖励"                     # 底栏这一格只有「奖励」，本页唯一
REWARD_ENTRY_AREA = (0.230, 0.775, 0.300, 0.865)
REWARD_ENTRY_WAIT = 3.0
REWARD_PANEL_TEXT = "竞技场奖励"
REWARD_DOT_AREA = (0.268, 0.752, 0.306, 0.800)
# 裁图识别区（crop=True）：采样 20261208_035342 实测
REWARD_TITLE_AREA = (0.43, 0.11, 0.57, 0.21)      # 面板标题（16 帧，众数 0.4563,0.1468–0.5417,0.1937）
REWARD_OVERLAY_AREA = (0.40, 0.79, 0.62, 1.00)    # 领奖遮罩底部「点击空白处继续」（实测 y 0.82–0.95 两种高度）
REWARD_DOT_MIN_PIXELS = 20
REWARD_TAB_AREA = (0.10, 0.20, 0.92, 0.32)
REWARD_TABS = (
    # (页签名, 到位判据词, 判据区域)
    # 只切前两个页签：后两个（段位奖励 / 排名奖励）只是说明，领不了，不用管。
    # 到位判据 = 这一页自己的列表真的画出来了——点页签那一瞬间还停在上一页，
    # 直接找「领取」会点到旧行（2026-12-09 用户截图反馈「还没识别到就切走了」）。
    ("每周挑战奖励", "累计", (0.230, 0.33, 0.330, 0.79)),   # 列表描述列「累计挑战N次」
    ("冲段奖励", "赛季", (0.140, 0.30, 0.260, 0.36)),       # 左上「赛季剩余时间」
)
REWARD_TAB_WAIT = 3.0           # 切页签后等本页标志词出现（实测 <1 s，留足慢的一次）
REWARD_CLAIM_AREA = (0.70, 0.30, 0.87, 0.82)   # 只框右边的按钮列（1510×831 实测按钮 x 1101–1241 / y 284–332，列 x 0.70–0.87）
REWARD_CLAIM_TEXT = "领取"
REWARD_CLAIM_MAX = 8
REWARD_CLAIM_WAIT = 2.5         # 切页签后列表重绘实测 0.3–0.6 s，留足慢的一次
REWARD_CLAIM_AGAIN = 0.8        # 已经领过一行、只是找下一行，列表早刷好了，不必再等满
REWARD_TAB_SETTLE = 0.15        # 点页签后先给一小段，避免第一帧还停在旧页签的列表上
REWARD_OVERLAY_TEXTS = ("获得物品", "点击空白")
REWARD_BLANK = (0.600, 0.855)    # 浮层内的真空白：列表末行下方、面板底边以上；(0.5,0.92) 已落到面板外
REWARD_OVERLAY_APPEAR = 2.0      # 点完「领取」→「获得物品」浮层浮出来（实测 0.3–0.8 s）
REWARD_ROW_FLIP = 1.5            # 浮层点掉后，这一行翻成「已领取」的等待（实测 <0.3 s）
REWARD_OVERLAY_TEXT = "点击空白"  # 浮层底部「点击空白处继续」
REWARD_CLOSE_BTN = (0.841, 0.187)

# 右上角「挑战次数」：纯数字、没有文字标签。只读顶部横带的右半
FIGHT_COUNT_AREA = (0.620, 0.004, 1.000, 0.100)
FIGHT_COUNT_ZERO_TEXT = ("十", "O", "o")

# 选对手页左上角的返回是纯图标（无文字），必须按坐标点
LOBBY_BACK_BTN = (0.067, 0.053)
LOBBY_BACK_WAIT = 4.0

# 动画中间帧的坐标不是最终落点，连续两次读数中心差 <= STABLE_PX 才认稳定
STABLE_PX = 8
STABLE_TRIES = 5
STABLE_GAP = 0.3

# 开关判定的亮度差（白底选中 vs 深色未选）
SWITCH_DELTA = 40.0

REFRESH_LIMIT = 5
FIGHT_ATTEMPTS = 2


class OutOfAttempts(CannotFindException):
    """右上角挑战次数已为 0：不是错误，是正常收工信号。"""


class ArenaTask(EtheriaTaskMixin, EtheriaOneTimeTask, PageLayer):
    """竞技场日常。mix 顺序：业务 Mixin → 外壳基类 → 页面层（页面层只加方法）。"""

    takeover = False         # 前台任务：低级鼠标钩子会让光标发涩，默认关
    failure_retry = 1
    frozen_retry = False

    # 从主城进竞技之域
    start_from_home = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "竞技场"
        self.description = ("选第二个对手打竞技场，输了刷新换人，打满场次回主页。"
                            "前台任务：开跑会把游戏窗口提到最前，期间别把游戏切到后台")
        self.group_name = "伊瑟日常"
        self.default_config.update({
            CONF_ROUNDS: 5,
            CONF_OPPONENT: 2,
            CONF_TIMEOUT: 600,
        })
        self.config_type.update({
            CONF_ROUNDS: {"min": 1, "max": 99},
            CONF_OPPONENT: {"min": 1, "max": 5},
            CONF_TIMEOUT: {"min": 120, "max": 3600},
        })
        self.config_description.update({
            CONF_ROUNDS: "打满这么多场就停（胜负都算一场）",
            CONF_OPPONENT: "固定选第几张对手卡（1–5，默认 2）",
            CONF_TIMEOUT: "单场从进战斗到出结算最多等多久，超时算失败并停止",
        })

    # ---------------- 入口 ----------------

    def run(self, *args, **kwargs):
        super().run(*args, **kwargs)
        # 前台任务：卡片点选走真实物理点击，必须让游戏窗口在前台
        if not self.bring_game_front():
            self.log_warning("没能把游戏窗口切到前台；卡片点击可能被当成拖动，建议先手动点一下游戏窗口")
        try:
            self.do_run()
        except TaskDisabledException:
            self.log_info("任务被手动停止")
            raise
        except Exception as e:
            self.record_failure(e)
            self.log_error("竞技场任务异常结束", e)
            return False
        self.log_completion("竞技场任务完成")
        return True

    def do_run(self):
        self.stage(type(self).__name__ + " · 开始")
        rounds = int(self.config.get(CONF_ROUNDS, 5) or 5)
        index = int(self.config.get(CONF_OPPONENT, 2) or 2)
        timeout = float(self.config.get(CONF_TIMEOUT, 600) or 600)
        index = min(max(index, 1), len(OPPONENT_X))

        self.log_info(f"开始：打 {rounds} 场，固定选第 {index} 个对手，单场超时 {timeout:.0f}s")
        if not self.leave_to_main():
            raise CannotFindException("开始时没有回到主城")

        self.enter_arena()

        refresh_left = REFRESH_LIMIT
        played = 0
        while played < rounds and not self.stop_requested():
            left = self.read_fight_count(refresh=True)   # 每场开头真读一次，其余调用共用
            if left == 0:
                self.log_info("右上角战斗次数已经为 0，停止挑战（接下来只领奖励）")
                break
            if left is not None:
                self.log_info(f"右上角剩余战斗次数：{left}")
            key = self.page_key()
            self.log_info(f"第 {played + 1}/{rounds} 场：当前页「{self.page_name(key)}」")
            if key != PAGE_OPPONENT_LIST:
                self.open_opponent_list()
            refresh_left = self.read_refresh_left(refresh_left)

            try:
                win = self.play_one(index, timeout)
            except OutOfAttempts as err:
                self.log_info(f"{err}，结束挑战（接下来只领奖励）")
                break
            played += 1
            self.log_info(f"第 {played}/{rounds} 场结束：{'胜利' if win else '失败'}")

            if played >= rounds or self.stop_requested():
                break

            if not win:
                if refresh_left > 0:
                    self.refresh_opponent()
                    refresh_left -= 1
                else:
                    self.log_info("刷新次数已用尽，直接选现有对手")

        self.log_info(f"已完成 {played} 场，开始领奖励")
        try:
            claimed = self.claim_rewards()
            self.log_info(f"已完成 {played} 场，本次领到 {claimed} 次奖励")
        except Exception as e:      # 领奖是附加环节，失败不拖累主流程回主城；但必须留下痕迹
            self.log_error("领奖环节出错，任务本体继续回主城", e)
            self.note_report(f"领奖失败：{e}")
            self.info_set("状态", f"领奖失败：{e}")
        self.log_info(f"已完成 {played} 场，返回主页")
        if not self.leave_to_main():
            self.log_warning("没能自动返回主城，请手动退出竞技场")

    def leave_to_main(self, time_out=45):
        """逐级退回主城：先认页，认得出是竞技场那两页就按它们的「返回」出口，其余交给 go_to_main_city。"""
        for _ in range(3):
            # 领奖浮层还在时，点「返回」会被这层全屏浮层吃掉，人就像卡在这页
            if self.has_text(REWARD_OVERLAY_TEXT, area=REWARD_OVERLAY_AREA, crop=True):
                self.dismiss_reward_overlay()
            key = self.page_key()
            if key == PAGE_MAIN:
                return True
            page = PAGES.get(key)
            if page is None or "返回" not in page.exits:
                break
            if not self.take("返回", src=key, after_sleep=0):
                self.log_warning(f"点「{page.name}」的返回没回上一页，改用 go_to_main_city 兜底")
                break
        return self.go_to_main_city()

    # ---------------- 进入竞技场 ----------------

    def enter_arena(self):
        """主城 → 竞技之域 → 竞技场（每步按目标页判据确认到达，出口表写在 pages.py）。"""
        key = self.page_key()
        self.log_info(f"进入竞技场前所在页：{self.page_name(key)}")
        if key not in (PAGE_MAIN, PAGE_ARENA_PARK, PAGE_ARENA_LOBBY):
            # 认不出来就先回主城：在未知页上盲点等于把问题往后推
            if not self.leave_to_main():
                raise CannotFindException("进竞技场前无法回到主城")
        ok = self.goto(PAGE_ARENA_LOBBY, via=(("进入竞技之域", PAGE_MAIN),
                                              ("进入竞技场", PAGE_ARENA_PARK)))
        if not ok:
            self.dump_texts("进竞技场失败，当前屏幕文本")
            raise CannotFindException("没有进入竞技场大厅")

    # ---------------- 选对手 ----------------

    def on_list_page(self):
        return self.page_is(PAGE_OPPONENT_LIST)

    def open_opponent_list(self):
        """竞技场大厅右下「挑战」→ 选对手页；到达以目标页判据「请选择挑战对手」确认。"""
        if self.page_is(PAGE_OPPONENT_LIST):
            return
        if self.take("进入选对手", src=PAGE_ARENA_LOBBY):
            return
        self.dump_texts("进选对手页失败，当前屏幕文本")
        raise CannotFindException("没有进入选择挑战对手页")

    def _stable_box(self, finder, what, samples=None, min_hits=None, seed=None,
                    trailing_hits=None):
        """等动画停稳再取框：连续两次读数中心差 ≤ STABLE_PX 才算稳定。

        比「只读一次」可靠：浮层从 x=734 滑到 476 的过程中间，单帧读数会点偏；
        一直动就按最后一次读数走。
        """
        need = int(samples or 2)
        prev = None
        seen = []
        for _ in range(max(STABLE_TRIES, need)):
            box = finder()
            if box is not None:
                seen.append(box)
            if box is not None and prev is not None:
                dx = abs((box.x + box.width / 2.0) - (prev.x + prev.width / 2.0))
                dy = abs((box.y + box.height / 2.0) - (prev.y + prev.height / 2.0))
                if dx <= STABLE_PX and dy <= STABLE_PX:
                    return box
            prev = box if box is not None else prev
            self.sleep(STABLE_GAP)
        if seen:
            self.log_warning(f"{what}一直没停稳，按最后一次读数点")
            return seen[-1]
        return None

    def challenge_area(self, box):
        """以已知的「挑战」框为中心，取整屏 1/8 面积的一块区域（比例同屏幕，贴边则内收）。

        为什么要限制在这块：每帧一次 OCR，整屏 0.58 s；只读 1/8 面积是 0.14 s。
        """
        width_px = float(self.frame_size()[0]) * self.CHALLENGE_AREA_SCALE
        height_px = float(self.frame_size()[1]) * self.CHALLENGE_AREA_SCALE
        center_x = float(box.x) + float(box.width) / 2.0
        center_y = float(box.y) + float(box.height) / 2.0
        full_w, full_h = float(self.frame_size()[0]), float(self.frame_size()[1])
        left = min(max(0.0, center_x - width_px / 2.0), full_w - width_px)
        top = min(max(0.0, center_y - height_px / 2.0), full_h - height_px)
        return (left / full_w, top / full_h,
                (left + width_px) / full_w, (top + height_px) / full_h)

    def stable_challenge_box(self, hint=None, seed=None):
        """浮层「挑战」的稳定框；一次都没读到返回 None。"""
        quick = dict(samples=self.CHALLENGE_SAMPLES, min_hits=self.CHALLENGE_MIN_HITS,
                     trailing_hits=self.CHALLENGE_TRAILING_HITS, seed=seed)
        if hint is None:
            return self._stable_box(lambda: self.find_exact("挑战", area=(0.3376, 0.8261, 0.9612, 1.0000), crop=True), "浮层「挑战」", **quick)
        area = self.challenge_area(hint)
        box = self._stable_box(lambda: self.find_exact("挑战", area=area, crop=True),
                               "浮层「挑战」", **quick)
        if box is not None:
            return box
        whole = self.find_exact("挑战", area=(0.3376, 0.8261, 0.9612, 1.0000), crop=True)
        if whole is None:
            return None
        self.log_warning(f"浮层「挑战」超出 1/8 区域（整屏实测({whole.x:.0f},{whole.y:.0f})），退回整屏共识")
        return self._stable_box(lambda: self.find_exact("挑战", area=(0.3376, 0.8261, 0.9612, 1.0000), crop=True), "浮层「挑战」", **quick)

    def stable_opponent_x(self, index):
        """等对手卡列表停稳再取第 index 张卡的实测 x；读不全就重读，最后才退回固定坐标。"""
        prev = None
        seen = 0
        for attempt in range(1, STABLE_TRIES + 1):
            boxes = [b for b in self.read_boxes(area=OPPONENT_LABEL_AREA, name="对手卡标签", crop=True)
                     if "胜利积分" in (b.name or "")]
            boxes = sorted(boxes, key=lambda b: b.x)
            seen = len(boxes)
            if seen < index:
                self.log_warning(f"第 {attempt} 次只测到 {seen} 个对手卡标签（要第 {index} 张），重读")
                self.sleep(STABLE_GAP)
                continue
            box = boxes[index - 1]
            x = (box.x + box.width / 2.0) / self.frame_size()[0]
            if prev is not None and abs(x - prev) * self.frame_size()[0] <= STABLE_PX:
                self.log_info(f"第 {index} 张对手卡实测中心 x={x:.3f}（共测到 {seen} 张，位置已稳定）")
                return x
            if prev is not None:
                self.log_info(f"对手卡列表还在滑（{prev:.3f} → {x:.3f}），等它停稳")
            prev = x
            self.sleep(STABLE_GAP)
        if prev is not None:
            self.log_warning(f"对手卡位置一直不稳，按最后一次实测 x={prev:.3f} 点")
            return prev
        self.log_warning(f"始终测不到第 {index} 张对手卡标签，退回固定坐标")
        return OPPONENT_X[index - 1]

    def read_fight_count(self, refresh=False):
        """右上角剩余挑战次数；读不到返回 None（不阻断流程）。

        顶部横带上还有钻石总数（5 位数）与键位提示，「0」又常被 OCR 读成「十」，
        所以按 x 从右往左取第一个 1–2 位数字，再退「十」。读不出时沿用本场已知值。
        """
        if not refresh and getattr(self, "_fight_count", None) is not None:
            return self._fight_count
        boxes = list(self.read_boxes(area=FIGHT_COUNT_AREA, name="右上角次数", crop=True) or [])
        boxes.sort(key=lambda b: -(b.x + b.width / 2.0))
        value = None
        for box in boxes:
            token = (box.name or "").strip()
            lead = re.match(r"^[^0-9]*(\d+)", token)
            if lead and len(lead.group(1)) <= 2:
                value = int(lead.group(1))
                break
        if value is None:
            for box in boxes:
                if (box.name or "").strip() in FIGHT_COUNT_ZERO_TEXT:
                    value = 0
                    break
        if value is None:
            texts = [(b.name or "").strip() for b in boxes]
            known = getattr(self, "_fight_count", None)
            if known is not None:
                self.log_info(f"右上角次数读不出（{texts}），沿用本场已知值 {known}")
                return known
            self.log_info(f"右上角战斗次数读不出数字：{texts}")
            return None
        self._fight_count = value
        return value

    def back_to_lobby(self):
        """从选对手页回竞技场大厅；左上返回是纯图标，take('返回') 拿不到出口。

        第一下走前台物理点击（采样里真人点 (0.0686,0.0550) 能过，合成点击在这个按钮上实测不生效），
        后面几下交替合成点击；都按不动就补一次 Esc 兜底。
        """
        if self.page_key() == PAGE_ARENA_LOBBY:
            return True
        for attempt in range(1, 4):
            if attempt == 1:
                self.tap_real(*LOBBY_BACK_BTN, after_sleep=0, name=f"选对手页返回大厅{attempt}")
            else:
                self.click_rel(*LOBBY_BACK_BTN, after_sleep=0, name=f"选对手页返回大厅{attempt}")
            if self.wait_until(lambda: self.page_key() == PAGE_ARENA_LOBBY,
                               time_out=LOBBY_BACK_WAIT):
                return True
            self.log_warning(f"第 {attempt} 次点左上返回后仍不在竞技场大厅（当前「{self.page_name()}」）")
        self.tap_escape()
        if self.wait_until(lambda: self.page_key() == PAGE_ARENA_LOBBY, time_out=LOBBY_BACK_WAIT):
            self.log_info("Esc 兜底回到了竞技场大厅")
            return True
        return False

    def opponent_card_x(self, index):
        """按当前屏实测的「胜利积分」标签算第 index 张卡中心 x。"""
        boxes = [b for b in self.read_boxes(area=OPPONENT_LABEL_AREA, name="对手卡标签", crop=True)
                 if "胜利积分" in (b.name or "")]
        boxes = sorted(boxes, key=lambda b: b.x)
        if len(boxes) < index:
            self.log_warning(f"只测到 {len(boxes)} 个对手卡标签，第 {index} 张退回固定坐标")
            return OPPONENT_X[index - 1]
        box = boxes[index - 1]
        x = (box.x + box.width / 2.0) / self.frame_size()[0]
        self.log_info(f"第 {index} 张对手卡实测中心 x={x:.3f}（共测到 {len(boxes)} 张）")
        return x

    def popup_area_from_anchor(self):
        """以「防守阵容」标签为锚点算浮层按钮区（浮层跟着被点卡片左右移）。"""
        box = self.find_text("防守阵容", area=(0.4100, 0.2800, 0.5200, 0.3800), crop=True)
        if box is None:
            return None
        left = max(0, box.x - 80)
        top = max(0, box.y - 30)
        right = min(self.frame_size()[0], box.x + box.width + 320)
        bottom = min(self.frame_size()[1], box.y + box.height + 420)
        return (left / self.frame_size()[0], top / self.frame_size()[1],
                right / self.frame_size()[0], bottom / self.frame_size()[1])

    def wait_popup_challenge(self, time_out=None):
        """等「防守阵容」浮层出现，并把**同一帧**里读到的「挑战」框一起带回来。

        返回 (挑战框或 None, 浮层是否已出现)。
        """
        time_out = POPUP_WAIT if time_out is None else float(time_out)
        deadline = time.monotonic() + time_out
        while True:
            boxes = self.read_boxes(area=self.POPUP_WAIT_AREA, name="浮层读屏", crop=True) or []
            title = None
            challenge = None
            for box in boxes:
                name = (getattr(box, "name", "") or "").strip()
                if "防守阵容" in name:
                    title = box
                elif name == "挑战":
                    challenge = box
            if title is not None:
                return challenge, True
            if self.stop_requested():
                return None, False
            if time.monotonic() >= deadline:
                return None, False
            self.sleep(0.2)

    def pick_opponent(self, index):
        """点第 index 张对手卡 → 等浮层出现 → 点浮层「挑战」。"""
        if self.read_fight_count() == 0:
            raise OutOfAttempts("右上角挑战次数已为 0，不再选对手")
        for attempt in range(POPUP_RETRY + 1):
            # 每轮都重新实测卡位：合成点击偶尔被游戏当成拖动，列表会横向位移
            x = self.stable_opponent_x(index)
            label = f"对手卡 {index}" if attempt == 0 else f"对手卡 {index}(重试)"
            if CARD_FOREGROUND_CLICK:
                self.tap_real(x, OPPONENT_Y, after_sleep=0, name=label)
            else:
                self.click_rel(x, OPPONENT_Y, after_sleep=0, name=label)
            hint, seen = self.wait_popup_challenge()
            if seen:
                break
            self.log_warning(f"点第 {index} 张对手卡后 {POPUP_WAIT:g} 秒没出现防守阵容浮层")
        else:
            self.dump_texts("对手浮层没出来，当前屏幕文本")
            raise CannotFindException(f"点第 {index} 张对手卡后没有弹出防守阵容浮层")

        self.click_popup_challenge(hint)

    # 浮层「挑战」的定位与点击
    POPUP_GONE_WAIT = 1.0
    POPUP_GONE_POLL = 0.25
    POPUP_CHALLENGE_TRIES = 3
    LOAD_WAIT = 30.0
    PREP_AREA = (0.0, 0.60, 0.85, 0.90)
    CHALLENGE_AREA_SCALE = 0.3536          # sqrt(0.125)：面积 1/8
    CHALLENGE_SAMPLES = 3
    CHALLENGE_MIN_HITS = 2
    CHALLENGE_TRAILING_HITS = 2
    POPUP_WAIT_AREA = (0.10, 0.12, 0.98, 0.92)

    def _popup_challenge_gone(self):
        """轮询「挑战」是否消失：消失=点进去了。"""
        return bool(self.wait_until(
            lambda: self.find_exact("挑战", area=(0.3376, 0.8261, 0.9612, 1.0000), crop=True) is None,
            time_out=self.POPUP_GONE_WAIT, settle_time=0))

    def click_popup_challenge(self, hint=None):
        """点浮层底部「挑战」；点完 1 秒判浮层是否消失，没消失就再点，一直循环到消失。"""
        if hint is None:
            hint = self.find_exact("挑战", area=(0.3376, 0.8261, 0.9612, 1.0000), crop=True)
        for attempt in range(1, self.POPUP_CHALLENGE_TRIES + 1):
            if self.stop_requested():
                raise TaskDisabledException("用户停止")
            if self.read_fight_count() == 0:
                # 次数用完时「挑战」是灰的，点多少下都不会有反应
                raise OutOfAttempts("右上角挑战次数已为 0")
            box = self.stable_challenge_box(hint, seed=hint if attempt == 1 else None)
            if box is None:
                self.log_info("浮层「挑战」已不在屏幕上（上一次点击已经点出去）")
                break
            x = box.x + box.width / 2.0
            y = box.y + box.height / 2.0
            name = "浮层 挑战" if attempt == 1 else f"浮层 挑战(重试{attempt - 1})"
            self.log_info(f"第 {attempt} 次点浮层挑战：全屏实测({x:.0f},{y:.0f})")
            self.tap_real(x / self.frame_size()[0], y / self.frame_size()[1],
                          after_sleep=0, name=name)
            if self._popup_challenge_gone():
                self.log_info(f"浮层已消失（第 {attempt} 次点击生效）")
                break
            self.log_warning(f"点了第 {attempt} 次浮层挑战，{self.POPUP_GONE_WAIT:g} 秒内浮层还在，继续点")
        else:
            self.dump_texts("浮层挑战连点仍未消失，当前屏幕文本")
            self.log_warning(f"浮层「挑战」点了 {self.POPUP_CHALLENGE_TRIES} 次都没反应，按次数已用完收工")
            raise OutOfAttempts(f"浮层「挑战」连点 {self.POPUP_CHALLENGE_TRIES} 次都没反应，按次数已用完处理")
        if not self.wait_screen(PREP_TEXTS, time_out=self.LOAD_WAIT, area=self.PREP_AREA, crop=True):
            self.dump_texts("浮层已关但没进战斗准备页，当前屏幕文本")
            raise CannotFindException("浮层「挑战」点了但没进战斗准备页")

    # ---------------- 战斗 ----------------

    def play_one(self, index, timeout):
        """完整打一场，返回是否胜利。每一步前后都显式断言「现在在哪一页」。"""
        if not self.page_is(PAGE_OPPONENT_LIST):
            raise CannotFindException(f"开打前不在选对手页（实际「{self.page_name()}」）")

        self.pick_opponent(index)
        if not self.wait_screen(PREP_TEXTS, time_out=self.LOAD_WAIT, area=self.PREP_AREA, crop=True):
            self.dump_texts("没进战斗准备页，当前屏幕文本")
            raise CannotFindException("没有进入战斗准备页")
        self.log_info(f"进入准备页，页面层识别为「{self.page_name()}」")

        self.ensure_quick_battle()
        self.start_battle()
        return self.wait_result(timeout)

    def ensure_quick_battle(self):
        """确认「快捷战斗」为开：靠分段控件的白底/深底亮度差判断，OCR 分不出选中态。"""
        state = self.read_switch_state()
        if state is None:
            self.log_warning("快捷战斗开关状态读不出来，保持原样继续")
            return
        if state == "on":
            self.log_info("快捷战斗已是开")
            return

        self.log_info("快捷战斗是关，点开")
        self.click_rel(SWITCH_ON_X, SWITCH_Y[0], after_sleep=0, name="快捷战斗 开")
        state = self.read_switch_state()
        if state == "on":
            self.log_info("快捷战斗已打开")
        else:
            self.log_warning(f"点了「开」之后开关读数为 {state}，继续执行")

    def read_switch_state(self):
        frame = self.grab()
        on = max((v for v in (self._luma_at(SWITCH_ON_X, y, frame) for y in SWITCH_Y) if v is not None),
                 default=None)
        off = max((v for v in (self._luma_at(SWITCH_OFF_X, y, frame) for y in SWITCH_Y) if v is not None),
                  default=None)
        if on is not None and off is not None:
            self.log_info(f"快捷战斗读数：关段亮度={off:.1f} 开段亮度={on:.1f}（白底为选中）")
        if on is None or off is None:
            return None
        if on - off >= SWITCH_DELTA:
            return "on"
        if off - on >= SWITCH_DELTA:
            return "off"
        return None

    def _luma_at(self, rel_x, rel_y, frame=None, radius=6):
        if frame is None:
            frame = self.grab()
        if frame is None:
            return None
        arr = frame if isinstance(frame, np.ndarray) else np.array(frame)
        if arr.ndim < 2:
            return None
        height, width = arr.shape[:2]
        px = int(round(rel_x * width))
        py = int(round(rel_y * height))
        patch = arr[max(0, py - radius):py + radius + 1, max(0, px - radius):px + radius + 1]
        if patch.size == 0:
            return None
        return float(patch.mean())

    def in_battle(self):
        """战斗中判据：直接问「现在在哪一页」，认战斗页（判据在 pages.PAGE_BATTLE 里，一小块区域）。

        原先整帧读屏再本地比对 HUD 词与准备页词（600 ms）；page_key 一轮判七页共 7 块小区域
        （约 378 ms），且判据词与其它地方共用同一份定义，不会各写一套。
        """
        return self.page_key() == PAGE_BATTLE

    def has_loadout_modal(self):
        """准备页「阵容配装与预设不一致」确认框在不在：只看「确定」这一个词，小区域裁图。

        这个框只在点过「战斗」之后才弹，且本页「确定」只出现在这个框的按钮上；
        原先整帧读屏拼「问句片段 + 确定 + 忽略」要 1.1 秒，而它查的是一个此刻还不可能出现的框。
        """
        return self.find_exact(LOADOUT_CONFIRM_TEXT, area=LOADOUT_CONFIRM_AREA, crop=True) is not None

    def dismiss_loadout_modal(self):
        """点「确定」（用上次的预设阵容）并等到框真的消失，返回点了几次。"""
        clicked = 0
        while clicked < LOADOUT_CLICK_MAX and self.has_loadout_modal():
            box = self.find_exact(LOADOUT_CONFIRM_TEXT, area=LOADOUT_CONFIRM_AREA, crop=True)
            if box is None:
                self.log_warning("配装确认框在，但没找到「确定」，改用 Esc 关掉")
                self.tap_escape()
                clicked += 1
            else:
                clicked += 1
                self.log_info(f"配装与预设不一致，点「确定」用上次的预设阵容（第 {clicked} 次）")
                self.click(box, after_sleep=0, name=f"配装确认-确定{clicked}")
            if self.wait_until(lambda: not self.has_loadout_modal(),
                               time_out=LOADOUT_GONE_WAIT, settle_time=0):
                return clicked
            self.log_warning("点过「确定」，确认框还在")
        if self.has_loadout_modal():
            self.dump_texts("配装确认框没关掉，当前屏幕文本")
        return clicked

    def start_battle(self):
        """点「战斗」；配装不一致的确认框是点完之后才弹的——读到就点「确定」、等它消失、再补一枪。"""
        self.log_info(f"点「战斗」前，页面层识别为「{self.page_name()}」")
        for attempt in range(1, BATTLE_RETRY + 1):
            label = "战斗" if attempt == 1 else f"战斗(重试{attempt - 1})"
            box = self.find_exact("战斗", area=BATTLE_AREA, crop=True)
            if box:
                self.click(box, after_sleep=0, name=label)
            else:
                self.click_rel(*BATTLE_BTN, after_sleep=0, name=f"{label}(兜底)")

            def settled():
                # 先判最便宜的：确认框只有一个小区域（约 30 ms），判页要 100 ms 以上
                if self.has_loadout_modal():
                    return "modal"
                key = self.page_key()
                if key == PAGE_RESULT:
                    return "result"
                if key == PAGE_BATTLE:
                    return "battle"
                return None

            outcome = self.wait_value(settled, time_out=BATTLE_CONFIRM_WAIT, poll=0.5,
                                      label=f"点「{label}」后进战斗")
            if outcome == "result":
                return      # 已经打到结算了，战斗很短
            if outcome == "modal":
                # 弹框盖着按钮，那一枪等于空点：点掉「确定」、等它消失，再补一枪「战斗」
                self.dismiss_loadout_modal()
                continue
            if outcome == "battle":
                self.log_info(f"点「{label}」后已进入战斗")
                return

        self.dump_texts("进战斗失败，当前屏幕文本")
        raise CannotFindException("点「战斗」后没有进入战斗")

    def wait_result(self, timeout):
        """等结算并点空白回选对手页，返回是否胜利。"""
        deadline = time.time() + timeout
        while time.time() < deadline and not self.stop_requested():
            key = self.page_key()
            if key == PAGE_RESULT:
                # 结算页标题区（约 8% 画面）：输赢各读一次、每次约 30 ms
                if self.has_text("战斗失败", area=RESULT_TITLE_AREA, crop=True):
                    win = False
                    break
                if self.has_text("战斗胜利", area=RESULT_TITLE_AREA, crop=True):
                    win = True
                    break
            self.sleep(0.4)
        else:
            raise CannotFindException(f"等待结算超时（{timeout:.0f}s）")

        self.sleep(0.3)
        self.dismiss_result()
        if not self.require_page(PAGE_OPPONENT_LIST, time_out=self.LOAD_WAIT):
            self.dump_texts("结算后没回选对手页，当前屏幕文本")
            raise CannotFindException("结算后没有回到选择挑战对手页")
        return win

    def dismiss_result(self):
        """结算页收尾：点空白 → 段位提升（可能连弹）→ 再点空白，直到离开结算页。"""
        for index in range(1, RESULT_DISMISS_MAX + 1):
            key = self.page_key()
            if key == PAGE_OPPONENT_LIST:
                return True
            names = self.screen_texts()          # 同一帧，不再读屏
            if not (key == PAGE_RESULT or any(t in n for t in UPGRADE_TEXTS for n in names)):
                self.log_info(f"结算页已离开（当前「{self.page_name(key)}」），不再点空白")
                return True
            if key != PAGE_RESULT:
                self.log_info(f"出现段位提升页（第 {index} 次），点空白继续")
            self.click_rel(*RESULT_BLANK, after_sleep=0, name=f"结算点空白{index}")
            self.sleep(0.15)
            self.dismiss_upgrade()
        return self.page_key() == PAGE_OPPONENT_LIST

    def dismiss_upgrade(self):
        """段位提升页（UPGRADE / 段位提升）：没有按钮，点空白继续，可能连弹。"""
        for index in range(1, UPGRADE_MAX_DISMISS + 1):
            if not self.has_text("段位提升", area=(0.3000, 0.0800, 0.7000, 0.3200), crop=True):
                return index - 1
            self.log_info(f"出现段位提升页（第 {index} 次），点空白继续")
            self.click_rel(*RESULT_BLANK, after_sleep=0, name=f"段位提升点空白{index}")
            self.sleep(0.2)
        if self.has_text("段位提升", area=(0.3000, 0.0800, 0.7000, 0.3200), crop=True):
            self.dump_texts("段位提升页没关掉，当前屏幕文本")
        return UPGRADE_MAX_DISMISS

    # ---------------- 领奖励（大厅底栏「奖励」） ----------------

    def has_reward_dot(self):
        """底栏「奖励」图标右上角有没有海蓝点（有=有可领奖励）。"""
        frame = self.grab()
        if frame is None or getattr(frame, "size", 0) == 0:
            self.log_warning("取不到帧，蓝点判定按「没有」处理")
            return False
        height, width = frame.shape[:2]
        x1, y1, x2, y2 = REWARD_DOT_AREA
        patch = frame[int(y1 * height):int(y2 * height), int(x1 * width):int(x2 * width)]
        if patch.size == 0:
            return False
        if patch.ndim == 2:
            self.log_warning("帧是灰度图，无法判蓝点，按「没有」处理")
            return False
        blue = patch[:, :, 0].astype(int)
        green = patch[:, :, 1].astype(int)
        red = patch[:, :, 2].astype(int)
        pixels = int(((blue > 170) & (green > 150) & (red < 110)).sum())
        self.log_info(f"奖励蓝点像素 {pixels}（阈值 {REWARD_DOT_MIN_PIXELS}）")
        return pixels >= REWARD_DOT_MIN_PIXELS

    def note_report(self, note):
        """把领奖环节的失败写进今日报表的备注：批量在跑就挂当前行，单跑随运行记录带走。

        以前这里只有一行 log_warning，报表上「打完没领奖励」看起来和正常收工一模一样。
        """
        try:
            from src.tasks import run_report

            run_report.add_current_note(note)
        except Exception as exc:
            self.log_warning(f"报表备注没写进去：{exc}")

    def claim_rewards(self):
        """打满场次后在大厅领奖励。

        以前这里先用「奖励」图标右上角的海蓝点做门禁：没有蓝点就 return 0。
        实测这个像素判据从来没命中过一次——2026-12-08 17:34 到 2026-12-09 00:32
        每次运行都是「奖励蓝点像素 0」，于是每次都在面板外就退出，
        用户看到的就是「打完立刻退回主城，没领奖」。
        现在改成直接开面板：有没有可领的，由面板里有没有「领取」按钮决定。
        面板里只有前两个页签能领（每周挑战 / 冲段），后两个只是说明；
        每个页签都等它自己的标志词出现（累计 / 赛季）再找「领取」，见 REWARD_TABS。
        """
        if not self.back_to_lobby():
            self.log_warning(f"没能回到竞技场大厅（当前「{self.page_name()}」），跳过领奖")
            self.note_report("领奖失败：没能回到竞技场大厅")
            return 0
        self.log_info(f"奖励蓝点={'有' if self.has_reward_dot() else '无'}（仅记录，不再据此跳过领奖）")
        if not self.wait_lobby_entry():
            self.log_warning("进大厅后底栏「奖励」没渲染出来，仍尝试点一次")
        if not self.open_reward_panel():
            self.log_warning("没打开「竞技场奖励」面板，跳过领奖")
            self.note_report("领奖失败：奖励面板没打开")
            return 0
        total = 0
        for tab, ready_word, ready_area in REWARD_TABS:
            if not self.switch_reward_tab(tab, ready_word, ready_area):
                continue
            total += self.claim_current_tab(tab)
        self.close_reward_panel()
        self.log_info(f"竞技场奖励领取完成：共点 {total} 次领取")
        if total == 0:
            # 蓝点在、面板也开了，却一次没点到「领取」：以后不会再无声无息
            self.note_report("领奖：进了奖励面板但一次没点到「领取」")
        return total

    def wait_lobby_entry(self, time_out=REWARD_ENTRY_WAIT):
        """等大厅底栏的「奖励」渲染出来再点。

        刚切进大厅那半秒底栏还在淡入，点入口会落到空处，白等一次 8 秒的面板超时。
        只判「奖励」这一格，不判页面（页面已由 back_to_lobby 确认过）。
        """
        return self.wait_until(
            lambda: self.has_text(REWARD_ENTRY_TEXT, area=REWARD_ENTRY_AREA, crop=True),
            time_out=time_out,
        )

    def open_reward_panel(self):
        for attempt in range(1, 3):
            self.click_rel(*REWARD_ENTRY_BTN, after_sleep=0, name=f"大厅奖励入口{attempt}")
            if self.wait_until(lambda: self.has_text(REWARD_PANEL_TEXT, area=REWARD_TITLE_AREA, crop=True), time_out=8):
                return True
            self.log_warning(f"点「奖励」后第 {attempt} 次没出现奖励面板")
        self.dump_texts("奖励面板没打开，当前屏幕文本")
        return False

    def switch_reward_tab(self, tab, ready_word, ready_area):
        """点页签，并等到这一页自己的标志词出现，才算真的站在这页上。

        「页签变亮」不等于「列表已经换成这一页的」——列表是整块重绘的，
        中间那几帧还是上一页的内容。所以用本页独有的词做到位判据：
        每周挑战页有「累计挑战N次」→ 判「累计」；冲段页有「赛季剩余时间」→ 判「赛季」。
        """
        box = self.find_exact(tab, area=REWARD_TAB_AREA, crop=True)
        if not box:
            self.log_warning(f"找不到「{tab}」页签，跳过该页")
            return False
        self.log_info(f"切到「{tab}」页签（框中心 {box.x + box.width / 2:.0f},{box.y + box.height / 2:.0f}）")
        self.click(box, after_sleep=REWARD_TAB_SETTLE)
        if not self.wait_until(
            lambda: self.has_text(ready_word, area=ready_area, crop=True),
            time_out=REWARD_TAB_WAIT,
        ):
            self.log_warning(f"切「{tab}」后没读到「{ready_word}」，这一页先不领")
            return False
        return True

    def claim_current_tab(self, tab):
        """把当前页签里能领的都点掉。

        切页签后列表要重绘（实测 0.3–0.6 s）。旧写法只读一帧就判「没有可领的」，
        于是四个页签几百毫秒内被切完、一个都没领到——这就是 2026-12-09 截图反馈的
        「领取按钮还没识别到，就切换到另一项奖励了」。
        现在改成：先轮询等「领取」出现（最多 REWARD_CLAIM_WAIT），
        点完等这一行变成「已领取」再找下一个，不再一帧定生死。

        每领一次都会浮出「获得物品」全屏浮层。浮层是半透明的，底下的「领取」照样读得到，
        但点下去落在浮层上——2026-12-09 11:21 卡在「获得物品 / 点击空白处继续」就是这么来的。
        所以点完必须：等浮层出来 → 真鼠标点空白点掉 → 再等这一行翻成「已领取」。
        """
        count = 0
        last_center = None
        for index in range(1, REWARD_CLAIM_MAX + 1):
            # 上一轮留下的浮层先点掉；读不到就立刻返回，不白等
            self.dismiss_reward_overlay()
            if self.has_text(REWARD_OVERLAY_TEXT, area=REWARD_OVERLAY_AREA, crop=True):
                self.log_warning(f"{tab}：领奖浮层点不掉，停止点领取")
                break
            found = {}

            def grab():
                box = self.find_exact(REWARD_CLAIM_TEXT, area=REWARD_CLAIM_AREA, crop=True)
                if box:
                    found["box"] = box
                return box is not None

            # 第一次找是在等列表重绘，给足；已经领过就说明列表早刷好了，找下一行用短超时
            wait = REWARD_CLAIM_WAIT if count == 0 else REWARD_CLAIM_AGAIN
            if not self.wait_until(grab, time_out=wait):
                break
            box = found["box"]
            center = (box.x + box.width / 2, box.y + box.height / 2)
            if last_center and abs(center[0] - last_center[0]) < 8 and abs(center[1] - last_center[1]) < 8:
                self.log_warning(f"{tab}：刚点过的那一行还是「领取」（没翻成已领取），停止重复点")
                break
            last_center = center
            self.log_info(f"{tab}：第 {index} 次点「领取」（框中心 "
                          f"{center[0]:.0f},{center[1]:.0f}）")
            self.click(box, after_sleep=0)
            count += 1
            # 领完必浮「获得物品」：等它出来点掉，再确认这一行真的翻成「已领取」
            self.dismiss_reward_overlay(wait=REWARD_OVERLAY_APPEAR)
            if not self.wait_until(lambda: not self.row_claimable(center),
                                   time_out=REWARD_ROW_FLIP, settle_time=0):
                self.log_warning(f"{tab}：领完这一行没翻成「已领取」，先停手（可能还没结算）")
                break
        if count == 0:
            self.log_info(f"{tab}：没有可领的奖励")
        return count

    def row_claimable(self, center):
        """这一行的按钮是否还挂着「领取」。只读该行按钮附近的一小块。

        必须整词：子串「领取」会命中「已领取」，那样这一行永远判成还能领。
        """
        width, height = self.frame_size()
        if not width or not height:
            return False
        cx, cy = center[0] / width, center[1] / height
        area = (cx - 0.06, cy - 0.03, cx + 0.06, cy + 0.03)
        return self.find_exact(REWARD_CLAIM_TEXT, area=area, crop=True) is not None

    def dismiss_reward_overlay(self, wait=0.0):
        """点掉「获得物品」浮层（底部「点击空白处继续」），返回点掉了几次。

        ``wait`` > 0 时先等它浮出来——点完「领取」到浮层出现有 0.3–0.8 s 动画，
        刚点完就去读必然读不到（2026-12-09 11:21:46 两次都读空，于是浮层没人管）。
        浮层是全屏阻塞层，后台送的点击它不认，这里用真鼠标点浮层内的空白。
        """
        if wait > 0:
            self.wait_until(lambda: self.has_text(REWARD_OVERLAY_TEXT, area=REWARD_OVERLAY_AREA, crop=True),
                            time_out=wait, settle_time=0)
        for index in range(1, 4):
            if not self.has_text(REWARD_OVERLAY_TEXT, area=REWARD_OVERLAY_AREA, crop=True):
                return index - 1
            self.tap_hard(*REWARD_BLANK, name=f"领奖浮层点空白{index}")
            if self.wait_until(lambda: not self.has_text(REWARD_OVERLAY_TEXT, area=REWARD_OVERLAY_AREA, crop=True),
                               time_out=2.0, settle_time=0):
                return index
        if self.has_text(REWARD_OVERLAY_TEXT, area=REWARD_OVERLAY_AREA, crop=True):
            self.dump_texts("领奖浮层没关掉，当前屏幕文本")
        return 3

    def close_reward_panel(self):
        # 浮层盖住面板标题时 has_text(标题) 会假阴性，先点掉浮层再判面板
        self.dismiss_reward_overlay()
        if not self.has_text(REWARD_PANEL_TEXT, area=REWARD_TITLE_AREA, crop=True):
            return True
        self.click_rel(*REWARD_CLOSE_BTN, after_sleep=0, name="关闭奖励面板")
        if self.wait_until(lambda: not self.has_text(REWARD_PANEL_TEXT, area=REWARD_TITLE_AREA, crop=True), time_out=6):
            return True
        self.log_warning("点 X 没关掉奖励面板，改用 ESC")
        self.tap_escape()
        self.wait_until(lambda: not self.has_text(REWARD_PANEL_TEXT, area=REWARD_TITLE_AREA, crop=True), time_out=2.0, settle_time=0)
        return not self.has_text(REWARD_PANEL_TEXT, area=REWARD_TITLE_AREA, crop=True)

    # ---------------- 刷新 ----------------

    def read_refresh_left(self, fallback):
        box = self.find_text("刷新", area=REFRESH_AREA, crop=True)
        if not box:
            return fallback
        for hit in self.read_boxes(area=REFRESH_AREA, name="刷新次数", crop=True) or []:
            match = REFRESH_RE.search(hit.name or "")
            if match:
                return int(match.group(1))
        return fallback

    def refresh_opponent(self):
        box = self.find_text("刷新", area=REFRESH_AREA, crop=True)
        if box:
            self.click(box, after_sleep=0, name="刷新对手")
        else:
            self.click_rel(*REFRESH_BTN, after_sleep=0, name="刷新对手(兜底)")
        if not self.wait_screen((LIST_HINT,), time_out=15, area=(0.25, 0.0, 0.78, 0.12), crop=True):
            self.log_warning("点了刷新但没看到对手列表，继续按原样选对手")
