"""协会日常：协会共助（发布祈愿 + 一键助力）→ 锚点勘测（预设编队 → 战斗 → 按评级决定是否重打）→ 回主城。

移植自 ok-Etheria ``src/tasks/AssocTask.py``（642 行），链路、判据、坐标、阈值全部保留。

链路（坐标全按 0–1 相对客户区）::

    主城底栏「超链协会」→ 协会主页 → 右侧「协会共助」
    → 蓝色空槽「点击发布祈愿模组」→ 弹「选择一种数据模因发布祈愿」
    → 左列属性图标（第 1 个是「全部」，后 3 个自上而下 火 / 水 / 草）→ 选模因卡 → 底部「确认祈愿」
    → 回共助面板 → 右下「一键助力」→ 左上返回 → 协会主页
    →「锚点勘测」卡 → BOSS 页 →「前往挑战」→ 战斗准备页
    →「预设」→ 选择编队 → 第一个预设的「使用」→（可能）配装冲突确认
    → 确认右上角战斗模式是「自动」（读到「手动」就点一下切过来）
    →「战斗」→（可能）源器空位确认 → 自动打完 → 结算页读评级 → 点空白回 BOSS 页。

用户口径（2026-12-04）：
  1) 先协会共助，再打锚点勘测；
  2) 共助的属性与角色都做成配置项，先选属性再选角色；
  3) 锚点勘测不设次数；结算时「当前评级」不是 SSS（等价于评分 < 80）就重打一次；
  4) 进战斗后让它自动打完，中途不干预。
"""

from __future__ import annotations

import re
import time

from ok import CannotFindException, TaskDisabledException

from src.tasks.EtheriaOneTimeTask import EtheriaOneTimeTask
from src.tasks.etheria.common import POPUP_CONFIRM_AREA, EtheriaTaskMixin
from src.tasks.etheria.DungeonTask import BOTTOM_NAV

CONF_ATTR = "祈愿属性"
CONF_CHAR = "祈愿角色"

ATTR_OPTIONS = ("火", "水", "草")

# ---------------- 坐标（0–1 相对值） ----------------

# 主城底栏「超链协会」兜底落点（底栏图标行 y≈0.925）
MAIN_ASSOC_TAB = (0.633, 0.925)

# 协会主页 / 共助面板 左上返回箭头（同一个位置附近）
BACK_BUTTON = (0.063, 0.052)

# 协会主页右侧竖排「协会共助」：真帧实测文字框中心 (1255,540) → (0.889,0.679)
MUTUAL_ENTRY = (0.889, 0.679)
# 只框「协会共助」这一行（实测 y 525–554），不带上方的「协会商店」
MUTUAL_ENTRY_AREA = (0.82, 0.64, 0.97, 0.72)

# 共助面板：蓝色空槽（「点击发布祈愿模组」）+ 右下「一键助力」
WISH_SLOT = (0.227, 0.376)
WISH_SLOT_AREA = (0.12, 0.15, 0.32, 0.60)
HELP_BTN = (0.893, 0.816)
HELP_AREA = (0.84, 0.72, 0.98, 0.90)

# 发布祈愿弹窗：左列属性图标 x，四个图标自上而下的 y（第 1 个是「全部」）
ATTR_ICON_X = 0.042
ATTR_ICON_Y = {"火": 0.254, "水": 0.361, "草": 0.470}
WISH_GRID_AREA = (0.06, 0.05, 0.32, 0.74)
WISH_FIRST_CARD = (0.106, 0.169)
WISH_MODAL_CLOSE = (0.350, 0.028)          # 祈愿弹窗右上角 X：ESC 关不掉时才点
WISH_GRID_POLL = 0.3
WISH_GRID_TIMEOUT = 6.0
WISH_CONFIRM_BTN = (0.216, 0.929)
WISH_CONFIRM_AREA = (0.10, 0.88, 0.33, 0.97)

# 协会主页「锚点勘测」卡（含阶段四 / 剩余能量 / 刷新文案）
ANCHOR_CARD = (0.855, 0.402)
ANCHOR_CARD_AREA = (0.70, 0.25, 0.96, 0.50)

# BOSS 页「前往挑战」（整块按钮 1030–1336, 655–705，取中心；按钮上有 F 键提示）
# 「前往挑战」白底横条：012133-897.jpg（1513×851）实测像素 x 1064–1428 / y 666–716，
# 中心 (1251, 691) → (0.8268, 0.8120)。旧值 (0.650, 0.667) 落在 BOSS 立绘上，点空过。
GO_CHALLENGE_BTN = (0.8268, 0.8120)
GO_CHALLENGE_AREA = (0.66, 0.75, 0.95, 0.87)

# 战斗准备页：右下「预设」菱形与「战斗」菱形（预设在上，战斗在下）
# 预设菱形实测（1513×851 截帧）：外框 x 1395–1472 / y 572–656，中心 (1434, 614)
#   → (0.9478, 0.7219)。「预设」二字压在下缘，OCR 读不出来，只能按坐标点。
PRESET_BTN = (0.944, 0.733)
PRESET_BTN_CENTER = (0.9478, 0.7219)
BATTLE_BTN = (0.882, 0.861)
BATTLE_AREA = (0.82, 0.78, 1.0, 0.92)

# 战斗准备页右上角「战斗模式」开关：同一个位置在「手动」↔「自动」之间切
AUTO_TOGGLE_AREA = (0.865, 0.01, 0.925, 0.10)
AUTO_TOGGLE_BTN = (0.884, 0.054)
AUTO_MODE_TEXT = "自动"
MANUAL_MODE_TEXT = "手动"
AUTO_TOGGLE_TRIES = 3
AUTO_TOGGLE_POLL = 0.6
AUTO_TOGGLE_READ = 4.0
AUTO_TOGGLE_CONFIRM = 3.0
# 点完开关后先静置再读：点完 0.51s 读到的仍是点击前那帧「手动」，会把它又翻回去
AUTO_TOGGLE_SETTLE = 1.0
# 读数要连续两次一致才认
AUTO_TOGGLE_STABLE = 2

# 选择编队页：第一个预设的「使用」按钮
USE_BTN = (0.264, 0.285)
USE_AREA = (0.13, 0.23, 0.33, 0.34)

# 结算页：点空白返回 + 评级文字区
RESULT_BLANK = (0.649, 0.775)
RATING_AREA = (0.0, 0.30, 0.30, 0.50)

# ---------------- 判据文案 ----------------

# 协会主页硬判据：只有协会大厅才有。主城顶栏也挂着「协会全球赛」
ASSOC_HINTS = ("成员人数",)
# 弱判据：主城、助理小恰面板都没有「锚点勘测」
ASSOC_LOOSE_HINTS = ("锚点勘测",)
# 协会主页右侧竖排入口：主城与共助面板都没有
ASSOC_ENTRY_HINTS = ("每周任务", "协会商店", "协会共助", "协会互助")
# 进协会后应当出现的东西
ASSOC_ARRIVED = ASSOC_ENTRY_HINTS + ASSOC_HINTS
# 这些页面上左上角都是「返回」箭头，逐级退出时按它一路往回
BACK_HINTS = ("共助面板", "协会全球赛", "锚点勘测", "选择编队")
MUTUAL_HINTS = ("共助面板", "MUTUAL AID")
# 入口文案容错：OCR 会把「共助」读成「互助」
MUTUAL_ENTRY_TEXT = re.compile("协会[共互]助")
WISH_MODAL_HINT = "选择一种数据模因发布祈愿"
WISH_MODAL_AREA = (0.05, 0.00, 0.22, 0.08)  # 18 帧实测（众数 12 次）  # 祈愿弹窗整块（粗框，靠 reread 兜底）
BOSS_HINTS = ("剩余能量", "前往挑战")
PREP_HINTS = ("可上阵人数", "波次")
TEAM_HINTS = ("选择编队", "预设阵容")
RESULT_HINTS = ("当前评级", "异常排除", "点击空白处返回")
# 结算页独有词：「当前评级」在战斗 HUD 上就有（会误判成结算），只能用这两句确认
RESULT_ONLY_HINTS = ("异常排除", "点击空白处返回")
# 战斗 HUD 独有词：屏上还有它就绝不判结算
BATTLE_HUD_HINT = "波次"

# 一键助力的各种「今天做过了」提示：出现即视为助力已处理，不报错
HELP_DONE_TEXTS = ("无法完成助力", "数量不足", "今日已助力", "已达到上限")
# 一键助力后的确认框：「是否消耗数据模因*2为超链者助力」
HELP_CONFIRM_TEXT = "是否消耗数据模因"
# 助力到位后卡片上会浮出礼盒 +「可领取」，领完的卡显示「已捐献」
CLAIM_TEXT = "可领取"
# 领奖是全屏「获得物品」遮罩，底部写「点击空白处继续」
CLAIM_HINTS = ("获得物品", "点击空白处继续")
# 领完奖、或当天祈愿已经满额时，卡片上写这句
WISH_DONE_TEXT = "今日愿望已达成"

# 评级通过线：SSS 在界面上写「当前评级 100」，80 以上等效 SSS
RATING_PASS = 80
# 重打次数（内部上限，不做成配置）
MAX_RETRY = 1
# 可选弹窗的观察窗口：出现就点，等不到就继续
POPUP_WAIT = 4.0
# 一场战斗最长等待（内部上限，不做成配置）
ANCHOR_TIMEOUT = 900


class AssocTask(EtheriaTaskMixin, EtheriaOneTimeTask):
    takeover = False         # 默认关：低级鼠标钩子会让光标发涩
    frozen_retry = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "协会日常"
        self.group_name = "伊瑟日常"
        self.description = "协会共助发祈愿+一键助力，再打一次锚点勘测，评级不满 80 重打一次"
        self.default_config.update({
            CONF_ATTR: ATTR_OPTIONS[0],
            CONF_CHAR: "",
        })
        self.config_type.update({
            CONF_ATTR: {"type": "drop_down", "options": list(ATTR_OPTIONS)},
        })
        self.config_description.update({
            CONF_ATTR: "发布祈愿时先选的属性（左列图标：火 / 水 / 草）",
            CONF_CHAR: "要祈愿的角色名，按网格里的名字模糊匹配；留空或找不到就用第一张卡",
        })

    # ---------------- 入口 ----------------

    def run(self, *args, **kwargs):
        try:
            self.do_run()
        except TaskDisabledException:
            self.log_info("任务被手动停止")
            raise
        except CannotFindException as error:
            self.log_error(f"协会日常中断：{error}")
            return False
        except Exception as error:
            self.record_failure(error)
            self.log_error("协会日常任务异常结束", error)
            return False
        self.log_completion("协会日常任务完成")
        return True

    def do_run(self):
        self.stage(type(self).__name__ + " · 开始")
        attr = str(self.config.get(CONF_ATTR, ATTR_OPTIONS[0]) or ATTR_OPTIONS[0]).strip()
        if attr not in ATTR_ICON_Y:
            self.log_warning(f"祈愿属性「{attr}」不认识，按火处理")
            attr = ATTR_OPTIONS[0]
        char = str(self.config.get(CONF_CHAR, "") or "").strip()

        self.log_info(f"开始：祈愿属性 {attr}，祈愿角色 {char or '（自动）'}")
        if not self.leave_to_main():
            raise CannotFindException("开始时没有回到主城")

        self.enter_assoc()
        self.do_mutual_aid(attr, char)
        self.do_anchor()

        self.log_info("协会日常完成，返回主城")
        if not self.leave_to_main():
            self.log_warning("没能自动返回主城，请手动退出协会页面")

    def leave_to_main(self, time_out=45):
        """逐级退回主城：共助面板 / 协会主页 / BOSS 页都用左上返回，其余交给 go_to_main_city。"""
        for _ in range(4):
            if self.is_main():
                return True
            # 只认「共助面板」：它是本流程唯一稳定出现的子页标题。
            # 万一还停在锚点勘测/全球赛/选择编队，循环会 break 交给 go_to_main_city 兜底。
            if self.has_text("共助面板", area=(0.1300, 0.0000, 0.2800, 0.1000), crop=True):
                self.click_rel(BACK_BUTTON[0], BACK_BUTTON[1], after_sleep=0, name="左上返回")
                continue
            break
        return self.go_to_main_city()

    # ---------------- 进入协会 ----------------

    def _in_assoc_home(self):
        """是否真在协会主页。

        「协会全球赛」在主城顶栏也有，单靠它会在主城就把这页当成协会主页，
        于是跳过底栏导航、继续在错页面上找「协会共助」。
        """
        if self.has_any(ASSOC_HINTS, area=(0.0600, 0.3500, 0.2600, 0.4400), crop=True):
            return True
        # 兜底只认「协会共助」这一个入口：主判据「成员人数」在绝大多数帧已先命中。
        return self.has_text("锚点勘测", area=(0.8353, 0.3784, 0.9552, 0.4630), crop=True) and self.has_text("协会共助", area=(0.8472, 0.6333, 0.9599, 0.7251), crop=True)

    def enter_assoc(self):
        """主城 → 超链协会；点了没反应会重点一次（底栏文字 → 坐标兜底）。"""
        if self._in_assoc_home():
            return
        try:
            ok = self.click_text_checked("超链协会", ASSOC_ARRIVED, area=BOTTOM_NAV, after_sleep=0)
        except CannotFindException:
            ok = False
        if not ok:
            ok = self.click_rel_checked(MAIN_ASSOC_TAB[0], MAIN_ASSOC_TAB[1], ASSOC_ARRIVED,
                                        after_sleep=0, name="底栏 超链协会(兜底)", expect_area=(0.0000, 0.0400, 1.0000, 0.6000))
        if not ok:
            self.dump_texts("进协会失败，当前屏幕文本")
            raise CannotFindException("没有进入协会主页")

    # ---------------- 协会共助 ----------------

    def do_mutual_aid(self, attr, char):
        """共助面板：先领已完成的助力奖励 → 发布祈愿（属性 → 角色）→ 一键助力 → 再领一次 → 返回。"""
        self.open_mutual_panel()
        self.claim_rewards()
        published = self.publish_wish(attr, char)
        if published is None:
            self.back_to_assoc()      # 弹窗关不掉时已经退回协会大厅，跳过助力
            return
        self.help_all()
        self.claim_rewards()
        self.back_to_assoc()

    def claim_rewards(self, rounds=3):
        """卡片上出现「可领取」就去点，领完（或弹奖励框）继续；没有就立刻返回。"""
        claimed = 0
        for _ in range(rounds):
            box = self.find_text(CLAIM_TEXT, area=WISH_SLOT_AREA, crop=True)
            if not box:
                break
            self.click(box, after_sleep=0, name="可领取")
            claimed += 1
            # 全屏「获得物品」遮罩：点空白处继续，然后等回到共助面板
            if self.wait_screen(CLAIM_HINTS, time_out=4, area=(0.4453, 0.1457, 0.5514, 0.2221), crop=True):
                confirm = self.find_exact("确定", area=POPUP_CONFIRM_AREA, crop=True)
                if confirm:
                    self.click(confirm, after_sleep=0, name="领取确定")
                else:
                    self.click_rel(RESULT_BLANK[0], RESULT_BLANK[1], after_sleep=0,
                                   name="点击空白处继续")
                if not self.wait_screen(MUTUAL_HINTS + (WISH_DONE_TEXT,), time_out=8, area=(0.2800, 0.1000, 0.7200, 0.7200), crop=True):
                    self.log_warning("领奖后没回到共助面板，继续下一步")
        if claimed:
            self.log_info(f"领取助力奖励 {claimed} 次")
        else:
            self.log_info("没有可领取的助力奖励")
        return claimed

    def open_mutual_panel(self):
        if self.has_text("共助面板", area=(0.1300, 0.0000, 0.2800, 0.1000), crop=True):
            return
        try:
            ok = self.click_text_checked(MUTUAL_ENTRY_TEXT, MUTUAL_HINTS,
                                         area=MUTUAL_ENTRY_AREA, after_sleep=0,
                                         name="协会共助")
        except CannotFindException:
            ok = False
        if not ok:
            ok = self.click_rel_checked(MUTUAL_ENTRY[0], MUTUAL_ENTRY[1], MUTUAL_HINTS,
                                        after_sleep=0, name="协会共助(兜底)", expect_area=(0.2800, 0.1000, 0.7200, 0.7200))
        if not ok:
            self.dump_texts("进共助面板失败，当前屏幕文本")
            raise CannotFindException("没有进入协会共助面板")

    def publish_wish(self, attr, char):
        """点空槽 → 选属性 → 选角色卡 → 确认祈愿。今天已经祈愿过（槽里已有卡）就跳过。"""
        slot = self.find_text("点击发布祈愿模组", area=WISH_SLOT_AREA, crop=True)
        if not slot:
            if self.has_text(WISH_DONE_TEXT, area=(0.1800, 0.2800, 0.8200, 0.7200), crop=True):
                self.log_info("卡片显示「今日愿望已达成」，跳过发布，直接去助力")
            else:
                self.log_info("共助面板已有祈愿卡（今天已祈愿过），跳过发布，直接去助力")
            return False

        self.click(slot, after_sleep=0, name="发布祈愿模组")

        # 弹窗没出来大概率是这一下被吞了：再点一次同一张空槽
        if not self.wait_screen((WISH_MODAL_HINT,), time_out=6, area=WISH_MODAL_AREA, crop=True):
            self.log_warning("祈愿弹窗没出来，再点一次空槽")
            self.click(slot, after_sleep=0, name="发布祈愿模组(重试)")
        if not self.wait_screen((WISH_MODAL_HINT,), time_out=8, area=WISH_MODAL_AREA, crop=True):
            self.dump_texts("祈愿弹窗没出来，当前屏幕文本")
            raise CannotFindException("没有弹出「选择一种数据模因发布祈愿」")

        self.log_info(f"选属性 {attr}")
        self.click_rel(ATTR_ICON_X, ATTR_ICON_Y[attr], after_sleep=0, name=f"属性 {attr}")

        if not self.pick_wish_card(char):
            self.dump_texts(f"等不到角色卡「{char}」，当前屏幕文本")
            self.log_warning(f"网格里等了 {WISH_GRID_TIMEOUT:g} 秒没等到「{char}」，"
                             "不点其它卡，退出祈愿弹窗继续后面的步骤")
            if not self.close_wish_modal():
                self.log_warning("祈愿弹窗关不掉，先退回协会大厅，跳过一键助力")
                return None
            self.log_info("已退出祈愿弹窗，回到共助面板，继续一键助力")
            return False

        if not self.click_rel_checked(WISH_CONFIRM_BTN[0], WISH_CONFIRM_BTN[1], MUTUAL_HINTS,
                                      wait_time=8, after_sleep=0, name="确认祈愿", expect_area=(0.2800, 0.1000, 0.7200, 0.7200)):
            self.dump_texts("确认祈愿后没回共助面板，当前屏幕文本")
            self.log_warning("确认祈愿后没回到共助面板，退回协会大厅继续后面的步骤")
            return False
        return True

    def wait_wish_card(self, char, time_out=WISH_GRID_TIMEOUT):
        """轮询网格直到按名字命中；只读屏、只等待，不点任何别的卡。"""
        keywords = [char, char[:-1]] if len(char) > 2 else [char]
        deadline = time.time() + time_out
        while not self.stop_requested() and time.time() < deadline:
            boxes = self.read_boxes(area=WISH_GRID_AREA, name="读祈愿网格", crop=True) or []
            for keyword in keywords:
                box = next((b for b in boxes if keyword in (getattr(b, "name", "") or "")), None)
                if box:
                    return box, keyword
            if time.time() >= deadline:
                return None, char
            self.sleep(WISH_GRID_POLL)
            self.invalidate_ocr()          # 下一轮重新抓帧，不吃 OCR 缓存

        if self.stop_requested():
            raise TaskDisabledException("用户停止")
        return None, char

    def pick_wish_card(self, char):
        """按角色名点卡：命中就点，只等不点别的卡；等不到返回 False，由调用方退出弹窗。

        留空表示不指定角色，这种情形才按第一张卡发布。
        """
        if not char:
            self.log_warning("没有配置祈愿角色，按第一张卡发布")
            self.click_rel(WISH_FIRST_CARD[0], WISH_FIRST_CARD[1], after_sleep=0,
                           name="祈愿卡(第一张)")
            return True
        box, keyword = self.wait_wish_card(char)
        if not box:
            return False
        if keyword != char:
            self.log_info(f"「{char}」按关键字「{keyword}」命中（OCR 可能漏了末字）")
        self.click(box, after_sleep=0, name=f"祈愿角色 {keyword}")
        return True

    def wait_modal_closed(self, time_out=3.0):
        """轮询到祈愿弹窗消失；每轮重新抓帧，不吃 OCR 缓存。"""
        deadline = time.time() + time_out
        while not self.stop_requested() and time.time() < deadline:
            if not self.has_text(WISH_MODAL_HINT, area=WISH_MODAL_AREA, crop=True):
                return True
            if time.time() >= deadline:
                return False
            self.invalidate_ocr()
            self.sleep(WISH_GRID_POLL)

        if self.stop_requested():
            raise TaskDisabledException("用户停止")
        return False

    def close_wish_modal(self):
        """关掉祈愿弹窗：先 ESC（不用坐标），不行再点右上角 X。"""
        if not self.has_text(WISH_MODAL_HINT, area=WISH_MODAL_AREA, crop=True):
            return True
        self.tap_escape()
        self.sleep(0.2)
        if self.wait_modal_closed():
            return True
        self.log_warning("ESC 没关掉祈愿弹窗，点右上角 X")
        self.click_rel(WISH_MODAL_CLOSE[0], WISH_MODAL_CLOSE[1], after_sleep=0,
                       name="关闭祈愿弹窗")
        return self.wait_modal_closed()

    def help_all(self):
        """一键助力：点完会先弹「是否消耗数据模因*N 为超链者助力」，确认后再处理做过了的提示。"""
        box = self.find_text("一键助力", area=HELP_AREA, crop=True)
        if box:
            self.click(box, after_sleep=0, name="一键助力")
        else:
            self.click_rel(HELP_BTN[0], HELP_BTN[1], after_sleep=0, name="一键助力(兜底)")

        # 确认框可能连弹（多个超链者），最多确认两次
        for index in (1, 2):
            if not self.confirm_if_popup(HELP_CONFIRM_TEXT, f"助力消耗确认{index}"):
                break

        names = self.screen_texts()          # 一次读屏判四个「做过/次数不足」提示
        for hint in HELP_DONE_TEXTS:
            if any(hint in name for name in names):
                self.log_info(f"提示「{hint}」，助力跳过")
                return
        self.log_info("一键助力已点")

    def back_to_assoc(self):
        """共助面板 → 协会主页。"""
        if self.has_text("成员人数", area=(0.0600, 0.3500, 0.2600, 0.4400), crop=True):
            return
        if not self.click_rel_checked(BACK_BUTTON[0], BACK_BUTTON[1], ASSOC_ARRIVED,
                                      wait_time=8, after_sleep=0, name="左上返回", expect_area=(0.0000, 0.0400, 1.0000, 0.6000)):
            self.log_warning("从共助面板返回后没看到协会主页，继续按原样推进")

    # ---------------- 锚点勘测 ----------------

    def do_anchor(self):
        """打锚点勘测：评级不到 SSS（评分 < 80）就重打一次，不设次数配置。"""
        self.open_anchor()
        rating = self.fight_once()

        retry = 0
        while retry < MAX_RETRY:
            if rating is None:
                self.log_warning("结算页读不出评级，按通过处理（重打会消耗挑战次数）")
                break
            if rating >= RATING_PASS:
                self.log_info(f"本次评级 {rating} ≥ {RATING_PASS}，通过")
                break
            retry += 1
            self.log_info(f"本次评级 {rating} < {RATING_PASS}，重打第 {retry} 次")
            rating = self.fight_once()

    def open_anchor(self):
        """协会主页 → 锚点勘测 BOSS 页。"""
        if not self.click_rel_checked(ANCHOR_CARD[0], ANCHOR_CARD[1], BOSS_HINTS,
                                      wait_time=8, after_sleep=0, name="锚点勘测", expect_area=(0.0600, 0.2000, 0.9400, 0.6200)):
            self.dump_texts("进锚点勘测失败，当前屏幕文本")
            raise CannotFindException("没有进入锚点勘测 BOSS 页")

    def fight_once(self):
        """一整场：前往挑战 → 套预设 → 开战 → 等结算 → 点空白回 BOSS 页，返回评级。"""
        self.go_battle_prep()
        self.apply_preset()
        self.start_battle()
        return self.wait_result()

    def go_battle_prep(self):
        """锚点勘测 BOSS 页 → 战斗准备页。

        顺序是「先等页面到位、再读字点」：点锚点勘测后画面还在淡入，早读一律读空；
        原来的「读一次、读不到就立刻用坐标兜底」正是点空的地方。
        「前往挑战」真读不到才用实测坐标兜底（消耗的是次数以外的东西，重试安全）。
        """
        if not self.wait_screen(BOSS_HINTS, time_out=8, area=(0.7778, 0.7646, 0.9544, 0.8816), crop=True):
            self.dump_texts("没等到锚点勘测 BOSS 页，当前屏幕文本")
            raise CannotFindException("没有进入锚点勘测 BOSS 页")

        ok = self.click_text_wait("前往挑战", area=GO_CHALLENGE_AREA, time_out=6,
                                  after_sleep=0, name="前往挑战")
        if ok:
            ok = self.wait_screen(PREP_HINTS, time_out=10, area=(0.0468, 0.0188, 0.1125, 0.0858), crop=True)
        if not ok:
            ok = self.click_rel_checked(GO_CHALLENGE_BTN[0], GO_CHALLENGE_BTN[1], PREP_HINTS,
                                        wait_time=10, after_sleep=0, name="前往挑战(兜底)", expect_area=(0.2000, 0.3000, 0.8000, 0.7800))
        if not ok:
            self.dump_texts("进战斗准备页失败，当前屏幕文本")
            raise CannotFindException("没有进入战斗准备页")

    def apply_preset(self):
        """右下「预设」→ 选择编队里第一个预设的「使用」→ 处理配装冲突提示。

        准备页是淡入的：判据（可上阵人数 / 波次）先读得到，按钮的点击响应还没挂上去，
        所以「判到就点」会被吞掉一次。这里给两拍——先轻微停顿后点菱形下缘，
        没开再点菱形中心，两拍都失败才报错，并留下当前屏幕文本。
        """
        self.sleep(0.8)
        opened = False
        for attempt, point in enumerate((PRESET_BTN, PRESET_BTN_CENTER), start=1):
            self.click_rel(point[0], point[1], after_sleep=0,
                           name="预设" if attempt == 1 else "预设(重试)")
            if self.wait_screen(TEAM_HINTS, time_out=4, area=(0.1800, 0.0400, 0.8200, 0.2400), crop=True):
                opened = True
                break
            self.log_warning(f"第 {attempt} 次点「预设」没打开选择编队")
        if not opened:
            self.dump_texts("选择编队没打开，当前屏幕文本")
            raise CannotFindException("没打开选择编队")

        for attempt in (1, 2):
            box = self.find_exact("使用", area=USE_AREA, crop=True)
            if box:
                self.click(box, after_sleep=0, name="使用" if attempt == 1 else "使用(重试)")
            else:
                self.click_rel(USE_BTN[0], USE_BTN[1], after_sleep=0, name="使用(兜底)")
            # 提示可能弹也可能不弹
            self.confirm_preset_popup(wait_time=3.0)
            if self.wait_screen(PREP_HINTS, time_out=8, area=(0.0468, 0.0188, 0.1125, 0.0858), crop=True):
                return
            if attempt == 1:
                self.log_warning("点「使用」后没看到准备页，重试一次")
        self.log_warning("点「使用」后仍没看到准备页，继续尝试开战")

    def _read_battle_mode_once(self):
        """读一次右上角战斗模式：返回「自动」/「手动」/ None（这一帧没读到字）。"""
        for name in self.names_in(AUTO_TOGGLE_AREA):
            if AUTO_MODE_TEXT in name:
                return AUTO_MODE_TEXT
            if MANUAL_MODE_TEXT in name:
                return MANUAL_MODE_TEXT
        return None

    def read_battle_mode(self, time_out=AUTO_TOGGLE_READ):
        """读右上角战斗模式开关的字样：返回「自动」/「手动」/ None（读不到）。

        只认这一个窄区：右上角同一行还有「X5」和暂停键，区域放整条顶栏会把它们读进来。
        读不到就多读几次（OCR 偶发漏读），仍读不到返回 None —— 不猜、不按默认值处理。
        """
        deadline = time.time() + time_out
        while not self.stop_requested() and time.time() < deadline:
            state = self._read_battle_mode_once()
            if state is not None:
                return state
            self.invalidate_ocr()
            self.sleep(AUTO_TOGGLE_POLL)

        if self.stop_requested():
            raise TaskDisabledException("用户停止")
        return None

    def wait_battle_mode(self, want, quiet=AUTO_TOGGLE_SETTLE, time_out=AUTO_TOGGLE_CONFIRM):
        """等右上角稳定显示 want，返回是否等到。

        点完开关画面有过渡，立刻读到的还是点击前那一帧；所以先静置 quiet 秒，
        再要求连续 AUTO_TOGGLE_STABLE 次读数一致才认。
        """
        self.sleep(quiet)
        deadline = time.time() + time_out
        last, same = None, 0
        while not self.stop_requested() and time.time() < deadline:
            state = self._read_battle_mode_once()
            if state is None:
                last, same = None, 0
            elif state == last:
                same += 1
                if same >= AUTO_TOGGLE_STABLE:
                    return state == want
            else:
                last, same = state, 1
            self.invalidate_ocr()
            self.sleep(AUTO_TOGGLE_POLL)

        if self.stop_requested():
            raise TaskDisabledException("用户停止")
        return last == want

    def ensure_auto_battle(self):
        """点「战斗」前确认右上角是「自动」；读到「手动」就点一下切过来。

        纪律：只认读数、每次点完都回读，绝不盲点（盲点会把「自动」切成「手动」）。
          - 读到「自动」→ 直接开战；
          - 读不到字样 → 只告警，不碰开关、照常开战；
          - 读到「手动」且点满次数仍读到「手动」→ 抛错不点「战斗」
            （手动开战不会自动打完，只会白耗挑战次数）。
        """
        state = self.read_battle_mode()
        if state == AUTO_MODE_TEXT:
            self.log_info("右上角战斗模式已是「自动」，不点")
            return True
        if state is None:
            self.log_warning("右上角战斗模式读不出字样，不盲点这个开关，按原样开战")
            return True

        for attempt in range(1, AUTO_TOGGLE_TRIES + 1):
            label = "战斗模式 手动→自动" if attempt == 1 else f"战斗模式 手动→自动(重试{attempt - 1})"
            box = self.find_text(MANUAL_MODE_TEXT, area=AUTO_TOGGLE_AREA, crop=True)
            if box:
                self.click(box, name=label)
            else:
                self.click_rel(AUTO_TOGGLE_BTN[0], AUTO_TOGGLE_BTN[1], name=label)
            # 静置 + 连续两次读数一致才算切换成功
            if self.wait_battle_mode(AUTO_MODE_TEXT):
                self.log_info(f"右上角已切到「自动」（点了 {attempt} 次）")
                return True
            if self._read_battle_mode_once() is None:
                self.log_warning("点过「手动」后读不出字样，按已切到「自动」处理，照常开战")
                return True
            self.log_warning(f"第 {attempt} 次点完仍读到「手动」")

        raise CannotFindException("右上角战斗模式一直是「手动」，切不到「自动」，没有点「战斗」")

    def start_battle(self):
        self.ensure_auto_battle()            # 手动开战不会自动打完，先确认右上角是「自动」
        box = self.find_exact("战斗", area=BATTLE_AREA, crop=True)
        if box:
            self.click(box, after_sleep=0, name="战斗")
        else:
            self.click_rel(BATTLE_BTN[0], BATTLE_BTN[1], after_sleep=0, name="战斗(兜底)")

        # 源器 / 智壳空位提示，可能弹也可能不弹
        self.confirm_battle_popup()
        self.log_info("已开战，等它自动打完")

    def wait_result(self, time_out=ANCHOR_TIMEOUT):
        """等结算页出现，读评级，点空白回 BOSS 页。中途停止会由 self.sleep 抛 TaskDisabledException。"""
        def on_result():
            names = self.screen_texts()      # 一次读屏，本地判断
            # 战斗 HUD 上也有「当前评级」，必须用结算页独有词，且屏上不能还有「波次」
            return (any(hint in name for hint in RESULT_ONLY_HINTS for name in names)
                    and not any(BATTLE_HUD_HINT in name for name in names))

        if not self.wait_value(on_result, time_out=time_out, poll=0.6, label="结算页"):
            self.dump_texts("等结算超时，当前屏幕文本")
            raise CannotFindException("等战斗结算超时")

        rating = self.read_rating()
        self.click_rel(RESULT_BLANK[0], RESULT_BLANK[1], after_sleep=0, name="结算点空白")
        if not self.wait_screen(BOSS_HINTS, time_out=25, area=(0.7778, 0.7646, 0.9544, 0.8816), crop=True):
            self.log_warning("结算点空白后没回到 BOSS 页")
        self.log_info(f"本次评级 {rating if rating is not None else '未知'}")
        return rating

    def read_rating(self):
        """读结算页左侧「当前评级」旁的数字；SSS 在界面上就是 100。"""
        try:
            boxes = self.read_boxes(area=RATING_AREA, name="读评级", crop=True) or []
        except Exception as error:
            self.log_info(f"评级 OCR 失败: {error}")
            return None
        best = None
        for box in boxes:
            text = (getattr(box, "name", "") or "").strip()
            if re.fullmatch(r"\d{1,3}", text):
                value = int(text)
                best = value if best is None else max(best, value)
        return best
