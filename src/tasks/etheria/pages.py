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
BOTTOM_NAV_STRICT = (0.0, 0.90, 1.0, 1.0)

# 左下聊天栏 / 世界频道：自由文本源，玩家说什么都可能出现。判页一律不看这块区域的字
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
        Judge(requires=(Req("超链协会", "超链终端", "异格者", area=BOTTOM_NAV_STRICT),
                        Req("竞技之域", "挑战", "主线", area=BOTTOM_NAV_STRICT)),
              forbids=("赛季剩余", "周结算", "请选择挑战对手"),
              note="底栏收紧到 y≥0.90，且必须两组底栏文案同时命中。"
                   "左下【模拟战】聊天栏会滚出「主线」「挑战」等词，"
                   "单条「任一命中」判据会被聊天字命中，把选对手页误判成主城；"
                   "「请选择挑战对手」直接排除选对手页"),
        exits=[
            Exit("进入竞技之域", PAGE_ARENA_PARK, text="竞技之域", area=BOTTOM_NAV,
                 point=(0.685, 0.909), note="底栏图标；点了没开落地页就用坐标兜底"),
        ],
        verified=True,
    ),
    PAGE_ARENA_PARK: Page(
        PAGE_ARENA_PARK, "竞技之域落地页",
        Judge(requires=(Req("竞技徽章", "竞技空间", "战场设置"),),
              forbids=("赛季剩余",),
              note="用右侧竖排「竞技徽章/竞技空间/战场设置」认落地页；"
                   "「赛季剩余」只出现在竞技场大厅，用它排除大厅"),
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
        Judge(requires=(Req("赛季剩余", "积分"), Req("挑战", area=RIGHT_BOTTOM)),
              forbids=("巅峰竞技场", "无畏竞技场"),
              note="「挑战」必须落在右下；落地页没有这个按钮，两者靠这一条分开"),
        exits=[
            Exit("进入选对手", PAGE_OPPONENT_LIST, text="挑战", area=RIGHT_BOTTOM, timeout=10.0,
                 note="点了没进选对手页会重点一次"),
            Exit("返回", PAGE_ARENA_PARK, press="point", point=(0.072, 0.055), timeout=10.0),
        ],
        verified=False,
    ),
    PAGE_OPPONENT_LIST: Page(
        PAGE_OPPONENT_LIST, "选对手页",
        Judge(requires=(Req("请选择挑战对手"),),
              note="这一句是选对手页独有的；对手卡上的「胜利积分」不用来判页，用来实测卡位"),
        verified=True,
    ),
    PAGE_BATTLE_PREP: Page(
        PAGE_BATTLE_PREP, "战斗准备页",
        Judge(requires=(Req("快捷战斗"), Req("可上阵人数", "波次")),
              note="「波次」在准备页本身就有，绝不能单独拿来判「已进战斗」"),
        verified=True,
    ),
    PAGE_BATTLE: Page(
        PAGE_BATTLE, "战斗界面",
        Judge(requires=(Req("X100", "自动"),), forbids=("快捷战斗",),
              note="准备页也可能有「自动」，所以用「快捷战斗消失」做排除"),
        verified=False,
    ),
    PAGE_RESULT: Page(
        PAGE_RESULT, "结算页",
        Judge(requires=(Req("战斗胜利", "战斗失败", "获得奖励"),), note="胜负都算结算"),
        verified=True,
    ),
}


class PageLayer:
    """给任务用的移动原语。混入顺序放在最后，只加方法、不改基类行为。

    只要求宿主对象有 read_boxes / find_text / click / click_rel / click_text_checked /
    click_rel_checked / log_info / log_warning / dump_texts / frame_size / sleep。
    """

    PAGE_TIMEOUT = 15.0
    PAGE_POLL = 0.6

    # ---------------- 认页 ----------------

    def page_key(self, boxes=None, texts=None):
        """当前页的页键；认不出返回 None（不猜、不默认成主城）。"""
        if boxes is None and texts is None:
            boxes = self.read_boxes(name="判页读屏") or []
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

    def page_is(self, key, boxes=None):
        return self.page_key(boxes=boxes) == key

    def page_name(self, key=None):
        if key is None:
            key = self.page_key()
        page = PAGES.get(key)
        return page.name if page else "未知页面"

    def require_page(self, key, time_out=None, dump=True):
        """等自己处在 key 这一页；等不到就返回 False。"""
        time_out = self.PAGE_TIMEOUT if time_out is None else time_out
        deadline = time.monotonic() + max(0.0, time_out)
        while True:
            actual = self.page_key()
            if actual == key:
                return True
            if time.monotonic() >= deadline:
                if dump:
                    self.dump_texts(f"等「{self.page_name(key)}」超时，"
                                    f"实际在「{self.page_name(actual)}」，当前屏幕文本")
                self.log_warning(f"require_page：期望 {key}，实际 {actual}")
                return False
            self.sleep(self.PAGE_POLL)

    # ---------------- 走页 ----------------

    def take(self, action, src=None, after_sleep=1.5):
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
