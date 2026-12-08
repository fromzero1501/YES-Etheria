"""凶影追缉（副本挑战）：挑战 → 副本卡片 → 横排 boss 卡左右翻页选 → boss 详情 →（可选）连续战斗。

移植自 ok-Etheria ``src/tasks/GrimTask.py``（636 行）。流程、坐标、翻页阶梯、判据全部保留。

流程::

    底栏「挑战」→ 页签「日常挑战」→ 点卡片「凶影追缉」（卡名在 y≈0.635）
    → 该副本的 WANTED 横排 boss 卡（一屏约 5 张，向左拖 = 看后面的 boss）
    → 点某张 boss 卡（卡名条带 y≈0.70）
    → boss 详情页：左列难度「噩梦/地狱/炼狱/修罗」，右下「连续战斗」「前往挑战」

挑选规则（2026-12-08 用户口径）：**点哪张打哪张**，不再按「起始boss 及其右侧」划范围；
「副本挑战」页选中的 boss / 难度 / 连战场次会写进本任务配置，任务按配置去找。
"""

from __future__ import annotations

import re

from ok import CannotFindException, TaskDisabledException

from src.tasks.EtheriaOneTimeTask import EtheriaOneTimeTask
from src.tasks.etheria.common import BOTTOM_NAV_STRICT, EtheriaTaskMixin
from src.tasks.etheria.DungeonTask import TAB_AREA
from src.utils.ocr_utils import normalize_ocr_text

CONF_TAB = "页签"
CONF_DUNGEON = "副本名称"
CONF_BOSS = "指定boss"
CONF_DIFFICULTY = "难度"
CONF_GO_BATTLE = "点前往挑战"
CONF_SWIPE_MAX = "最多滑动次数"
#: 连战打几场。设置入口在「副本挑战」页（队列），那里把次数写进这个键（2026-12-08 用户口径）
CONF_CHAIN_COUNT = "连续战斗场次"

TABS = ("日常挑战", "试炼挑战", "限时活动")
DIFFICULTIES = ("噩梦", "地狱", "炼狱", "修罗")

# 区域（0–1 相对坐标，按 1487x836 客户区量取）
TITLE_AREA = (0.02, 0.10, 0.45, 0.22)        # 左上角副本标题「[凶影追缉]」
CARD_NAME_AREA = (0.02, 0.63, 0.98, 0.79)    # boss 卡名条带（凶影追缉 boss 卡、觉醒试炼角色卡）
# 不同副本的第二级卡名条带位置不一样，按「先常见、后少见」逐带试读，读到就停：
#   20261208_113658 采样（用户把四个副本都点了一遍）实量
#   CARD_NAME_AREA  y0.711（觉醒试炼 角色名：幻音千明/杜兰铎/RC77/善雅/缬草/…）
#   MID_CARD_AREA   y0.445–0.505（秘闻调查 INV-22…INV-25）
#   HIGH_CARD_AREA  y0.366–0.416（源点前哨 属性卡：妖异/虚空/破序/恒定）
#                   y0.34–0.38  （熔断禁区 boss 卡：奥洛拉/维斯佩拉/重构兵祸/多琪）
MID_CARD_AREA = (0.02, 0.38, 0.98, 0.52)
HIGH_CARD_AREA = (0.24, 0.30, 0.94, 0.46)
CARD_BANDS = (CARD_NAME_AREA, MID_CARD_AREA, HIGH_CARD_AREA)
DETAIL_NAME_AREA = (0.68, 0.16, 1.0, 0.26)   # 详情页右上 boss 名（旧框 y0.07–0.15 读到的只有顶部资源数字 147433182，真名在 y0.197–0.236）
DETAIL_DESC_AREA = (0.68, 0.28, 1.0, 0.38)   # 详情页正文首行「修罗难度下…」
DIFFICULTY_AREA = (0.02, 0.22, 0.30, 0.78)   # 详情页左列难度
BATTLE_BTN_AREA = (0.60, 0.74, 1.0, 0.88)    # 右下「连续战斗 / 前往挑战」

# 裁图识别区（crop=True）—— 零漏验证口径：整帧在该块读到判据词的那些帧为基准，
# 裁「外扩 3%」（框架 crop_pad）后逐词重识别必须 100% 命中；同块噪声（水印 SURVIVAL
# SYSTEMS、资源数字、×50）不参与统计。
#   样本 A：2026-12-08 10:30 boss 详情页单帧（1510x831，与现场分辨率一致）
#     DIFFICULTY_AREA / DETAIL_DESC_AREA / BATTLE_BTN_AREA 全命中
#   样本 B：screenshots/samples/20261208_111136（用户手点一次凶影追缉全过程，111 帧原尺寸，
#     覆盖挑战页→列表页→详情页→连战弹框→编队预设→战斗→退出；脚本
#     adaptive_probe/verify_grim_areas.py，落盘 adaptive_probe/grim_111136.json）
#     TITLE_AREA        23/23 帧（「凶影追缉」「CHALLENGE」）
#     CARD_NAME_AREA    36/36 帧（13 只 boss 卡名，翻页读名单最重的一处）
#     DETAIL_NAME_AREA   5/5  帧（新框 y0.16–0.26，旧框 y0.07–0.15 只读到 147433182）
#     DETAIL_DESC_AREA   5/5  帧（「修罗难度下…」「增加100%」）
#     DIFFICULTY_AREA   27/27 帧（噩梦/地狱/炼狱/修罗）
#     BATTLE_BTN_AREA   19/19 帧（详情页的「前往挑战/连续战斗/快速战斗」）
# 仍未开：start_chain 的「开始战斗」、wait_battle_fight 的整帧判据（要同时判「可上阵人数」消失
#   与「波次」还在，不是单块区域能表达）—— 两处保持整帧。两个判据的 area 都不许当整块判否的口子：
#   同判据的开/关必须同一个 area（如 is_list_page 的开与 enter_list 的复核都用 TITLE_AREA）。
#   样本 C：screenshots/samples/20261208_113658（用户把五个副本各点一遍，171 帧原尺寸）实量
#     四条二级卡带零漏（adaptive_probe/_verify_bands.py，裁「外扩 3%」后逐词重识别）：
#       HIGH_CARD_AREA  熔断禁区 boss 卡 25/25 帧（奥洛拉/维斯佩拉；OCR 会读成「奧洛拉」，
#                       靠 VARIANT_CHARS 比较时归一）、源点前哨 属性卡 6/6 帧
#       MID_CARD_AREA   秘闻调查 INV-22…25 19/19 帧
#       CARD_NAME_AREA  觉醒试炼 角色卡 25/25 帧（幻音千明/杜兰铎/RC77/善雅/缬草/…）
#     同批还量到：挑战页副本卡分两排（秘闻调查/源点前哨 在 y≈0.41），所以 find_dungeon_card
#     也要两带试读；觉醒试炼详情页是「快速战斗」不是「连续战斗」。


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
# 2026-12-08 采样（screenshots/samples/20261208_111136）实测：卡面写的是「诡饲鸦主·柯洛罗」，
# 5 帧全部如此，一次「柯洛洛」都没有出现；配置里沿用「柯洛洛」当显示名，别名负责把两者并起来。
BOSS_ALIASES = {
    "诡饲鸦主·柯洛洛": "诡饲鸦主·柯洛罗",
    "幻音干明": "幻音千明",      # OCR 把「千」读成「干」（20261208_113658 采样 61 帧里多次）
    "成守卡奇": "戌守卡奇",      # OCR 把「戌」读成「成」
}

# 裁图后 OCR 的繁简混读（熔断禁区卡名「奥洛拉」被测成「奧洛拉」，只差一个字形就判不中）。
# 只做比较用的等价替换，不改日志里显示的原样文字。
VARIANT_CHARS = str.maketrans({"奧": "奥", "維": "维", "爾": "尔", "婭": "娅", "緹": "缇"})
BOSS_ANY = "（不指定）"
# 2026-12-08 起直接选 boss：老的「起始boss + 指定boss@X」二级联动已收成单一「指定boss」，
# 这两个只是旧配置迁移时用的老键名。
CONF_START_BOSS_LEGACY = "起始boss"
CONF_BOSS_PREFIX = "指定boss@"

# 副本挑战页上五个副本的卡名/难度档（页面 `dungeon_page.DUNGEONS` 是同一套数据）。
# 任务侧只用它们出下拉选项；运行时还是按 OCR 读到的文字匹配，不做白名单硬校验。
DUNGEON_BOSSES = {
    "凶影追缉": BOSS_ORDER,
    "熔断禁区": ("重构兵祸", "多琪", "奥洛拉", "维斯佩拉"),
    "秘闻调查": ("INV-25",),
    "源点前哨": ("神狸", "妖异", "虚空", "破序", "恒定"),
    "觉醒试炼": ("幻音千明", "杜兰铎", "RC77", "善雅", "缬草",
                 "戌守卡奇", "黛纳", "蝰蛇", "谛听"),
}
DUNGEON_DIFFICULTIES = {
    "凶影追缉": DIFFICULTIES,
    "熔断禁区": ("地狱二", "地狱三", "地狱四", "炼狱"),
    "秘闻调查": (),
    "源点前哨": (),
    "觉醒试炼": ("噩梦", "地狱", "炼狱"),
}
ALL_BOSSES = tuple(dict.fromkeys(name for names in DUNGEON_BOSSES.values() for name in names))
ALL_DIFFICULTIES = tuple(
    dict.fromkeys(level for levels in DUNGEON_DIFFICULTIES.values() for level in levels)
)


# 卡面上会 OCR 出来、但不是 boss 名的词
NAME_SKIP = {
    "修罗", "噩梦", "地狱", "炼狱", "普通", "困难", "简单",
    "地狱二", "地狱三", "地狱四",
    "挑战", "活动", "奖励", "通关", "难度", "相性", "技能",
    "前往挑战", "连续战斗", "点击空白处返回",
}

GO_BATTLE_FALLBACK = (0.88, 0.82)  # 「前往挑战」按钮中心（OCR 失败时兜底）

# ---- 连续战斗段（2026-12-05 22:22:34–22:23:13 整流程采样） ----
# 详情页右下「连续战斗」→ 场次弹框「开始战斗」→ 战斗界面里套预设、点「战斗」开打
# → 点「连续战斗中」右侧的退出按钮退出连战。退出后游戏自己在后台把场次打完，
# 所以脚本到这一步就结束：不循环、不等结算、不数次数。
CHAIN_ENTRY_TEXTS = ("连续战斗", "快速战斗")   # 觉醒试炼详情页是「快速战斗」（2026-12-08 用户口径）
CHAIN_BTN = (0.746, 0.823)        # 详情页右下「连续战斗」（OCR 失败时兜底）
CHAIN_START_FALLBACK = (0.503, 0.744)  # 场次弹框里的「开始战斗」（OCR 失败时兜底）
CHAIN_BATTLE_TEXT = "连续战斗中"
CHAIN_ENTER_TIMEOUT = 45.0        # 点开始战斗后等界面（采样约 6 秒）

# ---- 编队页（上阵准备页）----
# 2026-12-08 12:07 那次真机跑到这里就结束了：点完场次弹框的「开始战斗」，游戏进的是**编队页**，
# 不是战斗界面。这一页同时显示「连续战斗中 1/1」和「波次 1/1」，所以这两个词都不能当「已开打」判据；
# 它真正的特征是最底下那行「可上阵人数 4/4」。（实测帧：采样 20261208_111136 的 00069/00073/00084、
# 以及用户 12:09 发来的编队页截图，均 1510×831）
LINEUP_TEXT = "可上阵人数"
LINEUP_AREA = (0.02, 0.62, 0.40, 0.78)   # 编队页左下「可上阵人数: 4/4」那一行（实测 1510×831）
PRESET_ICON = (0.948, 0.745)      # 编队页右侧「预设」钻石图标（OCR 读到「预设」x0.940–0.956 y0.733–0.756）
PRESET_ICON_AREA = (0.90, 0.70, 1.00, 0.80)   # 找「预设」二字的那一小块
PRESET_AREA = (0.02, 0.02, 0.40, 1.00)        # 点开后左侧预设栏：「选择编队」「预设阵容」「使用」「替换」都在里面
PRESET_USED_TEXT = "使用"          # 面板里每套阵容右侧的「使用」按钮
PRESET_USE = (0.220, 0.288)        # 第一套「使用」（实测 x0.205–0.235 y0.270–0.307）
PRESET_PANEL_TIMEOUT = 4.0         # 面板实测 1.5–2 s 才画出来（DungeonTask 的 PRESET_READY_WAIT=3.0 同理）
FIGHT_AREA = (0.82, 0.85, 0.98, 0.96)   # 编队页右下「战斗」按钮那一块
FIGHT_BTN = (0.888, 0.901)        # 编队页「战斗」（实测「战斗」框 x0.864–0.913 y0.875–0.928）
QUIT_CHAIN = (0.940, 0.166)       # 「连续战斗中 1/1」右侧那个**白色方框内箭头**图标＝退出连战（用户 2026-12-08 12:26 截图指正）；上面那个红色图标不是它
BATTLE_ONLY_TEXTS = ("队列行动中",)  # 只在真战斗界面出现的词（编队页没有）

# 点卡片的落点：采样里用户点的是卡片中上部，不是卡名文字
CARD_TAP_Y = 0.542   # 挑战页副本卡片（采样点 0.180, 0.542）
BOSS_TAP_Y = 0.520   # WANTED 列表里 boss 卡片（采样点 0.811, 0.520）

# 场次弹框（采样 20261208_111136 第 00038 帧，1510x831；14 帧弹框裁「外扩 3%」全读到
# 「设置连续战斗场次：N」）：标题「连续战斗」/ 页签 基础设置·进阶设置 / 星级 /
# 「设置连续战斗场次： N」/ 一行 [−] N ──●── 15 [+] [▶|] /「消耗 ×50」/「开始战斗」
CHAIN_COUNT_AREA = (0.40, 0.42, 0.63, 0.49)   # 「设置连续战斗场次：N」这一行
CHAIN_MINUS = (0.325, 0.545)     # 场次左边的「−」
CHAIN_PLUS = (0.634, 0.545)      # 场次右边的「+」
CHAIN_COUNT_MAX = 15             # 滑轨右端写死的上限
CHAIN_COUNT_RE = re.compile(r"(\d+)")


class GrimTask(EtheriaTaskMixin, EtheriaOneTimeTask):
    takeover = False         # 默认关：低级鼠标钩子会让光标发涩（2026-12-07 用户反馈「鼠标都无法移动」）
    start_from_home = True   # 从主城进副本
    frozen_retry = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "副本挑战"
        self.group_name = "伊瑟日常"
        self.description = "日常挑战 → 副本卡片 → 横滑找指定 boss → boss 详情 → 难度 → 连战场次 → 前往挑战"
        self.default_config.update({
            CONF_TAB: "日常挑战",
            CONF_DUNGEON: "凶影追缉",
            CONF_BOSS: BOSS_ANY,
            CONF_DIFFICULTY: "修罗",
            CONF_GO_BATTLE: True,
            CONF_SWIPE_MAX: 12,
            CONF_CHAIN_COUNT: 1,
        })
        self.config_type.update({
            CONF_TAB: {"type": "drop_down", "options": list(TABS)},
            CONF_BOSS: {"type": "drop_down", "options": [BOSS_ANY] + list(ALL_BOSSES)},
            CONF_DIFFICULTY: {"type": "drop_down", "options": list(ALL_DIFFICULTIES)},
            CONF_SWIPE_MAX: {"min": 1, "max": 30},
            CONF_CHAIN_COUNT: {"min": 1, "max": CHAIN_COUNT_MAX},
        })
        # 设置入口只在「副本挑战」页（队列）：任务设定页那一侧不再展开这些行
        # （2026-12-08 用户要求「这个页面就是设置页，任务设定页用这里的设置」）。
        for key in (CONF_TAB, CONF_DUNGEON, CONF_BOSS, CONF_DIFFICULTY,
                    CONF_GO_BATTLE, CONF_SWIPE_MAX, CONF_CHAIN_COUNT):
            self.config_type.setdefault(key, {})["hidden"] = True
        self.config_description.update({
            CONF_TAB: "副本所在的挑战页签",
            CONF_DUNGEON: "要进的副本卡片名称（按 OCR 精确匹配）",
            CONF_BOSS: "直接选哪只 boss（「副本挑战」页点哪张卡就写到这里）；「不指定」= 列表最左边那张",
            CONF_DIFFICULTY: "详情页左列的难度，读到就点一下（已是该难度时点了也不变）",
            CONF_GO_BATTLE: "默认开启：选完 boss 直接走完整条连续战斗（进战斗、套预设、开打、退出连战），会消耗体力；关掉就只停在 boss 详情页供核对",
            CONF_SWIPE_MAX: "最多翻页多少次就放弃（一次约推进 4–5 张卡；13 只 boss 通常 3 次内命中）",
            CONF_CHAIN_COUNT: "连续战斗打几场（1–15）；「副本挑战」页的队列次数写到这里，跑的时候按它把游戏弹框的场次调成一致",
        })

    # ---------------- 配置迁移 ----------------

    def _migrate_legacy_boss(self):
        """老配置收口：把「起始boss」+「指定boss@X」二级联动并成单一「指定boss」。

        2026-12-08 起不再按范围挑 boss，点哪张打哪张；老键读一次就清掉。
        """
        try:
            current = str(self.config.get(CONF_BOSS, "") or "").strip()
            if not current or current == BOSS_ANY or current not in BOSS_ORDER:
                picked = ""
                for boss in BOSS_ORDER:
                    value = str(self.config.get(f"{CONF_BOSS_PREFIX}{boss}", "") or "").strip()
                    if value and value != BOSS_ANY:
                        picked = value
                        break
                if not picked:
                    legacy_start = str(self.config.get(CONF_START_BOSS_LEGACY, "") or "").strip()
                    if legacy_start in BOSS_ORDER:
                        picked = legacy_start
                if picked in BOSS_ORDER:
                    self.config[CONF_BOSS] = picked
                    self.log_info(f"旧配置迁移：指定boss → 「{picked}」")
            for boss in BOSS_ORDER:
                self.config.pop(f"{CONF_BOSS_PREFIX}{boss}", None)
            self.config.pop(CONF_START_BOSS_LEGACY, None)
            for boss in BOSS_ORDER:
                self.config_type.pop(f"{CONF_BOSS_PREFIX}{boss}", None)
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
        exact_boss = str(self.config.get(CONF_BOSS, "") or "").strip()
        if exact_boss == BOSS_ANY:
            exact_boss = ""
        if exact_boss and exact_boss not in ALL_BOSSES:
            self.log_info(f"「{exact_boss}」不在已知 boss 名单里，仍按卡名精确匹配去找")
        difficulty = str(self.config.get(CONF_DIFFICULTY, "修罗") or "").strip()
        go_battle = bool(self.config.get(CONF_GO_BATTLE, True))
        swipe_max = int(self.config.get(CONF_SWIPE_MAX, 8) or 8)

        scope = f"指定「{exact_boss}」" if exact_boss else "列表最左边那张"
        self.log_info(f"开始：副本「{dungeon}」，页签「{tab}」，{scope}，难度「{difficulty}」")

        self.go_to_main_city()
        self.enter_list(dungeon, tab)

        box, name = self.find_boss(exact_boss, swipe_max)
        self.log_info(f"选中 boss：{name}")
        self.open_detail(box, name)

        # 觉醒试炼这类副本，某个角色当天刷满后会停在「觉醒晶源：谛听已达上限」的详情页、
        # 右下没有战斗按钮。这不是故障，是「这个没法再打了」：正常结束，队列会接着跑下一项。
        if self.is_limit_reached():
            self.log_info(f"「{name}」{LIMIT_TEXT}，跳过（队列继续下一项）")
            return

        if difficulty:
            self.click_difficulty(difficulty)
            self.verify_detail_name(name)

        if go_battle:
            self.run_chain_battle()
        else:
            self.log_info("已停在 boss 详情页（「点前往挑战」被关掉了；打开就会继续往下走）")

    # ---------------- 进副本 ----------------

    # 觉醒试炼等副本「当天刷满」的判据字（详情页会写「觉醒晶源：谛听已达上限」，右下无战斗按钮）
    LIMIT_TEXT = "已达上限"

    def is_limit_reached(self):
        """详情页右下那块（按钮带）是否写着「已达上限」。

        只读一次裁图：没上限时那块是「前往挑战 / 连续战斗」，同样的地方被上限文案占住，
        所以「带内没有这两个按钮词、却有已达上限」就是刷满了。整帧再读一遍会多花一次全屏 OCR。
        """
        names = [(t or "").strip() for t in (self.text_names(area=BATTLE_BTN_AREA, crop=True) or ())]
        return any(self.LIMIT_TEXT in t for t in names)

    def is_list_page(self, dungeon):
        """boss 列表页判据：左上角出现副本标题。

        不能用「卡名条带有字」当判据 —— 挑战页的副本卡片名（凶影追缉/熔断禁区/
        觉醒试炼/异格回响）也落在同一条带里，会把「没点进去」当成「已进去」。
        """
        for text in self.text_names(area=TITLE_AREA, crop=True) or ():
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

        页签刚切过来时卡片还会重排，所以用 wait_value 边轮询边取框（取到就点，
        不再「先固定等一次页签生效、再读一次卡名」）。
        """
        box = self.find_dungeon_card(dungeon)
        if not box:
            self.dump_texts(f"挑战页没读到副本卡片「{dungeon}」")
            raise CannotFindException(f"挑战页没找到副本卡片「{dungeon}」")
        width = self.frame_size()[0]
        # x 取卡片中心（不是文字框左缘）：长卡名「巡夜星姬·夜离」的左缘可能落在上一张卡上
        self.tap_real((box.x + max(1.0, float(getattr(box, "width", 0) or 0)) / 2.0) / float(width),
                      CARD_TAP_Y, after_sleep=0, name=f"副本卡片 {dungeon}")

    def find_dungeon_card(self, dungeon):
        """轮询到副本卡片出现为止（6 秒），命中即返回文字框。

        挑战页上五个副本卡分两排：凶影追缉/熔断禁区/觉醒试炼/支线挑战在 y≈0.67，
        秘闻调查/源点前哨在 y≈0.41（20261208_113658 采样实量），所以两带都要试；
        最后兜底整帧读一次，免得漏在别的排版上。
        """
        def look():
            target = normalize_ocr_text(dungeon)
            for area in CARD_BANDS:
                # 一次读屏，先在本地找整词、再退到子串，避免同一块区域读两遍
                boxes = self.read_boxes(area=area, crop=True, name=f"找副本 {dungeon}")
                names = [normalize_ocr_text(getattr(b, "name", "") or "") for b in boxes]
                for box, name in zip(boxes, names):
                    if name == target:
                        return box
                for box, name in zip(boxes, names):
                    if target in name:
                        return box
            return self.find_text(dungeon)

        return self.wait_value(look, time_out=6, poll=0.25, label=f"副本卡片 {dungeon}")

    def open_challenge(self):
        if self.has_text("日常挑战", area=TAB_AREA, crop=True):
            return
        box = self.find_exact("挑战", area=BOTTOM_NAV_STRICT, crop=True)
        if box:
            self.tap_box_real(box, after_sleep=0, name="底栏挑战")
        else:
            self.log_info("底栏没读到「挑战」，直接等页面切换")
        if not self.wait_screen(TABS, time_out=15, area=TAB_AREA, crop=True):
            raise CannotFindException("点击「挑战」后没看到挑战页签")

    def select_tab(self, tab):
        if not tab:
            return
        box = self.find_exact(tab, area=TAB_AREA, crop=True)
        if not box:
            return
        self.tap_box_real(box, after_sleep=0, name=f"页签 {tab}")
        # 原来点完还要 wait_found(boss_names, 3) 确认「列表出来了」，但那一步是假确认：
        # 挑战页的副本卡名（凶影追缉/熔断禁区…）也落在 CARD_NAME_AREA 里、也不在 NAME_SKIP，
        # boss_names() 在没进列表时会照样返回非空 → 白花 1 次整屏 OCR 却什么也没确认。
        # 页签切换只需要一次过渡时间，紧接着 click_dungeon_card 的 wait_value 会轮询到卡片出现。

    # ---------------- 选 boss ----------------

    def boss_names(self, exact=""):
        """OCR 卡名条带，返回 [(box, name)]，按 x 从左到右排。

        副本不同、第二级卡名的条带位置不同（见 CARD_BANDS），逐带试读、读到就停。
        名字过滤会丢掉纯英文/数字（水印、资源数字），但**配置里指定的目标名例外**——
        觉醒试炼的「RC77」、秘闻调查的「INV-25」这类本来就不是中文。
        """
        fallback = []
        for area in CARD_BANDS:
            pairs = []
            for box in self.read_boxes(area=area, crop=True) or []:
                text = (getattr(box, "name", "") or "").strip()
                if not (2 <= len(text) <= 12):
                    continue
                if text in NAME_SKIP:
                    continue
                if exact and self.name_hit(text, exact):
                    pairs.append((box, text))
                    continue
                if any(ch.isascii() and ch.isalpha() for ch in text):
                    continue
                if not all("\u4e00" <= ch <= "\u9fff" or ch in "·-—" for ch in text):
                    continue
                pairs.append((box, text))
            if not pairs:
                continue
            pairs.sort(key=lambda item: item[0].x)
            if not exact:
                return pairs
            # 指定了目标：这个带里有它就交这个带；没有就先记下来当兜底，继续读下一条带
            # （目标可能在别的副本的条带上，不能因为第一带「有别的名字」就停）
            if any(self.name_hit(name, exact) for _, name in pairs):
                return pairs
            if not fallback:
                fallback = pairs
        return fallback

    def name_hit(self, name, target):
        if not target or not name:
            return False
        target = BOSS_ALIASES.get(target, target)
        # 裁图后 OCR 会把「奥洛拉」读成「奧洛拉」（繁简混读），只差一个字形就整张卡判不中，
        # 所以比较前先把这类同形异体字统一（不改日志里显示的原样文字）
        name_n = name.translate(VARIANT_CHARS)
        target_n = target.translate(VARIANT_CHARS)
        return (target_n in name_n or name_n in target_n
                or BOSS_ALIASES.get(name, "").translate(VARIANT_CHARS) == target_n)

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
            self.wheel_client_real((0.46, SWIPE_Y), clicks, interval=0.15, after_sleep=0)
        elif name == "翻页键":
            self.bring_game_front()
            self.send_key("pagedown" if direction > 0 else "pageup", after_sleep=0)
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

    def find_boss(self, exact_boss, swipe_max):
        """从最左端开始逐屏往右找。

        - 填了「指定boss」→ 卡名命中就用它（点哪张找哪张，2026-12-08 起不再按范围挑）；
        - 没填 → 取列表最左边那张。
        """
        for step in range(swipe_max + 1):
            if self.stop_requested():
                raise TaskDisabledException("手动停止")
            pairs = self.boss_names(exact_boss)
            names = [name for _, name in pairs]
            if names:
                self.log_info(f"第 {step + 1} 屏：{names}")

            if exact_boss:
                for box, name in pairs:
                    if self.name_hit(name, exact_boss):
                        return box, name
            elif pairs:
                return pairs[0]

            if step == swipe_max:
                break
            if not self.scroll_once(1):
                self.log_info("往右翻不动了（列表到底）")
                break

        raise CannotFindException(
            f"没找到 boss：指定「{exact_boss}」" if exact_boss else "列表里一张 boss 卡都没读到"
        )

    # ---------------- 详情页 ----------------

    def open_detail(self, box, fallback_name):
        # 落点用卡片中部（采样 0.811,0.520）；x 取卡名文字框中心，不用左缘
        width = self.frame_size()[0]
        self.tap_real((box.x + max(1.0, float(getattr(box, "width", 0) or 0)) / 2.0) / float(width),
                      BOSS_TAP_Y, after_sleep=0, name=f"boss 卡 {fallback_name}")
        if not self.wait_found(lambda: self.has_text("前往挑战", area=BATTLE_BTN_AREA, crop=True),
                               time_out=12):
            self.dump_texts(f"点 boss 卡「{fallback_name}」后没看到详情页")
            raise CannotFindException("没有进入 boss 详情页（未看到「前往挑战」）")

    def click_difficulty(self, difficulty):
        """点左列难度，并用详情页正文「X难度下…」核对；没切换就补按一次，仍不行只记日志。"""
        box = self.find_exact(difficulty, area=DIFFICULTY_AREA, crop=True)
        if not box:
            self.log_info(f"左列没读到难度「{difficulty}」，按当前选中的继续")
            return

        def switched():
            return f"{difficulty}难度" in "".join(
                self.text_names(area=DETAIL_DESC_AREA, crop=True) or ())

        outcome = self.press_and_confirm(
            f"难度 {difficulty}",
            press=lambda: self.tap_box_real(box, after_sleep=0, name=f"难度 {difficulty}"),
            confirmed=switched,
            still_before=lambda: bool(self.find_exact(difficulty, area=DIFFICULTY_AREA, crop=True)),
        )
        if outcome:
            self.log_info(f"难度已切到「{difficulty}」（按 {outcome.presses} 次，{outcome.reason}）")
        else:
            self.log_info(f"难度没能确认切到「{difficulty}」（{outcome.reason}），"
                          f"当前正文：{self.text_names(area=DETAIL_DESC_AREA, crop=True)}")

    def verify_detail_name(self, expected):
        texts = [(t or "").strip() for t in (self.text_names(area=DETAIL_NAME_AREA, crop=True) or ())]
        texts = [t for t in texts if t]
        if not texts:
            return
        if any(expected in t or t in expected for t in texts):
            self.log_info(f"详情页 boss 名核对通过：{texts}")
        else:
            self.log_info(f"详情页 boss 名与预期不一致：读到 {texts}，预期含「{expected}」")

    def tap_go_battle(self):
        """备用路径：只点「前往挑战」停在准备页，不走连续战斗。"""
        box = self.find_exact("前往挑战", area=BATTLE_BTN_AREA, crop=True)
        if box:
            self.tap_box_real(box, after_sleep=0, name="前往挑战")
        else:
            self.tap_real(*GO_BATTLE_FALLBACK, after_sleep=0, name="前往挑战(坐标兜底)")
        if not self.wait_found(
                lambda: not self.has_text("前往挑战", area=BATTLE_BTN_AREA, crop=True), time_out=8):
            self.log_info("点了「前往挑战」但按钮 8 秒内还在，可能没点上（后面仍会继续）")

    # ---------------- 连续战斗 ----------------

    def run_chain_battle(self):
        """详情页 → 连续战斗 → 场次弹框 → **编队页**（套预设）→ 战斗 → 退出连战，然后结束。

        2026-12-08 更正：点场次弹框的「开始战斗」之后进的是**编队页**，不是战斗界面；
        必须先在这一页点右侧「预设」把阵容套上，再点右下「战斗」才真的开打。
        退出连战之后游戏自己在后台把场次打完，脚本不循环、不等结算、不数次数。
        """
        self.start_chain()
        if not self.wait_lineup_page():
            self.dump_texts("点「开始战斗」后没进编队页")
            raise CannotFindException(f"没进编队页（未看到「{LINEUP_TEXT}」）")
        if not self.apply_battle_preset():
            self.log_info("这轮没套上预设，直接拿游戏当前阵容开打")
        self.tap_fight()
        if not self.wait_battle_fight():
            self.dump_texts("点「战斗」后没进战斗界面")
            raise CannotFindException(f"点「战斗」后没进战斗界面（「{LINEUP_TEXT}」还在）")
        self.quit_chain()
        # 用户 2026-12-08 口径：进战斗后不用等它打完，点退出连战、回主城就算完成
        self.log_info("已退出连续战斗，剩余场次由游戏后台打完；收尾回主城")
        if not self.go_to_main_city():
            self.log_info("没回到主城（本场已开打，任务照常结束）")

    def chain_count_target(self) -> int:
        """配置里的连战场次，钳进 1–15（游戏弹框的范围）。"""
        try:
            value = int(self.config.get(CONF_CHAIN_COUNT, 1))
        except (TypeError, ValueError):
            value = 1
        return max(1, min(CHAIN_COUNT_MAX, value))

    def read_chain_count(self):
        """弹框里「设置连续战斗场次：N」的 N；读不到返回 None（不猜）。"""
        for text in self.text_names(area=CHAIN_COUNT_AREA, crop=True):
            match = CHAIN_COUNT_RE.search(str(text))
            if match:
                return int(match.group(1))
        return None

    def set_chain_count(self, target: int) -> bool:
        """把场次弹框调到 target：点一次减/加号就重读一次确认。

        保守边界（2026-12-08）：**读不到那一行就一律不动**——宁可多打一场，
        也不能盲点加号把体力拉爆。
        """
        current = self.read_chain_count()
        if current is None:
            self.log_info("读不到「设置连续战斗场次」，保持游戏当前场次（不盲点加减）")
            return False
        if current != target:
            self.log_info(f"连续战斗场次：界面 {current} → 目标 {target}")
        for _ in range(CHAIN_COUNT_MAX + 4):
            if current == target:
                return True
            minus = current > target
            self.tap_real(*(CHAIN_MINUS if minus else CHAIN_PLUS), after_sleep=0,
                          name=f"场次{'−' if minus else '+'}")
            now = self.read_chain_count()
            if now is None:
                self.log_info("调场次时读不到数字了，停止调整（按界面当前值继续）")
                return False
            if now == current:
                self.log_info(f"点了场次按钮但数字没变（仍是 {now}），停止调整")
                return False
            current = now
        self.log_info(f"场次没调到 {target}（读到 {current}），按当前值继续")
        return current == target

    def start_chain(self):
        """详情页右下「连续战斗 / 快速战斗」→ 场次弹框（按「连续战斗场次」把场次调好）→「开始战斗」。

        凶影追缉/熔断禁区/秘闻调查/源点前哨 详情页右侧都是「连续战斗」；
        觉醒试炼走的是「快速战斗」（用户 2026-12-08：觉醒本按快速战斗考虑即可）。
        两个词任一读到就点，日志里按实际读到的词写。
        """
        box = None
        entry = ""
        for word in CHAIN_ENTRY_TEXTS:
            box = self.find_exact(word, area=BATTLE_BTN_AREA, crop=True)
            if box:
                entry = word
                break
        if box:
            self.tap_box_real(box, after_sleep=0, name=entry)
        else:
            entry = CHAIN_ENTRY_TEXTS[0]
            self.log_info(f"详情页右下没读到{'/'.join(CHAIN_ENTRY_TEXTS)}，按坐标兜底点一次")
            self.tap_real(*CHAIN_BTN, after_sleep=0, name=f"{entry}(坐标兜底)")
        # 点完必须弹出场次框（里面有「开始战斗」）；没弹就是这一下没点上，补按一次再判死
        if not self.wait_found(lambda: bool(self.find_exact("开始战斗", area=(0.4456, 0.6960, 0.6544, 0.7902), crop=True)), time_out=4):
            self.log_info(f"没等到场次弹框，再点一次「{entry}」")
            self.tap_real(*CHAIN_BTN, after_sleep=0, name=f"{entry}(重试)")
            if not self.wait_found(lambda: bool(self.find_exact("开始战斗", area=(0.4456, 0.6960, 0.6544, 0.7902), crop=True)), time_out=4):
                raise CannotFindException(f"点「{entry}」后没弹出场次框（没看到「开始战斗」）")
        target = self.chain_count_target()
        if self.set_chain_count(target):
            self.log_info(f"连战 {target} 场（消耗体力 = 50 × {target} = {50 * target}）")
        start = self.find_exact("开始战斗", area=(0.4456, 0.6960, 0.6544, 0.7902), crop=True)
        if start:
            self.tap_box_real(start, after_sleep=0, name="开始战斗")
        else:
            self.tap_real(*CHAIN_START_FALLBACK, after_sleep=0, name="开始战斗(坐标兜底)")

    # ---------------- 编队页（上阵准备页） ----------------

    def is_lineup_page(self) -> bool:
        """编队页判据：底部那行「可上阵人数 4/4」。"""
        return self.has_text(LINEUP_TEXT, area=LINEUP_AREA, crop=True)

    def wait_lineup_page(self) -> bool:
        return self.wait_found(self.is_lineup_page, time_out=CHAIN_ENTER_TIMEOUT)

    def preset_panel_open(self) -> bool:
        """左侧预设面板是否已经画出来（「预设阵容」标题或「使用」按钮任一条）。"""
        names = self.text_names(area=PRESET_AREA, crop=True) or ()
        joined = "|".join(names)
        return ("预设阵容" in joined) or ("选择编队" in joined) or (PRESET_USED_TEXT in joined)

    def apply_battle_preset(self) -> bool:
        """编队页右侧「预设」→ 左侧第一套「使用」→ 配装冲突提示点「确定」。

        实测（2026-12-08，1510×831）：预设图标 (0.948, 0.745)、面板 1.5–2 s 才画出来、
        第一套「使用」中心 (0.220, 0.288)。面板没出来就补点一次，还不行就放弃套预设直接开打。
        """
        for tries in range(2):
            box = self.find_text("预设", area=PRESET_ICON_AREA, crop=True)
            if box:
                self.tap_box_real(box, after_sleep=0, name=f"预设图标({tries + 1})")
            else:
                self.tap_real(*PRESET_ICON, after_sleep=0, name=f"预设图标(坐标{tries + 1})")
            if self.wait_found(self.preset_panel_open, time_out=PRESET_PANEL_TIMEOUT):
                break
            self.log_info("左侧预设面板还没出来，再点一次「预设」")
        else:
            self.log_info("预设面板始终没出来，这轮不套预设，直接拿游戏当前阵容开打")
            return False
        use = self.find_text(PRESET_USED_TEXT, area=PRESET_AREA, crop=True)
        if use:
            self.tap_box_real(use, after_sleep=0, name="使用预设")
        else:
            self.log_info(f"没读到「{PRESET_USED_TEXT}」，用坐标兜底")
            self.tap_real(*PRESET_USE, after_sleep=0, name="使用预设(坐标)")
        self.confirm_preset_popup()
        return True

    def tap_fight(self):
        """点编队页右下「战斗」；点完等「可上阵人数」消失才算开打，还在就补按一次。"""
        box = self.find_exact("战斗", area=FIGHT_AREA, crop=True)
        if not box:
            self.log_info("没读到「战斗」，按坐标兜底点一次")
            self.tap_real(*FIGHT_BTN, after_sleep=0, name="战斗(坐标兜底)")
            return
        for tries in range(2):
            self.tap_box_real(box, after_sleep=0, name=f"战斗({tries + 1})")
            if self.wait_found(lambda: not self.is_lineup_page(), time_out=4):
                return
            self.log_info("还停在编队页（「可上阵人数」还在），补按一次「战斗」")
            box = self.find_exact("战斗", area=FIGHT_AREA, crop=True)
            if not box:
                self.tap_real(*FIGHT_BTN, after_sleep=0, name="战斗(坐标兜底)")
                return
        self.log_info("点了两次「战斗」都没离开编队页，交给后面的开战判据")

    def wait_battle_fight(self) -> bool:
        """等真的进战斗界面：编队页也有「连续战斗中」「波次」，只能靠「可上阵人数」消失判。"""
        def in_fight():
            names = self.text_names()
            joined = "|".join(names)
            if LINEUP_TEXT in joined:
                return False
            return ("波次" in joined) or (CHAIN_BATTLE_TEXT in joined) or any(t in joined for t in BATTLE_ONLY_TEXTS)
        return self.wait_found(in_fight, time_out=CHAIN_ENTER_TIMEOUT)

    def quit_chain(self):
        """点战斗界面右上角红色「退出」图标；弹确认点掉。"""
        self.tap_real(*QUIT_CHAIN, after_sleep=0, name="退出连战")
        self.close_popup()
        if self.is_lineup_page():
            self.log_info(f"退出后还看到「{LINEUP_TEXT}」，可能没退出成功")
        elif not self.wait_found(lambda: not self.has_text(CHAIN_BATTLE_TEXT, area=(0.7700, 0.1300, 0.9300, 0.2000), crop=True), time_out=5):
            self.log_info(f"点了退出但「{CHAIN_BATTLE_TEXT}」还在，可能没点上")

    def close_popup(self):
        """关掉可能挡在前面的提示框（原版 ``close_popup``）：有「确定」就点，否则点空白。"""
        for word in ("确定", "点击空白处继续", "关闭"):
            box = self.find_text(word)
            if box:
                self.click(box, after_sleep=0, name=f"关弹窗 {word}")
                return True
        self.click_rel(0.500, 0.560, after_sleep=0, name="关弹窗(点空白)")
        return False
