"""异界纪行（伊瑟）：活动 → 异界奇遇记 → 异界纪行 → 签当天一次 → 退回主城。

照 ok-Etheria `src/tasks/JourneyTask.py` 重写（2026-12-05 22:18 采样，46 帧 + 8 次点击）：

  主城左列「活动」→ 活动页左列「异界奇遇记」→ 异界奇遇记主页右侧竖排「异界纪行」
  → CHECK-IN 面板（DAY01–07 七格）→ 当天格底部「签到」→ 弹「获得物品」
  →「点击空白处继续」→ 当天格变「已领取」→ 点面板外空白关掉浮层 → 左上返回箭头回主城。

范围（用户 2026-12-05 明确）：只签当天一次，不做补签；签到即领奖，没有单独的领取步骤。

判据取舍（同源脚本）：
  - 活动列表必须限定左列（x 0.05–0.22）：hub 底部大标题也叫「异界奇遇记」，不限定范围会认错页。
  - 入口「异界纪行」限定右侧竖排（x 0.86–1.0 / y 0.21–0.31）：签到页左侧艺术字同名。
  - 签到页独有「本周剩余时间」（hub 只有「剩余时间」）；弹窗盖上来时「已领取 / 待签到」会被
    压暗读不到，但这一句仍在，所以它当主判据。
  - 「签到」用整词且限定 DAY 卡行（y 0.60–0.72）：contains 会命中未来天的「待签到」。
  - 成功判据是「已领取」条数 +1（状态变化），不信点击返回值；弹窗没关掉前不校验。
"""

from __future__ import annotations

from ok import CannotFindException

from src.tasks.EtheriaOneTimeTask import EtheriaOneTimeTask
from src.tasks.etheria.common import EtheriaTaskMixin, normalize_ocr_text

TASK_NAME = "异界纪行"
CONF_BACK_MAIN = "结束后回主城"

# ---------------- 坐标（0–1 相对客户区，按 2026-12-05 采样帧量取） ----------------

# 主城左列「活动」图标（标签中心 0.079,0.217；采样实际点在图标上 0.087,0.178）
MAIN_ACTIVITY_AREA = (0.02, 0.10, 0.16, 0.28)
MAIN_ACTIVITY_POINT = (0.087, 0.178)
# 活动页左列活动卡（异界奇遇记实测中心 0.114,0.305）
ACTIVITY_LIST_AREA = (0.05, 0.14, 0.22, 0.90)
# 异界奇遇记主页右侧竖排入口：异界纪行实测中心 0.921,0.260（图标在上、文字在下，两块都能点）
JOURNEY_ICON_AREA = (0.86, 0.21, 1.0, 0.31)
JOURNEY_ICON_POINT = (0.919, 0.224)
# DAY 卡行（七格按钮 y 0.647–0.678，签到实测中心 0.598,0.662）
DAY_CARD_AREA = (0.32, 0.60, 0.88, 0.72)
# 面板外空白：实测点这里能关掉签到浮层
CLOSE_OUTSIDE = (0.615, 0.798)
# 各页左上返回箭头
BACK_BTN = (0.072, 0.050)
# 奖励弹窗底部「点击空白处继续」的兜底落点
POPUP_TIP = (0.50, 0.855)

# ---------------- 文案 ----------------

ACTIVITY_ENTRY = "活动"
ACTIVITY_ANCHOR = "异界奇遇记"
JOURNEY_ENTRY = "异界纪行"
CHECKIN_ANCHOR = "本周剩余时间"
CLAIM_TEXT = "签到"
CLAIMED_TEXT = "已领取"
POPUP_ANCHOR = "获得物品"
POPUP_CONTINUE = "点击空白处继续"

ENTRY_WAIT = 15.0
JOURNEY_CLICK_WAIT = 5.0
JOURNEY_CLICK_TRIES = 3
POPUP_WAIT = 6.0
CLAIM_WAIT = 8.0


class JourneyTask(EtheriaTaskMixin, EtheriaOneTimeTask):
    takeover = True
    failure_retry = 1        # 领奖类幂等
    frozen_retry = True      # 纯签到：冻死重来只是重新签一遍

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = TASK_NAME
        self.description = "活动 → 异界奇遇记 → 异界纪行：签当天一次并领掉奖励，签完退回主城"
        self.group_name = "伊瑟日常"
        self.default_config.update({CONF_BACK_MAIN: True})
        self.config_description.update({
            CONF_BACK_MAIN: "签完点返回退回主城；关掉则停在异界奇遇记主页",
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
        self.open_checkin()
        error = None
        claimed = False
        try:
            claimed = self.claim_today()
        except Exception as exc:      # 签到失败也要把浮层关掉、回主城，再把异常抛给 run()
            error = exc
        self.close_checkin()
        if self.config.get(CONF_BACK_MAIN, True):
            self.exit_to_main()
        if error is not None:
            raise error
        if claimed:
            self.log_info("异界纪行任务结束：今天的签到已领取")
        else:
            # 已签过 / 还没到天数：这一环今天不用做，记「跳过」而不是「没做成」
            self.done_already("今天没有可签到的格子（已签过或还没到天数）")
        return True

    # ---------------- 认页 ----------------

    def text_names_in(self, area=None, frame=None, name="读字") -> list[str]:
        """一帧的名字清单；``area`` 按框中心过滤（= 源脚本的 names_in）。"""
        return self.text_names(frame=frame, area=area, name=name, crop=True)

    def on_checkin(self, frame=None) -> bool:
        """签到浮层是否在：主判据「本周剩余时间」，兜底「已领取/待签到 + DAY」组合。"""
        names = self.text_names_in(frame=frame, name="判签到浮层")
        if any(normalize_ocr_text(CHECKIN_ANCHOR) in name for name in names):
            return True
        has_state = any(text in name for text in ("已领取", "待签到") for name in names)
        has_day = any("DAY" in name for name in names)
        return has_state and has_day

    def on_activity_page(self, frame=None) -> bool:
        """活动页：靠左列活动卡区分（hub 底部大标题不在这个范围里）。"""
        return self.has_text(ACTIVITY_ANCHOR, area=ACTIVITY_LIST_AREA, frame=frame, crop=True)

    def box_in(self, word: str, area, exact: bool = False):
        """在同一次读屏里按框中心落在 area 里找文本（不走裁像素 OCR）。"""
        finder = self.find_exact if exact else self.find_text
        return finder(word, area=area)

    # ---------------- 进签到页 ----------------

    def open_checkin(self) -> bool:
        if self.on_checkin():
            return True
        if not self.on_activity_page():
            # do_run 已经回主城并复核过，这里不再判一次（省一次整帧 OCR）。
            if not self.click_text(ACTIVITY_ENTRY, area=MAIN_ACTIVITY_AREA, after_sleep=0,
                                   name="主城活动"):
                self.log_info("主城左列没读到「活动」，用兜底坐标点入口")
                self.click_rel(*MAIN_ACTIVITY_POINT, after_sleep=0, name="主城活动(坐标)")
            if not self.wait_found(self.on_activity_page, time_out=ENTRY_WAIT):
                self.dump_texts("没进活动页，当前屏幕文本")
                raise CannotFindException("点「活动」后没看到活动列表")

        if not self.click_text(ACTIVITY_ANCHOR, area=ACTIVITY_LIST_AREA, after_sleep=0,
                               name="异界奇遇记"):
            self.dump_texts("活动列表没读到「异界奇遇记」，当前屏幕文本")
            raise CannotFindException("活动列表没找到「异界奇遇记」（可能被滚动走了）")

        if not self.wait_found(
                lambda: self.box_in(JOURNEY_ENTRY, JOURNEY_ICON_AREA) is not None,
                time_out=ENTRY_WAIT):
            self.dump_texts("异界奇遇记主页没读到「异界纪行」，当前屏幕文本")
            raise CannotFindException("异界奇遇记主页右侧没出现「异界纪行」入口")

        # 入口是「图标 + 文字」两块，两块都能点 → 按文字框中心点（文本优先，抗改版）。
        # 唯一要防的是「点太早」：hub 刚切过来时右侧入口还没就绪，点下去会被吞掉。
        for attempt in range(1, JOURNEY_CLICK_TRIES + 1):
            box = self.box_in(JOURNEY_ENTRY, JOURNEY_ICON_AREA)
            if box is not None:
                px = (float(box.x) + float(box.width) / 2.0) / max(1.0, float(self.width))
                py = (float(box.y) + float(box.height) / 2.0) / max(1.0, float(self.height))
                name = f"异界纪行(第{attempt}次)" if attempt > 1 else "异界纪行"
            else:
                px, py = JOURNEY_ICON_POINT
                name = f"异界纪行(坐标,第{attempt}次)"
                if attempt == 1:
                    self.log_info("右侧没读到「异界纪行」文字框，用兜底坐标点入口")
            self.pause_beat()
            self.click_rel(px, py, after_sleep=0, name=name)
            if self.wait_found(self.on_checkin, time_out=JOURNEY_CLICK_WAIT):
                if attempt > 1:
                    self.log_info(f"第 {attempt} 次才点开签到面板：上一次点下去时入口还没就绪"
                                  "（不是坐标问题）")
                return True

        self.dump_texts("没打开签到面板，当前屏幕文本")
        raise CannotFindException("点「异界纪行」后没出现 CHECK-IN 签到面板")

    # ---------------- 签到 ----------------

    def count_claimed(self, frame=None) -> int:
        names = self.text_names_in(area=DAY_CARD_AREA, frame=frame, name="数已领取")
        return sum(1 for name in names if name.replace(" ", "") == CLAIMED_TEXT)

    def claim_today(self) -> bool:
        box = self.find_exact(CLAIM_TEXT, area=DAY_CARD_AREA, crop=True)
        if box is None:
            self.log_info("DAY 卡里没有「签到」：今天已签过或还没到天数，跳过")
            return False

        before = self.count_claimed()
        self.log_info(f"找到当天「签到」，当前已领取 {before} 格")
        self.pause_beat()
        self.click(box, after_sleep=0, name="签到")

        if not self.wait_found(self.popup_open, time_out=POPUP_WAIT):
            # 只补点一次：可能第一次被弹窗动画吃掉，也可能确实点空了
            retry = self.find_exact(CLAIM_TEXT, area=DAY_CARD_AREA, crop=True)
            if retry is None:
                self.log_info("补点前「签到」已经消失，按已领取处理")
            else:
                self.log_info(f"点签到后 {POPUP_WAIT:g} 秒没弹「获得物品」，补点一次")
                self.pause_beat()
                self.click(retry, after_sleep=0, name="签到(重试)")
            if not self.wait_found(self.popup_open, time_out=POPUP_WAIT):
                self.dump_texts("签到点了没反应，当前屏幕文本")
                raise CannotFindException("点「签到」后没弹出「获得物品」奖励弹窗")

        if not self.close_popup():
            self.dump_texts("奖励弹窗关不掉，当前屏幕文本")
            raise CannotFindException("点「点击空白处继续」后奖励弹窗仍在")

        if not self.wait_found(lambda: self.count_claimed() > before, time_out=CLAIM_WAIT):
            self.dump_texts("签到后 DAY 卡没变成已领取，当前屏幕文本")
            raise CannotFindException(f"签到后「已领取」没有增加（点前 {before} 格）")
        if self.has_exact(CLAIM_TEXT, area=DAY_CARD_AREA, crop=True):
            self.log_warning("「已领取」增加了，但「签到」按钮还在：可能还有别的可签格子"
                             "（本次按用户口径只签一次）")
        self.log_info(f"签到成功：已领取 {self.count_claimed()} 格")
        return True

    def popup_open(self, frame=None) -> bool:
        names = self.text_names_in(frame=frame, name="判奖励弹窗")
        return any(POPUP_ANCHOR in name or POPUP_CONTINUE in name for name in names)

    def close_popup(self) -> bool:
        """奖励弹窗：出现就点掉，点不干净重来，最多三遍。"""
        for _ in range(3):
            if not self.popup_open():
                return True
            if self.click_text(POPUP_CONTINUE, after_sleep=0, name="点击空白处继续", area=(0.4261, 0.8131, 0.5752, 0.9671), crop=True):
                pass
            else:
                self.pause_beat()
                self.click_rel(*POPUP_TIP, after_sleep=0, name="关奖励弹窗(坐标)")
            if self.wait_found(lambda: not self.popup_open(), time_out=2.0):
                return True
        return not self.popup_open()

    # ---------------- 收尾 ----------------

    def close_checkin(self) -> bool:
        for _ in range(3):
            if not self.on_checkin():
                return True
            self.pause_beat()
            self.click_rel(*CLOSE_OUTSIDE, after_sleep=0, name="关签到浮层")
            if self.wait_found(lambda: not self.on_checkin(), time_out=4):
                return True
        self.log_warning("点面板外空白没关掉签到浮层，改按 ESC")
        self.tap_escape(after_sleep=0)
        self.wait_found(lambda: not self.on_checkin(), time_out=2.0)
        return not self.on_checkin()

    def exit_to_main(self) -> bool:
        for _ in range(4):
            if self.is_main():
                return True
            self.pause_beat(0.6)
            self.click_rel(*BACK_BTN, after_sleep=0, name="返回")
        if not self.is_main():
            self.log_info("点返回没回到主城，改用 go_to_main 兜底")
            return self.go_to_main_city()
        return True
