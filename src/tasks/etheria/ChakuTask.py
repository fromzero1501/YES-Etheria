"""助理小恰（伊瑟）：主城底栏「助理小恰」→ 助手面板 → 一键领取 → 退回主城。

照 ok-Etheria `src/tasks/ChakuTask.py` 重写，链路与判据都来自那份脚本
（2026-12-05 21:57 的界面采样，26 帧 + 3 次点击，离线对齐）：

  主城底栏第 4 格「助理小恰」（带红点）→ 面板展开（页签 助理小恰 / 常用副本 / 商店助手）
  → 底部粉色「一键领取」→ 按钮变灰「领取中」+ 右侧逐个飘奖励
  → 左上返回箭头 → 回主城，「助理小恰」红点消失。

判据取舍（同源脚本，不改）：
  - 面板用三句本页独有文案（工坊产出 / 补给中心 / 派遣任务）任一 + 「一键领取」同时命中，
    不用坐标判「我在面板里」——实测这三句只出现在面板页。
  - 底栏入口文案 OCR 会读成「理小恰」（漏首字），匹配用 contains('小恰')，找不到才退坐标。
  - 「有没有可领」只能按色相判：按钮粉 (BGR 102,51,221) 与灰 (100,100,100) 亮度几乎相同
    （120 vs 114），区域里 R−G>60 且 R>150 的像素占比，实测粉 0.926 / 灰 0.000，阈值 0.30。
  - 「点上了」的唯一判据是按钮变灰：点完只等变灰，不等礼包图标变化、不等红点消失。
"""

from __future__ import annotations

import numpy as np

from ok import CannotFindException

from src.tasks.EtheriaOneTimeTask import EtheriaOneTimeTask
from src.tasks.etheria.common import (
    BOTTOM_NAV_STRICT,
    EtheriaTaskMixin,
    normalize_ocr_text,
)

TASK_NAME = "助理小恰"
CONF_BACK_MAIN = "结束后回主城"

# ---------------- 坐标（0–1 相对客户区，按 2026-12-05 采样帧量取） ----------------

# 主城底栏「助理小恰」：OCR 命中优先，这里是兜底落点（底栏 9 格中第 4 格）
# 2026-12-08 用 OCR 实测的入口 (867,820) 对齐：820/851 ≈ 0.963；原来的 0.925（787px）
# 偏高 33px，底栏读不到字而走兜底时必定点空（01:10:40 / 01:19:31 两轮都因此异常结束）。
MAIN_ENTRY_POINT = (0.570, 0.963)
# 面板页签行：左起第一个页签「助理小恰」
PANEL_TAB_AREA = (0.03, 0.14, 0.32, 0.26)
PANEL_TAB_POINT = (0.150, 0.194)
# 「一键领取」按钮（bbox rel 0.0915–0.2690 / 0.7536–0.8086，内缩避开描边与高光）
CLAIM_BTN_AREA = (0.100, 0.760, 0.260, 0.802)
CLAIM_BTN_POINT = (0.180, 0.781)
# 面板左上返回箭头
BACK_BTN = (0.050, 0.046)

# ---------------- 文案 ----------------

# 底栏入口与面板页签都含「小恰」；OCR 会把「助理小恰」读成「理小恰」，只能按后缀匹配
CHAKU_TEXT = "小恰"
# 面板独有文案：任一命中即说明这层面板已经展开
PANEL_HINTS = ("工坊产出", "补给中心", "派遣任务")
# 面板停在别的页签时能认出来的页签名（此时看不到 PANEL_HINTS，但确实已经在面板里）
PANEL_OTHER_TABS = ("常用副本", "商店助手")
PANEL_ANCHOR = "一键领取"

# ---------------- 颜色判据（BGR） ----------------

PINK_DIFF_MIN = 60
PINK_RED_MIN = 150
PINK_RATIO_MIN = 0.30

PANEL_WAIT = 15.0
CLAIM_WAIT = 8.0
# 固定落点点下去之后先等这么久，没进面板才退到「按底栏文字找一次」
ENTRY_FAST_WAIT = 5.0
# 点「返回」之后等主城判据的上限（动画通常 0.4–1.0 s 就结束）
RETURN_WAIT = 3.0


class ChakuTask(EtheriaTaskMixin, EtheriaOneTimeTask):
    takeover = True          # 玩家一动鼠标/键盘就停本轮
    failure_retry = 1        # 领奖类幂等
    frozen_retry = True      # 冻死重来只是重新点一遍，不会重复消耗

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = TASK_NAME
        self.description = "主城底栏「助理小恰」→ 一键领取助手面板里所有可领礼包，领完退回主城"
        self.group_name = "伊瑟日常"
        self.default_config.update({CONF_BACK_MAIN: True})
        self.config_description.update({
            CONF_BACK_MAIN: "领完点返回退回主城；关掉则停在助手面板",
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
        if not self.go_to_main_city():
            raise CannotFindException("没能回到主城")
        self.open_panel()
        claimed = self.claim()
        if self.config.get(CONF_BACK_MAIN, True):
            self.exit_to_main()
        if claimed:
            self.log_info("助理小恰任务结束：已点一键领取，按钮已变灰")
        else:
            self.log_info("助理小恰任务结束：没有确认领取成功（按钮一直是灰的，或点了没变灰）")
        return True

    # ---------------- 面板 ----------------

    def panel_open(self, frame=None) -> bool:
        """面板：本页独有文案任一 + 「一键领取」，同一帧判（省一次抓帧）。"""
        names = self.text_names(frame=frame, name="判助手面板")
        if not any(normalize_ocr_text(hint) in name for hint in PANEL_HINTS for name in names):
            return False
        return any(normalize_ocr_text(PANEL_ANCHOR) in name for name in names)

    def open_panel(self) -> bool:
        """从主城进助手面板；已经在面板里就直接返回。"""
        if self.panel_open():
            return True
        # do_run 已经回主城并复核过，这里不再判一次（省一次整帧 OCR）。

        self.pause_beat()
        # 底栏位置是固定的：先按实测落点点一下（不读屏），没开面板才退到按文字找。
        # 这样开跑时少一次整帧 OCR；文字兜底链原样保留在下面。
        self.click_rel(*MAIN_ENTRY_POINT, after_sleep=0, name="助理小恰(固定落点)")
        if not self.wait_found(self.panel_open, time_out=ENTRY_FAST_WAIT):
            self.log_info("固定落点没打开助手面板，改按底栏文字找「小恰」再点一次")
            if self.click_text(CHAKU_TEXT, area=BOTTOM_NAV_STRICT, after_sleep=0,
                               name="助理小恰", beat=False):
                self.wait_found(self.panel_open, time_out=PANEL_WAIT - ENTRY_FAST_WAIT)

        if not self.panel_open():
            # 面板可能已经打开、只是停在「常用副本 / 商店助手」页签上：
            # 那样既看不到 PANEL_HINTS，也没有「一键领取」，不能当成「没进面板」。
            if self.has_text("常用副本", area=(0.0300, 0.1400, 0.3200, 0.2600), crop=True):
                self.log_info("面板停在别的页签上，切回「助理小恰」页签")
                self.align_tab()
                if self.wait_found(self.panel_open, time_out=PANEL_WAIT):
                    return True
            self.dump_texts("没打开助手面板，当前屏幕文本")
            raise CannotFindException("点底栏「助理小恰」后没出现助手面板")

        # panel_open 已经证明停在「助理小恰」页签上（另外两页没有 PANEL_HINTS），
        # 不再多点一次页签：那是一次 OCR + 一次点击。
        return True

    def align_tab(self) -> bool:
        """面板可能停在上次的页签上：点一次「助理小恰」页签（已选中时点也无副作用）。"""
        if self.click_text(CHAKU_TEXT, area=PANEL_TAB_AREA, after_sleep=0,
                           name="助理小恰页签"):
            return True
        self.log_info("页签行没读到「小恰」，用兜底坐标点页签")
        self.pause_beat()
        return self.click_rel(*PANEL_TAB_POINT, after_sleep=0, name="助理小恰页签(坐标)")

    # ---------------- 领取 ----------------

    def claim(self) -> bool:
        ratio = self.claim_pink_ratio()
        if ratio is None:
            self.log_warning("取不到彩色帧，判不了按钮颜色，按「没有可领取」处理")
            return False
        self.log_info(f"一键领取按钮粉色占比 {ratio:.2f}（阈值 {PINK_RATIO_MIN}）")
        if ratio < PINK_RATIO_MIN:
            # 「今天没有可领」不是「这个任务坏了」：记成跳过，别记成失败
            self.done_already("按钮是灰的：今天没有可领取的奖励")
            return False

        self.pause_beat()
        # 主路径：先把游戏提到前台，再按原来的方式发 PostMessage 点击。
        # 2026-12-08 01:26 探针实测：同一条后台点击序列，窗口在后台时 8 秒纹丝不动，
        # 提到前台后一次点通（粉色 0.92 → 0）。底栏入口、页签那类导航控件不受影响，
        # 所以现场看起来是「入口点得开、一键领取点不动」。
        if self.ensure_foreground():
            self.log_info("已把游戏提到前台，再点一键领取")
        box = self.find_text(PANEL_ANCHOR, area=CLAIM_BTN_AREA, crop=True)
        if box is not None:
            self.click(box, after_sleep=0, name="一键领取")
        else:
            self.click_rel(*CLAIM_BTN_POINT, after_sleep=0, name="一键领取(坐标)")

        if not self.wait_found(self.claim_button_grey, time_out=CLAIM_WAIT):
            # 最后一手：真实鼠标补点。本机 SetCursorPos/mouse_event 在受限环境里会静默
            # 失效，所以只当兜底，不当主路径；点不中也只是多花一次等待。
            self.log_info("一键领取点了没变灰，改用真实鼠标补点一次")
            self.tap_real(*CLAIM_BTN_POINT, after_sleep=0, name="一键领取(真鼠标)")
            if not self.wait_found(self.claim_button_grey, time_out=CLAIM_WAIT):
                self.log_warning(
                    f"点了一键领取，提前台点击与真鼠标补点共 {CLAIM_WAIT * 2:.0f} 秒，"
                    "按钮都没变灰")
                self.dump_texts("一键领取点了没反应，当前屏幕文本")
                return False
        self.log_info("按钮已变灰：领取成功")
        return True

    def claim_button_grey(self) -> bool:
        ratio = self.claim_pink_ratio()
        return ratio is not None and ratio < PINK_RATIO_MIN

    def claim_pink_ratio(self) -> float | None:
        """按钮区域里「粉」的像素占比；取不到彩色帧返回 None。"""
        frame = self.capture_frame()
        if frame is None or getattr(frame, "size", 0) == 0 or getattr(frame, "ndim", 0) == 2:
            return None
        height, width = frame.shape[:2]
        x1, y1, x2, y2 = CLAIM_BTN_AREA
        patch = frame[int(y1 * height):int(y2 * height), int(x1 * width):int(x2 * width)]
        if patch.size == 0:
            return None
        bgr = patch.astype(np.int16)
        green = bgr[:, :, 1]
        red = bgr[:, :, 2]
        pink = (red - green > PINK_DIFF_MIN) & (red > PINK_RED_MIN)
        return float(pink.sum()) / float(pink.size)

    # ---------------- 收尾 ----------------

    def exit_to_main(self) -> bool:
        """点左上返回；四次没回到主城就交给全局兜底。"""
        for _ in range(4):
            if self.is_main():
                return True
            self.pause_beat(0.6)
            self.click_rel(*BACK_BTN, after_sleep=0, name="返回")
            # 返回动画结束就立刻走，动画慢也不会误判成「没回到主城」
            if self.wait_found(self.is_main, time_out=RETURN_WAIT):
                return True
        if not self.is_main():
            self.log_info("点返回没回到主城，改用 go_to_main 兜底")
            return self.go_to_main_city()
        return True
