"""凶影追缉（副本挑战）：挑战 → 副本卡片 → 横排 boss 卡左右翻页选 → boss 详情 →（可选）连续战斗。

移植自 ok-Etheria ``src/tasks/GrimTask.py``（636 行）。流程、坐标、翻页阶梯、判据全部保留。

流程::

    底栏「挑战」→ 页签「日常挑战」→ 点卡片「凶影追缉」（卡名在 y≈0.635）
    → 该副本的 WANTED 横排 boss 卡（一屏约 5 张，向左拖 = 看后面的 boss）
    → 点某张 boss 卡（卡名条带 y≈0.70）
    → boss 详情页：左列难度「噩梦/地狱/炼狱/修罗」，右下「连续战斗」「前往挑战」

挑选规则（用户 2026-12-04 指定）：只选「起始boss」这张**以及它右边的**卡，
左边的（如亚克、惠特妮）一律不选。起始 boss 名字做成配置项，默认「尼可娜娜」。
"""

from __future__ import annotations

import re

from ok import CannotFindException, TaskDisabledException

from src.tasks.EtheriaOneTimeTask import EtheriaOneTimeTask
from src.tasks.etheria.common import BOTTOM_NAV_STRICT, EtheriaTaskMixin
from src.tasks.etheria.DungeonTask import TAB_AREA

CONF_TAB = "页签"
CONF_DUNGEON = "副本名称"
CONF_START_BOSS = "起始boss"
CONF_BOSS = "指定boss"
CONF_DIFFICULTY = "难度"
CONF_GO_BATTLE = "点前往挑战"
CONF_SWIPE_MAX = "最多滑动次数"

TABS = ("日常挑战", "试炼挑战", "限时活动")
DIFFICULTIES = ("噩梦", "地狱", "炼狱", "修罗")

# 区域（0–1 相对坐标，按 1487x836 客户区量取）
TITLE_AREA = (0.02, 0.10, 0.45, 0.22)        # 左上角副本标题「[凶影追缉]」
CARD_NAME_AREA = (0.02, 0.63, 0.98, 0.79)    # boss 卡名条带
DETAIL_NAME_AREA = (0.70, 0.07, 1.0, 0.15)   # 详情页右上 boss 名
DETAIL_DESC_AREA = (0.68, 0.28, 1.0, 0.38)   # 详情页正文首行「修罗难度下…」
DIFFICULTY_AREA = (0.02, 0.22, 0.30, 0.78)   # 详情页左列难度
BATTLE_BTN_AREA = (0.60, 0.74, 1.0, 0.88)    # 右下「连续战斗 / 前往挑战」

# 横滑：2026-12-05 整流程采样的两次拖拽都在 y≈0.57–0.60，
# 从 0.79 拖到 0.16（949px / 691ms）与 0.75→0.21（792px / 825ms）
SWIPE_Y = 0.58
SWIPE_FROM = 0.79
SWIPE_TO = 0.16
# 450ms 太快会被当成甩动、列表回弹；采样实测 691ms / 825ms
SWIPE_SECONDS = 0.9
SWIPE_SETTLE = 1.5
SCROLL_LADDER = ("前台滚轮", "真实拖拽", "消息滚轮", "翻页键", "框架拖拽")
SWIPE_WAIT = 4.0

# 翻页手段：滚轮 10 格 ≈ 前进 1 张卡（约 270px），一屏 5 张要 ~50 格；
# 实际取 40 格 ≈ 推进 4 张，前后各留 1 张重叠，翻页不会漏掉目标
WHEEL_CLICKS = 40
SCROLL_VERIFY = 2.0

# boss 卡实测顺序（2026-12-04 采样的 00008 帧 + 两次实跑日志拼接，从左到右）
# 「白忒」是滑动中 OCR 读到的噪声（用户确认列表里不存在该 boss），已剔除
BOSS_ORDER = (
    "亚克", "暗渡者", "阿帕忒", "库卢鲁", "菲彼安", "惠特妮", "尼可娜娜",
    "莎朗", "猎焰者·赫妍", "炼狱津", "诡饲鸦主·柯洛洛", "刺血大公·赫尔基德",
    "巡夜星姬·夜离",
)
# 实测 OCR 会把「诡伺鸦主·柯洛罗」读成「诡饲鸦主·柯洛洛」，两种写法都要能命中
BOSS_ALIASES = {"诡饲鸦主·柯洛洛": "诡伺鸦主·柯洛罗"}
BOSS_ANY = "（不指定）"
CONF_BOSS_PREFIX = "指定boss@"  # 每个起始boss 一份候选清单，做二级联动


def boss_key(start):
    """起始 boss 对应的「指定boss」配置键。"""
    return f"{CONF_BOSS_PREFIX}{start}"


def boss_chain(start):
    """起始 boss 及其右边的所有 boss（含自身）。"""
    if start in BOSS_ORDER:
        return list(BOSS_ORDER[BOSS_ORDER.index(start):])
    return list(BOSS_ORDER)


# 卡面上会 OCR 出来、但不是 boss 名的词
NAME_SKIP = {
    "修罗", "噩梦", "地狱", "炼狱", "普通", "困难", "简单",
    "挑战", "活动", "奖励", "通关", "难度", "相性", "技能",
    "前往挑战", "连续战斗", "点击空白处返回",
}

GO_BATTLE_FALLBACK = (0.88, 0.82)  # 「前往挑战」按钮中心（OCR 失败时兜底）

# ---- 连续战斗段（2026-12-05 22:22:34–22:23:13 整流程采样） ----
# 详情页右下「连续战斗」→ 场次弹框「开始战斗」→ 战斗界面里套预设、点「战斗」开打
# → 点「连续战斗中」右侧的退出按钮退出连战。退出后游戏自己在后台把场次打完，
# 所以脚本到这一步就结束：不循环、不等结算、不数次数。
CHAIN_BTN = (0.746, 0.823)        # 详情页右下「连续战斗」
CHAIN_START_FALLBACK = (0.503, 0.744)  # 场次弹框里的「开始战斗」（OCR 失败时兜底）
PANEL_BTN = (0.944, 0.724)        # 战斗界面右上「全部角色」面板
PRESET_SLOT = (0.228, 0.285)      # 面板里的第一套配队预设
FIGHT_BTN = (0.880, 0.843)        # 战斗界面右下「战斗」
QUIT_CHAIN = (0.941, 0.164)       # 「连续战斗中」右侧的退出按钮
CHAIN_BATTLE_TEXT = "连续战斗中"
CHAIN_ENTER_TIMEOUT = 45.0        # 点开始战斗后等战斗界面（采样约 6 秒）

# 点卡片的落点：采样里用户点的是卡片中上部，不是卡名文字
CARD_TAP_Y = 0.542   # 挑战页副本卡片（采样点 0.180, 0.542）
BOSS_TAP_Y = 0.520   # WANTED 列表里 boss 卡片（采样点 0.811, 0.520）


class GrimTask(EtheriaTaskMixin, EtheriaOneTimeTask):
    takeover = False         # 默认关：低级鼠标钩子会让光标发涩（2026-12-07 用户反馈「鼠标都无法移动」）
    start_from_home = True   # 从主城进副本
    frozen_retry = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "副本挑战"
        self.group_name = "伊瑟日常"
        self.description = "日常挑战 → 凶影追缉 → 横滑选 boss（只选起始boss及其右侧）→ 进 boss 详情"
        self.default_config.update({
            CONF_TAB: "日常挑战",
            CONF_DUNGEON: "凶影追缉",
            CONF_START_BOSS: "尼可娜娜",
            CONF_BOSS: BOSS_ANY,  # 旧键，只为兼容老配置保留
            CONF_DIFFICULTY: "修罗",
            CONF_GO_BATTLE: False,
            CONF_SWIPE_MAX: 12,
            **{boss_key(boss): BOSS_ANY for boss in BOSS_ORDER},
        })
        self.config_type.update({
            CONF_TAB: {"type": "drop_down", "options": list(TABS)},
            CONF_START_BOSS: {"type": "drop_down", "options": list(BOSS_ORDER)},
            CONF_BOSS: {"type": "drop_down", "options": [BOSS_ANY]},
            CONF_DIFFICULTY: {"type": "drop_down", "options": list(DIFFICULTIES)},
            CONF_SWIPE_MAX: {"min": 1, "max": 30},
            **{boss_key(boss): {"type": "drop_down", "options": [BOSS_ANY] + boss_chain(boss)}
               for boss in BOSS_ORDER},
        })
        self.config_description.update({
            CONF_TAB: "副本所在的挑战页签",
            CONF_DUNGEON: "要进的副本卡片名称（按 OCR 精确匹配）",
            CONF_START_BOSS: "选 boss 的范围下界：只选这张【以及它右边的】。选「尼可娜娜」就跳过亚克、惠特妮",
            CONF_BOSS: "旧版配置项，已由「起始boss」联动清单取代",
            CONF_DIFFICULTY: "详情页左列的难度，读到就点一下（已是该难度时点了也不变）",
            CONF_GO_BATTLE: "选完 boss 是否走完整条连续战斗：进战斗、套预设、开打、退出连战（默认只停在详情页，避免误耗体力）",
            CONF_SWIPE_MAX: "最多翻页多少次就放弃（一次约推进 4–5 张卡；13 只 boss 通常 3 次内命中）",
            **{boss_key(boss): "不指定 = 从起始 boss 起向右取第一只；也可以精确指定它右侧任意一只"
               for boss in BOSS_ORDER},
        })

    # ---------------- 配置迁移 ----------------

    def _migrate_legacy_boss(self):
        """旧版只有一个「指定boss」，迁进当前起始boss 那份清单。"""
        try:
            legacy = str(self.config.get(CONF_BOSS, "") or "").strip()
            if not legacy or legacy == BOSS_ANY:
                return
            start = str(self.config.get(CONF_START_BOSS, "") or "").strip()
            if start in BOSS_ORDER and legacy in boss_chain(start):
                key = boss_key(start)
                if self.config.get(key) in (None, BOSS_ANY):
                    self.config[key] = legacy
            self.config[CONF_BOSS] = BOSS_ANY
        except Exception as error:
            self.log_info(f"旧 boss 配置迁移跳过：{type(error).__name__}: {error}")

    # ---------------- 入口 ----------------

    def run(self, *args, **kwargs):
        try:
            self._migrate_legacy_boss()
            self.bring_game_front()
            self.do_run()
        except TaskDisabledException:
            self.log_info("任务被手动停止")
            raise
        except CannotFindException as error:
            self.record_failure(error)
            self.log_error(f"凶影追缉中断：{error}")
            return False
        except Exception as error:
            self.record_failure(error)
            self.log_error("凶影追缉任务异常结束", error)
            return False
        self.log_completion("凶影追缉任务完成")
        return True

    def do_run(self):
        self.stage(type(self).__name__ + " · 开始")
        dungeon = str(self.config.get(CONF_DUNGEON, "凶影追缉") or "凶影追缉").strip()
        tab = str(self.config.get(CONF_TAB, "日常挑战") or "日常挑战").strip()
        start_boss = str(self.config.get(CONF_START_BOSS, "尼可娜娜") or "").strip()
        if start_boss not in BOSS_ORDER:
            start_boss = BOSS_ORDER[0]
        # 二级联动：指定boss 读的是「当前起始boss」那一份清单
        exact_boss = str(self.config.get(boss_key(start_boss), "") or "").strip()
        if exact_boss == BOSS_ANY:
            exact_boss = ""
        if not exact_boss:
            legacy = str(self.config.get(CONF_BOSS, "") or "").strip()
            if legacy and legacy != BOSS_ANY and legacy in boss_chain(start_boss):
                exact_boss = legacy
                self.log_info(f"沿用旧配置里的指定boss「{legacy}」")
        if exact_boss and exact_boss not in boss_chain(start_boss):
            self.log_info(f"「{exact_boss}」不在起始boss「{start_boss}」及其右侧，忽略，按范围取第一只")
            exact_boss = ""
        difficulty = str(self.config.get(CONF_DIFFICULTY, "修罗") or "").strip()
        go_battle = bool(self.config.get(CONF_GO_BATTLE, False))
        swipe_max = int(self.config.get(CONF_SWIPE_MAX, 8) or 8)

        scope = (f"指定「{exact_boss}」" if exact_boss
                 else (f"「{start_boss}」及其右侧" if start_boss else "第一张起"))
        self.log_info(f"开始：副本「{dungeon}」，页签「{tab}」，范围 {scope}，难度「{difficulty}」")

        self.go_to_main_city()
        self.enter_list(dungeon, tab)

        box, name = self.find_boss(exact_boss, start_boss, swipe_max)
        self.log_info(f"选中 boss：{name}")
        self.open_detail(box, name)

        if difficulty:
            self.click_difficulty(difficulty)
            self.verify_detail_name(name)

        if go_battle:
            self.run_chain_battle()
        else:
            self.log_info("已停在 boss 详情页（配置里把「点前往挑战」打开就会继续往下走）")

    # ---------------- 进副本 ----------------

    def is_list_page(self, dungeon):
        """boss 列表页判据：左上角出现副本标题。

        不能用「卡名条带有字」当判据 —— 挑战页的副本卡片名（凶影追缉/熔断禁区/
        觉醒试炼/异格回响）也落在同一条带里，会把「没点进去」当成「已进去」。
        """
        for text in self.text_names(area=TITLE_AREA) or ():
            text = (text or "").strip()
            if not text:
                continue
            if dungeon and dungeon in text:
                return True
            if "CHALLENGE" in text.upper():
                return True
        return False

    def enter_list(self, dungeon, tab):
        if self.is_list_page(dungeon):
            self.log_info(f"已经在「{dungeon}」页")
            return
        self.open_challenge()
        self.select_tab(tab)
        self.click_dungeon_card(dungeon)
        if not self.wait_found(lambda: self.is_list_page(dungeon), time_out=12):
            self.dump_texts(f"点副本卡片「{dungeon}」后左上角没出现副本标题")
            raise CannotFindException(f"点「{dungeon}」后没进入 boss 列表页")
        if not self.wait_found(lambda: bool(self.boss_names()), time_out=8):
            self.dump_texts(f"在「{dungeon}」列表页没读到 boss 卡名")
            raise CannotFindException(f"「{dungeon}」列表页没读到任何 boss 卡片")

    def click_dungeon_card(self, dungeon):
        """点挑战页的副本卡片：x 取卡名中心，y 用卡片中部。

        2026-12-05 实测踩过：按 OCR 文字框中心点（落点 y≈0.69，正压在卡名上）
        游戏没反应，页面停在挑战页；采样里用户点的是 (0.180, 0.542)，卡片中上部。
        """
        box = (self.find_exact(dungeon, area=CARD_NAME_AREA)
               or self.find_text(dungeon, area=CARD_NAME_AREA)
               or self.find_text(dungeon))
        if not box:
            self.dump_texts(f"挑战页没读到副本卡片「{dungeon}」")
            raise CannotFindException(f"挑战页没找到副本卡片「{dungeon}」")
        width = self.frame_size()[0]
        # x 取卡片中心（不是文字框左缘）：长卡名「巡夜星姬·夜离」的左缘可能落在上一张卡上
        self.tap_real((box.x + max(1.0, float(getattr(box, "width", 0) or 0)) / 2.0) / float(width),
                      CARD_TAP_Y, after_sleep=0.15, name=f"副本卡片 {dungeon}")

    def open_challenge(self):
        if self.has_any(TABS, area=TAB_AREA):
            return
        box = self.find_exact("挑战", area=BOTTOM_NAV_STRICT)
        if box:
            self.tap_box_real(box, after_sleep=0.15, name="底栏挑战")
        else:
            self.log_info("底栏没读到「挑战」，直接等页面切换")
        if not self.wait_screen(TABS, time_out=15, area=TAB_AREA):
            raise CannotFindException("点击「挑战」后没看到挑战页签")

    def select_tab(self, tab):
        if not tab:
            return
        box = self.find_exact(tab, area=TAB_AREA)
        if not box:
            return
        self.tap_box_real(box, after_sleep=0.15, name=f"页签 {tab}")
        if not self.wait_found(lambda: bool(self.boss_names()), time_out=3):
            self.log_info(f"点了页签「{tab}」但还没看到列表内容，交给后面的等待判据")

    # ---------------- 选 boss ----------------

    def boss_names(self):
        """OCR 卡名条带，返回 [(box, name)]，按 x 从左到右排。"""
        pairs = []
        for box in self.read_boxes(area=CARD_NAME_AREA) or []:
            text = (getattr(box, "name", "") or "").strip()
            if not (2 <= len(text) <= 12):
                continue
            if any(ch.isascii() and ch.isalpha() for ch in text):
                continue
            if not all("\u4e00" <= ch <= "\u9fff" or ch in "·-—" for ch in text):
                continue
            if text in NAME_SKIP:
                continue
            pairs.append((box, text))
        pairs.sort(key=lambda item: item[0].x)
        return pairs

    def name_hit(self, name, target):
        if not target or not name:
            return False
        target = BOSS_ALIASES.get(target, target)
        return target in name or name in target or BOSS_ALIASES.get(name, "") == target

    # ---------------- 翻页 ----------------

    def scroll_methods(self):
        """翻页手段顺序；已经验证有效的那种排最前。"""
        methods = list(SCROLL_LADDER)
        known = getattr(self, "_scroll_method", None)
        if known in methods:
            methods.remove(known)
            methods.insert(0, known)
        return methods

    def use_scroll_method(self, name, direction):
        clicks = -WHEEL_CLICKS * direction
        if name == "前台滚轮":
            self.wheel_client_real((0.46, SWIPE_Y), clicks, interval=0.02,
                                   after_sleep=0.25 + 0.02 * abs(clicks))
        elif name == "真实拖拽":
            self.swipe_screen(direction)
        elif name == "消息滚轮":
            self.wheel_client_real((0.46, SWIPE_Y), clicks, interval=0.15, after_sleep=0.25)
        elif name == "翻页键":
            self.bring_game_front()
            self.send_key("pagedown" if direction > 0 else "pageup", after_sleep=0.2)
        elif name == "框架拖拽":
            start, end = (SWIPE_FROM, SWIPE_TO) if direction > 0 else (SWIPE_TO, SWIPE_FROM)
            self.post_swipe(start, SWIPE_Y, end, SWIPE_Y, duration=SWIPE_SECONDS)

    def scroll_once(self, direction=1):
        """把列表翻一屏：几种手段逐个试，列表真的变了才算成功。

        direction > 0 看后面的 boss（向左拖 / 滚轮向下），< 0 回看前面的。
        """
        before = [name for _, name in self.boss_names()]
        # 「列表读空」和「列表翻不动」是两件事：读空时列表多半还在入场/加载，
        # 这时翻页会把列表拖到别处、还白等一轮。空就先等它出内容。
        if not before:
            if not self.wait_found(lambda: bool(self.boss_names()), time_out=4):
                self.log_info("列表一直是空的（还在加载或没进对页），这轮不翻页")
                return False
            before = [name for _, name in self.boss_names()]

        def moved():
            now = [n for _, n in self.boss_names()]
            # 读空不算「动了」：空列表被当成新页面会把翻页判据骗成成功
            return bool(now) and now != before

        def attempt(name):
            try:
                self.use_scroll_method(name, direction)
            except Exception as error:
                self.log_info(f"翻页方式「{name}」异常（{error!r}）")
                return False
            if self.wait_found(moved, time_out=SCROLL_VERIFY):
                if getattr(self, "_scroll_method", None) != name:
                    self._scroll_method = name
                    self.log_info(f"翻页方式确定为：{name}")
                return True
            self.log_info(f"翻页方式「{name}」没让列表移动")
            return False

        # 阶梯：上次成功的先试，失败补一次；其余手法各试一次
        methods = self.scroll_methods()
        for index, name in enumerate(methods):
            if self.stop_requested():
                raise TaskDisabledException("手动停止")
            if attempt(name):
                return True
            if index == 0 and attempt(name):
                return True
        self.log_info("五种翻页手法（" + "、".join(methods) + "）都没让列表移动")
        return False

    def swipe_screen(self, direction):
        """direction > 0 看后面的 boss（向左拖），< 0 回看前面的。

        必须走前台物理拖拽：PostMessage 合成消息在游戏窗口失焦时根本不被消费，
        列表一动不动（2026-12-05 实测）。
        """
        if direction > 0:
            x1, x2 = SWIPE_FROM, SWIPE_TO
        else:
            x1, x2 = SWIPE_TO, SWIPE_FROM
        if not self.bring_game_front():
            self.log_info("游戏窗口没拿到前台，这次拖动跳过（前台拿不到，拖了也白拖）")
            return False
        self.post_swipe(x1, SWIPE_Y, x2, SWIPE_Y, duration=SWIPE_SECONDS)
        self.sleep(0.3)  # 列表还要停一下，下一步 find_boss 会读 boss 卡
        return True

    def find_boss(self, exact_boss, start_boss, swipe_max):
        """从最左端开始逐屏往右找。

        - 填了「指定boss」→ 卡名命中就用它；
        - 否则按「起始boss」划范围：这张卡（以及同屏它在右边的兄弟卡）起算，
          它左边的卡直接跳过；一路往右翻，先遇到的那张就是结果。
        """
        for step in range(swipe_max + 1):
            if self.stop_requested():
                raise TaskDisabledException("手动停止")
            pairs = self.boss_names()
            names = [name for _, name in pairs]
            if names:
                self.log_info(f"第 {step + 1} 屏：{names}")

            if exact_boss:
                for box, name in pairs:
                    if self.name_hit(name, exact_boss):
                        return box, name
            elif start_boss:
                for index, (box, name) in enumerate(pairs):
                    if self.name_hit(name, start_boss):
                        right = names[index:]
                        self.log_info(f"起点「{name}」在屏内第 {index + 1} 位，"
                                      f"本屏候选（含它及其右侧）：{right}")
                        return box, name
            else:
                if pairs:
                    return pairs[0]

            if step == swipe_max:
                break
            if not self.scroll_once(1):
                self.log_info("往右翻不动了（列表到底）")
                break

        raise CannotFindException(
            f"没找到 boss：指定「{exact_boss}」" if exact_boss else f"没找到起始 boss「{start_boss}」"
        )

    # ---------------- 详情页 ----------------

    def open_detail(self, box, fallback_name):
        # 落点用卡片中部（采样 0.811,0.520）；x 取卡名文字框中心，不用左缘
        width = self.frame_size()[0]
        self.tap_real((box.x + max(1.0, float(getattr(box, "width", 0) or 0)) / 2.0) / float(width),
                      BOSS_TAP_Y, after_sleep=0.15, name=f"boss 卡 {fallback_name}")
        if not self.wait_found(lambda: self.has_text("前往挑战"), time_out=12):
            self.dump_texts(f"点 boss 卡「{fallback_name}」后没看到详情页")
            raise CannotFindException("没有进入 boss 详情页（未看到「前往挑战」）")

    def click_difficulty(self, difficulty):
        """点左列难度，并用详情页正文「X难度下…」核对；没切换就补按一次，仍不行只记日志。"""
        box = self.find_exact(difficulty, area=DIFFICULTY_AREA)
        if not box:
            self.log_info(f"左列没读到难度「{difficulty}」，按当前选中的继续")
            return

        def switched():
            return f"{difficulty}难度" in "".join(self.text_names(area=DETAIL_DESC_AREA) or ())

        outcome = self.press_and_confirm(
            f"难度 {difficulty}",
            press=lambda: self.tap_box_real(box, after_sleep=0.2, name=f"难度 {difficulty}"),
            confirmed=switched,
            still_before=lambda: bool(self.find_exact(difficulty, area=DIFFICULTY_AREA)),
        )
        if outcome:
            self.log_info(f"难度已切到「{difficulty}」（按 {outcome.presses} 次，{outcome.reason}）")
        else:
            self.log_info(f"难度没能确认切到「{difficulty}」（{outcome.reason}），"
                          f"当前正文：{self.text_names(area=DETAIL_DESC_AREA)}")

    def verify_detail_name(self, expected):
        texts = [(t or "").strip() for t in (self.text_names(area=DETAIL_NAME_AREA) or ())]
        texts = [t for t in texts if t]
        if not texts:
            return
        if any(expected in t or t in expected for t in texts):
            self.log_info(f"详情页 boss 名核对通过：{texts}")
        else:
            self.log_info(f"详情页 boss 名与预期不一致：读到 {texts}，预期含「{expected}」")

    def tap_go_battle(self):
        """备用路径：只点「前往挑战」停在准备页，不走连续战斗。"""
        box = self.find_exact("前往挑战", area=BATTLE_BTN_AREA)
        if box:
            self.tap_box_real(box, after_sleep=0.15, name="前往挑战")
        else:
            self.tap_real(*GO_BATTLE_FALLBACK, after_sleep=0.15, name="前往挑战(坐标兜底)")
        if not self.wait_found(lambda: not self.has_text("前往挑战", area=BATTLE_BTN_AREA), time_out=8):
            self.log_info("点了「前往挑战」但按钮 8 秒内还在，可能没点上（后面仍会继续）")

    # ---------------- 连续战斗 ----------------

    def run_chain_battle(self):
        """详情页 → 连续战斗 → 战斗里套预设、开打 → 退出连战，然后结束。

        退出连战之后游戏自己在后台把场次打完，脚本不循环、不等结算、不数次数。
        """
        self.start_chain()
        if not self.wait_chain_battle():
            self.dump_texts("点「开始战斗」后没进战斗界面")
            raise CannotFindException(f"没进战斗界面（未看到「{CHAIN_BATTLE_TEXT}」）")
        self.apply_battle_preset()
        self.tap_fight()
        self.quit_chain()
        self.log_info("已退出连续战斗，剩余场次由游戏后台打完，任务结束")

    def start_chain(self):
        """详情页右下「连续战斗」→ 场次弹框（场次用游戏当前值，不调整）→「开始战斗」。"""
        box = self.find_exact("连续战斗", area=BATTLE_BTN_AREA)
        if box:
            self.tap_box_real(box, after_sleep=0.15, name="连续战斗")
        else:
            self.tap_real(*CHAIN_BTN, after_sleep=0.15, name="连续战斗(坐标兜底)")
        # 点完必须弹出场次框（里面有「开始战斗」）；没弹就是这一下没点上，补按一次再判死
        if not self.wait_found(lambda: bool(self.find_exact("开始战斗")), time_out=4):
            self.log_info("没等到场次弹框，再点一次「连续战斗」")
            self.tap_real(*CHAIN_BTN, after_sleep=0.15, name="连续战斗(重试)")
            if not self.wait_found(lambda: bool(self.find_exact("开始战斗")), time_out=4):
                raise CannotFindException("点「连续战斗」后没弹出场次框（没看到「开始战斗」）")
        start = self.find_exact("开始战斗")
        if start:
            self.tap_box_real(start, after_sleep=0.15, name="开始战斗")
        else:
            self.tap_real(*CHAIN_START_FALLBACK, after_sleep=0.15, name="开始战斗(坐标兜底)")

    def wait_chain_battle(self):
        """等「连续战斗中」出现；期间弹的战前确认框由基类逻辑顺带点掉。"""
        return self.wait_battle_start((CHAIN_BATTLE_TEXT,), time_out=CHAIN_ENTER_TIMEOUT)

    def apply_battle_preset(self):
        """战斗界面里套配队预设：右上角面板 → 点第一套预设 → 覆盖提示点确定。"""
        self.tap_real(*PANEL_BTN, after_sleep=0.15, name="全部角色面板")
        # 面板没打开时，下一步会点到战斗界面空地，还可能把界面拖走；先确认右上角出现了「预设」
        if not self.wait_found(lambda: bool(self.find_text("预设", area=(0.52, 0.02, 1.0, 0.58))),
                               time_out=4):
            self.log_info("没在右上角看到「预设」，面板可能没打开（这一步会点空）")
        self.tap_real(*PRESET_SLOT, after_sleep=0.15, name="配队预设")
        self.confirm_preset_popup()

    def tap_fight(self):
        """点战斗界面右下「战斗」开打；点完看按钮是否消失，没变就补按一次。"""
        box = self.find_exact("战斗", area=BATTLE_BTN_AREA)
        if not box:
            self.tap_real(*FIGHT_BTN, after_sleep=0.15, name="战斗(坐标兜底)")
            return
        for tries in range(2):
            self.tap_box_real(box, after_sleep=0.15, name=f"战斗({tries + 1})")
            if self.wait_found(lambda: not self.has_text("战斗", area=BATTLE_BTN_AREA), time_out=4):
                return
            self.log_info("「战斗」按钮还在，补按一次")
        self.log_info("点两次「战斗」按钮都还在，交给后面的连战判据")

    def quit_chain(self):
        """点「连续战斗中」右侧的退出按钮：退出连战模式，当前这场照常打完。"""
        self.tap_real(*QUIT_CHAIN, after_sleep=0.2, name="退出连续战斗")
        if not self.wait_found(lambda: not self.has_text(CHAIN_BATTLE_TEXT), time_out=5):
            self.log_info(f"点了退出但「{CHAIN_BATTLE_TEXT}」还在，可能没点上")
        self.close_popup()

    def close_popup(self):
        """关掉可能挡在前面的提示框（原版 ``close_popup``）：有「确定」就点，否则点空白。"""
        for word in ("确定", "点击空白处继续", "关闭"):
            box = self.find_text(word)
            if box:
                self.click(box, after_sleep=0.15, name=f"关弹窗 {word}")
                return True
        self.click_rel(0.500, 0.560, after_sleep=0.15, name="关弹窗(点空白)")
        return False
