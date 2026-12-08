"""拼图活动：主城「活动」→ 活动页「<活动名称>」→ 主页「<活动子名称>」→ 拼图任务逐日领取 + 自动拼图 + 进度奖励。

活动名称 / 活动子名称是任务设定里的两个配置项（默认 异界奇遇记 / 异界邂逅）：
这类活动隔一阵就换名字、玩法不变，所以名字不写死在代码里。
  - 活动名称：在活动页左列那一块里认（主城底部有同名大标题，全屏认会点到它）；
  - 活动子名称：主页上**全屏**认，认到哪个框就点哪个框的中心，不写死坐标。

照 ok-Etheria `src/tasks/EncounterTask.py` 重写，链路与判据都来自那份脚本：
  链路采样 2026-12-05 02:33（会话 20261205_023338，109 帧 + 点击记录，离线逐帧对齐）：
  主城左列「活动」→ 活动页左列「<活动名称>」→ 主页「<活动子名称>」
  → 拼图页右下「任务」→「拼图任务」面板（第1天…第7天 页签，每行一个「领取」）
  → 点「领取」→ 弹「获得物品」→「点击空白处继续」→ 回面板继续领
  → 关闭面板 → 左上返回箭头逐级退回主城。

  盘面与进度奖励来自 2026-12-06 00:01 的第二次采样（会话 20261206_000137，59 帧 + 9 次点击）：
  拼图页点右下「拼图」→ 底部托盘展开并列出图块（同时出现「自动」按钮）
  → 点「自动」→ 图块自动上身，托盘回到「暂无拼图」
  → 右侧进度奖励轨 6 档（100/80/60/40/20/10%）中，可领档位的图标右上角挂青色菱形
  → 点该档图标即领（无「获得物品」弹窗，图标随即变暗、菱形消失）。

判据取舍（同脚本，不改）：
  - 页签蓝点：该天有奖可领时「第N天」页签右上角挂青色菱形。第1天质心实测 rel
    (0.2443, 0.2470)、宽 0.0134、高 0.0227、青色 215px；其余按页签间距 0.1005 顺推，
    判定窗 ±0.020 x / ±0.014 y，阈值 40px。
  - 进度奖励菱形与页签蓝点同一个颜色判据（B>170, G>150, R<130），只换窗口。
  - 「拼图」二字实测 box 左缘在 0.837–0.839，TASK_BTN_AREA 左边界必须留到 0.80，
    否则裁到半个字、OCR 只读出「图」。
  - 文本定位优先：页签、领取、弹窗都用 OCR 文案匹配，坐标只作点击落点与兜底。
  - 领进度奖励每枪都要有「菱形消失」判据：2026-12-07 真机两个可领连点两下只到账上面
    那个，第二枪落在「获得物品」弹窗/领取动效上被吃掉。不消失先关弹窗再补按一次。
  - 节奏：本页没有点击采样，沿用同规格列表领奖页最近一次 P25=0.61 s
    （screenshots/samples/20261206_232743：29 次点击、相邻间隔 P25=0.61s、按压中位 0.091s）。
"""

from __future__ import annotations

import re

import numpy as np

from ok import CannotFindException

from src.tasks.EtheriaOneTimeTask import EtheriaOneTimeTask
from src.tasks.etheria.common import EtheriaTaskMixin
from src.utils.ocr_utils import normalize_ocr_text

CONF_DAYS = "检查天数"
CONF_MAX_CLAIM = "每天最多领取"
CONF_DO_PUZZLE = "自动拼图并领进度奖励"
CONF_BACK_MAIN = "结束后回主城"
CONF_EVENT = "活动名称"
CONF_SUB = "活动子名称"

TASK_NAME = "拼图活动"

# 配置没填时的默认值
DEFAULT_EVENT = "异界奇遇记"
DEFAULT_SUB = "异界邂逅"

# ---------------- 坐标（0–1 相对值，按 2026-12-05 采样帧量取） ----------------

# 主城左列「活动」图标
MAIN_ACTIVITY_AREA = (0.02, 0.10, 0.16, 0.28)
# 活动页左列活动卡
ACTIVITY_LIST_AREA = (0.05, 0.10, 0.24, 0.95)
# 活动主页上的「活动子名称」不再按区域找：全屏认字、点识别框中心。
# HUB_AREA 只留作旧坐标存档，不再参与点击。
HUB_AREA = (0.22, 0.42, 0.52, 0.70)
# 拼图页右下「拼图 / 任务」两个按钮（左边界留到 0.80，见文件头）
TASK_BTN_AREA = (0.80, 0.87, 1.0, 0.99)
# 「拼图任务」面板：只判标题那一小块，不读整块白卡（实测全屏 293–640ms，这一块约 40ms）
PANEL_TITLE_AREA = (0.40, 0.14, 0.62, 0.22)
TAB_AREA = (0.13, 0.20, 0.89, 0.32)
# 领取按钮那一列：原先读整块面板（实测 251–368ms），收窄到这一列只要 49–116ms
CLAIM_COL = (0.70, 0.26, 0.92, 0.94)
# 面板右上关闭 X（无文字）
CLOSE_BTN = (0.847, 0.182)
# 各页左上返回箭头
BACK_BTN = (0.063, 0.052)
# 奖励弹窗：「获得物品」在上、「点击空白处继续」在下，取中间偏下一条
POPUP_AREA = (0.26, 0.50, 0.80, 0.95)
# 弹窗提示读不到时的兜底落点（沿用采样里玩家点的那一下）
POPUP_TIP = (0.50, 0.70)
# 识别→点击的人速等待（同规格列表领奖页 P25）
STEP_WAIT = 0.25

# 拼图页右下「拼图」按钮（图标+文字中心，点它展开底部托盘）
PUZZLE_BTN = (0.854, 0.877)
# 托盘展开后右侧「自动」按钮
AUTO_BTN = (0.784, 0.857)
AUTO_BTN_AREA = (0.745, 0.78, 0.825, 0.93)
# 底部托盘：图块列表 + 「拖拽或点击放置图块」/「暂无拼图」提示
TRAY_AREA = (0.48, 0.72, 0.95, 1.0)

# 右侧进度奖励轨（6 档）——图标横坐标统一，各档竖排
RAIL_ICON_X = (0.862, 0.904)
RAIL_BANDS = (
    (0.188, 0.255),   # 100%
    (0.278, 0.347),   # 80%
    (0.367, 0.441),   # 60%
    (0.459, 0.525),   # 40%
    (0.547, 0.610),   # 20%
    (0.634, 0.699),   # 10%
)
# 可领标记：图标右上角的青色菱形（实测 rgb≈(76,209,226)，同位置点过后像素归零）
RAIL_DOT_X = (0.878, 0.912)
RAIL_DOT_HEIGHT = 0.040
RAIL_DOT_MIN_PIXELS = 20
# 领取节奏：本页没有点击采样，按项目规则用兜底 0.6s；点完必须看到该档菱形消失，
# 2.5 秒没消失就先关弹窗再补按一次。
RAIL_CLICK_WAIT = 0.4
RAIL_VERIFY_WAIT = 2.5
RAIL_TRIES = 2

# ---------------- 文案 ----------------

# 名字的默认值；实际值由任务设定里的「活动名称 / 活动子名称」决定。
ACTIVITY_ANCHOR = DEFAULT_EVENT
SUB_ANCHOR = DEFAULT_SUB
HUB_ANCHOR = "超级对对碰"
MEET_TEXTS = ("拼图", "任务")
# 右下角任意一个字命中就算在拼图页（「且」关系会让一次 OCR 失手就整轮判负）
MEET_PATTERN = re.compile("拼图|任务")
PANEL_ANCHOR = "拼图任务"
CLAIM_TEXT = "领取"
POPUP_ANCHOR = "获得物品"
POPUP_CONTINUE = "点击空白处继续"
POPUP_PATTERN = re.compile("获得物品|点击空白处继续")

TRAY_OPEN_TEXT = "拖拽或点击放置图块"
TRAY_EMPTY_TEXT = "暂无拼图"
AUTO_TEXT = "自动"

MAX_CLAIM_DEFAULT = 8

DAY_PATTERN = r"第\s*{}\s*天"
# 面板里任意一个「第N天」页签：用来等页签行入场完成（不再靠固定 sleep）
DAY_ANY_PATTERN = re.compile(r"第\s*[1-7]\s*天")
# 页签蓝点几何：第1天质心，其余按 0.1005 间距顺推
TAB_DOT_CENTERS = tuple((round(0.2443 + 0.1005 * i, 4), 0.2470) for i in range(7))
TAB_DOT_HALF_W = 0.020
TAB_DOT_HALF_H = 0.014
TAB_DOT_MIN_PIXELS = 40
# 页签文字中心：运行日志实测第2天 (421,212)/(1412x794) → rel (0.298, 0.267)
TAB_CENTER_Y = 0.267
TAB_DOT_TO_CENTER = 0.047


def day_pattern(day: int):
    return re.compile(DAY_PATTERN.format(day))


class EncounterTask(EtheriaTaskMixin, EtheriaOneTimeTask):
    takeover = False         # 与 ok-Etheria 对齐：低级鼠标钩子会让光标发涩（2026-12-07 用户反馈「鼠标都无法移动」）
    failure_retry = 1        # 领奖类幂等
    frozen_retry = True      # 冻死重来只是重新领一遍

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = TASK_NAME
        self.description = ("按设定里的活动名称 / 子名称进入：领「拼图任务」各天奖励、"
                            "自动拼图并领进度奖励")
        self.group_name = "伊瑟日常"
        self.default_config.update({
            CONF_EVENT: DEFAULT_EVENT,
            CONF_SUB: DEFAULT_SUB,
            CONF_DAYS: 7,
            CONF_MAX_CLAIM: MAX_CLAIM_DEFAULT,
            CONF_DO_PUZZLE: True,
            CONF_BACK_MAIN: True,
        })
        self.config_type.update({
            CONF_DAYS: {"min": 1, "max": 7},
            CONF_MAX_CLAIM: {"min": 1, "max": 20},
        })
        self.config_description.update({
            CONF_EVENT: "活动页左列要点的那个活动名。活动换名字就改这里，不用动脚本",
            CONF_SUB: "活动主页上要点的子活动名，全屏认字并点它；换名字就改这里",
            CONF_DAYS: "要检查到第几天（1–7，逐天点页签把可领的领掉）",
            CONF_MAX_CLAIM: "单天最多点几次「领取」，防界面不刷新时死循环",
            CONF_DO_PUZZLE: "领完任务后点「拼图」→「自动」拼图，再领右侧带蓝点的进度奖励",
            CONF_BACK_MAIN: "领完关掉面板并退回主城；关掉则停在活动页",
        })

    # ---------------- 入口 ----------------

    def run(self):
        self.info_set("状态", f"启动{TASK_NAME}。")
        try:
            done = self.do_run()
        except CannotFindException as error:
            self.log_error(f"{TASK_NAME}中断", error)
            return False
        except Exception as error:
            self.log_error(f"{TASK_NAME}异常结束", error)
            return False
        if done:
            self.info_set("状态", f"{TASK_NAME}完成。")
            self.log_completion(f"{TASK_NAME}：流程完成。")
        return done

    def do_run(self) -> bool:
        days = int(self.config.get(CONF_DAYS, 7) or 7)
        cap = int(self.config.get(CONF_MAX_CLAIM, MAX_CLAIM_DEFAULT) or MAX_CLAIM_DEFAULT)
        self.log_info(f"开始：检查到第 {days} 天，单天最多领 {cap} 次")

        if not self.go_to_main_city():
            raise CannotFindException("没能回到主城")
        self.enter_meet()
        total = self.claim_days(days, cap)
        self.log_info(f"本次共领取 {total} 次奖励")

        self.close_panel()
        if self.config.get(CONF_DO_PUZZLE, True):
            self.do_puzzle()
        if self.config.get(CONF_BACK_MAIN, True):
            self.exit_to_main()
        self.log_info(f"{TASK_NAME}任务结束")
        return True

    # ---------------- 进页面 ----------------

    def _event_name(self) -> str:
        """活动名称：配置里填的，空着就用默认。"""
        return str(self.config.get(CONF_EVENT, "") or "").strip() or DEFAULT_EVENT

    def _sub_name(self) -> str:
        """活动子名称：配置里填的，空着就用默认。"""
        return str(self.config.get(CONF_SUB, "") or "").strip() or DEFAULT_SUB

    def find_sub_entry(self, frame=None):
        """活动主页上的子活动入口：全屏认字，认到哪个框就点哪个框。

        同一个名字在主页上可能不止一处（大标题也是这几个字），点大标题没反应，
        所以同名多框时取**字高最小**的那个（入口是正文小字，标题是大字）；同高再取最靠上的。
        """
        word = self._sub_name()
        target = normalize_ocr_text(word)
        if not target:
            return None
        boxes = []
        for box in self.read_boxes(frame=frame, name=f"找「{word}」"):
            if normalize_ocr_text(getattr(box, "name", "") or "") == target:
                boxes.append(box)
        if not boxes:
            return None
        return min(boxes, key=lambda box: (int(getattr(box, "height", 0) or 0),
                                          int(getattr(box, "y", 0) or 0)))

    def hub_open(self, frame=None) -> bool:
        """活动主页：读到 hub 锚点，或者已经能全屏找到子活动入口。"""
        if self.has_text(HUB_ANCHOR, frame=frame, area=(0.7520, 0.5518, 0.8791, 0.6308), crop=True):
            return True
        return self.find_sub_entry(frame=frame) is not None

    def on_meet_page(self, frame=None) -> bool:
        return self.has_text("拼图", area=TASK_BTN_AREA, frame=frame, crop=True)

    def panel_open(self) -> bool:
        return self.find_text(PANEL_ANCHOR, area=PANEL_TITLE_AREA, crop=True) is not None

    def click_exact_wait(self, word: str, area, time_out: float = 10.0,
                         after_sleep: float = 0.0, name: str = "") -> bool:
        """等整词读得到再点它的框中心（「活动」「自动」不能被长词命中）。"""
        if not self.wait_found(lambda: self.find_exact(word, area=area, crop=True) is not None,
                               time_out=time_out):
            return False
        box = self.find_exact(word, area=area, crop=True)
        if box is None:
            return False
        self.pause_beat()
        return bool(self.click(box, after_sleep=after_sleep, name=name or word))

    def enter_meet(self) -> None:
        """从主城（或任意页）走到拼图页；已经在页面里则直接返回。"""
        if self.panel_open():
            return
        if self.on_meet_page():
            return

        event = self._event_name()
        # 活动名称只在活动页左列那一块里认：主城底部有同名大标题，全屏认会点错。
        if not self.has_text(event, area=ACTIVITY_LIST_AREA, crop=True):
            # do_run 已经回主城并复核过，这里不再判一次（省一次整帧 OCR）。
            self.click_exact_wait("活动", MAIN_ACTIVITY_AREA, time_out=10,
                                  after_sleep=0, name="主城活动")
            if not self.wait_found(
                    lambda: self.has_text(event, area=ACTIVITY_LIST_AREA, crop=True),
                    time_out=15):
                self.dump_texts("没进活动页，当前屏幕文本")
                raise CannotFindException(f"点「活动」后没在左列看到活动「{event}」")

        self.click_text_wait(event, area=ACTIVITY_LIST_AREA, time_out=10,
                             after_sleep=0, name=event)
        if not self.wait_found(self.hub_open, time_out=15):
            self.dump_texts("没进活动主页，当前屏幕文本")
            raise CannotFindException(f"没进入活动「{event}」主页")

        sub = self._sub_name()
        # 子活动入口全屏认，认到框就点框中心（不写死坐标、不限定区域）。
        if not self.wait_found(lambda: self.find_sub_entry() is not None, time_out=15):
            self.dump_texts("主页上没读到子活动入口，当前屏幕文本")
            raise CannotFindException(f"主页上没看到子活动「{sub}」")
        self.pause_beat()
        box = self.find_sub_entry()
        if box is None:
            raise CannotFindException(f"子活动「{sub}」的框读丢了")
        self.click(box, after_sleep=0, name=sub)
        if not self.wait_found(self.on_meet_page, time_out=20):
            self.dump_texts(f"没进「{sub}」，当前屏幕文本")
            raise CannotFindException(f"没进入「{sub}」拼图页")

    # ---------------- 领取 ----------------

    def claim_days(self, days: int, cap: int) -> int:
        total = 0
        self.open_panel()          # 页签行只在面板里，面板没开时扫蓝点会扫到空帧
        targets = self.dotted_days()
        if targets is not None and not targets:
            self.sleep(0.4)        # 页签行可能还在画：再看一帧才认「今天没得领」
            targets = self.dotted_days()
        if targets is None:
            targets = list(range(1, days + 1))
            self.log_info("页签蓝点扫不出来，按全部天逐个点")
        elif not targets:
            self.log_info("页签上都没有蓝点，这次没有可领的每日奖励")
            return 0
        else:
            self.log_info("页签带蓝点的只有第 " + "、".join(str(day) for day in targets) + " 天")
        for day in targets:
            self.open_panel()
            box = self.find_tab(day)
            if box is None:
                # 蓝点告诉这天有奖，但页签文字没读出来：按蓝点几何反推页签中心点一次
                self.click_rel(TAB_DOT_CENTERS[day - 1][0] - TAB_DOT_TO_CENTER, TAB_CENTER_Y,
                               after_sleep=STEP_WAIT, name=f"第{day}天(蓝点定位)")
            else:
                self.pause_beat()
                self.click(box, after_sleep=STEP_WAIT, name=f"第{day}天")
            got = self.claim_current_day(day, cap)
            total += got
            self.log_info(f"第{day}天领取 {got} 次")
        return total

    def find_tab(self, day: int):
        """页签行还在入场时可能一行都读不到：重试两次再判「没有这天」。"""
        for _ in range(3):
            box = self.find_regex(day_pattern(day), area=TAB_AREA)
            if box is not None:
                return box
            self.sleep(0.35)
        return None

    def dotted_days(self):
        """页签行里挂青色菱形的那几天；同一帧一次扫完，不逐天读屏。

        返回 None 表示这一帧判不了（退化成全部天逐个点）；返回 [] 表示扫到了且没有蓝点。
        """
        frame = self.capture_frame()
        if frame is None or getattr(frame, "size", 0) == 0 or frame.ndim != 3:
            return None
        height, width = frame.shape[:2]
        days = []
        for day, (x_center, y_center) in enumerate(TAB_DOT_CENTERS, start=1):
            patch = frame[int((y_center - TAB_DOT_HALF_H) * height):int((y_center + TAB_DOT_HALF_H) * height),
                          int((x_center - TAB_DOT_HALF_W) * width):int((x_center + TAB_DOT_HALF_W) * width)]
            if patch.size == 0 or patch.ndim != 3:
                continue
            blue = patch[:, :, 0].astype(int)
            green = patch[:, :, 1].astype(int)
            red = patch[:, :, 2].astype(int)
            if int(((blue > 170) & (green > 150) & (red < 130)).sum()) >= TAB_DOT_MIN_PIXELS:
                days.append(day)
        return days

    def open_panel(self) -> None:
        if self.panel_open():
            return
        self.click_text_wait("任务", area=TASK_BTN_AREA, time_out=10,
                             after_sleep=STEP_WAIT, name="拼图任务")
        if not self.panel_open():
            self.dump_texts("没打开拼图任务面板，当前屏幕文本")
            raise CannotFindException("点「任务」后没出现「拼图任务」面板")
        # 页签行入场：等到任意一个「第N天」读得出来再往下走，不靠固定 sleep
        if not self.wait_found(lambda: self.has_regex(DAY_ANY_PATTERN, area=TAB_AREA),
                               time_out=6):
            self.log_warning("面板打开了但读不到任何「第N天」页签")

    def claim_current_day(self, day: int, cap: int) -> int:
        got = 0
        for _ in range(cap):
            box = self.find_exact(CLAIM_TEXT, area=CLAIM_COL, crop=True)
            if box is None:
                break
            self.pause_beat()
            self.click(box, after_sleep=0, name=f"领取(第{day}天)")
            got += 1
            # 点完不猜时长：1.2 秒内力判弹窗，出现用这次读到的框直接点掉
            self.dismiss_popup(self.wait_popup(time_out=1.2))
        else:
            self.log_warning(f"第{day}天点到上限 {cap} 次，可能界面没刷新")
        return got

    def find_popup(self):
        for box in self.read_boxes(area=POPUP_AREA, name="找奖励弹窗", crop=True):
            name = str(getattr(box, "name", "") or "")
            if POPUP_ANCHOR in name or POPUP_CONTINUE in name:
                return box
        return None

    def wait_popup(self, time_out: float = 1.2):
        """等弹窗出现并返回它的框（PS：这里用轮询拿框，不用 wait_found 的 bool）。"""
        end = time_out
        while end > 0:
            box = self.find_popup()
            if box is not None:
                return box
            self.sleep(0.2)
            end -= 0.2
        return None

    def dismiss_popup(self, box=None) -> bool:
        """关掉奖励弹窗：有现成框就不重读，关完等它真的消失（残第二层再点一次）。"""
        if box is None:
            box = self.find_popup()
        if box is None:
            return False
        self._click_popup(box)
        if self.wait_found(lambda: self.find_popup() is None, time_out=2):
            return True
        again = self.find_popup()
        if again is not None:
            self._click_popup(again)
        return True

    def _click_popup(self, box) -> None:
        if POPUP_CONTINUE in (getattr(box, "name", "") or ""):
            self.click(box, after_sleep=0, name="点击空白处继续")
        else:
            self.click(*POPUP_TIP, after_sleep=0, name="关奖励弹窗")

    # ---------------- 拼图与进度奖励 ----------------

    def do_puzzle(self) -> int:
        """点「拼图」开托盘 → 有图块就交给「自动」→ 再领右侧带蓝点的进度奖励。"""
        if not self.tray_open() and not self.open_tray():
            return 0
        placed = self.auto_place()
        claimed = self.claim_rail_rewards()
        if not placed and not claimed:
            self.log_info("拼图这边没有可做的事：没有待放图块，也没有可领进度奖励")
        return claimed

    def tray_names(self) -> list[str]:
        """托盘区的文本：一次读屏，供下面两个单词判据共用。"""
        return self.text_names(area=TRAY_AREA, crop=True, name="判拼图托盘")

    def tray_has_tile(self, names=None) -> bool:
        """托盘里还有待放的图块。"""
        names = self.tray_names() if names is None else names
        target = normalize_ocr_text(TRAY_OPEN_TEXT)
        return any(target in name for name in names)

    def tray_empty(self, names=None) -> bool:
        """托盘是空的（「暂无拼图」）。"""
        names = self.tray_names() if names is None else names
        target = normalize_ocr_text(TRAY_EMPTY_TEXT)
        return any(target in name for name in names)

    def tray_open(self) -> bool:
        """托盘已打开：有图块或明确空。两个词判据共用同一份读屏结果。"""
        names = self.tray_names()
        return self.tray_has_tile(names) or self.tray_empty(names)

    def open_tray(self) -> bool:
        self.click_rel(*PUZZLE_BTN, after_sleep=0, name="打开拼图托盘")
        if not self.wait_found(
                self.tray_open,
                time_out=8):
            self.log_warning("点「拼图」后没看到托盘，这次跳过拼图")
            return False
        return True

    def auto_place(self) -> bool:
        """托盘里有图块时右侧会冒出「自动」，点它让图块自己上身；没有就跳过。"""
        if not self.has_exact(AUTO_TEXT, area=AUTO_BTN_AREA, crop=True):
            self.log_info("托盘里没有待放图块，跳过自动拼图")
            return False
        self.click_exact_wait(AUTO_TEXT, AUTO_BTN_AREA, time_out=6,
                              after_sleep=0, name="自动拼图")
        done = self.wait_found(lambda: self.has_text(TRAY_EMPTY_TEXT, area=TRAY_AREA, crop=True),
                               time_out=25)
        self.log_info("自动拼图完成" if done else "自动拼图后没等到「暂无拼图」，继续去领进度奖励")
        return done

    def rail_dot_pixels(self, frame, index: int) -> int:
        """某一档图标右上角青色菱形的像素数（与页签蓝点同一个判据，只换窗口）。"""
        if frame is None or getattr(frame, "size", 0) == 0 or frame.ndim != 3:
            return 0
        height, width = frame.shape[:2]
        y_top = RAIL_BANDS[index - 1][0]
        patch = frame[int(y_top * height):int((y_top + RAIL_DOT_HEIGHT) * height),
                      int(RAIL_DOT_X[0] * width):int(RAIL_DOT_X[1] * width)]
        if patch.size == 0 or patch.ndim != 3:
            return 0
        blue = patch[:, :, 0].astype(int)
        green = patch[:, :, 1].astype(int)
        red = patch[:, :, 2].astype(int)
        return int(((blue > 170) & (green > 150) & (red < 130)).sum())

    def rail_claimable(self, frame=None):
        """右侧 6 档里，图标右上角挂青色菱形（可领）的档位：[(序号, y 中心, 像素)]。

        一帧扫完 6 档，不做「每领一次重扫一遍」——档位 100→10 互不重复。
        """
        frame = self.capture_frame() if frame is None else frame
        if frame is None or getattr(frame, "size", 0) == 0 or frame.ndim != 3:
            self.log_warning("取不到彩色帧，判不了进度奖励蓝点")
            return []
        found = []
        for index, (y_top, y_bottom) in enumerate(RAIL_BANDS, start=1):
            pixels = self.rail_dot_pixels(frame, index)
            if pixels >= RAIL_DOT_MIN_PIXELS:
                found.append((index, (y_top + y_bottom) / 2, pixels))
        return found

    def rail_band_left(self, index: int) -> bool:
        """只复读一档：这颗菱形还在不在（点完领取的判据）。帧读不到时按「还在」算，宁可补按。"""
        return self.rail_dot_pixels(self.capture_frame(), index) >= RAIL_DOT_MIN_PIXELS

    def claim_rail_rewards(self) -> int:
        """一帧定目标，再逐档「点一次 → 等菱形消失」；不消失先关弹窗、补按一次。"""
        targets = self.rail_claimable()
        if not targets:
            self.log_info("右侧进度奖励没有带蓝点的档位")
            return 0
        self.log_info("可领档位：" + "、".join(f"第{index}档({pixels}px)"
                                          for index, _, pixels in targets))
        self.log_info(f"本页没有点击采样，按项目规则用兜底 {RAIL_CLICK_WAIT:g}s")
        center_x = (RAIL_ICON_X[0] + RAIL_ICON_X[1]) / 2
        claimed = 0
        for index, y_center, pixels in targets:
            for attempt in range(1, RAIL_TRIES + 1):
                name = f"领第{index}档进度奖励" if attempt == 1 else f"领第{index}档进度奖励(补按)"
                self.click_rel(center_x, y_center, after_sleep=RAIL_CLICK_WAIT, name=name)
                if self.wait_found(lambda: not self.rail_band_left(index),
                                   time_out=RAIL_VERIFY_WAIT):
                    claimed += 1
                    self.log_info(f"第{index}档已到账（菱形消失，原 {pixels}px）")
                    break
                if attempt < RAIL_TRIES:
                    self.log_warning(f"点第{index}档后菱形还在，先关弹窗再补按一次")
                    self.dismiss_popup()
                else:
                    self.log_warning(f"第{index}档两次都没消失，先放下")
        left = [f"第{index}档({pixels}px)" for index, _, pixels in self.rail_claimable()]
        self.log_info(f"进度奖励领取 {claimed} 次" + ("；仍有可领：" + "、".join(left) if left else ""))
        return claimed

    # ---------------- 收尾 ----------------

    def close_panel(self) -> bool:
        if not self.panel_open():
            return True
        self.click_rel(*CLOSE_BTN, after_sleep=STEP_WAIT, name="关闭拼图任务")
        if not self.panel_open():
            return True
        self.tap_escape(after_sleep=0)
        return not self.panel_open()

    def exit_to_main(self) -> bool:
        """原版收尾：点左上返回箭头逐级退，退不到主城再用 ESC 兜底。"""
        for _ in range(5):
            if self.is_main():
                return True
            self.click_rel(*BACK_BTN, after_sleep=0, name="返回")
            self.sleep(0.15)
        if not self.is_main():
            self.log_info("点返回没回到主城，改用 ESC 兜底")
            return self.go_to_main_city()
        return True
