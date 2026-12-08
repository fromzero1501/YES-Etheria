"""通行证（伊瑟）：主城右上菜单 →【先看蓝点】→ 同行纪事 / 同行赠礼 一键领取。

照 ok-Etheria `src/tasks/PassTask.py` 重写（2026-12-05 22:02 采样，61 帧 + 12 次点击）：

  主城右上菜单按钮 → 菜单第 3 行第 4 格「通行证」（格右上角带青点）→ 通行证页
  → 「同行纪事」页签（本期任务，右侧粉色「领取」）→ 一键领取 ×N
  → 「同行赠礼」页签（10–20 级奖励条）→ 一键领取 ×N → 左上返回 → 关菜单回主城。

判据取舍（同源脚本）：
  - 执行前闸门是用户口径：「通行证」格右上角的蓝点必须在，没有就整单不执行。
    紧凑框青色占比 菜单展开 0.172 / 主城 0.000，阈值 0.03。
    主城右上菜单按钮自己上方那颗菱形是按钮装饰，不作判据。
  - 青点只能在菜单完全不透明之后测：淡入帧同框占比 0.000，会把「有」判成「没有」，
    所以先等菜单文本命中，再多等 0.3 秒才抓帧。
  - 通行证页的一键领取领完不变灰（一直亮金色），不能用助理小恰那套变色判据；
    这里用「右列还有没有整词『领取』」+「点完有没有弹『获得物品』」两条。
  - 两页的一键领取按钮同位置（rel 0.879, 0.818）：文本定位优先、坐标兜底。
"""

from __future__ import annotations

from ok import CannotFindException

from src.tasks.EtheriaOneTimeTask import EtheriaOneTimeTask
from src.tasks.etheria.common import (
    MENU_BTN,
    MENU_CLOSE_POINT,
    MENU_HINTS,
    RIGHT_BOTTOM,
    EtheriaTaskMixin,
    normalize_ocr_text,
)

TASK_NAME = "通行证"
CONF_BACK_MAIN = "结束后回主城"
CONF_MAX_CLAIM = "每页最多点几次一键领取"

# ---------------- 坐标（0–1 相对客户区，按 2026-12-05 采样帧量取） ----------------

# 菜单右侧区域：找「通行证」格子文本用
MENU_AREA = (0.56, 0.15, 1.0, 0.75)
# 「通行证」格子中心（文本在格子下部，这里取格子中部偏上）
PASS_CELL_POINT = (0.892, 0.455)
# 蓝点检测框：只覆盖通行证格右上角，避开上一行「挑战」格与右侧边缘
PASS_BLUE_AREA = (0.908, 0.385, 0.936, 0.422)

# 页签行（y≈0.269），左「同行赠礼」、右「同行纪事」
PASS_TAB_AREA = (0.02, 0.19, 0.98, 0.32)
TAB_ZENGLI_POINT = (0.507, 0.269)
TAB_JISHI_POINT = (0.805, 0.269)

# 一键领取按钮（纪事页 / 赠礼页同位置）
CLAIM_BTN_POINT = (0.879, 0.818)
# 「一键领取」文本框实测 (0.8616,0.8123)-(0.9086,0.8472)（采样 pass_page 1510x831），两侧外扩
CLAIM_BTN_AREA = (0.8400, 0.8000, 0.9400, 0.8600)
# 纪事页右侧「领取 / 未完成」那一列：只在这一列找整词「领取」
CLAIM_COL = (0.68, 0.28, 0.96, 0.74)
# 关奖励弹窗的落点：页面底部正中，两页都是空白
POPUP_DISMISS_POINT = (0.500, 0.900)
# 通行证页左上返回
BACK_BTN = (0.081, 0.053)

# ---------------- 文案 ----------------

PASS_TEXT = "通行证"
# 通行证页独有文案（OCR 稳定 1.00，其余页面为 0 次）
PASS_PAGE_HINTS = ("解锁尊享",)
# 按钮印的是「一键领取」，但 OCR 常把首字漏掉读成「键领取」，故判据取后半段
PASS_ANCHOR = "键领取"
POPUP_HINTS = ("获得物品", "点击空白处继续")
# 领完时屏中央闪一句提示（可能一闪而过，只当软信号）
ALL_CLAIMED_TEXT = "已全部领"

# ---------------- 颜色判据（BGR） ----------------

CYAN_BLUE_MIN = 150
CYAN_GREEN_MIN = 120
CYAN_RED_MAX = 110
CYAN_DIFF_MIN = 80
PASS_BLUE_MIN = 0.03

MENU_SETTLE = 0.3
MENU_WAIT = 6.0
PAGE_WAIT = 8.0
# 点「返回」之后等主城判据的上限（动画通常 0.4–1.0 s 就结束）
RETURN_WAIT = 3.0
POPUP_WAIT = 3.0


def _cyan_mask(blue, green, red):
    return ((blue > CYAN_BLUE_MIN) & (green > CYAN_GREEN_MIN)
            & (red < CYAN_RED_MAX) & (blue - red > CYAN_DIFF_MIN))


class PassTask(EtheriaTaskMixin, EtheriaOneTimeTask):
    takeover = True
    failure_retry = 1        # 领奖类幂等
    frozen_retry = True      # 纯领取：冻死重来只是重新点一遍

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = TASK_NAME
        self.description = ("主城右上菜单 → 通行证（格子右上角有蓝点才进）"
                            "→ 同行纪事 / 同行赠礼一键领取，领完回主城")
        self.group_name = "伊瑟日常"
        self.default_config.update({
            CONF_BACK_MAIN: True,
            CONF_MAX_CLAIM: 4,
        })
        self.config_description.update({
            CONF_BACK_MAIN: "领完点返回退回主城；关掉则停在通行证页",
            CONF_MAX_CLAIM: "每个页签最多点几次一键领取，防止死循环",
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
        if not self.open_menu():
            raise CannotFindException("没能打开主城右上角菜单")

        # 蓝点判据依赖菜单完全不透明（淡入帧会把「有」判成「没有」）
        self.sleep(MENU_SETTLE)
        if not self.blue_dot_present():
            self.log_info("通行证格右上角没有蓝点：本次不执行领取")
            self.exit_to_main()
            return True

        if not self.enter_pass():
            raise CannotFindException("点了「通行证」没进通行证页")

        total = 0
        self.go_tab("同行纪事", TAB_JISHI_POINT, "同行纪事页签")
        total += self.claim_loop("同行纪事", need_claimable=True)
        self.go_tab("同行赠礼", TAB_ZENGLI_POINT, "同行赠礼页签")
        total += self.claim_loop("同行赠礼", need_claimable=False)

        if self.config.get(CONF_BACK_MAIN, True):
            self.exit_to_main()
        self.log_info(f"通行证任务结束：共领到 {total} 次奖励")
        return True

    # ---------------- 菜单与蓝点 ----------------

    def menu_open(self, frame=None) -> bool:
        """这层右侧菜单是否铺开：命中「通行证」且命中任一菜单独有格子文案。"""
        names = self.text_names(frame=frame, name="判右上菜单")
        has_pass = any(normalize_ocr_text(PASS_TEXT) in name for name in names)
        has_other = any(normalize_ocr_text(hint) in name for hint in MENU_HINTS
                        for name in names)
        return has_pass and has_other

    def open_menu(self) -> bool:
        if self.menu_open():
            return True
        self.pause_beat()
        self.click_rel(*MENU_BTN, after_sleep=0, name="右上菜单")
        if self.wait_found(self.menu_open, time_out=MENU_WAIT):
            return True
        # 上一轮可能本来开着、被这一下关掉了：再点一次
        self.log_info("菜单没展开，再点一次右上菜单按钮")
        self.click_rel(*MENU_BTN, after_sleep=0, name="右上菜单(重试)")
        if self.wait_found(self.menu_open, time_out=MENU_WAIT):
            return True
        self.dump_texts("菜单没展开，当前屏幕文本")
        return False

    def blue_dot_present(self) -> bool:
        ratio = self.region_ratio(PASS_BLUE_AREA, _cyan_mask)
        if ratio is None:
            self.log_warning("取不到彩色帧，判不了蓝点，按「没有蓝点」处理")
            return False
        self.log_info(f"通行证格右上角青色占比 {ratio:.3f}（阈值 {PASS_BLUE_MIN}）")
        return ratio >= PASS_BLUE_MIN

    # ---------------- 通行证页 ----------------

    def pass_page_open(self, frame=None) -> bool:
        names = self.text_names(frame=frame, name="判通行证页")
        has_hint = any(normalize_ocr_text(hint) in name
                       for hint in PASS_PAGE_HINTS for name in names)
        has_anchor = any(normalize_ocr_text(PASS_ANCHOR) in name for name in names)
        return has_hint and has_anchor

    def enter_pass(self) -> bool:
        if self.pass_page_open():
            return True
        if self.click_text(PASS_TEXT, area=MENU_AREA, after_sleep=0, name="通行证"):
            pass
        else:
            self.log_info("菜单里没读到「通行证」，用兜底坐标")
            self.click_rel(*PASS_CELL_POINT, after_sleep=0, name="通行证(坐标)")
        if self.wait_found(self.pass_page_open, time_out=PAGE_WAIT):
            return True
        self.dump_texts("没进通行证页，当前屏幕文本")
        return False

    def go_tab(self, text: str, point, name: str) -> bool:
        """切页签：已在该页签时点它也无副作用。"""
        if self.click_text(text, area=PASS_TAB_AREA, after_sleep=0, name=name):
            return True
        self.log_info(f"页签行没读到「{text}」，用兜底坐标")
        return self.click_rel(*point, after_sleep=0, name=f"{name}(坐标)")

    # ---------------- 领取 ----------------

    def claim_loop(self, label: str, need_claimable: bool) -> int:
        """点一键领取直到不再弹奖励；need_claimable=True 时先看右列还有没有「领取」。"""
        claimed = 0
        quiet = 0
        limit = max(1, int(self.config.get(CONF_MAX_CLAIM, 4) or 4))
        for _ in range(limit):
            if need_claimable and not self.has_claimable():
                self.log_info(f"{label}：右列已经没有「领取」，不点了")
                break
            if self.has_text(ALL_CLAIMED_TEXT, area=(0.4400, 0.4600, 0.5600, 0.5500), crop=True):
                self.log_info(f"{label}：屏幕提示已全部领取，收工")
                break

            self.click_claim()
            if self.wait_found(self.popup_open, time_out=POPUP_WAIT):
                self.dismiss_popup()
                claimed += 1
                quiet = 0
                self.sleep(0.3)
                continue

            quiet += 1
            self.log_info(f"{label}：点了一键领取没弹奖励（第 {quiet} 次）")
            if quiet >= 2:
                break
            self.sleep(0.3)

        if claimed:
            self.log_info(f"{label}：领到 {claimed} 次奖励")
        else:
            self.log_info(f"{label}：没有可领奖励")
        return claimed

    def has_claimable(self) -> bool:
        """纪事页右列是否还有可点的「领取」；只认整词，避免命中「一键领取」。"""
        return self.has_exact("领取", area=CLAIM_COL, crop=True)

    def click_claim(self) -> bool:
        self.pause_beat()
        if self.click_text(PASS_ANCHOR, area=CLAIM_BTN_AREA, after_sleep=0,
                           name="一键领取", beat=False):
            return True
        return self.click_rel(*CLAIM_BTN_POINT, after_sleep=0, name="一键领取(坐标)")

    def popup_open(self, frame=None) -> bool:
        return self.has_text("获得物品", frame=frame, area=(0.4453, 0.1457, 0.5514, 0.2221), crop=True)

    def dismiss_popup(self) -> bool:
        """点掉奖励弹窗；一次没关掉就补按一次（同一个 press_and_confirm，不手写第二份重试）。"""
        box = self.find_text("点击空白处继续", area=(0.4261, 0.8131, 0.5752, 0.9671), crop=True)

        def press():
            if box is not None:
                return self.click(box, after_sleep=0, name="关奖励弹窗")
            return self.click_rel(*POPUP_DISMISS_POINT, after_sleep=0,
                                  name="关奖励弹窗(兜底)")

        outcome = self.press_and_confirm(
            "关奖励弹窗", press, lambda: not self.popup_open(),
            timeout=3.0, retries=1, poll=0.25,
            still_before=lambda: self.popup_open())
        confirmed = bool(getattr(outcome, "confirmed", outcome))
        if not confirmed:
            self.log_warning("奖励弹窗没关掉，继续往下走")
        return confirmed

    # ---------------- 收尾 ----------------

    def exit_to_main(self) -> bool:
        for _ in range(4):
            if self.menu_open():
                self.pause_beat()
                self.click_rel(*MENU_CLOSE_POINT, after_sleep=0, name="关菜单")
                self.sleep(0.2)
                continue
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
