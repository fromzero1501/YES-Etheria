"""页面层：一页的定义（判据 + 出口）与「按页面走」的移动原语。

移植自 ok-Etheria ``src/pages.py``（357 行）。只保留本工作区用得到的页：
主城 / 竞技之域落地页 / 竞技场大厅 / 选对手页 / 战斗准备页 / 战斗界面 / 结算页。

这一层只做两件事：

  1 认页。一条判据必须「本页有、别的页没有」（独有文本）或「多句组合」。
  2 走页。页面之间的移动写成出口表，按下后必须看到目标页的判据才算到达，没到达就重试，
    重试还不行就带着当时屏幕文本显式报错，绝不「等下去看会不会自己好」。

纪律：
  - area 只在「同帧出现多处同文案」时用来按框中心过滤，绝不裁像素；默认全屏 OCR。
  - 判据里禁止出现「本页本来就有」的功能性名词（如准备页的「波次」）。
  - 业务动作留在任务里；但每一步前后都要 require_page 显式断言当前页。
"""

from __future__ import annotations

import time

# 与 src/tasks/etheria/common.py 里的同名区域保持一致（不直接 import 是为了避免循环引用）
BOTTOM_NAV = (0.0, 0.85, 1.0, 1.0)
RIGHT_BOTTOM = (0.55, 0.70, 1.0, 1.0)

# ---------------- 页键 ----------------

PAGE_MAIN = "main"
PAGE_ARENA_PARK = "arena_park"      # 竞技之域落地页（三张卡：竞技场 / 巅峰竞技场 / 赛季）
PAGE_ARENA_LOBBY = "arena_lobby"    # 竞技场大厅（右下「挑战」）
PAGE_OPPONENT_LIST = "opponent_list"
PAGE_BATTLE_PREP = "battle_prep"
PAGE_BATTLE = "battle"
PAGE_RESULT = "result"

# 主城判定必须收紧：竞技场大厅右下的「挑战」在 y≈0.87，用整条底栏（0.85）会把它误判成主城
#  底栏判据区：去掉左侧【模拟战】聊天栏（x<0.13）。全宽 0.90-1.00 那条太扁太宽，
# det 在 1513x851 的窗口帧上会把底栏四字整段漏掉；收到 0.13-0.87 后 3/3 帧稳定读到。
BOTTOM_NAV_STRICT = (0.13, 0.90, 0.87, 1.0)

# 主城只认右下角「异格者」这一格（用户 2026-12-08 定：判主城就只看这一个词）。
# 实测框 (0.8510,0.9495)-(0.8815,0.9771)；裁 166x71 读 2 框、25.6 ms，而上面那条
# 1208 宽的横带要读 17–18 框、394 ms（把左下聊天栏与底栏上方图标碎片一起框了进来）。
MAIN_EXIT_AREA = (0.8400, 0.9450, 0.8900, 0.9850)
# 底栏「竞技之域」按钮：只框图标+文字这一格，不再读满宽的 BOTTOM_NAV。
# 实测文字 (0.6709,0.9495)-(0.7106,0.9771)；裁 211x75 读 3 框、38.4 ms（满宽那条约 265 ms）。
PARK_NAV_AREA = (0.6500, 0.9400, 0.7300, 0.9850)

# 左下聊天栏 / 世界频道：自由文本源，玩家说什么都可能出现。判页一律不看这块区域的字
# 认页只读的小区域（2026-12-08 按 327 帧实测；众数稳、并集 <2%）
PARK_ENTRY_AREA = (0.88, 0.40, 0.95, 0.46)      # 「竞技徽章」2 帧完全重合
LOBBY_POINT_AREA = (0.08, 0.06, 0.20, 0.12)     # 大厅顶栏「积分」x0.097-0.180 y0.075-0.112
# 大厅「赛季剩余时间5天6小时」实测 (0.101, 0.120, 0.258, 0.166)，只有大厅这一页有
LOBBY_SEASON_AREA = (0.09, 0.11, 0.27, 0.18)
OPPONENT_TITLE_AREA = (0.40, 0.02, 0.60, 0.09)  # 「请选择挑战对手」顶部居中
PREP_QUICK_AREA = (0.54, 0.67, 0.64, 0.72)      # 「快捷战斗」
PREP_SLOTS_AREA = (0.12, 0.67, 0.29, 0.73)      # 「可上阵人数」
BATTLE_AUTO_AREA = (0.78, 0.13, 0.93, 0.20)     # 战斗界面右上「自动」26 帧众数 9
RESULT_TITLE_AREA = (0.36, 0.41, 0.64, 0.57)    # 结算标题「战斗胜利」

CHAT_AREA = (0.0, 0.86, 0.55, 1.0)


def box_center_in(box, area, width, height):
    """框中心是否落在 area（rel 四元组）内；取不到框/尺寸时按「不在」处理。"""
    try:
        cx = (float(getattr(box, "x", 0)) + float(getattr(box, "width", 0)) / 2.0) / float(width)
        cy = (float(getattr(box, "y", 0)) + float(getattr(box, "height", 0)) / 2.0) / float(height)
    except Exception:
        return False
    x1, y1, x2, y2 = area
    return x1 <= cx <= x2 and y1 <= cy <= y2


class Req:
    """判据的一项：alternatives 里任一命中即满足；给了 area 就只看这个范围内的文字。"""

    def __init__(self, *alternatives, area=None):
        if not alternatives:
            raise ValueError("Req 至少要一个候选文案")
        self.alternatives = tuple(alternatives)
        self.area = area

    def satisfied(self, texts_all, texts_in_area):
        pool = texts_all if self.area is None else texts_in_area(self.area)
        if pool is None:
            # 有范围要求却没有框可过滤：按「不满足」处理。认不出比误判便宜。
            return False
        return any(alt in text for alt in self.alternatives for text in pool)

    def describe(self):
        text = " 或 ".join(self.alternatives)
        return f"{text}@{self.area}" if self.area else text


class Judge:
    """一页的判据：requires 全部满足才算本页；forbids 命中任意一个就排除（先排后判）。"""

    def __init__(self, requires=(), forbids=(), note=""):
        self.requires = tuple(requires)
        self.forbids = tuple(forbids)
        self.note = note

    def satisfied(self, texts_all, texts_in_area):
        for bad in self.forbids:
            if any(bad in text for text in texts_all):
                return False
        if not self.requires:
            return False
        return all(req.satisfied(texts_all, texts_in_area) for req in self.requires)

    def describe(self):
        text = " 且 ".join(f"[{req.describe()}]" for req in self.requires) or "（空）"
        if self.forbids:
            text += "（且不含 " + " / ".join(self.forbids) + "）"
        return text


class Exit:
    """一个出口：按什么、走到哪一页、怎么确认到了。

    press='text'  按 OCR 命中 text 的文字（area 收窄，找不到时用 point 兜底）
    press='point' 直接按相对坐标（无文字可点的箭头一类）
    """

    def __init__(self, action, dst, press="text", text=None, area=None, point=None,
                 expect=None, timeout=8.0, note=""):
        self.action = action
        self.dst = dst
        self.press = press
        self.text = text
        self.area = area
        self.point = point
        self.expect = tuple(expect or ())
        self.timeout = timeout
        self.note = note

    def __repr__(self):
        how = f"文字「{self.text}」" if self.press == "text" else f"坐标 {self.point}"
        return f"<{self.action}: {how} → {self.dst}>"


class Page:
    def __init__(self, key, name, judge, exits=(), verified=False, note=""):
        self.key = key
        self.name = name
        self.judge = judge
        self.exits = {e.action: e for e in exits}
        self.verified = verified
        self.note = note

    def __repr__(self):
        return f"<Page {self.key} {self.name}>"


PAGES = {
    PAGE_MAIN: Page(
        PAGE_MAIN, "主城",
        Judge(requires=(Req("异格者", area=MAIN_EXIT_AREA),),
              note="只判右下角「异格者」这一格（用户定：判主城就只看这一个词）。"
                   "它只在主城底栏最右一格出现、别页没有；侧边菜单铺开时会盖住它，"
                   "读不到自然判否，不必再排除 MENU_HINTS"),
        exits=[
            Exit("进入竞技之域", PAGE_ARENA_PARK, text="竞技之域", area=PARK_NAV_AREA,
                 point=(0.685, 0.909), note="底栏图标；点了没开落地页就用坐标兜底"),
        ],
        verified=True,
    ),
    PAGE_ARENA_PARK: Page(
        PAGE_ARENA_PARK, "竞技之域落地页",
        Judge(requires=(Req("竞技徽章", area=PARK_ENTRY_AREA),),
              note="右侧竖排「竞技徽章/竞技空间/战场设置」认落地页；"
                   "三个词各占一行（x~0.90），本页只读「竞技徽章」那一行"),
        exits=[
            Exit("进入竞技场", PAGE_ARENA_LOBBY, text="竞技场", area=(0.12, 0.24, 0.44, 0.86),
                 point=(0.289, 0.578), note="左起第一张卡；OCR 把卡名切碎时退化用坐标"),
            Exit("返回", PAGE_MAIN, press="point", point=(0.072, 0.055), timeout=10.0,
                 note="左上返回箭头无文字，只能按坐标"),
        ],
        verified=False,
    ),
    PAGE_ARENA_LOBBY: Page(
        PAGE_ARENA_LOBBY, "竞技场大厅",
        Judge(requires=(Req("赛季剩余", area=LOBBY_SEASON_AREA),),
              note="「赛季剩余时间」只有大厅这一页有，单这一个词就够；"
                   "右下「挑战」不参与判页（它同时是出口按钮），省一块区域"),
        exits=[
            Exit("进入选对手", PAGE_OPPONENT_LIST, text="挑战", area=RIGHT_BOTTOM, timeout=10.0,
                 note="点了没进选对手页会重点一次"),
            Exit("返回", PAGE_ARENA_PARK, press="point", point=(0.072, 0.055), timeout=10.0),
        ],
        verified=False,
    ),
    PAGE_OPPONENT_LIST: Page(
        PAGE_OPPONENT_LIST, "选对手页",
        Judge(requires=(Req("请选择挑战对手", area=OPPONENT_TITLE_AREA),),
              note="这一句是选对手页独有的（顶部居中）；对手卡上的「胜利积分」不用来判页"),
        verified=True,
    ),
    PAGE_BATTLE_PREP: Page(
        PAGE_BATTLE_PREP, "战斗准备页",
        Judge(requires=(Req("快捷战斗", area=PREP_QUICK_AREA),
                        Req("可上阵人数", area=PREP_SLOTS_AREA)),
              note="「波次」在准备页本身就有，绝不能单独拿来判「已进战斗」"),
        verified=True,
    ),
    PAGE_BATTLE: Page(
        PAGE_BATTLE, "战斗界面",
        Judge(requires=(Req("自动", area=BATTLE_AUTO_AREA),),
              note="右上「自动」是战斗界面专有位置；准备页的「自动」不在这块，"
                   "所以不再需要「快捷战斗消失」做排除"),
        verified=False,
    ),
    PAGE_RESULT: Page(
        PAGE_RESULT, "结算页",
        Judge(requires=(Req("战斗胜利", "战斗失败", area=RESULT_TITLE_AREA),),
              note="胜负都算结算；「战斗失败」尚无采样帧，与「战斗胜利」共用标题区"),
        verified=True,
    ),
}


class PageLayer:
    """给任务用的移动原语。混入顺序放在最后，只加方法、不改基类行为。

    只要求宿主对象有 read_boxes / find_text / click / click_rel / click_text_checked /
    click_rel_checked / log_info / log_warning / dump_texts / frame_size / sleep。
    """

    PAGE_TIMEOUT = 15.0
    # 纯轮询：一轮 = 抓一帧 + 认一次页，抓帧本身就要一百多毫秒，再睡 0.6 秒纯属白等。
    # 认不出来时靠 deadline 兜底，不需要「间隔」这个东西。
    PAGE_POLL = 0.0

    # ---------------- 认页 ----------------

    def page_key(self, boxes=None, texts=None):
        """当前页的页键；认不出返回 None（不猜、不默认成主城）。

        无参调用时**逐页只读该页判据自己的那几块区域**，不做整屏 OCR：
        每页一到两块小区域，判不过立刻换下一页，认得出就返回。
        外部传了 boxes/texts 时仍按传进来的那一帧判（兼容旧调用）。
        """
        if boxes is None and texts is None:
            # 一轮只抓一帧：所有页共用这一帧，避免每个 Req 各抓一次
            t0 = time.perf_counter()
            frame = self.capture_frame()
            grab_ms = (time.perf_counter() - t0) * 1000.0
            for page in PAGES.values():
                if self._page_requires_ok(page.judge, frame=frame):
                    self._note_page_cost(page.name, grab_ms, t0)
                    return page.key
            self._note_page_cost("", grab_ms, t0)
            return None
        if boxes:
            page_width = float(self.frame_size()[0] or 0) or 1.0
            page_height = float(self.frame_size()[1] or 0) or 1.0
            boxes = [b for b in boxes if not box_center_in(b, CHAT_AREA, page_width, page_height)]
        if texts is None:
            texts = [getattr(b, "name", "") or "" for b in boxes or []]

        cache = {}

        def in_area(area):
            if area in cache:
                return cache[area]
            if not boxes:
                cache[area] = None
                return None
            width = float(self.frame_size()[0] or 0) or 1.0
            height = float(self.frame_size()[1] or 0) or 1.0
            x1, y1, x2, y2 = area
            picked = []
            for box in boxes:
                cx = float(getattr(box, "x", 0) + getattr(box, "width", 0) / 2.0) / width
                cy = float(getattr(box, "y", 0) + getattr(box, "height", 0) / 2.0) / height
                if x1 <= cx <= x2 and y1 <= cy <= y2:
                    picked.append(getattr(box, "name", "") or "")
            cache[area] = picked
            return picked

        for page in PAGES.values():
            if page.judge.satisfied(texts, in_area):
                return page.key
        return None

    def _note_wait_cost(self, page_name, grab_ms, t0, hit=True):
        """一轮「等某页出现」超过 200ms 才记一行，把抓帧和判据分开。

        没命中页面时，`require_page` 每轮都要重来一次，所以这一行会连续出现；
        命中那次也会记，方便对比「判不中」和「判中」分别要多久。
        """
        total_ms = (time.perf_counter() - t0) * 1000.0
        if total_ms < 1.0:
            return
        judge_ms = total_ms - grab_ms
        tail = "命中" if hit else "还不是它"
        self.log_info(f"等「{page_name}」一轮 {total_ms:.0f} ms"
                      f"（抓帧 {grab_ms:.0f} + 判据 {judge_ms:.0f}），{tail}")

    def _note_page_cost(self, page_name, grab_ms, t0):
        """一轮判页超过 400ms 才记一行，用来把「抓帧慢」和「判据慢」分开。

        抓帧走的是宿主的 WGC（画面剧变时要重建帧池，0.5–0.9 秒），业务侧改不了；
        判据这边是一两块小区域，正常几十毫秒。分不清就只能猜。
        """
        total_ms = (time.perf_counter() - t0) * 1000.0
        if total_ms < 400.0:
            return
        judge_ms = total_ms - grab_ms
        where = f"认出「{page_name}」" if page_name else "没认出"
        self.log_info(
            f"判页 {total_ms:.0f} ms（抓帧 {grab_ms:.0f} + 判据 {judge_ms:.0f}），{where}")

    def _page_requires_ok(self, judge, frame=None):
        """只读这一页判据自己要的那几块区域；任一不满足立刻 False。

        同一块区域只读一次（本帧内复用）；判据没给区域时才退回整屏读。
        """
        pools = {}
        spent = 0.0
        for req in judge.requires:
            key = req.area
            if key not in pools:
                started = time.perf_counter()
                if key is None:
                    boxes = self.read_boxes(frame=frame, name="判页读屏", reread=False) or []
                else:
                    # reread=False：判页读空是正常结果（这一页不是当前页），
                    # 不该触发「整帧重读」——那会让每块多花 400–600 ms。
                    boxes = self.read_boxes(frame=frame, area=key, crop=True,
                                            name="判页读屏", reread=False) or []
                spent += (time.perf_counter() - started) * 1000.0
                pools[key] = [getattr(b, "name", "") or "" for b in boxes]
            names = pools[key]
            if not any(alt in name for alt in req.alternatives for name in names):
                if spent >= 80.0:
                    self.log_info(f"判页读屏 {spent:.0f} ms（{len(pools)} 块），不满足")
                return False
        if spent >= 80.0:
            self.log_info(f"判页读屏 {spent:.0f} ms（{len(pools)} 块），满足")
        return bool(judge.requires)


    def page_is(self, key, boxes=None):
        return self.page_key(boxes=boxes) == key

    def page_name(self, key=None):
        if key is None:
            key = self.page_key()
        page = PAGES.get(key)
        return page.name if page else "未知页面"

    def require_page(self, key, time_out=None, dump=True):
        """等自己处在 key 这一页；等不到就返回 False。"""
        page = PAGES.get(key)
        if page is None:
            self.log_warning(f"require_page：没有「{key}」这一页")
            return False
        time_out = self.PAGE_TIMEOUT if time_out is None else time_out
        deadline = time.monotonic() + max(0.0, time_out)
        while True:
            # 轮询时只判目标页：认「是不是它」只要 1–2 块区域，
            # 而判「我在哪」要按顺序问七页。只有超时那一刻才需要后者（为了报错）。
            t0 = time.perf_counter()
            frame = self.capture_frame()
            grab_ms = (time.perf_counter() - t0) * 1000.0
            if self._page_requires_ok(page.judge, frame=frame):
                self._note_wait_cost(page.name, grab_ms, t0)
                return True
            self._note_wait_cost(page.name, grab_ms, t0, hit=False)
            if time.monotonic() >= deadline:
                actual = self.page_key()
                if dump:
                    self.dump_texts(f"等「{self.page_name(key)}」超时，"
                                    f"实际在「{self.page_name(actual)}」，当前屏幕文本")
                self.log_warning(f"require_page：期望 {key}，实际 {actual}")
                return False
            self.sleep(self.PAGE_POLL)

    # ---------------- 走页 ----------------

    def take(self, action, src=None, after_sleep=0.0):
        """在当前页执行出口 action，并按目标页判据确认到达。到达返回 True。"""
        if src is None:
            src = self.page_key()
        page = PAGES.get(src)
        if page is None:
            self.log_warning(f"take：「{action}」——当前页认不出来（{src}），不敢按")
            return False
        exit_ = page.exits.get(action)
        if exit_ is None:
            self.log_warning(f"take：「{page.name}」没有出口「{action}」（可用：{list(page.exits)}）")
            return False
        expect = self._expect_of(exit_)
        name = f"{page.name} · {action}"
        if exit_.press == "point":
            return self.click_rel_checked(*exit_.point, expect, after_sleep=after_sleep, name=name)
        return self.click_text_checked(exit_.text, expect, area=exit_.area,
                                       after_sleep=after_sleep, wait_time=exit_.timeout,
                                       name=name)

    @staticmethod
    def _expect_of(exit_):
        """到达判据：优先用出口自带的，否则用目标页第一条判据的候选文案。"""
        if exit_.expect:
            return exit_.expect
        dst = PAGES.get(exit_.dst)
        if dst is None or not dst.judge.requires:
            return ()
        return dst.judge.requires[0].alternatives

    def goto(self, key, via=(), time_out=45.0):
        """按 via 里的出口一页页走；src 与当前页不符的步骤直接跳过。"""
        if self.page_key() == key:
            return True
        for action, src in via:
            if self.page_key() != src:
                continue
            if not self.take(action, src=src):
                self.dump_texts(f"前往「{self.page_name(key)}」失败在「{action}」，当前屏幕文本")
                self.log_warning(f"goto：{action} 没生效")
                return False
        return self.require_page(key, time_out=time_out)
