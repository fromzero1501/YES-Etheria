"""领取邮件（伊瑟）：主城右上菜单 → 邮件格右上角有蓝点才进 → 全部领取 → 关奖励弹窗 → 回主城。

照 ok-Etheria `src/tasks/MailTask.py` 的脚本重写，链路与判据都来自那份脚本
（2026-12-07 00:10:17–00:10:28 的界面采样，1412×794）：

  主城右上菜单按钮 → 右侧菜单第 4 行第 4 格「邮件」（格右上角青点）
  → 邮件页（左列表 / 右详情，底部「删除已读」「全部领取」）
  → 点「全部领取」→ 约 1.4 s 后弹「获得物品」全屏遮罩
  → 点「点击空白处继续」关掉 → 列表全变「兑换成功」
  → 左上返回回主城 → 点主城空白关菜单

判据取舍（同脚本，不改）：
  - 入口闸门：菜单「邮件」格右上角那颗青点。紧框 (0.908, 0.498, 0.938, 0.540)
    的青色占比：有蓝点 0.134 / 领完 0.000 / 主城 0.000，取 0.03 留噪点余量。
    没有蓝点就整单不执行，直接退回主城。
  - 青点只能在菜单完全不透明之后测：菜单淡入的动画帧会把「有」判成「没有」，
    所以先等菜单文本命中，再多等 0.3 s 才抓帧。
  - 「全部领取」领完仍亮红色、不变灰，也不能用「页面里还有没有『全部领取』」判断
    ——奖励弹窗是半透明遮罩，底下这行字照样读得到。唯一有效信号是「点完有没有
    弹『获得物品』」。一次没弹不算没得领，连续两次才收工；MAX_CLAIM 只是卡死出口。
  - 节奏：采样 6 次点击相邻间隔 P25 = 1.663 s，动作前留 1.2 s；点击后的
    after_sleep 只留 0.15 s 的鼠标落点余量，后续一律交给判据轮询（越快发现
    判据成立就越快进下一步，判据本身一个都不变）。
  - 开 crop_reads：判据只裁底部按钮条（MAIL_BOTTOM_AREA，占全幅 4.8%）再 OCR。
    2026-12-08 用原尺寸 1513×851 帧量过，「删除已读」完整框 (0.085, 0.886)-(0.141, 0.926)、
    「全部领取」(0.241, 0.888)-(0.301, 0.926)，窄区把两个框整颗都包住，全帧与裁剪
    读出的词完全一致。注意别拿 problem_report 里 480×270 的分块缩略图当整页帧量，
    那种图 OCR 本身就会读错（「删除已读」被读成「删踪已读」）。
"""

from __future__ import annotations

import numpy as np

from ok import CannotFindException

from src.tasks.EtheriaOneTimeTask import EtheriaOneTimeTask
from src.tasks.etheria.common import MENU_BTN, MENU_CLOSE_POINT, EtheriaTaskMixin

TASK_NAME = "领取邮件"
CONF_BACK_MAIN = "结束后回主城"

# ---------------- 坐标（0–1 相对客户区，按 1412×794 采样量取） ----------------

# 右侧菜单区域：找「邮件」格子文本用
MENU_AREA = (0.56, 0.15, 1.0, 0.75)
# 「邮件」格中心（OCR 文本 [0.8846, 0.5793, 0.9086, 0.6083]，采样点击点 0.8924, 0.563）
MAIL_CELL_POINT = (0.8924, 0.563)
# 蓝点检测框：只覆盖「邮件」格右上角，避开上一行「通行证」格与右侧面板边缘
MAIL_BLUE_AREA = (0.908, 0.498, 0.938, 0.540)
# 邮件页左上返回（采样点 0.0751, 0.0529）
BACK_BTN = (0.075, 0.053)

# 邮件页底部「全部领取」：文本 [0.2387, 0.8866, 0.3031, 0.9307]，采样点 0.2797, 0.9106
CLAIM_AREA = (0.10, 0.84, 0.46, 0.97)
CLAIM_BTN_POINT = (0.271, 0.909)
# 奖励弹窗「点击空白处继续」：[0.4455, 0.8275, 0.5545, 0.8678]
POPUP_TIP_AREA = (0.38, 0.79, 0.62, 0.90)
POPUP_DISMISS_POINT = (0.500, 0.900)

# ---------------- 文案 ----------------

MAIL_TEXT = "邮件"
# 菜单独有格子文案：任一再命中才说明这层菜单确实铺开了（邮件页里没有这几句）
MENU_ONLY_HINTS = ("成就", "图鉴", "通行证")
# 邮件页独有文案
MAIL_PAGE_HINTS = ("全部领取", "删除已读")
# 底部按钮条的完整框并集（两个按钮框 x 0.085-0.301、y 0.886-0.926）再加余量
MAIL_BOTTOM_AREA = (0.03, 0.84, 0.40, 0.97)
CLAIM_ANCHOR = "全部领取"
POPUP_TIP = "点击空白处继续"
POPUP_HINTS = ("获得物品", POPUP_TIP)

# ---------------- 颜色判据（BGR） ----------------

CYAN_BLUE_MIN = 150
CYAN_GREEN_MIN = 120
CYAN_RED_MAX = 110
CYAN_DIFF_MIN = 80
MAIL_BLUE_MIN = 0.03

# ---------------- 节奏与出口 ----------------

MENU_SETTLE = 0.3
MENU_WAIT = 6.0
PAGE_WAIT = 8.0
POPUP_WAIT = 5.0
POPUP_GONE_WAIT = 3.0
MAX_CLAIM = 6


class MailTask(EtheriaTaskMixin, EtheriaOneTimeTask):
    takeover = True
    failure_retry = 1
    frozen_retry = True
    # 带 area 的判据先裁小图再 OCR（整帧 OCR 是这条链路上最大的单项耗时）
    crop_reads = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = TASK_NAME
        self.description = ("主城右上菜单 → 邮件（格子右上角有蓝点才进）→ 全部领取、"
                            "关掉「获得物品」→ 回主城")
        self.group_name = "伊瑟日常"
        self.default_config.update({CONF_BACK_MAIN: True})
        self.config_description.update({CONF_BACK_MAIN: "领完点返回退回主城；关掉则停在邮件页"})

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
        if self.menu_visible():
            self.log_info("进入时侧边菜单已展开，先关掉")
            self.pause_beat()
            self.click_rel(*MENU_CLOSE_POINT, after_sleep=0, name="关菜单")
            self.sleep(0.2)
        if not self.go_to_main_city():
            raise CannotFindException("没能回到主城")
        if not self.open_menu():
            raise CannotFindException("没能打开主城右上角菜单")

        # 蓝点判据依赖菜单完全不透明（淡入帧会把「有」判成「没有」）
        self.sleep(MENU_SETTLE)
        if not self.menu_open():
            self.log_warning("菜单格子文案没读全，蓝点判据可能落在淡入帧上（继续测，日志留证）")
        if not self.blue_dot_present():
            self.log_info("邮件格右上角没有蓝点：本次不执行领取")
            self.exit_to_main()
            return True

        if not self.enter_mail():
            raise CannotFindException("点了「邮件」没进邮件页")

        claimed = self.claim_loop()

        if self.config.get(CONF_BACK_MAIN, True):
            if self.popup_open():
                self.log_warning("收尾时奖励弹窗还在，再关一次")
                self.dismiss_popup()
            self.exit_to_main()
        self.log_info(f"邮件任务结束：领到 {claimed} 次奖励")
        return True

    # ---------------- 菜单与蓝点 ----------------

    def open_menu(self) -> bool:
        if self.menu_visible():
            return True
        self.pause_beat()
        self.click_rel(*MENU_BTN, after_sleep=0, name="右上菜单")
        if self.wait_found(self.menu_visible, time_out=MENU_WAIT):
            return True
        # 上一轮可能本来开着、被这一下关掉了：再点一次
        self.log_info("菜单没展开，再点一次右上菜单按钮")
        self.pause_beat()
        self.click_rel(*MENU_BTN, after_sleep=0, name="右上菜单(重试)")
        if self.wait_found(self.menu_visible, time_out=MENU_WAIT):
            return True
        self.dump_texts("菜单没展开，当前屏幕文本")
        return False

    def blue_dot_present(self) -> bool:
        ratio = self.blue_ratio()
        if ratio is None:
            self.log_warning("取不到彩色帧，判不了蓝点，按「没有蓝点」处理")
            return False
        self.log_info(f"邮件格右上角青色占比 {ratio:.3f}（阈值 {MAIL_BLUE_MIN}）")
        return ratio >= MAIL_BLUE_MIN

    def blue_ratio(self):
        frame = self.capture_frame()
        if frame is None or getattr(frame, "size", 0) == 0 or frame.ndim == 2:
            return None
        height, width = frame.shape[:2]
        x1, y1, x2, y2 = MAIL_BLUE_AREA
        patch = frame[int(y1 * height):int(y2 * height), int(x1 * width):int(x2 * width)]
        if patch.size == 0:
            return None
        bgr = patch.astype(np.int16)
        blue, green, red = bgr[:, :, 0], bgr[:, :, 1], bgr[:, :, 2]
        cyan = ((blue > CYAN_BLUE_MIN) & (green > CYAN_GREEN_MIN)
                & (red < CYAN_RED_MAX) & (blue - red > CYAN_DIFF_MIN))
        return float(cyan.sum()) / float(cyan.size)

    # ---------------- 邮件页 ----------------

    def mail_page_open(self) -> bool:
        return self.has_text("删除已读", area=MAIL_BOTTOM_AREA)

    def enter_mail(self) -> bool:
        if self.mail_page_open():
            return True
        self.pause_beat()
        if not self.click_text(MAIL_TEXT, area=MENU_AREA, after_sleep=0,
                               name="邮件", beat=False):
            self.log_info("菜单里没读到「邮件」，用兜底坐标")
            self.click_rel(*MAIL_CELL_POINT, after_sleep=0, name="邮件(坐标)")
        if self.wait_found(self.mail_page_open, time_out=PAGE_WAIT):
            return True
        self.dump_texts("没进邮件页，当前屏幕文本")
        return False

    # ---------------- 领取 ----------------

    def claim_loop(self) -> int:
        claimed = 0
        quiet = 0
        for _ in range(MAX_CLAIM):
            if not self.mail_page_open():
                self.log_warning("已经不在邮件页，停止领取")
                break
            self.pause_beat()
            self.click_claim()
            if self.wait_found(self.popup_open, time_out=POPUP_WAIT):
                if not self.dismiss_popup():
                    self.log_warning("奖励弹窗没关掉，停止领取，避免叠着点")
                    break
                claimed += 1
                quiet = 0
                continue
            quiet += 1
            self.log_info(f"点了「全部领取」没弹奖励（第 {quiet} 次）")
            if quiet >= 2:
                break
        if claimed:
            self.log_info(f"邮件：领到 {claimed} 次奖励")
        else:
            self.log_info("邮件：没有弹任何奖励，判没得领")
        return claimed

    def click_claim(self) -> None:
        if not self.click_text(CLAIM_ANCHOR, area=CLAIM_AREA, after_sleep=0,
                               name="全部领取", beat=False):
            self.click_rel(*CLAIM_BTN_POINT, after_sleep=0, name="全部领取(坐标)")

    def popup_open(self) -> bool:
        return self.has_text("获得物品", area=(0.4453, 0.1457, 0.5514, 0.2221), crop=True)

    def dismiss_popup(self) -> bool:
        box = self.find_text(POPUP_TIP, area=POPUP_TIP_AREA)
        if box is not None:
            press = lambda: self.click(box, after_sleep=0, name="关奖励弹窗")
        else:
            press = lambda: self.click(*POPUP_DISMISS_POINT, after_sleep=0,
                                       name="关奖励弹窗(兜底)")
        outcome = self.press_and_confirm(
            "关奖励弹窗", press, lambda: not self.popup_open(),
            timeout=POPUP_GONE_WAIT, retries=1, poll=0.25,
            still_before=lambda: self.popup_open(),
        )
        return bool(getattr(outcome, "confirmed", False))
