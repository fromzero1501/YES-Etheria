"""活动主线（奋战之志）：活动 → 异界奇遇记 → 奋战之志 → 逐关推进 → 回主城。

移植自 ok-Etheria ``src/tasks/ActivityMainTask.py``（760 行）。链路来自界面采样：

  主城左列「活动」→ 活动页左列「异界奇遇记」→ 异界奇遇记主页「奋战之志」
  → 奋战之志主页底部轨道：当前可打的关卡永远在**中间**那一格（ACT-05 / BTL-04 …）
  → 点中间关卡节点 → 剧情关：右上「跳过」→「获得物品」→「点击空白处继续」
                    → 战斗关：右侧详情「前往挑战」→ 配队页「战斗」→（源器未装载确认）
                    → 战斗 → 结算页（等完整态）→ 连点空白回主页
  → 再读中间节点，直到没有可打关卡。

用户口径（2026-12-06）：
  - 「点完关卡节点后，1 秒没出就再点」；19:46 真机更正为「点完要等 2 秒才进去」，
    所以读屏窗口 STAGE_ENTER_WAIT=5 秒并轮询，页一切走就收手。
  - 选活动关卡与战斗结算页都要先等加载：结算页要等到完整态（「战斗统计」+「通关时长」）。
  - 结算页连点空白不设次数/时长上限（这里保留 30 次防呆）。
  - 可打关卡在中间那一片（TRACK_AREA）；已完成的靠名字右侧青色对勾排除，
    未解锁的靠「数字被锁图标并成 3 位」排除。

判据取舍：
  - 主页用「奋战之志」标题 +「通关奖励」两块，且都限在左侧信息区。
  - hub 用「超级对对碰」或 hub 区的「奋战之志」按钮识别。
  - 战斗界面用「波次」且不是配队页（配队页左上角也有「波次 1/1」）。
"""

from __future__ import annotations

import re
import time

import numpy as np

from ok import CannotFindException

from src.tasks.EtheriaOneTimeTask import EtheriaOneTimeTask
from src.tasks.etheria.common import BATTLE_POPUP_TEXTS, EtheriaTaskMixin

CONF_MAX_STAGE = "最多打几关"
CONF_SKIP_STORY = "自动跳过剧情"
CONF_BACK_MAIN = "结束后回主城"
CONF_RESULT_GAP = "结算页连点间隔"

TASK_NAME = "活动主线（奋战之志）"

# ---------------- 坐标（0–1 相对值） ----------------

MAIN_ACTIVITY_AREA = (0.02, 0.10, 0.16, 0.28)
MAIN_ACTIVITY_POINT = (0.087, 0.178)
ACTIVITY_LIST_AREA = (0.05, 0.10, 0.24, 0.95)
HUB_BATTLE_AREA = (0.24, 0.38, 0.47, 0.50)
HUB_BATTLE_POINT = (0.348, 0.435)
HOME_INFO_AREA = (0.06, 0.46, 0.42, 0.62)
TRACK_AREA = (0.05, 0.76, 0.95, 0.96)
SKIP_AREA = (0.85, 0.02, 1.0, 0.10)
SKIP_POINT = (0.933, 0.050)
CHALLENGE_AREA = (0.80, 0.71, 0.97, 0.83)
CHALLENGE_ALT_AREA = (0.7778, 0.7646, 0.9544, 0.8816)   # 同一按钮的第二种排版落点
CHALLENGE_POINT = (0.864, 0.767)
FIGHT_AREA = (0.84, 0.80, 0.99, 0.91)
FIGHT_POINT = (0.885, 0.859)
RESULT_POINT = (0.571, 0.762)
RESULT_BLANKS = ((0.571, 0.762), (0.528, 0.758), (0.649, 0.775))
POPUP_TIP = (0.50, 0.855)
BACK_BTN = (0.072, 0.055)

# ---------------- 文案 ----------------

ACTIVITY_CARD = "异界奇遇记"
HUB_ANCHOR = "超级对对碰"
BATTLE_ENTRY = "奋战之志"
HOME_ANCHOR = "通关奖励"
STAGE_PATTERN = re.compile(r"#?\s*(ACT|BTL)\s*[-—–_]?\s*(\d+)")
# 「#」是 BTL 关卡名的正常前缀（游戏里就叫 #BTL-05），不是锁定标记，别拿它过滤。
DONE_MARK_SPAN = 0.09
DONE_MARK_HALF_H = 0.035
DONE_CYAN_G = 150
DONE_CYAN_B = 150
DONE_CYAN_R_MAX = 130
DONE_CYAN_DIFF = 50
DONE_CYAN_PIXELS = 25
LOCKED_DIGITS = 3
SKIP_TEXT = "跳过"
POPUP_ANCHOR = "获得物品"
POPUP_CONTINUE = "点击空白处继续"
POPUP_TITLE_AREA = (0.4453, 0.1457, 0.5514, 0.2221)      # 结算弹窗顶部「获得物品」
POPUP_CONTINUE_AREA = (0.4261, 0.8131, 0.5752, 0.9671)   # 底部「点击空白处继续」
DETAIL_ANCHOR = "前往挑战"
PREP_ANCHOR = "可上阵人数"
FIGHT_TEXT = "战斗"
RESULT_MAIN = "战斗统计"
RESULT_SUB = "通关时长"
# 结算页两个标记词位置差很远，各自量：战斗统计实测 (0.062,0.915)-(0.113,0.950) 6 帧众数 6，
# 通关时长实测 (0.028,0.581)-(0.140,0.626) 7 帧众数 6。原来两处共用 (0.18,0.18,0.82,0.50)，
# 两个词都不在里头，每次都要靠基类整帧重读兜底。
RESULT_MAIN_AREA = (0.0400, 0.8900, 0.1400, 0.9700)
RESULT_SUB_AREA = (0.0100, 0.5600, 0.1600, 0.6500)
BATTLE_TEXTS = ("波次",)
LOADING_TEXTS = ("SCRIPTS", "LOADING")

# ---------------- 等待参数 ----------------

STAGE_CLICK_TRIES = 3
CLICK_GAP = 0.2
STAGE_CLICK_WAIT = 0.4
STAGE_ENTER_WAIT = 5.0
HOME_WAIT = 15.0
STORY_WAIT = 10.0
POPUP_WAIT = 12.0
POPUP_MAX_CLICKS = 12
POPUP_BLANKS = ((0.50, 0.94), (0.50, 0.78), (0.75, 0.86))
BATTLE_START_WAIT = 30.0
BATTLE_TRIES = 2
RESULT_WAIT = 90.0
STAGE_CYCLE_TIMEOUT = 300.0
POLL = 0.8
TRACK_SETTLE_WAIT = 12.0
TRACK_SETTLE_POLL = 1.0
HOME_STABLE_READS = 2
HOME_STABLE_GAP = 1.0


class ActivityMainTask(EtheriaTaskMixin, EtheriaOneTimeTask):
    """活动主线：从主城活动入口进，逐关推进到没有可打关卡。"""

    takeover = False
    failure_retry = 1
    frozen_retry = False
    start_from_home = True
    TAP_ACTION_COST = 0.38

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = TASK_NAME
        self.description = "活动 → 异界奇遇记 → 奋战之志：逐关推进（剧情跳过 / 战斗打完），打到没有可打关卡为止"
        self.group_name = "伊瑟日常"
        self.default_config.update({
            CONF_MAX_STAGE: 0,
            CONF_SKIP_STORY: True,
            CONF_BACK_MAIN: True,
            CONF_RESULT_GAP: 0.3,
        })
        self.config_type.update({
            CONF_MAX_STAGE: {"min": 0, "max": 200},
            CONF_RESULT_GAP: {"min": 0.15, "max": 5},
        })
        self.config_description.update({
            CONF_MAX_STAGE: "本轮回合最多推进几关；0 = 打到没有可打关卡为止",
            CONF_SKIP_STORY: "剧情关直接点右上「跳过」；关掉则等剧情自己播完",
            CONF_RESULT_GAP: "结算页每次点空白后等多久再读屏（秒）",
            CONF_BACK_MAIN: "打完点返回退回主城；关掉则停在奋战之志主页",
        })

    # ---------------- 入口 ----------------

    def run(self, *args, **kwargs):
        super().run(*args, **kwargs)
        # 前台脚本：开跑前置顶 + 激活，点关卡走物理点击。
        # 后台合成点击在可横滑的关卡轨道上会被 UE 当成拖动，只有真实鼠标事件不产生相对位移。
        self._enter_foreground()
        try:
            self.do_run()
        except CannotFindException as error:
            self.record_failure(error)
            self.log_error("活动主线任务中断", error)
        except Exception as error:
            self.record_failure(error)
            self.log_error("活动主线任务异常结束", error)

    def do_run(self):
        self.stage(type(self).__name__ + " · 开始")
        cap = int(self.config.get(CONF_MAX_STAGE, 0) or 0)
        self.log_info(f"开始：最多打 {cap} 关（0=不限）"
                      + ("，剧情自动跳过" if self.config.get(CONF_SKIP_STORY, True) else "，剧情不跳过"))
        if not self.go_to_main_city():
            raise CannotFindException("没能回到主城")
        self.open_battle_home()
        done = self.run_stages(cap)
        self.log_info(f"本次推进 {done} 关")
        if self.config.get(CONF_BACK_MAIN, True):
            self.exit_to_main()
        self.log_info(f"{TASK_NAME}任务结束")

    # ---------------- 读屏小工具 ----------------

    def _rel_center(self, box):
        width = float(self.frame_size()[0] or 0) or 1.0
        height = float(self.frame_size()[1] or 0) or 1.0
        cx = (float(getattr(box, "x", 0) or 0) + float(getattr(box, "width", 0) or 0) / 2.0) / width
        cy = (float(getattr(box, "y", 0) or 0) + float(getattr(box, "height", 0) or 0) / 2.0) / height
        return cx, cy

    def _screen_boxes(self, name="活动主线读屏"):
        return self.read_boxes(name=name) or []

    # ---------------- 点击：节奏按真机采样 ----------------

    def _click_settled(self, x, y, name, gap=None):
        """点一下就交给读屏确认，只在 click 后留一个界面过渡的间隔。

        原先按真机相邻点击 P25=0.934 s 原地等满，但点的下一步都是 ``_wait`` 判据，
        等于每次都白睡近 1 秒。现在同页按钮只留 0.2 秒过渡，跨页一律靠判据等。
        """
        gap = CLICK_GAP if gap is None else gap
        self.click_rel(x, y, after_sleep=0, name=name)
        self.sleep(gap)

    def _click_box_settled(self, box, name, gap=None):
        cx, cy = self._rel_center(box)
        self._click_settled(cx, cy, name, gap)

    def _enter_foreground(self):
        """开跑前把游戏置顶并激活；失败只告警，不拦任务。"""
        self.log_info("活动主线按前台方式运行：游戏窗口置顶并激活，点关卡用物理点击")
        try:
            return bool(self.bring_game_front())
        except Exception as error:
            self.log_warning(f"前置顶/激活失败（{error!r}），继续按原方式跑")
            return False

    def _tap_settled(self, x, y, name, gap=None):
        """前台物理点击（点关卡专用）：真实鼠标事件，不产生相对位移。"""
        gap = CLICK_GAP if gap is None else gap
        self.tap_real(x, y, after_sleep=0, name=name)
        self.sleep(max(0.0, gap - self.TAP_ACTION_COST))

    def _box_in(self, pattern, area):
        """在一次读屏里按框中心落在 area 里找文本。"""
        boxes = self._screen_boxes()
        x1, y1, x2, y2 = area
        for box in boxes:
            if not pattern.search(getattr(box, "name", "") or ""):
                continue
            cx, cy = self._rel_center(box)
            if x1 <= cx <= x2 and y1 <= cy <= y2:
                return box
        return None

    def _wait(self, check, time_out, tag, poll=POLL):
        """等判据：等到了 True；超时或收到停止 False。每 10 秒在日志里报一次进度。"""
        start = time.time()
        deadline = start + time_out
        last_log = start
        while time.time() < deadline:
            if self.stop_requested():
                self.log_info(f"等「{tag}」时收到停止，退出等待")
                return False
            if check():
                return True
            now = time.time()
            if now - last_log >= 10.0:
                self.log_info(f"等「{tag}」中… 已等 {now - start:.0f}/{time_out:g} 秒")
                last_log = now
            self.sleep(poll)
        return False

    def on_story_page(self):
        """剧情/对白页：右上角「跳过」。"""
        return self._box_in(re.compile(SKIP_TEXT), SKIP_AREA) is not None \
            or self.has_text(SKIP_TEXT, area=SKIP_AREA, crop=True)

    def detail_panel_at_challenge(self):
        """关卡详情面板：「前往挑战」在标准落点。"""
        return self.has_text(DETAIL_ANCHOR, area=CHALLENGE_AREA, crop=True, name="判详情面板")

    def detail_panel_at_alt(self):
        """关卡详情面板：「前往挑战」在备用落点（同一按钮的第二种排版）。"""
        return self.has_text(DETAIL_ANCHOR, area=CHALLENGE_ALT_AREA, crop=True, name="判详情面板(备用)")

    def on_detail_panel(self):
        """关卡详情面板：「前往挑战」在任一落点。

        同一按钮两种排版、两块区域不重叠，只能各读一次。
        """
        return self.detail_panel_at_challenge() or self.detail_panel_at_alt()

    def on_prep_page(self):
        """配队/战斗准备页：「可上阵人数」。"""
        return self.has_text(PREP_ANCHOR, area=(0.0000, 0.0400, 0.4500, 0.2000), crop=True)

    def on_battle_ui(self):
        """打斗中：有「波次」且已经不是配队页。"""
        return self.has_any(BATTLE_TEXTS, area=(0.0468, 0.0188, 0.1125, 0.0858), crop=True) and not self.on_prep_page()

    def result_main_visible(self):
        """结算页：「战斗统计」（左下角）。"""
        return self.has_text(RESULT_MAIN, area=RESULT_MAIN_AREA, crop=True, name="判结算页(主)")

    def result_sub_visible(self):
        """结算页：「通关时长」（左侧）。"""
        return self.has_text(RESULT_SUB, area=RESULT_SUB_AREA, crop=True, name="判结算页(副)")

    def on_result_page(self):
        """结算页（含入场动画态）：两个标签任一出现即算。"""
        return self.result_main_visible() or self.result_sub_visible()

    def on_result_ready(self):
        """结算页完整态：等级/掉落/BattleID 都出来了，这时点才走得掉。"""
        return self.result_main_visible() and self.result_sub_visible()

    def on_loading(self):
        return self.has_text("LOADING", area=(0.2200, 0.3200, 0.7800, 0.5100), crop=True)

    def on_hub(self):
        """异界奇遇记主页：中排「奋战之志」按钮 /「超级对对碰」。"""
        if self._box_in(re.compile(BATTLE_ENTRY), HUB_BATTLE_AREA) is not None:
            return True
        return self.has_text(HUB_ANCHOR, area=(0.7520, 0.5518, 0.8791, 0.6308), crop=True)

    def on_battle_home(self):
        """奋战之志主页：左侧信息区有「通关奖励」（或「奋战之志」标题），且不在剧情/详情/配队/结算页。"""
        if self.on_result_page() or self.on_detail_panel() or self.on_story_page() or self.on_prep_page():
            return False
        if self.has_text(HOME_ANCHOR, area=HOME_INFO_AREA, crop=True):
            return True
        return self._box_in(re.compile(BATTLE_ENTRY), HOME_INFO_AREA) is not None

    def home_stable(self):
        """连续读到主页才算真回来了：弹窗消失/加载收尾的过渡帧容易假命中。"""
        for _ in range(max(1, HOME_STABLE_READS - 1)):
            self.sleep(HOME_STABLE_GAP)
            if not self.on_battle_home():
                return False
        return self.on_battle_home()

    def wait_track_node(self, time_out=TRACK_SETTLE_WAIT):
        """回主页后等中间轨道把下一关画出来；等到就返回节点，等满才返回 None。"""
        box = self.read_stage_node()
        if box is not None:
            return box
        self.log_info(f"轨道上暂时没读到可打关卡，先等 {time_out:g} 秒（卡顿时节点会晚一点刷出来）")
        box = self.wait_value(self.read_stage_node, time_out=time_out,
                              poll=TRACK_SETTLE_POLL, label="轨道节点")
        if box is not None:
            self.log_info(f"轨道刷出来了：{self.stage_label(box)}")
        return box

    # ---------------- 走到奋战之志主页 ----------------

    def open_battle_home(self):
        if self.on_battle_home():
            self.log_info("已经在奋战之志主页")
            return True
        if self.on_hub():
            return self.enter_from_hub()
        if not self.has_text(ACTIVITY_CARD, area=ACTIVITY_LIST_AREA, crop=True):
            # do_run 已经回主城并复核过（回不去会直接中断），这里不再判一次。
            box = self._box_in(re.compile("活动"), MAIN_ACTIVITY_AREA)
            if box is not None:
                self._click_box_settled(box, "主城活动")
            else:
                self.log_info("主城左列没读到「活动」，用兜底坐标点入口")
                self._click_settled(*MAIN_ACTIVITY_POINT, name="主城活动(坐标)")
            if not self._wait(lambda: self.has_text(ACTIVITY_CARD, area=ACTIVITY_LIST_AREA, crop=True),
                              HOME_WAIT, "活动页"):
                self.dump_texts("没进活动页，当前屏幕文本")
                raise CannotFindException("点「活动」后没看到活动列表")

        for attempt in range(1, STAGE_CLICK_TRIES + 1):
            box = self._box_in(re.compile(ACTIVITY_CARD), ACTIVITY_LIST_AREA)
            if box is None:
                self.dump_texts("活动列表没读到「异界奇遇记」，当前屏幕文本")
                raise CannotFindException("活动列表没找到「异界奇遇记」卡（可能被滚动走了）")
            name = "异界奇遇记" if attempt == 1 else f"异界奇遇记(第{attempt}次)"
            self._click_box_settled(box, name)
            if self._wait(self.on_hub, HOME_WAIT, "异界奇遇记主页"):
                break
        else:
            self.dump_texts("没进异界奇遇记，当前屏幕文本")
            raise CannotFindException("点「异界奇遇记」后没进主页")
        return self.enter_from_hub()

    def enter_from_hub(self):
        for attempt in range(1, STAGE_CLICK_TRIES + 1):
            box = self._box_in(re.compile(BATTLE_ENTRY), HUB_BATTLE_AREA)
            if box is not None:
                name = "奋战之志" if attempt == 1 else f"奋战之志(第{attempt}次)"
                self._click_box_settled(box, name)
            else:
                self.log_info("hub 上没读到「奋战之志」文字框，用兜底坐标点入口")
                self._click_settled(*HUB_BATTLE_POINT, name=f"奋战之志(坐标,第{attempt}次)")
            if self._wait(self.on_battle_home, HOME_WAIT, "奋战之志主页"):
                return True
        self.dump_texts("点「奋战之志」后没进主页，当前屏幕文本")
        raise CannotFindException("点「奋战之志」后没进奋战之志主页")

    # ---------------- 读中间关卡 ----------------

    def stage_label(self, box):
        match = STAGE_PATTERN.search(getattr(box, "name", "") or "")
        if not match:
            return "?"
        return f"{match.group(1)}-{int(match.group(2)):02d}"

    def has_done_mark(self, box, frame=None):
        """节点右侧有没有青色对勾（打过的关卡才有）。取不到彩色帧时当作没有。"""
        if frame is None:
            frame = self.grab()
        if frame is None or getattr(frame, "size", 0) == 0 or frame.ndim != 3:
            return False
        height, width = frame.shape[:2]
        bx = float(getattr(box, "x", 0) or 0)
        by = float(getattr(box, "y", 0) or 0)
        bw = float(getattr(box, "width", 0) or 0)
        bh = float(getattr(box, "height", 0) or 0)
        cy = by + bh / 2.0
        left = max(0, int(bx) - 4)
        right = min(width, int(bx + bw + DONE_MARK_SPAN * width))
        top = max(0, int(cy - DONE_MARK_HALF_H * height))
        bottom = min(height, int(cy + DONE_MARK_HALF_H * height))
        if right <= left or bottom <= top:
            return False
        patch = frame[top:bottom, left:right].astype(np.int16)   # grab() 是 BGR
        blue = patch[:, :, 0]
        green = patch[:, :, 1]
        red = patch[:, :, 2]
        cyan = ((green > DONE_CYAN_G) & (blue > DONE_CYAN_B)
                & (red < DONE_CYAN_R_MAX) & (green - red > DONE_CYAN_DIFF))
        return int(cyan.sum()) >= DONE_CYAN_PIXELS

    def read_stage_node(self):
        """轨道上当前可打的关卡节点：多个命中时取最靠左的那个（关卡从左往右推进）。

        判「可打」= 名字匹配 ACT/BTL + 数字没被锁图标并成 3 位 + 右侧没有青色对勾。
        """
        boxes = self._screen_boxes()
        frame = self.grab()          # 一次帧，多个候选共用
        x1, y1, x2, y2 = TRACK_AREA
        best = None
        seen = []
        for box in boxes:
            name = getattr(box, "name", "") or ""
            match = STAGE_PATTERN.search(name)
            if not match:
                continue
            cx, cy = self._rel_center(box)
            if not (x1 <= cx <= x2 and y1 <= cy <= y2):
                continue
            label = f"{match.group(1)}-{int(match.group(2)):02d}"
            where = f"{label}@({cx:.3f},{cy:.3f})"
            if len(match.group(2)) >= LOCKED_DIGITS:
                seen.append(f"{where}[未解锁]")
                continue
            if self.has_done_mark(box, frame):
                seen.append(f"{where}[打过]")
                continue
            seen.append(where)
            if best is None or cx < best[0]:
                best = (cx, box)
        self._stage_seen = seen
        return best[1] if best else None

    # ---------------- 主循环 ----------------

    def run_stages(self, cap):
        done = 0
        tried = set()
        while not self.stop_requested() and not (cap and done >= cap):
            if not self.on_battle_home():
                if not self._wait(self.on_battle_home, HOME_WAIT, "奋战之志主页"):
                    self.dump_texts("没回到奋战之志主页，当前屏幕文本")
                    raise CannotFindException("打完/加载完没回到「奋战之志」主页")
            box = self.wait_track_node()
            if box is None:
                seen = getattr(self, "_stage_seen", None) or []
                if seen:
                    self.log_info(f"轨道上只剩不可打的节点（已打过/未解锁）：{seen}")
                    self.log_info("活动主线这一轮打完了")
                else:
                    self.dump_texts("轨道上没读到任何 ACT/BTL，当前屏幕文本")
                    self.log_warning("轨道上一个 ACT/BTL 都没读到（页面可能不在主页/文字没识别出来）")
                break
            label = self.stage_label(box)
            if label in tried:
                self.log_warning(f"{label} 已打过一轮却仍停在中间：关卡没推进（可能体力不够/未解锁），结束避免空转")
                break
            tried.add(label)
            self.log_info(f"打第 {done + 1} 关：{label}")
            if not self.enter_stage(box, label):
                self.log_warning(f"点 {label} 三次都没进关，结束避免空转")
                break
            if not self.handle_stage(label):
                break
            done += 1
        return done

    def enter_stage(self, box, label):
        """点关卡节点：点完等 STAGE_CLICK_WAIT 秒读屏，还在主页就再点同一处。"""
        px, py = self._rel_center(box)
        for attempt in range(1, STAGE_CLICK_TRIES + 1):
            name = f"关卡 {label}" if attempt == 1 else f"关卡 {label}(第{attempt}次)"
            self._tap_settled(px, py, name, gap=STAGE_CLICK_WAIT)
            if self._wait(lambda: not self.on_battle_home(), STAGE_ENTER_WAIT, f"{label} 进关"):
                if attempt > 1:
                    self.log_info(f"{label} 点了 {attempt} 次才进关：前一次点下去界面还没就绪（不是坐标问题）")
                return True
        self.dump_texts(f"点关卡 {label} 没反应，当前屏幕文本")
        return False

    def handle_stage(self, label):
        """进关后的分支：剧情跳过 / 详情→战斗 / 直接配队 / 演出等待，直到回到主页。"""
        deadline = time.time() + STAGE_CYCLE_TIMEOUT
        last_log = time.time()
        while time.time() < deadline:
            if self.stop_requested():
                self.log_info("收到停止，放弃本关")
                return False
            if self.on_battle_home():
                if self.home_stable():
                    self.log_info(f"{label} 这一关走完，回到主页")
                    return True
                continue
            if self.on_result_page():
                if not self._wait(self.on_result_ready, RESULT_WAIT, f"{label} 结算页完整"):
                    self.log_warning(f"{label} 结算页一直停在入场态，仍按连点处理")
                if not self.finish_battle(label):
                    return False
                continue
            if self.popup_open():
                self.close_reward_popup(label)
                continue
            if self.on_story_page():
                self.skip_story(label)
                continue
            if self.on_detail_panel():
                self.click_challenge(label)
                continue
            if self.on_prep_page():
                self.fight_battle(label)
                continue
            if self.on_battle_ui():
                self.sleep(1.0)          # 打斗中，不点
                continue
            now = time.time()
            if now - last_log >= 10.0:
                self.log_info(f"{label} 等待中（加载/演出），已等 {now - (deadline - STAGE_CYCLE_TIMEOUT):.0f} 秒")
                last_log = now
            self.sleep(POLL)             # 加载或纯演出，等它自己走
        self.dump_texts(f"{label} 超时没走完，当前屏幕文本")
        self.log_warning(f"{label} 一关等了 {STAGE_CYCLE_TIMEOUT:g} 秒还没回主页，放弃本关")
        return False

    # ---------------- 剧情 ----------------

    def skip_story(self, label):
        if not self.config.get(CONF_SKIP_STORY, True):
            self.log_info(f"{label} 是剧情段，按配置不跳过：等它自己播完")
            self._wait(lambda: not self.on_story_page(), STAGE_CYCLE_TIMEOUT, f"{label} 剧情播完")
            return True
        for attempt in range(1, STAGE_CLICK_TRIES + 1):
            box = self._box_in(re.compile(SKIP_TEXT), SKIP_AREA)
            if box is not None:
                name = "跳过剧情" if attempt == 1 else f"跳过剧情(第{attempt}次)"
                self._click_box_settled(box, name)
            else:
                self.log_info("剧情页没读到「跳过」文字框，用兜底坐标点")
                self._click_settled(*SKIP_POINT, name=f"跳过剧情(坐标,第{attempt}次)")
            if self._wait(lambda: not self.on_story_page(), STORY_WAIT, f"{label} 剧情结束"):
                return self.close_reward_popup(label)
            self.log_info(f"{label} 点了「跳过」后剧情页还在，再点一次")
        self.dump_texts(f"{label} 剧情跳不掉，当前屏幕文本")
        self.log_warning(f"{label} 连点 {STAGE_CLICK_TRIES} 次「跳过」剧情页仍在，继续往下走")
        return False

    # ---------------- 弹窗 ----------------

    def popup_title_visible(self):
        """整屏提示弹窗：顶部标题「获得物品」。"""
        return self.has_text(POPUP_ANCHOR, area=POPUP_TITLE_AREA, crop=True, name="判弹窗标题")

    def popup_continue_visible(self):
        """整屏提示弹窗：底部「点击空白处继续」。"""
        return self.has_text(POPUP_CONTINUE, area=POPUP_CONTINUE_AREA, crop=True, name="判弹窗继续")

    def popup_open(self):
        """整屏提示弹窗在：标题或底部提示任一出现。

        两块区域上下分离、不重叠，只能各读一次。
        """
        return self.popup_title_visible() or self.popup_continue_visible()

    def close_reward_popup(self, label, gap=None):
        """「获得物品 / 章节完成」这类整屏提示：读到就点空白，直到它消失。"""
        if not self._wait(self.popup_open, POPUP_WAIT, f"{label} 奖励/章节完成页"):
            self.log_info(f"{label} 没出现「获得物品 / 章节完成」页，继续")
            return False
        for n in range(1, POPUP_MAX_CLICKS + 1):
            if self.stop_requested():
                self.log_info("收到停止，不再关这个提示页")
                return False
            if not self.popup_open():
                self.log_info(f"{label} 提示页关掉了（共点 {n - 1} 次）")
                return True
            box = self._box_in(re.compile(POPUP_CONTINUE), (0.0, 0.0, 1.0, 1.0))
            if box is not None:
                name = "点击空白处继续" if n == 1 else f"点击空白处继续(第{n}次)"
                self._click_box_settled(box, name, gap=gap)
            else:
                x, y = POPUP_BLANKS[(n - 1) % len(POPUP_BLANKS)]
                self._click_settled(x, y, name=f"关提示页点空白(第{n}次)", gap=gap)
            self.sleep(0.3)          # 只等淡出起势，下一轮循环开头就用判据复核
        still = self.popup_open()
        if still:
            self.log_warning(f"{label} 提示页点了 {POPUP_MAX_CLICKS} 次还在，先往下走")
        return not still

    # ---------------- 战斗 ----------------

    def click_challenge(self, label):
        box = self._box_in(re.compile(DETAIL_ANCHOR), CHALLENGE_AREA)
        if box is None:
            box = self._box_in(re.compile(DETAIL_ANCHOR), (0.0, 0.0, 1.0, 1.0))
        if box is not None:
            self._click_box_settled(box, f"{label} 前往挑战")
        else:
            self.log_info("详情面板没读到「前往挑战」文字框，用兜底坐标点")
            self._click_settled(*CHALLENGE_POINT, name=f"{label} 前往挑战(坐标)")

    def wait_into_battle(self, label, time_out=BATTLE_START_WAIT):
        """点完「战斗」后推进到开打：战前确认框点掉，直到离开配队页或出结算。"""
        deadline = time.time() + time_out
        confirms = 0
        while time.time() < deadline:
            if self.stop_requested():
                return False
            if self.on_result_page():
                return True
            if self.has_any(BATTLE_POPUP_TEXTS, area=(0.2000, 0.5500, 0.8000, 0.8200), crop=True):
                confirms += 1
                self.click_popup_confirm(f"{label} 战前确认(第{confirms}次)")
                continue
            if not self.on_prep_page():
                return True
            self.sleep(POLL)
        return False

    def fight_battle(self, label):
        clicked = False
        for attempt in range(1, BATTLE_TRIES + 1):
            if not self.on_prep_page():
                break
            box = self._box_in(re.compile(FIGHT_TEXT), FIGHT_AREA)
            name = f"{label} 战斗" if attempt == 1 else f"{label} 战斗(第{attempt}次)"
            if box is not None:
                self._click_box_settled(box, name)
            else:
                self.log_info("配队页没读到「战斗」文字框，用兜底坐标点")
                self._click_settled(*FIGHT_POINT, name=f"{name}(坐标)")
            clicked = True
            if self.wait_into_battle(label):
                self.log_info(f"{label} 战斗已开始")
                break
            self.log_warning(f"{label} 点「战斗」后 {BATTLE_START_WAIT:g} 秒没离开配队页")
        if not clicked:
            self.log_warning(f"{label} 没在配队页（可能已在战斗中或加载中），直接等结算")
        if not self._wait(self.on_result_page, RESULT_WAIT, f"{label} 结算页"):
            self.dump_texts(f"{label} 没等到结算页，当前屏幕文本")
            raise CannotFindException(f"{label} 打完后没出现结算页")
        if not self._wait(self.on_result_ready, RESULT_WAIT, f"{label} 结算页完整"):
            self.dump_texts(f"{label} 结算页一直是入场态，当前屏幕文本")
            self.log_warning(f"{label} 结算页没等到「战斗统计/通关时长」，仍按连点处理")
        return True

    def finish_battle(self, label):
        """结算页连点空白回主页：保留 30 次防呆，只由读屏确认或停止键退出。"""
        gap = float(self.config.get(CONF_RESULT_GAP, 0.3) or 0.3)
        clicks = 0
        while clicks < 30 and not self.stop_requested():
            if self.on_battle_home():
                self.log_info(f"{label} 结算页点空白 {clicks} 次后回到主页")
                return True
            if self.popup_open():
                # 最后一关打完会出「章节完成 · CHAPTER」页，不点它不会自己走
                self.close_reward_popup(label, gap=gap)
                self.sleep(0.4)
                continue
            self._click_settled(*RESULT_POINT, name=f"结算空白(第{clicks + 1}次)", gap=gap)
            clicks += 1
            if clicks % 10 == 0:
                self.log_info(f"结算页已连点 {clicks} 次还没回主页：继续点（点一次→等 {gap:g} 秒→读屏）")

        if clicks >= 30:
            self.log_warning(f"结算页连点 {clicks} 次还没有回主页，本轮先收工")
            return False
        if self.stop_requested():
            self.log_info(f"收到停止，退出结算页（已点 {clicks} 次）")
            return False

    # ---------------- 收尾 ----------------

    def exit_to_main(self):
        """点左上返回退回主城；点不动就交给 go_to_main_city。"""
        for _ in range(5):
            if self.is_main():
                return True
            self._click_settled(*BACK_BTN, name="返回")
            self.sleep(0.2)
        if not self.is_main():
            self.log_info("点返回没回到主城，改用 go_to_main_city 兜底")
            return self.go_to_main_city()
        return True
