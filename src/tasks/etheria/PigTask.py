"""鸿运金猪（活动页砸金猪）：领任务票券 → 连点「砸一下」→ 一直点到「福运彩券不足」。

照 ok-Etheria `src/tasks/PigTask.py`（632 行）重写，流程与判据原样保留：

  主城左列「活动」(0.087, 0.178) → 活动页左列纵向标签列表
  → 纵向滑动直到左侧读到「鸿运金猪」（标签中心实测 x≈0.108）
  → 点标签 → 鸿运金猪页：中间金色「砸一下」(0.497, 0.699)，右侧三行任务
  → 右侧票券列（x≈0.885）逐行点一次领票，弹「获得物品：福运彩券」，同一点再点一次关弹窗；
    领掉的那行会变灰并沉到列表底部
  → 「砸一下」反复点：每次弹「获得物品：伊瑟币 ×N / 累积获取」，同一点即关
  → 票耗尽后再点，屏幕中部弹「福运彩券不足」
  → 左上返回回主城

用户口径（2026-12-06，原版注释原文）：
  - 「不需要管它显示什么，就一直点，一直点，一直点到出现彩票不足为止」
  - 点击次数与滑动次数都不做成配置项，出口只有「读到提示」与「标签出现」
  - 「这个脚本需要滑动活动页面，所以要提到前台」→ 全程前台真实鼠标事件

本工作区的原语替换（原版 → 这里）：
  tap_real → real_mouse_click((x,y), label) + sleep；grab/screenshot → capture_frame
  wait_for → wait_found；ocr(box=box_of_screen(a)) / ocr_texts(a) / names_in(a) → read_boxes / text_names(area=a)
  activate_game / bring_game_front → _bring_game_to_foreground()（Etheria 自带的前台激活）
  post_swipe → common.post_swipe：先走 EtheriaInteraction.post_swipe 的窗口消息通路，拿不到再退 drag_client；
              wheel_client_real 只作第三档兜底（2026-12-07 21:31 版曾把它删掉，真机左列滑不动，已补回）
  consensus_box → 连读两次取同值（停稳）代替；invalidate_ocr → Etheria 的 ocr 默认 reread
  stage(…) → info_set("状态", …)；go_to_main / back_to_main → go_to_main_city
"""

from __future__ import annotations

import time

import numpy as np
from ok import CannotFindException, TaskDisabledException

from src.tasks.EtheriaOneTimeTask import EtheriaOneTimeTask
from src.tasks.etheria.common import EtheriaTaskMixin

TASK_NAME = "鸿运金猪"

# ---------------- 坐标（0–1 相对值，按 1412×794 客户区、逐帧 OCR 实测） ----------------

MAIN_ACTIVITY_AREA = (0.02, 0.10, 0.16, 0.28)   # 主城左列「活动」
MAIN_ACTIVITY_POINT = (0.087, 0.178)            # 读不到文字时的兜底入口
ACTIVITY_LIST_AREA = (0.05, 0.10, 0.20, 0.95)   # 活动页左列纵向标签列表
PIG_TAG = "鸿运金猪"
PIG_TAG_CLICK_X = 0.152
PIG_TITLE_AREA = (0.72, 0.09, 0.98, 0.25)
SMASH_AREA = (0.40, 0.66, 0.52, 0.74)
PIG_HEAD_AREA = (0.70, 0.16, 0.99, 0.26)        # 右上「剩余时间：…」
PIG_SLOGAN_AREA = (0.70, 0.25, 0.99, 0.35)      # 说明文字「…砸开金猪获得海量伊瑟币！」
SMASH_POINT = (0.497, 0.699)                    # 采样 21 次连点都落在这点
BACK_POINT = (0.072, 0.055)

TICKET_ROW_AREA = (0.68, 0.56, 0.94, 0.90)
TICKET_ROW_TEXTS = ("领取每日进度奖励", "完成凶影追缉战斗", "完成熔断禁区战斗")
TICKET_X = 0.885
TICKET_ROW_DY = 0.0
CLAIM_ROUNDS = 9
# 领没领过只看卡片右上角那颗「蓝点」（2026-12-06 20:38 用户口径）：
# 带蓝点的才是可领的，领掉的变灰、且点不动。DOT_TO_BUTTON_DY 是蓝点中心到「领取」中心的纵向偏移。
DOT_AREA = (0.66, 0.54, 0.995, 0.92)
DOT_ROW_TOL = 0.06
DOT_TO_BUTTON_DY = 0.040

MID_BAND = (0.34, 0.42, 0.66, 0.60)
SHORT_TEXT = "福运彩券不足"
SHORT_MARK = "不足"
REWARD_MARKS = ("福运彩券不足", "福运彩券", "伊瑟币", "累积获取")
POPUP_TIP_AREA = (0.38, 0.82, 0.62, 0.92)

LIST_DRAG_X = 0.15
# 起点压到列表底部、终点拉到上部：一次约 0.58 屏（1513x851 下 ≈ 494 px ≈ 4–5 行）。
# 原版 0.14 屏只够一行，靠连滑两次；本机列表要往下走 4–5 行才见「鸿运金猪」。
LIST_DRAG_Y_BOTTOM = 0.88
LIST_DRAG_Y_TOP = 0.30
LIST_DRAG_DURATION = 0.85   # 放慢：步距 ≈41 px、每步 0.07 s，游戏采样跟得上
LIST_DRAG_STEPS = 12
ACTIVITY_ICON_DY = 0.045
# 左列滑动手法。配置项让用户自己挑一种去试，剩下的按顺序兜底：
# real —— pynput 真实按住 + SendInput 分步位移（raw input），ok-Etheria 真机就靠它
# post —— EtheriaInteraction.post_swipe 的窗口消息通路
# drag —— drag_client 真拖（只挪系统光标、中途不发位移）
# wheel —— 前台真实滚轮
CONF_CLICK = "点击方式"
CLICK_LABELS = ("直接真鼠标（快）", "先送游戏点击（稳）")
POPUP_QUICK_WAIT = 0.6   # 奖励弹窗通常立刻出：先快查这么久，没出再按原上限继续等

CONF_SCROLL = "左列滑动方式"
SCROLL_LABELS = (
    "真实拖拽（raw input 分步位移）",
    "消息拖拽（PostMessage）",
    "前台拖拽（光标瞬移）",
    "滚轮",
    "连拖（按住分段走，累计位移）",
    "长按后拖（按住停顿再走）",
    "慢速细拖（200 步极慢）",
    "绝对坐标注入（SendInput 绝对）",
)
SCROLL_LABEL_TO_METHOD = {
    SCROLL_LABELS[0]: "real",
    SCROLL_LABELS[1]: "post",
    SCROLL_LABELS[2]: "drag",
    SCROLL_LABELS[3]: "wheel",
    SCROLL_LABELS[4]: "burst",
    SCROLL_LABELS[5]: "hold",
    SCROLL_LABELS[6]: "slow",
    SCROLL_LABELS[7]: "abs",
}
SCROLL_METHODS = tuple(SCROLL_LABEL_TO_METHOD.values())
SCROLL_POINT = (0.145, 0.60)
SCROLL_NOTCHES = -5
BURST_SEGMENTS = 5        # 连拖：一次按住走完全程，中途分 5 段顿一下
BURST_PAUSE = 0.18
HOLD_BEFORE = 0.8         # 长按后拖：按下先停这么久再走
SLOW_STEPS = 200          # 慢速细拖：每步约 2–3 px，全程约 3.2 s
SLOW_GAP = 0.016
ABS_STEPS = 60            # 绝对坐标注入：60 个归一化绝对点

# ---------------- 节奏 ----------------
CLICK_GAP = 0.6
CLAIM_GAP = 0.7
READ_DELAY = 0.25
POPUP_POLL_WAIT = 1.2
CLAIM_REWARD_WAIT = 2.0   # 领票弹窗实测晚 1.2 秒以上才出来；等太短会把领到的票当成没领到
POPUP_POLL = 0.3
SCROLL_SETTLE = 0.9
MISS_LIMIT = 6            # 连点既没奖励也没「彩券不足」到这么多次、且仍在金猪页 → 按票用完收手
CLAIM_STUCK_ROUNDS = 2    # 连续这么多轮点蓝点都没领到票 → 按已领完收手（别对着同一处点到上限）
STUCK_ROUNDS = 3
EMPTY_ROUNDS = 3
PIG_WAIT = 8.0
HOME_WAIT = 8.0
ACTIVITY_OPEN_WAIT = 4.0  # 主城点「活动」到活动页实测 1–2 秒（2026-12-08 22:05 日志）；留一倍余量
POLL = 0.4


class PigTask(EtheriaTaskMixin, EtheriaOneTimeTask):
    takeover = True          # 砸票要前台真实鼠标，和已跑通的 MailTask 一致；不需要钩子
    failure_retry = 1        # 券不足是正常出口，重来一次几乎必然立刻「不足」，但仍留一次兜底
    frozen_retry = False     # 连点是幂等的，冻死重来没意义

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = TASK_NAME
        self.description = ("活动 → 左列滑到「鸿运金猪」→ 领三行任务票券 → 连点「砸一下」，"
                            "一直点到「福运彩券不足」为止（前台任务：运行期间别把游戏切到后台）")
        self.group_name = "伊瑟日常"
        # 默认用绝对坐标注入：2026-12-07 真机实测这一手最顺（另外几种只滚一小段）。
        self.default_config.update({CONF_SCROLL: SCROLL_LABELS[7]})
        self.config_type.update({
            CONF_SCROLL: {"type": "drop_down", "options": list(SCROLL_LABELS)},
        })
        self.config_description.update({
            CONF_SCROLL: "先试哪一种手法滑左列；它连续 3 次没让列表动才会自动换下一手。"
                         "想逐个试就把这里改一种、重跑一次，看日志里的位移量",
        })
        # 默认直接真鼠标：日志里「送游戏点击、补按、Esc」每次都没反应，白等 1.2–1.5 s。
        self.default_config.update({CONF_CLICK: CLICK_LABELS[0]})
        self.config_type.update({
            CONF_CLICK: {"type": "drop_down", "options": list(CLICK_LABELS)},
        })
        self.config_description.update({
            CONF_CLICK: "「直接真鼠标」跳过「送游戏点击→补按→Esc→真鼠标」那条阶梯，"
                        "每次点省 1 秒上下；点不动再切回「先送游戏点击（稳）」",
        })

    # ---------------- 入口 ----------------

    def run(self):
        self.info_set("状态", f"启动{TASK_NAME}。")
        try:
            if not self._bring_game_to_foreground():
                self.log_warning("游戏没拿到前台：活动列表只能前台拖拽，这时候拖大概率没动静")
            else:
                self.log_info("鸿运金猪按前台方式运行：活动列表要滑动，掉到后台滑不动")
            self.do_run()
            self.info_set("状态", f"{TASK_NAME}完成。")
            self.log_completion(f"{TASK_NAME}：流程完成。")
            return True
        except TaskDisabledException:
            self.log_info("任务被手动停止")
            return False
        except CannotFindException as error:
            self.log_error(f"{TASK_NAME}中断", error)
            return False
        except Exception as error:
            self.log_error(f"{TASK_NAME}异常结束", error)
            return False

    def do_run(self) -> bool:
        self.info_set("状态", f"{TASK_NAME} · 进活动页")
        self.go_to_main_city()
        self.open_pig_page()
        self.info_set("状态", f"{TASK_NAME} · 领票")
        claimed = self.claim_tickets()
        self.log_info(f"领票结束：本次领到 {claimed} 张福运彩券")
        self.info_set("状态", f"{TASK_NAME} · 砸票")
        clicks = self.smash_until_empty()
        self.log_info(f"砸票结束：共点「砸一下」{clicks} 次，读到了「{SHORT_TEXT}」")
        self.info_set("状态", f"{TASK_NAME} · 回主城")
        self.back_to_main()
        self.log_info(f"{TASK_NAME}任务结束")
        return True

    # ---------------- 读屏小工具 ----------------

    def _rel_center(self, box):
        width = float(getattr(self, "width", 0) or 0) or 1.0
        height = float(getattr(self, "height", 0) or 0) or 1.0
        cx = (float(getattr(box, "x", 0) or 0) + float(getattr(box, "width", 0) or 0) / 2.0) / width
        cy = (float(getattr(box, "y", 0) or 0) + float(getattr(box, "height", 0) or 0) / 2.0) / height
        return cx, cy

    def _stopped(self) -> bool:
        for name in ("stop_event", "_stop_event"):
            event = getattr(self, name, None)
            if event is not None and hasattr(event, "is_set"):
                return bool(event.is_set())
        flag = getattr(self, "stopped", None)
        return bool(flag) if isinstance(flag, bool) else False

    def tap_real(self, x: float, y: float, after_sleep: float = 0.0, name: str = "") -> bool:
        """前台真实鼠标点一下（原版 tap_real 的对等物）。"""
        ok = False
        try:
            ok = bool(self.real_mouse_click((x, y), label=name or "点击"))
        except Exception as error:
            self.log_debug(f"前台点击失败（{error!r}）")
        self.sleep(after_sleep)
        return ok

    def band_texts(self) -> list[str]:
        """读屏幕中带一次（原版论证：全屏 OCR 约 0.6 秒，中带只有 12%）。"""
        return self.text_names(area=MID_BAND, name="中带", crop=True)

    def ticket_short(self, names) -> bool:
        """票不足提示。页面说明写的是「福运彩卷」（卷），提示是「福运彩券不足」，只认后者。"""
        return any(SHORT_MARK in name for name in names)

    def reward_popup(self, names) -> bool:
        for name in names:
            if SHORT_MARK in name:
                continue
            if any(mark in name for mark in REWARD_MARKS):
                return True
        return False

    def click_pref(self) -> str:
        value = self.config.get(CONF_CLICK)
        return value if value in CLICK_LABELS else CLICK_LABELS[0]

    def tap_fast(self, x: float, y: float, after_sleep: float = 0.0, name: str = "") -> bool:
        """按配置项选点击链路：默认直接真鼠标（快），稳档仍走 tap_real 那条完整阶梯。"""
        if self.click_pref() == CLICK_LABELS[0]:
            return self.tap_hard(x, y, after_sleep=after_sleep, name=name)
        return self.tap_real(x, y, after_sleep=after_sleep, name=name)

    def wait_reward_popup(self, time_out=POPUP_POLL_WAIT) -> bool:
        """先 0.6 s 快查（奖励弹窗通常立刻出），没出再把剩下的时间用完。判定标准不变。"""
        if self.wait_found(lambda: self.reward_popup(self.band_texts()), time_out=POPUP_QUICK_WAIT):
            return True
        if time_out <= POPUP_QUICK_WAIT:
            return False
        return self.wait_found(lambda: self.reward_popup(self.band_texts()),
                               time_out=time_out - POPUP_QUICK_WAIT)

    def popup_tip_visible(self) -> bool:
        return self.find_text("点击空白处继续", area=POPUP_TIP_AREA, crop=True) is not None

    # ---------------- 认页 ----------------

    def main_activity_gone(self) -> bool:
        """主城左侧的「活动」入口是不是已经不在了。

        这一个词就是「离开主城」的唯一判据（单词 + 固定区域，准则 1.1）。
        2026-12-08 22:05 的故障：原来拿 `PIG_TAG`（鸿运金猪）判「点活动后进没进活动页」，
        可活动列表首屏只到「盈满的挽留」，鸿运金猪在下面必须滑动才可见 ——
        判据恒假，三个落点全试一遍都报「没看到活动标签」，直接抛错，一次都没滑。
        """
        return self.find_text("活动", area=MAIN_ACTIVITY_AREA, crop=True) is None

    def ticket_rows(self):
        """右侧任务行：[(行名, 行名中心 y)]，按 y 从小到大。领掉的行会沉到底部。"""
        rows = []
        for box in self.read_boxes(area=TICKET_ROW_AREA, name="读任务行", crop=True):
            text = (getattr(box, "name", "") or "").strip()
            for hint in TICKET_ROW_TEXTS:
                if hint in text:
                    _, cy = self._rel_center(box)
                    rows.append((hint, cy))
                    break
        rows.sort(key=lambda item: item[1])
        return rows

    def ticket_dots(self) -> list:
        """读右侧卡片右上角的「蓝点」，返回每个点中心的相对 y（自上而下）。

        只看颜色不看字：蓝点比「领取」两个字稳，不会因为 OCR 漏字把已领的当可领、
        也不会因为领完变灰还去点（2026-12-06 20:38 原版实测口径）。
        """
        frame = self.capture_frame()
        if frame is None or getattr(frame, "ndim", 0) < 3:
            return []
        height, width = frame.shape[:2]
        if not height or not width:
            return []
        x1, y1, x2, y2 = DOT_AREA
        roi = frame[int(y1 * height):int(y2 * height), int(x1 * width):int(x2 * width)]
        if roi.size == 0:
            return []
        blue = roi[:, :, 0].astype("int16")
        green = roi[:, :, 1].astype("int16")
        red = roi[:, :, 2].astype("int16")
        mask = ((blue >= 140) & (green >= 130) & (red <= 120)
                & ((blue - red) >= 60) & ((green - red) >= 50))
        rows, cols = np.nonzero(mask)
        if rows.size < 20:
            return []
        order = np.argsort(rows, kind="stable")
        rows = rows[order]
        cols = cols[order]
        dots = []
        start = 0
        for index in range(1, rows.size + 1):
            if index == rows.size or rows[index] - rows[index - 1] > 12:
                chunk_rows = rows[start:index]
                chunk_cols = cols[start:index]
                start = index
                if chunk_rows.size < 20:
                    continue
                # 蓝点是圆点：太细太长的（UI 边框、细竖线）一律不算，否则一屏会读出好几个假蓝点。
                height_px = int(chunk_rows.max() - chunk_rows.min()) + 1
                width_px = int(chunk_cols.max() - chunk_cols.min()) + 1
                if height_px < 8 or width_px < 6 or width_px > height_px * 4:
                    continue
                center = (int(chunk_rows.min()) + int(chunk_rows.max())) / 2.0
                dots.append((int(y1 * height) + center) / float(height))
        return dots

    def pick_claim_targets(self, dots, rows):
        """把蓝点配到行名上：落点优先用行名中心，配不上就按偏移从蓝点推。

        有蓝点就只点蓝点那几个位置——蓝点才是「这张票现在可领」的唯一凭据；
        把没配对的行名也排进来会让一屏点满（2026-12-07 23:36 真机：只有 1 个蓝点，
        却把 3 个票位全点了一遍）。一个蓝点都读不到时，才退回全部行名兜底。
        """
        if not dots:
            return list(rows)
        targets = []
        used = set()
        for dot_y in dots:
            best = None
            for index, (_name, row_y) in enumerate(rows):
                if index in used:
                    continue
                if best is None or abs(row_y - dot_y) < abs(rows[best][1] - dot_y):
                    best = index
            if best is not None and abs(rows[best][1] - dot_y) <= DOT_ROW_TOL:
                used.add(best)
                targets.append((rows[best][0], rows[best][1]))
            else:
                targets.append((f"蓝点 y={dot_y:.3f}", dot_y + DOT_TO_BUTTON_DY))
        return targets

    def on_pig_page(self) -> bool:
        """鸿运金猪页：全屏读到「砸一下」就算在这一页（用户口径，20:38）。

        标题与「砸一下」都是艺术字，OCR 认不全，所以再留三路常规字体兜底：
        右侧任务行、「剩余时间」、「砸开金猪」。不要用「右半屏有多少条文字」这类弱判据
        —— 活动页右半屏也有文字，会把「还没进活动页」当成「已在金猪页」直接开领票。
        """
        if self.find_text("砸一下", area=(0.4000, 0.6500, 0.5000, 0.7500), crop=True) is not None:
            return True
        if self.ticket_rows():
            return True
        if self.find_text("剩余时间", area=PIG_HEAD_AREA, crop=True) is not None:
            return True
        return self.find_text("砸开金猪", area=PIG_SLOGAN_AREA, crop=True) is not None

    def pig_page_visible(self) -> bool:
        return self.on_pig_page()

    # ---------------- 走进鸿运金猪 ----------------

    def open_pig_page(self) -> None:
        if self.on_pig_page():
            self.log_info("已经在鸿运金猪页")
            return
        if not self.main_activity_gone():
            self.click_activity_entry()
        if not self.main_activity_gone():
            self.dump_texts("点「活动」后主城入口仍在，当前屏幕文本")
            raise CannotFindException("点「活动」后没进活动页")
        self.scroll_to_pig()
        self.click_pig_tag()
        if not self.wait_found(self.on_pig_page, time_out=PIG_WAIT):
            self.dump_texts("点「鸿运金猪」后没进活动页，当前屏幕文本")
            raise CannotFindException("点「鸿运金猪」后没进鸿运金猪页")

    def click_activity_entry(self) -> None:
        """入口不赌一个落点：图标固定点 → 文字框中心 → 文字上方图标位，依次试。"""
        candidates = [("图标固定点", MAIN_ACTIVITY_POINT)]
        box = self.find_text("活动", area=MAIN_ACTIVITY_AREA, crop=True)
        if box is not None:
            cx, cy = self._rel_center(box)
            candidates.append(("文字框中心", (cx, cy)))
            candidates.append(("文字上方图标位", (cx, max(0.05, cy - ACTIVITY_ICON_DY))))
        for label, (px, py) in candidates:
            self.tap_real(px, py, after_sleep=0, name=f"主城活动({label})")
            if self.wait_found(self.main_activity_gone, time_out=ACTIVITY_OPEN_WAIT):
                self.log_info(f"点「活动」({label}) 后进了活动页")
                names = self.text_names(area=ACTIVITY_LIST_AREA, name="读活动列表", crop=True)
                if not names:
                    # 判据只证明主城入口不在了；左列一个字没读到时留一条痕，滑不动时好归因
                    self.log_warning("活动页左列没读到任何文字，按已进入处理（下一步滑动会兜底）")
                else:
                    self.log_info(f"活动列表首屏：{names}")
                return
            self.log_warning(f"点「活动」({label}) 后主城入口还在，换下一个落点")
        self.dump_texts("点「活动」三个落点都没进活动页，当前屏幕文本")
        raise CannotFindException("点「活动」后没进活动页")

    def list_signature(self):
        """左列区域的缩略灰度签名：判「这一拖到底动没动」。

        OCR 文本不能用来判滚动——同一行识别成「原质突／原质突破」或噪声
        「557」就会让文本签名变化，空拖也会被当成「列表动了」（2026-12-07
        22:34 的日志连中 9 次）。图像签名只认像素真的挪了。
        """
        frame = self.capture_frame()
        if frame is None or getattr(frame, "size", 0) == 0:
            return None
        height, width = frame.shape[:2]
        left = int(ACTIVITY_LIST_AREA[0] * width)
        top = int(ACTIVITY_LIST_AREA[1] * height)
        right = int(ACTIVITY_LIST_AREA[2] * width)
        bottom = int(ACTIVITY_LIST_AREA[3] * height)
        crop = frame[top:bottom, left:right]
        if crop.size == 0:
            return None
        gray = crop if crop.ndim == 2 else np.dot(crop[..., :3], [0.114, 0.587, 0.299])
        rows, cols = gray.shape
        thumb = gray[:: max(1, rows // 64), :: max(1, cols // 24)][:64, :24]
        return thumb.astype(np.int16)

    @staticmethod
    def list_diff(before, after) -> float:
        """两帧左列缩略图的平均灰度差（像素值 0–255 尺度）；取不到给 0。"""
        if before is None or after is None:
            return 0.0
        if before.shape != after.shape:
            return 255.0
        return float(np.abs(before - after).mean())

    @staticmethod
    def list_moved(before, after, threshold: float = 2.0) -> bool:
        """平均灰度差超过阈值，才算列表真的动了。"""
        return PigTask.list_diff(before, after) > threshold

    def current_scroll_method(self) -> str:
        """配置项里选的手法；值不认识就退回第一档。"""
        try:
            label = str(self.config.get(CONF_SCROLL, "") or "").strip()
        except Exception:
            label = ""
        return SCROLL_LABEL_TO_METHOD.get(label, SCROLL_METHODS[0])

    def scroll_methods(self) -> list[str]:
        """用户选的手法排第一，其余按固定阶梯兜底。"""
        first = self.current_scroll_method()
        return [first] + [item for item in SCROLL_METHODS if item != first]

    def drag_list_once(self, method: str = "real") -> str:
        """把活动标签列表往上拖一次，返回 'moved' / 'same' / 'empty'。

        手法阶梯与原版一致：
        - real：``common.drag_real`` 真实鼠标按住 + SendInput 分步位移（原版真机全靠它）
        - post：``common.post_swipe`` 的窗口消息通路（本项目实测只滑一小段）
        - drag：``drag_client`` 真拖（只挪系统光标、中途不发位移，作兜底）
        - wheel：前台真实滚轮
        - burst：同 real，但按住不分段手，每走一小段顿一下（累计位移）
        - hold：同 real，但按下后先停 ``HOLD_BEFORE`` 秒再走（先进拖拽态）
        - slow：同 real，但 200 步、每步 2–3 px、全程约 3.2 s（每帧都有位移）
        - abs：``common.drag_abs`` 绝对坐标注入（``MOUSEEVENTF_MOVE|ABSOLUTE``）
        """
        before = self.list_signature()
        if method == "real":
            if not self._bring_game_to_foreground():
                self.log_warning("真实拖拽要前台：这几下可能落到别的窗口上")
            self.drag_real(LIST_DRAG_X, LIST_DRAG_Y_BOTTOM,
                           LIST_DRAG_X, LIST_DRAG_Y_TOP,
                           duration=LIST_DRAG_DURATION,
                           steps=LIST_DRAG_STEPS)
        elif method == "post":
            if not self.post_swipe(LIST_DRAG_X, LIST_DRAG_Y_BOTTOM,
                                   LIST_DRAG_X, LIST_DRAG_Y_TOP,
                                   duration=LIST_DRAG_DURATION,
                                   steps=LIST_DRAG_STEPS):
                self.log_warning("消息通路这一拖没发出去")
        elif method == "drag":
            width = int(self.width or 1)
            height = int(self.height or 1)
            self.drag_client((int(LIST_DRAG_X * width), int(LIST_DRAG_Y_BOTTOM * height)),
                             (int(LIST_DRAG_X * width), int(LIST_DRAG_Y_TOP * height)),
                             duration=LIST_DRAG_DURATION)
        elif method == "burst":
            if not self._bring_game_to_foreground():
                self.log_warning("连拖要前台：这几下可能落到别的窗口上")
            self.drag_real(LIST_DRAG_X, LIST_DRAG_Y_BOTTOM,
                           LIST_DRAG_X, LIST_DRAG_Y_TOP,
                           duration=LIST_DRAG_DURATION,
                           steps=LIST_DRAG_STEPS,
                           segments=BURST_SEGMENTS,
                           segment_pause=BURST_PAUSE)
        elif method == "hold":
            if not self._bring_game_to_foreground():
                self.log_warning("长按后拖要前台：这几下可能落到别的窗口上")
            self.drag_real(LIST_DRAG_X, LIST_DRAG_Y_BOTTOM,
                           LIST_DRAG_X, LIST_DRAG_Y_TOP,
                           duration=LIST_DRAG_DURATION,
                           steps=LIST_DRAG_STEPS,
                           hold_before=HOLD_BEFORE)
        elif method == "slow":
            if not self._bring_game_to_foreground():
                self.log_warning("慢速细拖要前台：这几下可能落到别的窗口上")
            self.drag_real(LIST_DRAG_X, LIST_DRAG_Y_BOTTOM,
                           LIST_DRAG_X, LIST_DRAG_Y_TOP,
                           duration=SLOW_STEPS * SLOW_GAP,
                           steps=SLOW_STEPS,
                           gap=SLOW_GAP,
                           hold_before=0.2)
        elif method == "abs":
            if not self._bring_game_to_foreground():
                self.log_warning("绝对注入要前台：这几下可能落到别的窗口上")
            self.drag_abs(LIST_DRAG_X, LIST_DRAG_Y_BOTTOM,
                          LIST_DRAG_X, LIST_DRAG_Y_TOP,
                          duration=LIST_DRAG_DURATION,
                          steps=ABS_STEPS)
        else:
            if not self._bring_game_to_foreground():
                self.log_warning("前台滚轮要前台：这几格可能滚到别的窗口上")
            self.wheel_client_real(SCROLL_POINT, SCROLL_NOTCHES, interval=0.08)
        self.sleep(SCROLL_SETTLE)
        after = self.list_signature()
        if before is None or after is None:
            return "empty"
        diff = self.list_diff(before, after)
        if not self.list_moved(before, after):
            self.log_info(f"{method} 拖完左列图像没变（差值 {diff:.1f}）：这一手没让列表动")
            return "same"
        self.log_info(f"{method} 拖完左列图像变了（差值 {diff:.1f}）：列表动了")
        return "moved"

    def scroll_to_pig(self):
        """一直往下滑左侧标签列表，直到读到「鸿运金猪」；不设滑动次数上限。"""
        box = self.find_text(PIG_TAG, area=ACTIVITY_LIST_AREA, crop=True)
        if box is not None:
            self.log_info("活动列表里已经能看到「鸿运金猪」，不用滑")
            return box
        methods = self.scroll_methods()
        method = methods[0]
        self.log_info(f"左列滑动首选手法「{method}」（配置项「{CONF_SCROLL}」）；不动再按 "
                      f"{' → '.join(methods)} 兜底")
        same = 0
        empty = 0
        rounds = 0
        while not self._stopped():
            rounds += 1
            state = self.drag_list_once(method)
            box = self.find_text(PIG_TAG, area=ACTIVITY_LIST_AREA, crop=True)
            if box is not None:
                self.log_info(f"第 {rounds} 次滑动（{method}）后看到「鸿运金猪」")
                return box
            if state == "empty":
                empty += 1
                self.log_warning(f"第 {rounds} 次滑动后左列读空（{empty}/{EMPTY_ROUNDS}）")
                if empty >= EMPTY_ROUNDS:
                    self.dump_texts(f"滑了 {rounds} 次，左列一直读不出字")
                    raise CannotFindException("活动列表读不出来，认不出页面")
            else:
                empty = 0
                same = same + 1 if state != "moved" else 0
            if same >= STUCK_ROUNDS:
                if len(methods) > 1:
                    methods.pop(0)
                    method = methods[0]
                    same = 0
                    self.log_info(f"列表图像没变化，换手法「{method}」再试")
                else:
                    self.dump_texts(f"滑了 {rounds} 次（三种手法都试过）也没看到「鸿运金猪」")
                    raise CannotFindException("活动列表滑到底也没找到「鸿运金猪」")
            if rounds % 3 == 0:
                self.log_info(f"已滑动 {rounds} 次（{method}），左列当前文本："
                              f"{self.text_names(area=ACTIVITY_LIST_AREA, name='读左列', crop=True)}")
        raise TaskDisabledException("用户停止")

    def settled_tag_y(self):
        """等「鸿运金猪」标签停稳再取 y：连读两次同一个 y 才算停稳。"""
        last = None
        for _ in range(4):
            box = self.find_text(PIG_TAG, area=ACTIVITY_LIST_AREA, crop=True)
            if box is None:
                self.sleep(0.4)
                continue
            _, cy = self._rel_center(box)
            if last is not None and abs(cy - last) < 0.004:
                return cy
            last = cy
            self.sleep(0.3)
        return last

    def click_pig_tag(self) -> None:
        """点左列「鸿运金猪」标签进页；落点按三档换，每档点完先看画面变没变再等判页。"""
        found_y = self.settled_tag_y()
        if found_y is None:
            self.log_info("标签位置一直读不到，按采样坐标兜底点")
            found_y = 0.676
        else:
            self.log_info(f"「鸿运金猪」标签停在 y={found_y:.3f}")
        for attempt in range(1, 4):
            if attempt == 1:
                x, y, spot = PIG_TAG_CLICK_X, found_y, "文字中心"
            elif attempt == 2:
                x, y, spot = PIG_TAG_CLICK_X, found_y + 0.03, "卡片主体"
            else:
                x, y, spot = 0.13, found_y, "卡片缩略图"
            before = self.screen_signature()
            self.tap_real(x, y, after_sleep=0, name=f"鸿运金猪标签（{spot}，第{attempt}次）")
            moved = self.screen_changed(before)
            if moved is False:
                self.log_info(f"点「鸿运金猪」标签（{spot}）后画面没变：这一下没点到东西")
            if self.wait_found(self.on_pig_page, time_out=PIG_WAIT):
                return
            self.log_info(f"点「鸿运金猪」标签（{spot}）后没判出金猪页（画面变化={moved}）")
            self.log_info(f"判页现场：任务行 {[r[0] for r in self.ticket_rows()]}"
                          f"｜右半屏 {self.text_names(area=TICKET_ROW_AREA, crop=True)}")
        raise CannotFindException("点了三次「鸿运金猪」也没进页面")

    def screen_signature(self):
        """整屏缩略灰度签名，用来判「点一下之后画面到底变没变」。"""
        frame = self.capture_frame()
        if frame is None or getattr(frame, "ndim", 0) == 2:
            return None
        try:
            import cv2
        except Exception:
            return None
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
        return cv2.resize(gray, (32, 18), interpolation=cv2.INTER_AREA)

    def screen_changed(self, before, time_out=2.0, poll=0.25, threshold=2.0):
        if before is None:
            return None
        deadline = time.time() + float(time_out)
        while time.time() < deadline:
            self.sleep(poll)
            now = self.screen_signature()
            if now is None:
                return None
            diff = float(np.abs(now.astype("int16") - before.astype("int16")).mean())
            if diff >= threshold:
                self.log_debug(f"画面变了（平均差 {diff:.1f} 级）")
                return True
        return False

    # ---------------- 领票 ----------------

    def claim_tickets(self) -> int:
        """领票：看蓝点，每轮把这一屏带蓝点的全领掉，再回读一遍（原版 20:38 口径）。

        不按行名记 dead —— 弹窗晚出一次就会被记死、那行从此永久跳过，正是漏领的成因。
        """
        claimed = 0
        stuck = 0
        for rounds in range(1, CLAIM_ROUNDS + 1):
            if self._stopped():
                break
            rows = self.ticket_rows()
            dots = self.ticket_dots()
            used_fallback = False
            if not dots:
                # 蓝点变 0 个是「票已领完」的正常状态，不是识别失败：隔一下再读一次，
                # 仍读不到就收手。只有首轮、且任务行都在时，才按行名兜底试 1 个当健康检查。
                self.sleep(0.35)
                self.capture_frame()
                dots = self.ticket_dots()
                if not dots and rows and rounds == 1:
                    used_fallback = True
                    self.log_info(f"首轮读不到蓝点（任务行 {len(rows)} 行都在），按行名兜底试 1 个")
                elif not dots:
                    self.log_info(f"复读一次仍无蓝点（任务行 {len(rows)} 行都在），按票已领完处理")
                    break
            targets = self.pick_claim_targets(dots, rows)
            if used_fallback:
                targets = targets[:1]
            self.log_info(f"第 {rounds} 轮领票：蓝点 {len(dots)} 个、行名 {len(rows)} 行 → "
                          f"{len(targets)} 个落点（{', '.join(name for name, _ in targets)}）")
            claimed_before = claimed
            for name, row_y in targets:
                if self._stopped():
                    break
                y = row_y + TICKET_ROW_DY
                self.tap_fast(TICKET_X, y, after_sleep=READ_DELAY, name=f"领取（「{name}」）")
                if not (self.wait_reward_popup(time_out=CLAIM_REWARD_WAIT)
                        or self.popup_tip_visible()):
                    self.log_info(f"「{name}」点了「领取」没弹奖励弹窗，接着点下一个蓝点")
                    continue
                claimed += 1
                self.log_info(f"领到 1 张福运彩券，本次累计 {claimed}")
                self.tap_fast(TICKET_X, y, after_sleep=READ_DELAY, name="关奖励弹窗")
                self.capture_frame()
            if claimed == claimed_before:
                stuck += 1
                if used_fallback:
                    self.log_info("兜底点了一轮没领到票，按已领完处理")
                    break
                if stuck >= CLAIM_STUCK_ROUNDS:
                    self.log_info(f"连续 {stuck} 轮点蓝点都没领到票，按已领完处理")
                    break
            else:
                stuck = 0
            self.sleep(CLAIM_GAP)
        else:
            self.log_info(f"领票到轮数上限 {CLAIM_ROUNDS}，按已领完处理")
        if self._stopped():
            raise TaskDisabledException("用户停止")
        return claimed

    # ---------------- 砸到底 ----------------

    def smash_until_empty(self) -> int:
        """连点「砸一下」到读出「福运彩券不足」；按钮与弹窗遮罩同一点，一下同时干两件事。"""
        clicks = 0
        rewards = 0
        idle = 0
        while not self._stopped():
            self.tap_fast(*SMASH_POINT, after_sleep=READ_DELAY, name="砸一下")
            clicks += 1
            names = self.band_texts()
            if self.ticket_short(names):
                self.log_info(f"读到「{SHORT_TEXT}」，连点结束（共 {clicks} 次，读到奖励 {rewards} 次）")
                return clicks
            reward = self.reward_popup(names)
            if reward:
                rewards += 1
                idle = 0
            else:
                idle += 1
                self.log_debug(f"第 {clicks} 次点击没读到奖励弹窗（连续 {idle} 次）")
                if idle >= MISS_LIMIT:
                    if self.pig_page_visible():
                        # 仍在金猪页、又连着好几次既没奖励也没提示：票已经用完，
                        # 只是「福运彩券不足」那行没读出来。按用完收手，别一直点下去。
                        self.log_info(f"连点 {clicks} 次，最近 {idle} 次既没奖励也没提示，"
                                      f"按票已用完收手（画面仍在鸿运金猪页）")
                        return clicks
                    self.dump_texts("连点既没奖励弹窗也没提示，当前屏幕文本")
                    raise CannotFindException(
                        f"连点 {clicks} 次都没读到奖励或「{SHORT_TEXT}」，界面可能已不在鸿运金猪页")
            if clicks % 20 == 0:
                self.log_info(f"已连点 {clicks} 次（读到奖励 {rewards} 次），继续")
                if not self.on_pig_page():
                    raise CannotFindException("连点期间已离开鸿运金猪页")
            self.sleep(CLICK_GAP)
        raise TaskDisabledException("用户停止")

    # ---------------- 回主城 ----------------

    def back_to_main(self) -> bool:
        for attempt in range(1, 4):
            if self.is_main():
                self.log_info("已经回到主城")
                return True
            self.tap_real(*BACK_POINT, after_sleep=0, name=f"返回(第{attempt}次)")
            if self.wait_found(self.is_main, time_out=4.0):
                self.log_info("已回到主城")
                return True
        self.log_info("连点返回没回主城，交给 go_to_main_city 兜底")
        return self.go_to_main_city()
