"""协会全球赛助威（后台点击，整个任务不需要把游戏切到前台）。

移植自 ok-Etheria ``src/tasks/RaceCheerTask.py``（476 行），流程、判据词、坐标、节奏全部保留。

采样来源：20261207_000821（2026-12-07 00:08:21–00:08:46，1412×794，15 次点击）

用户口径（2026-12-07 00:19）：
  「这个脚本不需要前台。助威就点榜一。」
  → 全程走后台合成点击（self.click），不做 bring_game_front / tap_real；
  → 助威对象固定为「协会名单」榜单第一张卡（榜一），不按名字找卡，也不做成配置项。

流程（rel 坐标 = 1412×794 客户区归一值）：
  1) 主城顶栏「协会全球赛」→ 侧边卡片（落点在标签上方图标 0.3562,0.073）
  2) 卡片底部按钮 → 直接到「开赛预告」页（0.7712,0.67）；右栏出现「协会名单」
  3) 右栏页签「协会名单」→ 协会榜单页（0.9051,0.4194；左上出现「2026 EWCS」才算就绪）
  4) 榜单第一张协会卡（榜一）→ 「战绩信息」面板（0.1877,0.3652）
  5) 面板右下「助威」连点（同一个点 0.596×0.790）：奇数次出奖励弹窗，
     偶数次落在弹窗外的面板空白把弹窗关掉；「今日助威:3/3」递减，0/3 是正常出口
  6) 面板右上 X 关面板（0.847,0.185）→ 左上返回两次回主城

节奏：采样 P25 = 0.68 s；按压时长中位 0.106 s，合成点击 down_time 取 0.06 s。
点完一律「判据轮询 + 明确出口」，不写固定长 sleep；卡片是侧边滑入的浮层，
点它之前先等「剩余时间」读数稳定。
"""

from __future__ import annotations

import re

from ok import CannotFindException, TaskDisabledException

from src.tasks.EtheriaOneTimeTask import EtheriaOneTimeTask
from src.tasks.etheria.common import EtheriaTaskMixin

TASK_NAME = "全球赛助威"

# ---------------- 节奏（采样标定） ----------------
SAMPLE_CLICK_GAP = 0.68          # 采样 P25（唯一来源：20261207_000821）
CLICK_DOWN = 0.06                # 采样按压时长中位 0.106 s
STABLE_PX = 8                    # 浮层/列表停稳判据
STABLE_TRIES = 6
STABLE_GAP = 0.30                # 必须 > OCR 缓存 TTL，否则两次读数命中同一帧

STEP_WAIT = 9.0                  # 单步认页上限
POPUP_WAIT = 3.0                 # 点「助威」后等奖励弹窗
COUNT_WAIT = 6.0                 # 面板打开后等「今日助威:X/3」可读
COUNT_MISS_LIMIT = 3             # 连读三次都没有 → 判读屏失败，不当 0 处理
IDLE_LIMIT = 2                   # 连点两次计数不动 → 卡死出口
MAX_CHEER_ROUNDS = 14            # 3 次助威 × 2 击 + 弹窗遮住计数时的重读余量

# ---------------- 文案锚点 ----------------
TOP_ENTRY_TEXT = "协会全球赛"
CARD_TIME_PATTERN = "剩余时间"
EVENT_ENTER_TEXT = "进入赛事"
PREVIEW_TITLE_TEXT = "开赛预告"
RAIL_TEXT = "协会名单"
ROSTER_TABS_TEXT = "国服协会"
ROSTER_COUNT_TEXT = "今日助威次数"
PANEL_TITLE_TEXT = "战绩信息"
PANEL_COUNT_PATTERN = "今日助威"
REWARD_TITLE_TEXT = "获得物品"
REWARD_TIP_TEXT = "点击空白处继续"

# ---------------- 坐标（0–1 相对值，按 1412×794 客户区逐帧 OCR 实测） ----------------
TOP_ENTRY_AREA = (0.29, 0.06, 0.45, 0.13)       # 主城顶栏标签中心 (0.359,0.102)
TOP_ENTRY_POINT = (0.3562, 0.073)

CARD_TITLE_AREA = (0.66, 0.34, 0.90, 0.39)      # 侧边卡片标题中心 (0.727,0.364)
CARD_TIME_AREA = (0.61, 0.395, 0.93, 0.44)      # 「剩余时间：27天23小时」中心 (0.749,0.418)
CARD_BTN_POINT = (0.7712, 0.67)                 # 卡片底部按钮

EVENT_ENTER_AREA = (0.70, 0.62, 0.85, 0.72)     # 赛事页「进入赛事」中心 (0.766,0.67)
EVENT_ENTER_POINT = (0.7712, 0.67)              # 与卡片按钮同一相对位置
# 20261207 00:53 真机实测：同一页面整体比采样帧的 y 小约 0.07，
# 下面这些区域一律按「采样值 ∪ 真机值」放宽，判据文本本身页内独有，放宽不会误判。
EVENT_HEADER_AREA = (0.84, 0.00, 0.99, 0.10)    # 榜单页左上「2026 EWCS」

PREVIEW_TITLE_AREA = (0.82, 0.08, 0.97, 0.22)   # 「开赛预告」
RAIL_AREA = (0.84, 0.28, 0.99, 0.50)            # 右栏「协会名单」
RAIL_POINT = (0.909, 0.349)                     # 兜底点＝真机实测中心

ROSTER_COUNT_AREA = (0.86, 0.00, 0.99, 0.17)    # 榜单页右上「今日助威次数」+「X/3」
ROSTER_TABS_AREA = (0.13, 0.09, 0.87, 0.28)     # 国服协会 / 国际服协会 / 东亚服协会
FIRST_CARD_AREA = (0.09, 0.30, 0.29, 0.47)      # 首卡协会名
TOP_CARD_POINT = (0.1877, 0.3652)               # 榜单第一张卡（榜一）图标区
CARD_ICON_DY = 0.047                            # 首卡图标区 y 减去首卡名 y

PANEL_TITLE_AREA = (0.36, 0.08, 0.64, 0.28)     # 「战绩信息」
PANEL_COUNT_AREA = (0.66, 0.66, 0.88, 0.90)     # 面板右下「今日助威:X/3」
PANEL_CLOSE_POINT = (0.847, 0.185)              # 面板右上 X
CHEER_AREA = (0.50, 0.66, 0.70, 0.90)           # 「助威」按钮（文本定位优先）
CHEER_POINT = (0.596, 0.790)                    # 「助威」按钮中心
REWARD_TITLE_AREA = (0.36, 0.08, 0.64, 0.28)    # 奖励弹窗「获得物品」
REWARD_TIP_AREA = (0.33, 0.74, 0.67, 0.95)      # 弹窗底部「点击空白处继续」
BACK_POINT = (0.0722, 0.0479)                   # 左上返回

COUNT_PATTERN = re.compile(r"(\d)\s*[/／|]\s*(\d)")


class RaceCheerTask(EtheriaTaskMixin, EtheriaOneTimeTask):
    takeover = False         # 默认关：低级鼠标钩子会让光标发涩（2026-12-07 用户反馈「鼠标都无法移动」）
    frozen_retry = False     # 应援有次数，不自动重试
    crop_reads = True        # 只识别判据所在小块：整帧 0.30 s → 裁图 0.02–0.04 s，读空由基类加边放大兜底

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = TASK_NAME
        self.group_name = "伊瑟日常"
        self._last_cheer_point = None   # 助威按钮实测落点，关弹窗时复用同一个点
        self._left_hint = None          # 上一个环节读到的剩余次数，轮首不再重读
        # 全程后台点击，没有任何可调参数
        self.description = ("主城顶栏「协会全球赛」→ 卡片按钮 → 「进入赛事」→ 右栏「协会名单」"
                            "→ 点榜单第一张协会卡 → 「助威」连点到「今日助威:0/3」为止"
                            "（后台点击，不需要前台）")
        self.default_config = {}
        self.config_type = {}
        self.config_description = {}

    # ---------------- 生命周期 ----------------

    def run(self, *args, **kwargs):
        # 用户口径：不需要前台。这里不调 bring_game_front。
        self.log_info(f"全球赛助威按后台方式运行（点击间隔沿用采样 P25={SAMPLE_CLICK_GAP:.2f}s）")
        try:
            self.do_run()
        except TaskDisabledException:
            self.log_info("任务被手动停止")
            raise
        except CannotFindException as error:
            self.log_error(f"全球赛助威中断：{error}")
            return False
        except Exception as error:
            self.record_failure(error)
            self.log_error("全球赛助威任务异常结束", error)
            return False
        self.log_completion("全球赛助威任务完成")
        return True

    def do_run(self):
        self.stage(type(self).__name__ + " · 开始")
        if not self.go_to_main_city():
            raise CannotFindException("开始时没有回到主城")
        self.open_event_card()
        self.enter_preview()
        self.open_roster()
        if self.count_left() == 0:
            # 重复运行时今日次数已用完：不用再点开面板，直接收尾
            self.log_info("榜单显示今日助威次数已用完（0/3），本次不再打开战绩面板")
            self.back_to_main()
            return
        self.open_top_card()
        clicks = self.cheer_until_exhausted()
        self.log_info(f"助威结束：点「助威」{clicks} 次，计数已到 0/3")
        self.back_to_main()

    # ---------------- 基础动作 ----------------

    def tap_rel(self, rel_x, rel_y, name=None):
        """相对坐标点击：换算成像素后统一走 self.click（后台合成点击）。"""
        width, height = self.frame_size()
        self.click(int(width * rel_x), int(height * rel_y), name=name, down_time=CLICK_DOWN)
        self.invalidate_ocr()

    def stable_box(self, pattern, area, what):
        """等浮层停稳再取框：连续两次读数中心差 ≤ STABLE_PX 才认（列表/浮层入场动画）。"""
        previous = None
        current = None
        for _ in range(STABLE_TRIES):
            self.invalidate_ocr()
            current = self.find_text(pattern, area=area)
            if current is not None and previous is not None:
                if (abs(current.x - previous.x) <= STABLE_PX
                        and abs(current.y - previous.y) <= STABLE_PX):
                    return current
            if current is not None and previous is not None:
                self.log_info(f"{what}还在动（{int(previous.x)},{int(previous.y)} → "
                              f"{int(current.x)},{int(current.y)}），等它停稳")
            previous = current
            self.sleep(STABLE_GAP)
        if current is not None:
            self.log_warning(f"{what}等了 {STABLE_TRIES} 次仍在动，按最后一次读数点")
        return current

    def region_stable(self, area, what):
        """列表/浮层入场动画期不点：同一区域连续两次读到的文案完全一致才算停稳。"""
        previous = None
        for _ in range(STABLE_TRIES):
            self.invalidate_ocr()
            texts = tuple(self.text_names(area=area, crop=True))
            if texts and texts == previous:
                return texts
            if previous is not None:
                self.log_info(f"{what}内容还在变（{previous} → {texts}），等它停稳")
            previous = texts
            self.sleep(STABLE_GAP)
        if previous:
            self.log_warning(f"{what}等了 {STABLE_TRIES} 次仍在变，按当前读数点")
        return previous

    @staticmethod
    def _parse_count(texts):
        """从一块区域的文本里解析「X/Y」：只认「数字 + 分隔符 + 数字」，不认带字母的标题。

        排行榜右上区域里「2026 EWCS」这类标题也含数字，直接拼全文会把 2026 读成 2/X ——
        所以先按单框严格匹配，再退到「单框两位数字」，最后才退到「两框分离」的情形。
        """
        for text in texts:
            match = COUNT_PATTERN.search(text)
            if match is not None:
                left, total = int(match.group(1)), int(match.group(2))
                if 0 <= left <= total <= 9:
                    return left
        for text in texts:
            digits = re.findall(r"\d", text)
            if len(digits) == 2 and len(text) <= 4:
                left, total = int(digits[0]), int(digits[1])
                if 0 <= left <= total <= 9:
                    return left
        for index, text in enumerate(texts):
            if not re.fullmatch(r"\d{1,2}", text):
                continue
            for follower in texts[index + 1:index + 2]:
                pair = re.findall(r"\d", text + follower)
                if len(pair) == 2:
                    left, total = int(pair[0]), int(pair[1])
                    if 0 <= left <= total <= 9:
                        return left
        return None

    def _read_count_once(self):
        """读一次面板右下的「今日助威:X/3」：读一次，读不出回 None。

        只认带分隔符的「X/Y」——这种写法在面板上是独一份，所以「读得出」同时证明两件事：
        战绩面板开着、奖励弹窗也已经关掉（弹窗盖住这块时读不出）。
        不带分隔符的两数字退路只在本块里还读到「今日助威」时才用，免得把榜单卡片上的数字当计数。
        """
        texts = self.text_names(area=PANEL_COUNT_AREA, crop=True)
        if not texts:
            return None
        for text in texts:
            match = COUNT_PATTERN.search(text)
            if match is not None:
                left, total = int(match.group(1)), int(match.group(2))
                if 0 <= left <= total <= 9:
                    return left
        if any(PANEL_COUNT_PATTERN in "".join(str(text).split()) for text in texts):
            return self._parse_count(texts)
        return None

    def _poll_count(self, time_out):
        """轮询计数块：读到就返回，超时返回 None（取最后一次读数）。"""
        last = [None]

        def read():
            last[0] = self._read_count_once()
            return last[0] is not None

        self.wait_until(read, time_out=time_out)
        return last[0]

    def count_left(self):
        """读「今日助威:X/3」的剩余次数：先读面板右下，再退回顶栏右上；读不到回 None（不当 0）。

        只在战绩面板或协会榜单上读：「开赛预告」页右上也有个孤立数字，不加页面闸门会被当成计数。
        顺序上先读计数块：「面板右下的计数读得出」本身就证明面板开着（旧写法先单独判面板、再读计数，
        是 3 次读屏）；读不出才检查页面，面板开着就当计数没出来，否则在榜单页读顶栏右上。
        """
        left = self._read_count_once()
        if left is not None:
            return left
        if self.panel_visible():
            return None
        if not self.roster_visible():
            return None
        texts = self.text_names(area=ROSTER_COUNT_AREA, crop=True)
        return self._parse_count(texts) if texts else None

    # ---------------- 页面判据 ----------------

    def card_time_visible(self):
        """赛事卡片：开赛时间行。"""
        return self.has_text(CARD_TIME_PATTERN, area=CARD_TIME_AREA, name="判赛事卡片(时间)")

    def card_title_visible(self):
        """赛事卡片：「全球赛」标题。"""
        return self.has_text("全球赛", area=CARD_TITLE_AREA, name="判赛事卡片(标题)")

    def card_visible(self):
        """赛事卡片在：时间行或标题任一出现。两块区域不重叠，各读一次。"""
        return self.card_time_visible() or self.card_title_visible()

    def enter_visible(self):
        return self.has_text(EVENT_ENTER_TEXT, area=EVENT_ENTER_AREA)

    def event_page_visible(self):
        """赛事页（EWCS）判据：左上「2026 EWCS」。卡片弹窗与开赛预告页也带这行标题。"""
        return self.has_text("EWCS", area=EVENT_HEADER_AREA)

    def preview_visible(self):
        return self.has_text(PREVIEW_TITLE_TEXT, area=PREVIEW_TITLE_AREA)

    def roster_count_visible(self):
        """榜单顶栏：「今日助威次数」计数行。"""
        return self.has_text(ROSTER_COUNT_TEXT, area=ROSTER_COUNT_AREA, name="判榜单(计数)")

    def roster_tabs_visible(self):
        """榜单顶栏：三服页签。"""
        return self.has_text(ROSTER_TABS_TEXT, area=ROSTER_TABS_AREA, name="判榜单(页签)")

    def roster_visible(self):
        """协会榜单就绪：左上「2026 EWCS」+ 顶栏计数（或三服页签），且没有战绩面板压在上面。

        两个反例：加载中的半成品页（只有「今日助威次数」、计数还在爬）没有 EWCS 标题；
        战绩面板盖住榜单时「榜单可见」也不再成立。
        """
        if self.panel_visible() or not self.event_page_visible():
            return False
        return self.roster_count_visible() or self.roster_tabs_visible()

    def panel_title_visible(self):
        """战绩面板：标题行。"""
        return self.has_text(PANEL_TITLE_TEXT, area=PANEL_TITLE_AREA, name="判战绩面板(标题)")

    def panel_count_visible(self):
        """战绩面板：次数行。"""
        return self.has_text(PANEL_COUNT_PATTERN, area=PANEL_COUNT_AREA, name="判战绩面板(计数)")

    def panel_visible(self):
        """战绩面板在：标题或次数行任一出现。两块区域不重叠，各读一次。"""
        return self.panel_title_visible() or self.panel_count_visible()

    def reward_tip_visible(self):
        """助威奖励弹窗：底部提示。"""
        return self.has_text(REWARD_TIP_TEXT, area=REWARD_TIP_AREA, name="判奖励弹窗(提示)")

    def reward_title_visible(self):
        """助威奖励弹窗：标题。"""
        return self.has_text(REWARD_TITLE_TEXT, area=REWARD_TITLE_AREA, name="判奖励弹窗(标题)")

    def reward_visible(self):
        """助威奖励弹窗在：提示或标题任一出现。两块区域不重叠，各读一次。"""
        return self.reward_tip_visible() or self.reward_title_visible()

    # ---------------- 逐段推进 ----------------

    def open_event_card(self):
        """主城顶栏「协会全球赛」→ 侧边卡片（卡片从右侧滑入，停稳后才点按钮）。"""
        box = self.find_text(TOP_ENTRY_TEXT, area=TOP_ENTRY_AREA)
        if box is not None:
            self.click(box, name=f"顶栏「{TOP_ENTRY_TEXT}」", down_time=CLICK_DOWN)
        else:
            self.log_warning(f"顶栏没读到「{TOP_ENTRY_TEXT}」，按采样坐标 {TOP_ENTRY_POINT} 点")
            self.tap_rel(TOP_ENTRY_POINT[0], TOP_ENTRY_POINT[1], name=f"顶栏「{TOP_ENTRY_TEXT}」(兜底坐标)")
        self.invalidate_ocr()
        if not self.wait_for_step(self.card_visible, "侧边卡片"):
            raise CannotFindException("点了顶栏「协会全球赛」没等到侧边卡片")
        # 卡片从右侧滑入，但「卡片底部按钮」是固定相对坐标、不随入场动画位移：
        # 读到「剩余时间」/「全球赛」即认卡片到位，不再做 6 轮文字全等停稳
        #（日志实测那一步白吃 4 次读屏）。
        self.log_info("侧边卡片已展开")

    def enter_preview(self):
        """卡片按钮 → 赛事页「进入赛事」→ 「开赛预告」页。

        采样里这两下点在同一个相对位置，而且两处按钮文案都叫「进入赛事」
        （卡片底部按钮 = 赛事页金色按钮）。所以先点一下卡片按钮、认赛事页标题，
        再点「进入赛事」，最后以「开赛预告」为到达判据；真没到才补一下。
        """
        self.tap_rel(CARD_BTN_POINT[0], CARD_BTN_POINT[1], name="卡片底部按钮")
        if not self.wait_for_step(lambda: self.event_page_visible() or self.preview_visible(),
                                 "赛事页或开赛预告"):
            raise CannotFindException("点了卡片底部按钮没进赛事页")
        if not self.preview_visible():
            self.click_enter_button()
            if not self.wait_for_step(self.preview_visible, "开赛预告"):
                self.log_warning(f"点了「{EVENT_ENTER_TEXT}」还没到「{PREVIEW_TITLE_TEXT}」，补点一次")
                self.click_enter_button()
                if not self.wait_for_step(self.preview_visible, "开赛预告(补)"):
                    raise CannotFindException("点了「进入赛事」没到「开赛预告」页")
        self.log_info("已进入「开赛预告」")

    def click_enter_button(self):
        box = self.find_text(EVENT_ENTER_TEXT, area=EVENT_ENTER_AREA)
        if box is not None:
            self.click(box, name=f"「{EVENT_ENTER_TEXT}」", down_time=CLICK_DOWN)
        else:
            self.tap_rel(EVENT_ENTER_POINT[0], EVENT_ENTER_POINT[1], name=f"「{EVENT_ENTER_TEXT}」(兜底坐标)")
        self.invalidate_ocr()

    def open_roster(self):
        """右栏页签「协会名单」→ 协会榜单页。"""
        box = self.find_text(RAIL_TEXT, area=RAIL_AREA)
        if box is not None:
            self.click(box, name=f"右栏「{RAIL_TEXT}」", down_time=CLICK_DOWN)
        else:
            self.log_warning(f"右栏没读到「{RAIL_TEXT}」，按真机实测坐标 {RAIL_POINT} 点")
            self.tap_rel(RAIL_POINT[0], RAIL_POINT[1], name=f"右栏「{RAIL_TEXT}」(兜底坐标)")
        self.invalidate_ocr()
        if not self.wait_for_step(self.roster_visible, "协会榜单页"):
            raise CannotFindException("点了「协会名单」没到榜单页")
        self.log_info("已到协会榜单页")

    def first_card_point(self):
        """榜一首卡的可点落点：用首卡名框实测中心，往上抬 CARD_ICON_DY 落到图标区。

        真机整页比采样上移约 0.07，所以不能写死坐标，按实测名框反推落点。
        """
        box = self.find_text(re.compile(r".+"), area=FIRST_CARD_AREA)
        if box is None:
            return TOP_CARD_POINT
        width, height = self.frame_size()
        width = float(width or 0) or 1.0
        height = float(height or 0) or 1.0
        cx = (float(box.x) + float(box.width) / 2.0) / width
        cy = (float(box.y) + float(box.height) / 2.0) / height
        return (cx, cy - CARD_ICON_DY)

    def open_top_card(self):
        """榜单第一张卡（榜一）→ 「战绩信息」面板；面板计数读得出来才算到位。

        落点由首卡名框实测反推，读一次拿到框就能点：不再等「同一区域文字逐字全等」的停稳
        （日志实测那一步吃了 6 次读屏 / 8 秒，而画面早已静止，卡的是识别抖动）。
        点完直接轮询面板右下计数——读得出即证明面板已开，省掉单独的「面板在不在」判读。
        """
        point = self.first_card_point()
        if point == TOP_CARD_POINT:
            self.log_warning("榜单首卡没读到协会名，按采样坐标点榜一")
        self.log_info(f"点榜单第一张协会卡，落点 {point[0]:.3f},{point[1]:.3f}")
        self.tap_rel(point[0], point[1], name="榜单第一张协会卡")
        left = self._poll_count(COUNT_WAIT)
        self._left_hint = left
        if left is None:
            if not self.wait_for_step(self.panel_visible, "战绩信息面板"):
                raise CannotFindException("点了榜单第一张卡没等到「战绩信息」面板")
            self.log_warning("面板已开，但「今日助威:X/3」还没读出来，先试着助威一次看计数是否变化")
        else:
            self.log_info(f"战绩面板已打开，剩余助威次数 {left}/3")

    # ---------------- 助威 ----------------

    def cheer_point(self):
        """「助威」按钮落点：优先按文本框实测中心（真机整页比采样上移约 0.07）。"""
        box = self.find_text("助威", area=CHEER_AREA)
        if box is None:
            return CHEER_POINT
        width, height = self.frame_size()
        width = float(width or 0) or 1.0
        height = float(height or 0) or 1.0
        return ((float(box.x) + float(box.width) / 2.0) / width,
                (float(box.y) + float(box.height) / 2.0) / height)

    def dismiss_reward(self):
        """关奖励弹窗：在「助威」按钮同一个点再打一下（弹窗外的面板空白），弹窗吃掉这一下后消失。

        不在这里轮询「弹窗消失」：调用方紧接着的那次计数读取同时充当确认——弹窗盖着计数块时读不出，
        读得出就同时说明「弹窗已关」和「新计数是多少」，省掉一次读屏与一次轮询。
        """
        point = getattr(self, "_last_cheer_point", None) or CHEER_POINT
        self.tap_rel(point[0], point[1], name="关奖励弹窗")

    def cheer_until_exhausted(self):
        """连点「助威」到「今日助威:0/3」；计数读不到算读屏失败，连点两次不动算卡死。

        每轮读屏压到 2 次：①点前不重读计数（沿用上一轮读数）②点后在同一个点打一下空白，
        再读一次计数块，这一次读同时确认「弹窗已关」与「新计数」。
        """
        clicks = 0
        idle = 0
        miss = 0
        left = self._left_hint          # open_top_card 已经读过一次，轮首不再重读
        point = None
        for _ in range(MAX_CHEER_ROUNDS):
            if left is None:
                left = self.count_left()
            if left is None:
                miss += 1
                self.log_warning(f"读不到「今日助威:X/3」（第 {miss} 次）")
                if miss >= COUNT_MISS_LIMIT:
                    raise CannotFindException("战绩面板上连读三次都读不到「今日助威:X/3」")
                self.sleep(0.4)
                continue
            miss = 0
            if left <= 0:
                return clicks
            before = left
            if point is None:
                point = self.cheer_point()
                self._last_cheer_point = point
            self.tap_rel(point[0], point[1], name="助威")
            clicks += 1
            if self.wait_until(self.reward_visible, time_out=POPUP_WAIT):
                self.log_info(f"助威生效（计数 {before}/3），弹出「{REWARD_TITLE_TEXT}」")
                self.dismiss_reward()
            else:
                self.log_warning(f"点了「助威」没看到奖励弹窗（计数 {before}/3），继续核对计数")
            after = self._read_count_once()
            if after is None and self.reward_visible():
                self.log_warning("奖励弹窗没关掉，再补一下空白")
                self.dismiss_reward()
                after = self._read_count_once()
            self._left_hint = after
            left = after
            if after is None:
                self.log_warning("助威后读不到计数，按已推进处理，下一轮重读")
                idle = 0
                continue
            if after >= before:
                idle += 1
                self.log_warning(f"点「助威」后计数没变（{before}/3 → {after}/3），第 {idle} 次")
                if idle >= IDLE_LIMIT:
                    raise CannotFindException("连点两次「助威」计数都没变，停住等人工确认")
            else:
                idle = 0
                self.log_info(f"助威计数 {before}/3 → {after}/3")
        raise CannotFindException(f"点了 {clicks} 次「助威」还没到 0/3")

    # ---------------- 收尾 ----------------

    def back_to_main(self):
        """关面板 → 左上返回（采样两次）→ 主城；返回按不动就交给 go_to_main_city 兜底。"""
        if self.panel_visible():
            self.tap_rel(PANEL_CLOSE_POINT[0], PANEL_CLOSE_POINT[1], name=f"关「{PANEL_TITLE_TEXT}」面板")
            if not self.wait_until(lambda: not self.panel_visible(), time_out=4.0):
                self.log_warning("「战绩信息」面板没关掉，继续按返回尝试")
        for index in range(3):
            if self.is_main():
                self.log_info(f"已回到主城（返回 {index} 次）")
                return True
            self.tap_rel(BACK_POINT[0], BACK_POINT[1], name=f"左上返回({index + 1})")
        if self.go_to_main_city():
            self.log_info("已通过 go_to_main_city 回到主城")
            return True
        self.log_warning("收尾没能回到主城，请手动退出全球赛页面")
        return False

    # ---------------- 本地小工具 ----------------

    def wait_for_step(self, condition, what, time_out=STEP_WAIT):
        """点完一步等判据（统一 9 秒上限，轮询到就算完成，不为加载预设固定等待）。"""
        ok = bool(self.wait_until(condition, time_out=time_out))
        if not ok:
            self.log_info(f"等「{what}」超时（{time_out:.0f} 秒）")
        return ok
