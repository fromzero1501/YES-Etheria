"""伊瑟业务层共用件：读字、判页面、点、回主城。

只调用 BaseEtheriaTask 已经有的原语，不改外壳一行：

  capture_frame()         取一帧（BGR ndarray）
  ocr(frame=…, name=…)    ok 2.0.6 的 OCR，返回 Box 列表（name / x / y / width / height）
  click(x, y)             0<x<1 自动走相对坐标
  click(box)              点框中心
  wait_until(cond, time_out=…)
  press_and_confirm(…)    按一次 + 判据（src/utils/press_confirm.py）
  press_dismiss(x, y, …)  关弹窗的落点（同一处刚按过就不再按）
  sleep(sec) / tap_escape()

为什么业务层要自己判主城：Etheria 的 recovery.recover_to_home、home_confirmation、
known_popups、field_battle 全是 Etheria 的坐标与文案，伊瑟上会「永远到不了主城」
并按 Etheria 坐标盲点。所以伊瑟任务一律 start_from_home=False、
recover_home_on_failure=False，进任务、回主城、关弹窗都由本层自己按伊瑟判定。
"""

from __future__ import annotations

import re
import threading
import time

import numpy as np

from ok import CannotFindException, TaskDisabledException

from src.utils.ocr_utils import normalize_ocr_text

# ---------------- 伊瑟主城（0–1 相对客户区） ----------------

# 主城判据只认右下角「异格者」这一个入口（用户 2026-12-08 定：判主城就只看这一条）。
# 实测该词框 (0.8510,0.9495)-(0.8815,0.9771)，裁 166x71 读 2 框、25.6 ms；
# 旧的那条 1208 宽横带要读 17–18 框、394 ms，因为它把左下聊天栏与上方图标碎片一起框了进来。
MAIN_EXIT_TEXT = "异格者"
MAIN_EXIT_AREA = (0.8400, 0.9450, 0.8900, 0.9850)

# 旧口径的四入口词表：只留给还需要「多入口交叉验证」的地方，主城判据不再用它。
MAIN_TEXTS = ("主线", "挑战", "超链协会", "竞技之域")

# 主城底部入口栏。四个入口全在这一条带上（实测：主线 (0.151,0.935)-(0.229,0.989) 14 帧
# 众数 9；超链协会 (0.565,0.941)-(0.655,0.996) 32 帧众数 16；竞技之域 (0.669,0.941)-(0.864,0.987)
# 31 帧众数 11；挑战在主城栏内 (0.796,0.947)-(0.819,0.978)）。只读这一条 5% 的带，
# 比整屏快十倍；侧边菜单铺开会把这排盖住，因此不必再整屏读 MENU_HINTS。
MAIN_BAR_AREA = (0.1400, 0.9300, 0.8700, 1.0000)

# 锚定区域（准则 §0.1）：读不到就把区域放大 ANCHOR_GROW 倍再找一次；找到后以命中框中心
# 重定「等面积」区域，所以常态只平移不膨胀，耗时不会随轮数变长。
# ANCHOR_MIN_SCALE 只防一种情况：换到低分辨率后文字本身变大，原面积装不下整框。
ANCHOR_GROW = 1.8
ANCHOR_MIN_SCALE = 2.6
MAIN_MIN_HITS = 2

# 侧边菜单铺开后独有的格子文案（主城里没有这几句，邮件页里也没有「邮件」）
MENU_HINTS = ("邮件", "通行证", "成就", "图鉴")
# 主城 ESC 系统菜单（继续游戏 / 设置 / 返回登录 / 退出游戏）独有的句子。
# 故意不写「设置」：它在别处也出现，会把普通页面误判成菜单。
ESC_MENU_TEXTS = ("继续游戏", "返回登录", "退出游戏")
# 主城右上角的菜单按钮（四方块无文字，只能固定坐标）
MENU_BTN = (0.928, 0.043)
# 点主城空白处关掉侧边菜单
MENU_CLOSE_POINT = (0.558, 0.627)
# 主城底栏（只认最下面那一行，避开页面中间的同类字）
BOTTOM_NAV_STRICT = (0.0, 0.90, 1.0, 1.0)
# 页面右下角：页内「一键领取」这类按钮优先在这一带找文本
RIGHT_BOTTOM = (0.55, 0.70, 1.0, 1.0)

# 人速闸：采样相邻点击 P25 = 1.663 s，动作前留 1.2 s（基类另加 0.4 s ≈ 1.6 s）
ACTION_GAP = 1.2
# 回主城的 ESC 上限（卡死出口，不是可调项）
MAIN_ESCAPES = 6

# 弹窗「确定」按钮的查找区（中央偏下）；读不到字时用同区的坐标兜底
POPUP_CONFIRM_AREA = (0.32, 0.54, 0.68, 0.86)
# 配装冲突提示（选完预设可能弹）
PRESET_POPUP_TEXTS = ("是否继续使用", "配装已被其他角色装备")
# 战前提示（源器 / 智壳空位）
BATTLE_POPUP_TEXTS = ("是否确定进入战斗",)

#: 暂停闸的轮询间隔（秒）：暂停中每这么久醒一次看玩家有没有点继续。
PAUSE_POLL = 0.2


def center_y(box) -> float | None:
    try:
        return float(box.y) + float(box.height) / 2
    except (AttributeError, TypeError, ValueError):
        return None


def center_x(box) -> float | None:
    try:
        return float(box.x) + float(box.width) / 2
    except (AttributeError, TypeError, ValueError):
        return None


class EtheriaTaskMixin:
    """伊瑟业务的读字/判页面原语。混在 EtheriaOneTimeTask 前面用。"""

    # 外壳钩子：伊瑟不需要 Etheria 的「开跑先回主城 / 失败后回主城」那套恢复流程
    start_from_home = False
    recover_home_on_failure = False

    # ---------------- 鼠标落点（业务口径，框架不动） ----------------
    # 用户 2026-12-08：「算了，不用动框架了，只需要后续脚本没这个鼠标复位就行了。」
    # 框架侧（src/interaction/EtheriaInteraction.py）每次 click 结束按 move_back、每次 operate 结束按
    # restore_cursor 把光标 SetCursorPos 挪回操作前的位置，任务连点时像鼠标被反复拽回去。
    # 这里在业务混入层把它关掉：本仓库所有伊瑟任务都混入本类，等于只有脚本改行为、框架保持原样。
    def operate(self, func, block: bool = True, restore_cursor: bool = True):
        """原版 operate(func, block, restore_cursor)；restore_cursor 恒按 False 走。"""
        return super().operate(func, block=block, restore_cursor=False)

    def click(self, x=-1, y=-1, move_back=None, **kwargs):
        """原版 click(..., move_back=...)；恒按 move_back=False，点完停在点的位置。

        第三个位置参数必须收进形参，不能留在 ``**kwargs`` 里再塞 move_back：
        框架的 click_relative 用 ``self.click(x, y, move_back, ...)`` 这种位置传法，
        两下一撞就是 ``got multiple values for argument 'move_back'``，
        所有相对坐标点击（click_rel）都会当场抛 TypeError。
        """
        return super().click(x, y, move_back=False, **kwargs)

    # ---------------- 读字 ----------------

    # 区域读（默认关）：打开后只把 area 那一块裁出来送 OCR，而不是整帧识别后在本地过滤。
    # 关着时行为与改动前逐字一致，其余任务不受影响；目前只有全球赛助威打开。
    crop_reads = False
    crop_pad = 0.03          # 裁图四周外扩（相对值），防贴边文字被检测器切掉
    crop_min_pixels = 40     # 区域太窄就不裁，免得送进去一块无意义的碎片

    def _crop_for_area(self, frame, area, crop=None):
        """``area`` 对应的裁图与左上偏移；不裁时返回 (None, (0, 0))。

        ``crop`` 为 None 时跟随类属性 ``crop_reads``；显式 True/False 按调用点覆盖，
        这样只给热点判据开裁图，不会把整个任务的读数区一起变成裁剪区。
        """
        if crop is None:
            crop = self.crop_reads
        if not crop or area is None:
            return None, (0, 0)
        height, width = frame.shape[:2]
        if width <= 0 or height <= 0:
            return None, (0, 0)
        x1, y1, x2, y2 = area
        left = int(max(0.0, float(x1) - self.crop_pad) * width)
        top = int(max(0.0, float(y1) - self.crop_pad) * height)
        right = int(min(1.0, float(x2) + self.crop_pad) * width)
        bottom = int(min(1.0, float(y2) + self.crop_pad) * height)
        if right - left < self.crop_min_pixels or bottom - top < self.crop_min_pixels:
            return None, (0, 0)
        patch = frame[top:bottom, left:right]
        if getattr(patch, "size", 0) == 0:
            return None, (0, 0)
        if not patch.flags["C_CONTIGUOUS"]:
            patch = np.ascontiguousarray(patch)
        return patch, (left, top)

    def read_boxes(self, frame=None, area=None, name="伊瑟读字", crop=None, reread=None):
        """一帧的 OCR 结果；``area`` = (x1, y1, x2, y2) 相对坐标，按框中心过滤。

        ``crop_reads`` 打开时只识别 ``area`` 那一块（外扩 ``crop_pad``），再把框坐标换算回整帧；
        裁出来的小块读空会走基类的「加边框 → 放大 2× · 3×」重读。裁图里落在外扩余量上的框
        仍按 ``area`` 过滤掉，所以判定口径与整帧识别一致。

        ``reread`` 显式控制「读空就整帧重读」：默认（None）跟着裁图走。判页这种
        「读空本来就正常」的调用传 False——每块都重读一次整帧，一轮判页就是 400 毫秒起步。
        """
        frame = frame if frame is not None else self.capture_frame()
        if frame is None:
            return []
        patch, offset = self._crop_for_area(frame, area, crop)
        source = frame if patch is None else patch
        flag = (patch is not None) if reread is None else bool(reread)
        try:
            boxes = list(self.ocr(frame=source, name=name, reread=flag) or [])
        except TaskDisabledException:
            raise
        except Exception as error:  # 读字失败就是没读到，不往上抛
            self.log_info(f"{name}：读字失败 {error}")
            return []
        if patch is not None and boxes:
            dx, dy = offset
            for box in boxes:
                box.x = int(box.x) + dx
                box.y = int(box.y) + dy
        if area is None or not boxes:
            return boxes
        x1, y1, x2, y2 = area
        height, width = frame.shape[:2]
        keep = []
        for box in boxes:
            cx, cy = center_x(box), center_y(box)
            if cx is None or cy is None:
                continue
            if x1 <= cx / width <= x2 and y1 <= cy / height <= y2:
                keep.append(box)
        return keep

    def text_names(self, *args, **kwargs) -> list[str]:
        return [normalize_ocr_text(getattr(box, "name", "") or "")
                for box in self.read_boxes(*args, **kwargs)]

    def has_any(self, words, *args, **kwargs) -> bool:
        names = self.text_names(*args, **kwargs)
        return any(normalize_ocr_text(word) in name for word in words for name in names)

    def has_text(self, word, *args, **kwargs) -> bool:
        return self.has_any((word,), *args, **kwargs)

    def has_exact(self, word, area=None, frame=None, crop=None) -> bool:
        """整词相等（「领取」不能命中「一键领取」时用）。"""
        target = normalize_ocr_text(word)
        return any(name == target
                   for name in self.text_names(frame=frame, area=area, crop=crop,
                                               name=f"整词「{word}」"))

    def region_ratio(self, area, mask_fn) -> float | None:
        """区域里满足 ``mask_fn(b, g, r)`` 的像素占比（BGR int16）；取不到彩色帧返回 None。"""
        frame = self.capture_frame()
        if frame is None or getattr(frame, "size", 0) == 0 or getattr(frame, "ndim", 0) == 2:
            return None
        height, width = frame.shape[:2]
        x1, y1, x2, y2 = area
        patch = frame[int(y1 * height):int(y2 * height), int(x1 * width):int(x2 * width)]
        if patch.size == 0:
            return None
        bgr = patch.astype(np.int16)
        mask = mask_fn(bgr[:, :, 0], bgr[:, :, 1], bgr[:, :, 2])
        return float(mask.sum()) / float(mask.size)

    def find_text(self, word, area=None, frame=None, crop=None):
        """命中的第一个框（全帧坐标）；读不到返回 None。"""
        target = normalize_ocr_text(word)
        for box in self.read_boxes(frame=frame, area=area, crop=crop, name=f"找「{word}」"):
            if target and target in normalize_ocr_text(getattr(box, "name", "") or ""):
                return box
        return None

    def find_exact(self, word, area=None, frame=None, crop=None):
        """整词命中的第一个框（「签到」不能命中「待签到」时用）。"""
        target = normalize_ocr_text(word)
        for box in self.read_boxes(frame=frame, area=area, crop=crop, name=f"整词找「{word}」"):
            if target and normalize_ocr_text(getattr(box, "name", "") or "") == target:
                return box
        return None

    # ---------------- 锚定区域（自适应，准则 §0.1） ----------------

    def _anchor_cache(self) -> dict:
        cache = getattr(self, "_anchor_areas", None)
        if cache is None:
            cache = {}
            self._anchor_areas = cache
        return cache

    def locate_anchor(self, word, area, frame=None, grow=None, min_scale=None):
        """在 ``area`` 里找 ``word``；找到就返回一块以它为中心的新区域，读不到返回 None。

        准则 §0.1 的通用实现：判据读的是「一块跟着文字走的活区域」，不是写死的常量。

        两级读：先按当前区域读（实测 20–35 ms）；读不到才把它按 ``grow`` 放大再读一次——
        这一步只在区域偏了、界面平移了、或换了分辨率时才会发生。

        找到之后以命中框中心重定一块**等面积**区域：尺寸不小于原区域，也不小于实测框的
        ``min_scale`` 倍。所以常态下只有平移、没有膨胀，耗时不会随运行轮数变长。

        学到的新区域按 ``word`` 记在本实例上，下次同一个词直接用记下的那块（传 ``area`` 也一样，
        常量只在第一次生效）。``read_boxes`` 裁剪后已把框坐标折回整帧，所以这里取到的
        ``center_x/center_y`` 就是整帧像素。

        返回 None 表示这次没读到（调用方判否；基类的 ``reread`` 还会整帧重读一次兜底）。
        """
        cache = self._anchor_cache()
        base = cache.get(word) or area
        if base is None:
            return None
        grow = ANCHOR_GROW if grow is None else float(grow)
        min_scale = ANCHOR_MIN_SCALE if min_scale is None else float(min_scale)

        frame = frame if frame is not None else self.grab()
        if frame is None:
            return None
        height, width = frame.shape[:2]
        if width <= 0 or height <= 0:
            return None

        x1, y1, x2, y2 = base
        base_w, base_h = x2 - x1, y2 - y1

        hit = self.find_text(word, area=base, frame=frame, crop=True)
        if hit is None:
            cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
            half_w, half_h = base_w * grow / 2.0, base_h * grow / 2.0
            wide = (max(0.0, cx - half_w), max(0.0, cy - half_h),
                    min(1.0, cx + half_w), min(1.0, cy + half_h))
            hit = self.find_text(word, area=wide, frame=frame, crop=True)
            if hit is None:
                return None
            self.log_info(f"「{word}」不在原区域里，放大 {grow} 倍后找到了，重定区域")

        cx = center_x(hit)
        cy = center_y(hit)
        if cx is None or cy is None:
            return None
        cx /= width
        cy /= height
        box_w = float(getattr(hit, "width", 0) or 0) / width
        box_h = float(getattr(hit, "height", 0) or 0) / height
        w = max(base_w, box_w * min_scale)
        h = max(base_h, box_h * min_scale)
        learned = (max(0.0, cx - w / 2.0), max(0.0, cy - h / 2.0),
                   min(1.0, cx + w / 2.0), min(1.0, cy + h / 2.0))
        cache[word] = learned
        return learned

    def anchor_visible(self, word, area, frame=None) -> bool:
        """``locate_anchor`` 的布尔版：命中即 True 并顺手学好区域，读不到 False。"""
        return self.locate_anchor(word, area, frame) is not None

    def dump_texts(self, label: str) -> list[str]:
        names = self.text_names(name=label)
        self.log_info(f"{label}：{' / '.join(names) if names else '（一个都没读到）'}")
        return names

    # ---------------- 判页面 ----------------

    def is_main(self, frame=None) -> bool:
        """主城：右下角「异格者」在，就是主城——只判这一个词。

        这个词只出现在主城底栏最右一格，别的页面没有；侧边菜单铺开会把底栏整排盖住，
        读不到自然判否，所以不必再额外排除 MENU_HINTS。
        实测裁 166x71 读 2 框、25.6 ms；旧的 1208 宽横带要 394 ms、18 框。
        """
        return self.has_text(MAIN_EXIT_TEXT, frame=frame, area=MAIN_EXIT_AREA,
                             crop=True, name="判主城")

    def menu_visible(self, frame=None) -> bool:
        """侧边菜单在不在：只认「邮件」二字（邮件页里也没有这两个字）。"""
        return self.has_text("邮件", frame=frame, area=(0.5500, 0.0600, 0.7800, 0.2200), crop=True)

    def menu_open(self, frame=None) -> bool:
        """严格一档：命中「邮件」且命中任一菜单独有格（日志/兜底用）。"""
        return self.has_text("邮件", frame=frame, area=(0.5500, 0.0600, 0.7800, 0.2200), crop=True) and self.has_any(MENU_HINTS[1:], frame=frame)

    def esc_menu_visible(self, frame=None) -> bool:
        """主城的 ESC 系统菜单开着（继续游戏 / 返回登录 / 退出游戏）。"""
        return self.has_any(ESC_MENU_TEXTS, frame=frame, area=(0.2279, 0.5111, 0.3406, 0.5899), crop=True)

    def _scan_main(self, names):
        """一帧文本判三件：主城 / 侧边菜单 / ESC 系统菜单。

        口径与 is_main / menu_visible / esc_menu_visible 完全一致，只是把三遍读屏
        合成一遍：回主城的每一轮都要判这三件，分开判就是三轮整帧 OCR。
        """
        def hit(word):
            return any(normalize_ocr_text(word) in name for name in names)

        # 主城口径与 is_main 完全一致：右下角「异格者」在就是主城。
        main = hit(MAIN_EXIT_TEXT)
        return main, hit("邮件"), any(hit(word) for word in ESC_MENU_TEXTS)

    def close_esc_menu(self) -> bool:
        """关掉 ESC 系统菜单：优先点「继续游戏」，读不到才补一次 ESC。

        ESC 在伊瑟主城是「打开」这个菜单，不是「退出」，所以这里绝不循环按 ESC；
        按完必须复核菜单是否真的关了，关不掉就把结论交给调用方。
        """
        box = self.find_text("继续游戏", area=(0.2279, 0.5111, 0.3406, 0.5899), crop=True)
        if box is not None:
            self.pause_beat()
            self.click(box, after_sleep=0, name="继续游戏")
        else:
            self.pause_beat(0.6)
            self.tap_escape(after_sleep=0)
        if self.esc_menu_visible():
            self.log_info("ESC 系统菜单没关掉")
            return False
        return True

    # ---------------- 暂停 ----------------

    def sleep(self, timeout: float):
        """框架的暂停只拦在 sleep 里，所以每次睡之前先过一次暂停闸。"""
        self._pause_gate()
        return super().sleep(timeout)

    def _pause_gate(self) -> None:
        """暂停中把这一轮卡在这里，直到玩家点继续（或停止）。

        ok 的任务级暂停（BaseTask.pause → executor.pause(task)）只是把
        ``task.paused`` 置真，真正的等待发生在 ``executor.sleep`` 里；
        所以只要业务在动之前走到这里，就不会在暂停状态下继续点。
        """
        while bool(getattr(self, "paused", False)):
            super().sleep(PAUSE_POLL)

    def wait_until(self, condition, *args, **kwargs):
        """轮询判据里也要过暂停闸：ok 的 wait_condition 本身不等暂停。"""

        def guarded():
            self._pause_gate()
            return condition()

        return super().wait_until(guarded, *args, **kwargs)

    # ---------------- 点 ----------------

    def click_rel(self, x: float, y: float, after_sleep: float = 0.0, name: str = "") -> bool:
        return bool(self.click(x, y, after_sleep=after_sleep, name=name))

    def pause_beat(self, gap: float = ACTION_GAP) -> None:
        """识别到 → 点击之间的人速闸。"""
        self.sleep(gap)

    def click_text(self, word: str, area=None, after_sleep: float = 0.0, name: str = "",
                   beat: bool = True) -> bool:
        """读得到就点框中心，读不到返回 False（坐标兜底由调用方决定）。

        ``beat=False`` 给「调用方已经先 pause_beat 过」的场景用，避免人速闸叠两次。
        """
        box = self.find_text(word, area=area, crop=True)
        if box is None:
            return False
        if beat:
            self.pause_beat()
        return bool(self.click(box, after_sleep=after_sleep, name=name or word))

    def wait_text(self, word: str, area=None, time_out: float = 10.0) -> bool:
        """等某段文字读得出来（原版 ``click_text(time_out=…)`` 的等待那半）。"""
        return self.wait_found(lambda: self.has_text(word, area=area, crop=True), time_out=time_out)

    def click_text_wait(self, word: str, area=None, time_out: float = 10.0,
                        after_sleep: float = 0.0, name: str = "") -> bool:
        """等文字出现再点它的框中心；超时返回 False（不兜底坐标）。"""
        if not self.wait_text(word, area=area, time_out=time_out):
            return False
        return self.click_text(word, area=area, after_sleep=after_sleep, name=name)

    def find_regex(self, pattern, area=None, frame=None):
        """正则匹配 OCR 文本的第一个框（「第N天」这类中间夹空格的整句）。"""
        target = pattern.pattern if hasattr(pattern, "pattern") else str(pattern)
        for box in self.read_boxes(frame=frame, area=area, name=f"正则「{target}」"):
            name = normalize_ocr_text(getattr(box, "name", "") or "")
            if re.search(target, name):
                return box
        return None

    def has_regex(self, pattern, area=None, frame=None) -> bool:
        return self.find_regex(pattern, area=area, frame=frame) is not None

    def wait_found(self, check, time_out: float = 6.0) -> bool:
        """轮询判据（每次自己取新帧）；超时返回 False。"""
        result = self.wait_until(lambda: bool(check()), time_out=time_out)
        return bool(result)

    # ---------------- 回主城 ----------------

    def go_to_main_city(self, frame=None, names=None) -> bool:
        """伊瑟版回主城：先关 ESC 系统菜单，再关侧边菜单，再 ESC 逐级退，最后按四入口复核。

        ESC 在伊瑟主城是「打开」系统菜单而不是「退出」：菜单开着时再按只会反复开关，
        所以每一轮都先认菜单、先点「继续游戏」，绝不带着菜单按 ESC。

        每轮只读一次屏：ESC 菜单 / 主城 / 侧边菜单在同一份文本上判（原本是三遍整帧 OCR）。
        ``frame`` / ``names`` 可以传入调用方刚拿到的那一帧与它的文本，省掉开头重复的一次
        读屏（exit_to_main 就这么用）；只传 frame 仍要重新 OCR。
        """
        for _ in range(MAIN_ESCAPES):
            if names is None:
                if frame is None:
                    frame = self.capture_frame()
                names = self.text_names(frame=frame, name="判主城") or ()
            frame = None
            main, menu, esc = self._scan_main(names)
            names = None
            if esc:
                self.close_esc_menu()
                continue
            if main:
                return True
            if menu:
                self.pause_beat()
                self.click_rel(*MENU_CLOSE_POINT, after_sleep=0, name="关菜单")
                self.sleep(0.2)
                continue
            self.pause_beat(0.6)
            self.tap_escape(after_sleep=0)
        if self.esc_menu_visible():
            self.close_esc_menu()
        return self.is_main()

    def exit_to_main(self) -> bool:
        """收尾：与 go_to_main_city 走同一个出口（ESC 预算只算一份，不各自再数一遍）。

        收尾这句日志原先要读三次屏才判得出来（is_main / menu_visible / esc_menu_visible），
        现在只读一次，并且那一帧与文本直接交给 go_to_main_city 复用。
        """
        frame = self.capture_frame()
        names = self.text_names(frame=frame, name="判收尾") or ()
        main, menu, esc = self._scan_main(names)
        if not main or menu or esc:
            self.log_info("收尾：交给回主城流程（ESC 预算共用 MAIN_ESCAPES）")
        return self.go_to_main_city(frame=frame, names=names)

    # ---------------- 原版基类兼容层 ----------------
    #
    # ok-Etheria 的业务脚本是按 BaseEtheriaTask 的私有原语写的（tap_real / key_real /
    # hold_key_until / post_swipe / screen_texts / wait_value / stage …）。
    # 移植到宿主时不动那些业务脚本的调用点，改成在这里用 BaseEtheriaTask 已有原语实现同名方法，
    # 这样 9 个业务的移植都是「常量 + 判据 + 流程」逐行搬运，不再各写一份点击逻辑。

    def grab(self):
        """取一帧（原版 ``self.grab()``）。"""
        return self.capture_frame()

    def frame_size(self):
        """客户区宽高（像素）；取不到返回 (0, 0)。"""
        width = int(getattr(self, "width", 0) or 0)
        height = int(getattr(self, "height", 0) or 0)
        if width > 0 and height > 0:
            return width, height
        frame = self.capture_frame()
        if frame is None:
            return 0, 0
        height, width = frame.shape[:2]
        return int(width), int(height)

    def screen_texts(self, area=None, frame=None):
        """整屏（或指定区域）读到的文字清单。"""
        return self.text_names(frame=frame, area=area) or []

    def stage(self, text: str, *args) -> None:
        """进度一句话：优先写进宿主状态栏，退化到日志。"""
        message = " ".join(str(item) for item in (text,) + args if item != "")
        self.info_set("状态", message)
        self.log_info(message)

    def stop_requested(self) -> bool:
        """玩家是否按了停止（宿主不同版本字段不一样，逐个试，取不到就当没停）。"""
        for name in ("_accounts_stop", "stop_requested"):
            checker = getattr(self, name, None)
            if callable(checker):
                try:
                    return bool(checker())
                except TaskDisabledException:
                    raise
                except Exception:
                    continue
        for name in ("stop_event", "_stop_event"):
            event = getattr(self, name, None)
            is_set = getattr(event, "is_set", None)
            if callable(is_set):
                try:
                    return bool(is_set())
                except TaskDisabledException:
                    raise
                except Exception:
                    continue
        return False

    def wait_screen(self, words, time_out: float = 8.0, area=None, crop=None) -> bool:
        """等这批词里任意一个出现（原版 ``wait_screen``）。

        ``area``/``crop`` 会透传给判据：轮询里读整屏是最贵的组合（整帧 623 ms，比固定睡还慢），
        调用方只要知道目标在哪一块，就该把 ``area`` 给上并让 ``crop=True``。
        """
        return self.wait_found(lambda: self.has_any(tuple(words), area=area, crop=crop),
                               time_out=time_out)

    def wait_value(self, producer, time_out: float = 6.0, poll: float = 0.3, label: str = ""):
        """轮询一个「取到值就算成功」的函数；超时返回 None（原版 ``wait_value``）。"""
        deadline = time.time() + max(0.0, float(time_out))
        while True:
            value = producer()
            if value:
                return value
            if self.stop_requested():
                return None
            if time.time() >= deadline:
                if label:
                    self.log_info(f"等「{label}」超时（{time_out:.1f} 秒）")
                return None
            self.sleep(poll)

    def capture_frame(self, screenshot_name=None):
        """包一层记整段耗时：超过 100 ms 就记一行，和 `next_frame` 的等待日志对照着看。

        正常一轮取帧不到 100 ms。记了它就能把「抓帧慢」和「判据慢」分开：
        本行是整段，`等画面重试了 N 次` 那行是其中的等待，两者的差是冻结检测与兜底开销。
        """
        started = time.perf_counter()
        frame = super().capture_frame(screenshot_name)
        spent = (time.perf_counter() - started) * 1000.0
        if spent >= 100.0:
            size = ""
            shape = getattr(frame, "shape", None)
            if shape is not None and len(shape) >= 2:
                size = f"，{shape[1]}x{shape[0]}"
            self.log_info(f"取帧整段 {spent:.0f} ms{size}")
        return frame

    def next_frame(self):
        """取下一帧；宿主那个「拿不到就睡 1 秒」在这里换成 40 ms 重试。

        宿主的 ``TaskExecutor.next_frame`` 在 ``can_capture()`` 为假（WGC 正在重建
        帧池）或 ``get_frame()`` 返回空时，会 ``sleep_time = 1`` 整秒白睡一次。
        界面明明已经停稳，日志里两帧之间却隔了 1.2 秒，差的就是这一下。

        这里保持同样的超时上限与 ``check_enabled`` 语义，只把重试间隔降到 40 ms。

        必须落到 executor 的抓帧：``BaseEtheriaTask.capture_frame()`` 第一句就是
        ``self.next_frame()``，这里若回调 capture_frame 会形成互递归
        （2026-12-07 实测 RecursionError: maximum recursion depth exceeded）。
        """
        executor = getattr(self, "executor", None)
        if executor is None:
            return super().next_frame()

        # 只打一次：用来确认跑的是新版（旧进程不会打这一行）
        if not getattr(self, "_next_frame_noted", False):
            self._next_frame_noted = True
            self.log_info("next_frame 走本地实现（40 ms 重试，替代宿主的整秒等待）")

        deadline = time.monotonic() + 6.0
        tries = 0
        started = time.monotonic()
        while not executor.exit_event.is_set():
            executor.check_enabled()
            if executor.can_capture():
                frame = executor.method.get_frame()
                if frame is not None:
                    executor._frame = frame
                    executor._last_frame_time = time.time()
                    blur = getattr(executor, "blur_overlay_processor", None)
                    if blur is not None:
                        blur.next_frame(frame)
                    waited = time.monotonic() - started
                    if waited >= 0.3:
                        self.log_info(f"等画面重试了 {tries} 次、{waited * 1000:.0f} ms 才拿到帧")
                    return frame
            tries += 1
            if time.monotonic() >= deadline:
                return None
            self.sleep(0.04)
        return None

    def invalidate_ocr(self) -> None:
        """丢掉 OCR 缓存；宿主每次 ocr() 都 reread，这里不需要额外动作。"""
        return None

    def clear_pressed(self) -> None:
        """清残留的按下态（宿主走真实输入，抬键由 hold/release 负责，这里空实现）。"""
        return None

    def bring_game_front(self) -> bool:
        """把游戏窗口提到前台；后台截图/后台点击不依赖它，只有真实键鼠要。"""
        try:
            return bool(self._bring_game_to_foreground())
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_info(f"提游戏到前台失败（{error!r}）")
            return False

    def ensure_foreground(self) -> bool:
        """提前台，失败再试一次；两次都不成才告警（不抛异常）。"""
        if self.bring_game_front():
            return True
        self.sleep(0.3)
        if self.bring_game_front():
            return True
        self.log_warning("游戏没拿到前台：真实键鼠这一步可能打空")
        return False

    def tap_real(self, x: float, y: float, after_sleep: float = 0.0, name: str = "") -> bool:
        """前台真实鼠标点（相对坐标）。前台点不动就退回后台点击，两种情况都如实记日志。"""
        point = (float(x), float(y))
        ok = False
        try:
            ok = bool(self.real_mouse_click(point, name or "前台点击"))
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_info(f"{name or '前台点击'}：前台点击不可用（{error!r}），退回后台点击")
        if not ok:
            ok = bool(self.click(point[0], point[1], after_sleep=0.0, name=name))
        self.sleep(after_sleep)
        return ok

    def tap_hard(self, x: float, y: float, after_sleep: float = 0.0, name: str = "") -> bool:
        """直接真鼠标点一下（相对坐标），不走「送游戏点击→补按→Esc→真鼠标」那条阶梯。

        PigTask 声明了按前台方式运行、窗口已经在前台；那条阶梯每点一次要先释放滞留按键、
        再把窗口前台化、移动光标、点完还原，实测每次 1.2–1.5 s，而它试的前三个手段在本机
        100% 无效。这里用 pynput 直接按下/抬起，和「绝对坐标注入」拖拽是同一个输入族。
        取不到画面或窗口原点时如实退回 ``tap_real``，不静默降级。
        """
        try:
            from pynput.mouse import Button, Controller
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_info(f"{name or '点击'}：pynput 不可用（{error!r}），退回 tap_real")
            return self.tap_real(x, y, after_sleep=after_sleep, name=name)
        width, height = self.frame_size()
        origin = self.capture_origin()
        if not width or not height or origin is None:
            self.log_info(f"{name or '点击'}：取不到画面或窗口原点，退回 tap_real")
            return self.tap_real(x, y, after_sleep=after_sleep, name=name)
        target = (int(origin[0]) + int(round(float(x) * width)),
                  int(origin[1]) + int(round(float(y) * height)))
        try:
            mouse = Controller()
            mouse.position = target
            self.sleep(0.02)
            mouse.click(Button.left)
            self.log_info(f"{name or '点击'}：真鼠标 {target[0]},{target[1]}")
            ok = True
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_info(f"{name or '点击'}：真鼠标不可用（{error!r}），退回 tap_real")
            ok = self.tap_real(x, y, after_sleep=after_sleep, name=name)
            return ok
        self.sleep(after_sleep)
        return ok

    def tap_box_real(self, box, after_sleep: float = 0.0, name: str = "") -> bool:
        """点 OCR 框中心（前台真实鼠标）。"""
        width, height = self.frame_size()
        if not width or not height:
            return bool(self.click(box, after_sleep=after_sleep, name=name))
        center_x = float(getattr(box, "x", 0)) + float(getattr(box, "width", 0)) / 2.0
        center_y = float(getattr(box, "y", 0)) + float(getattr(box, "height", 0)) / 2.0
        return self.tap_real(center_x / width, center_y / height,
                             after_sleep=after_sleep, name=name)

    def key_real(self, key: str, down_time: float = 0.08, after_sleep: float = 0.0,
                 name: str = "") -> bool:
        """真实按一次键（原版 ``key_real``）：down_time 用来控「按住多久」。"""
        ok = False
        try:
            if down_time and down_time > 0:
                ok = bool(self.hold_key(key, float(down_time)))
            else:
                ok = bool(self.tap_key(key))
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_info(f"{name or key}：真实按键不可用（{error!r}）")
            ok = False
        self.sleep(after_sleep)
        return ok

    def hold_key_until(self, key: str, condition, time_out: float = 15.0, poll: float = 0.25,
                       name: str = "") -> bool:
        """长按住某个键，直到判据成立或到时间；返回判据是否成立（到时间会抬键）。"""
        hit = {"ok": False}

        def press():
            try:
                self.hold_key(key, float(time_out))
            except TaskDisabledException:
                raise
            except Exception as error:
                self.log_info(f"{name or ('长按 ' + key)}：按住失败（{error!r}）")

        worker = threading.Thread(target=press, daemon=True)
        worker.start()
        try:
            deadline = time.time() + float(time_out)
            while time.time() < deadline:
                if self.stop_requested():
                    break
                if condition():
                    hit["ok"] = True
                    break
                self.sleep(poll)
        finally:
            try:
                self.release_move_keys()
            except TaskDisabledException:
                raise
            except Exception:
                pass
        return hit["ok"]

    def post_swipe(self, x_from: float, y_from: float, x_to: float, y_to: float,
                   duration: float = 0.6, settle_time: float = 0.3,
                   steps: int = 12) -> bool:
        """相对坐标拖一下：先走宿主的消息通路，拿不到再退真拖。

        原版 ``post_swipe`` 是 ``EtheriaInteraction.post_swipe``——把
        WM_LBUTTONDOWN / WM_MOUSEMOVE / WM_LBUTTONUP 直接投给游戏窗口，
        不按真实左键、可以后台。伊瑟这类直接读鼠标输入的游戏只认这条路；
        而 ``drag_client`` 的真实拖拽只挪系统光标、中途不发移动消息，
        滑这条活动列表时几乎不动（2026-12-07 22:34 日志 9 次空拖）。
        """
        width, height = self.frame_size()
        if not width or not height:
            return False
        interaction = getattr(getattr(self, "executor", None), "interaction", None)
        swipe = getattr(interaction, "post_swipe", None)
        if swipe is not None:
            try:
                # 宿主这个方法没有返回值：没抛异常就代表消息已经发完。
                swipe(int(x_from * width), int(y_from * height),
                      int(x_to * width), int(y_to * height),
                      duration=duration, steps=steps)
            except TaskDisabledException:
                raise
            except Exception as error:
                self.log_info(f"消息通路拖动失败（{error!r}），改用真拖")
            else:
                self.sleep(settle_time)
                return True
        start = (int(x_from * width), int(y_from * height))
        end = (int(x_to * width), int(y_to * height))
        try:
            ok = bool(self.drag_client(start, end, duration=duration))
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_info(f"拖动失败（{error!r}）")
            ok = False
        self.sleep(settle_time)
        return ok

    def capture_origin(self):
        """捕获画面左上角在屏幕上的绝对坐标；取不到返回 None。"""
        capture = getattr(getattr(self, "executor", None), "interaction", None)
        capture = getattr(capture, "capture", None)
        if capture is None:
            return None
        for getter in ("get_capture_origin", "get_abs_cords"):
            method = getattr(capture, getter, None)
            if method is None:
                continue
            try:
                if getter == "get_abs_cords":
                    point = method(0, 0)
                else:
                    point = method()
                return int(point[0]), int(point[1])
            except TaskDisabledException:
                raise
            except Exception:
                continue
        return None

    def drag_real(self, x_from: float, y_from: float, x_to: float, y_to: float,
                  duration: float = 0.9, steps: int = 18, settle_time: float = 0.3,
                  hold_before: float = 0.0, gap: float = None,
                  segments: int = 1, segment_pause: float = 0.0) -> bool:
        """真实鼠标拖拽（时序照 ok-Etheria 的 ``drag_real_line``）。

        位移必须靠 pynput 的 ``mouse.move()``——Windows 上它走 ``SendInput``
        的 ``MOUSEEVENTF_MOVE``，产生的是 raw input；伊瑟这类游戏只认
        raw input 的位移。``SetCursorPos``（``mouse.position = ...``）只是把
        光标瞬移过去，游戏读不到中途位移，表现就是「按下去了、滑一下就
        脱手」——原版把这条结论写在 ``drag_real_line`` 的注释里。
        """
        try:
            from pynput.mouse import Button, Controller
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_info(f"真实拖拽：pynput 不可用（{error!r}）")
            return False
        width, height = self.frame_size()
        origin = self.capture_origin()
        if not width or not height or origin is None:
            self.log_info("真实拖拽：拿不到画面尺寸或窗口屏幕原点")
            return False
        start = (origin[0] + int(x_from * width), origin[1] + int(y_from * height))
        end = (origin[0] + int(x_to * width), origin[1] + int(y_to * height))
        total_x = end[0] - start[0]
        total_y = end[1] - start[1]
        steps = max(1, int(steps))
        segments = max(1, int(segments))
        if gap is None:
            gap = max(0.0, float(duration)) / steps
        else:
            gap = max(0.0, float(gap))
        per_segment = max(1, steps // segments)
        mouse = Controller()
        try:
            original = mouse.position
        except TaskDisabledException:
            raise
        except Exception:
            original = None
        done_x = done_y = 0
        try:
            mouse.position = start
            self.sleep(0.15)
            mouse.press(Button.left)
            self.sleep(0.12 + max(0.0, float(hold_before)))
            for index in range(1, steps + 1):
                want_x = int(round(total_x * index / float(steps)))
                want_y = int(round(total_y * index / float(steps)))
                mouse.move(want_x - done_x, want_y - done_y)
                done_x, done_y = want_x, want_y
                self.sleep(gap)
                if (segment_pause > 0 and segments > 1 and index < steps
                        and index % per_segment == 0):
                    self.sleep(segment_pause)
            self.sleep(0.12)
            mouse.release(Button.left)
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_info(f"真实拖拽失败（{error!r}）")
            return False
        finally:
            # 停止信号会打断 self.sleep，抬键与归位必须用 time.sleep 收尾。
            try:
                mouse.release(Button.left)
            except TaskDisabledException:
                raise
            except Exception:
                pass
            time.sleep(0.05)
            if original is not None:
                try:
                    mouse.position = original
                except TaskDisabledException:
                    raise
                except Exception:
                    pass
        self.sleep(settle_time)
        self.log_info(f"真实拖拽 ({x_from:.3f},{y_from:.3f})→({x_to:.3f},{y_to:.3f})，"
                      f"{duration:.2f}s / {steps} 步 × {segments} 段 / 实际位移 {abs(total_y)}px")
        return True

    def drag_abs(self, x_from: float, y_from: float, x_to: float, y_to: float,
                 duration: float = 1.2, steps: int = 60, hold_before: float = 0.0,
                 settle_time: float = 0.3) -> bool:
        """绝对坐标注入拖拽：``mouse_event(MOUSEEVENTF_MOVE|ABSOLUTE)`` 逐点走。

        与 :meth:`drag_real` 的差别只在位移的投递形态：pynput 发的是相对
        移动，这里发的是归一化到 0–65535 的绝对屏幕坐标。有些引擎只吃
        绝对坐标的注入序列，两者都不动时才轮到这里。
        """
        try:
            import win32api
            import win32con
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_info(f"绝对注入拖拽：win32 不可用（{error!r}）")
            return False
        width, height = self.frame_size()
        origin = self.capture_origin()
        if not width or not height or origin is None:
            self.log_info("绝对注入拖拽：拿不到画面尺寸或窗口屏幕原点")
            return False
        screen_w = max(1, win32api.GetSystemMetrics(0))
        screen_h = max(1, win32api.GetSystemMetrics(1))

        def to_abs(point: tuple[int, int]) -> tuple[int, int]:
            return (int(round(point[0] * 65535 / max(1, screen_w - 1))),
                    int(round(point[1] * 65535 / max(1, screen_h - 1))))

        start = (origin[0] + int(x_from * width), origin[1] + int(y_from * height))
        end = (origin[0] + int(x_to * width), origin[1] + int(y_to * height))
        steps = max(1, int(steps))
        gap = max(0.0, float(duration)) / steps
        move_abs = win32con.MOUSEEVENTF_MOVE | win32con.MOUSEEVENTF_ABSOLUTE
        old = win32api.GetCursorPos()
        held = False
        try:
            ax, ay = to_abs(start)
            win32api.mouse_event(move_abs, ax, ay, 0, 0)
            time.sleep(0.06)
            win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
            held = True
            if hold_before > 0:
                self.sleep(float(hold_before))
            for index in range(1, steps + 1):
                point = (int(round(start[0] + (end[0] - start[0]) * index / float(steps))),
                         int(round(start[1] + (end[1] - start[1]) * index / float(steps))))
                ax, ay = to_abs(point)
                win32api.mouse_event(move_abs, ax, ay, 0, 0)
                self.sleep(gap)
            win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
            held = False
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_info(f"绝对注入拖拽失败（{error!r}）")
            return False
        finally:
            if held:
                try:
                    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
                except TaskDisabledException:
                    raise
                except Exception:
                    pass
            time.sleep(0.05)
            try:
                win32api.SetCursorPos(old)
            except TaskDisabledException:
                raise
            except Exception:
                pass
        self.sleep(settle_time)
        self.log_info(f"绝对注入拖拽 ({x_from:.3f},{y_from:.3f})→({x_to:.3f},{y_to:.3f})，"
                      f"{duration:.2f}s / {steps} 步 / 实际位移 {abs(end[1] - start[1])}px")
        return True

    def click_popup_confirm(self, label: str = "") -> bool:
        """点弹窗里的「确定」：先读字，读不到再用中央偏下落点。"""
        box = self.find_text("确定", area=(0.32, 0.54, 0.68, 0.86), crop=True)
        if box is not None:
            return bool(self.click(box, after_sleep=0, name=label or "弹窗确定"))
        self.log_info(f"{label or '弹窗确定'}：没读到「确定」，用坐标兜底")
        return self.click_rel(0.500, 0.726, after_sleep=0, name=(label or "弹窗确定") + "(坐标)")

    def wait_battle_start(self, markers=("波次",), time_out: float = 15.0) -> bool:
        """等战斗/结算特征出现（原版 ``wait_battle_start``）。"""
        return self.wait_screen(markers, time_out=time_out)

    def record_failure(self, error) -> None:
        """原版把失败写进运行历史；宿主自己记，这里只在日志里留一句。"""
        self.log_info(f"失败原因：{error!r}")

    # ---------------- 「点一下 + 核对到达」组合动作 ----------------

    def names_in(self, area=None, frame=None) -> list[str]:
        """某区域里的全部文字（原版 ``names_in``）。"""
        return self.text_names(area=area, frame=frame)

    def click_rel_checked(self, x: float, y: float, expect, wait_time: float = 6.0,
                          after_sleep: float = 0.0, name: str = "",
                          expect_area=None) -> bool:
        """相对坐标点一下，再等 expect 里的任一句出现；返回是否到达。

        原版语义：点完等判据，判据到就算成功，等不到返回 False（由调用方决定重试或报错）。

        准则 §2.1：点完不必睡，判据会在抓到新帧时命中；``after_sleep=0`` 配合 ``expect_area``
        是这套脚本的标准写法（轮询里读整屏比睡眠更贵）。
        """
        self.click_rel(x, y, after_sleep=after_sleep, name=name or "相对点击")
        return bool(self.wait_screen(expect, time_out=wait_time,
                                     area=expect_area,
                                     crop=True if expect_area is not None else None))

    def click_text_checked(self, word: str, expect, area=None, after_sleep: float = 0.0,
                           wait_time: float = 6.0, name: str = "",
                           expect_area=None) -> bool:
        """按文字点一下，再等 expect 到达；文字找不到就抛 CannotFindException（与原版一致）。

        ``area`` 是「找这个字在哪」的区域，``expect_area`` 是「等结果出现」的区域，两者可以不同。
        """
        box = self.find_text(word, area=area, crop=True)
        if box is None:
            raise CannotFindException(f"没读到「{word}」，无法点击")
        self.click(box, after_sleep=after_sleep, name=name or word)
        return bool(self.wait_screen(expect, time_out=wait_time,
                                     area=expect_area,
                                     crop=True if expect_area is not None else None))

    def confirm_popup(self, texts, name: str = "", wait_time: float = 4.0,
                      area=None) -> bool:
        """等一句提示出现 → 点「确定」→ 等它消失；没弹直接返回 False。

        原版 ``confirm_popup((text,), name, wait_time)`` 的语义：只在弹出时动手。
        ``area`` 给了就只在那一块里判「出现」和「消失」，轮询才不会整屏读。
        """
        crop = True if area is not None else None
        if not self.wait_screen(texts, time_out=wait_time, area=area, crop=crop):
            return False
        self.click_popup_confirm(name or "弹窗确定")
        self.wait_until(lambda: not self.has_any(texts, area=area, crop=crop), time_out=6.0)
        return True

    def confirm_if_popup(self, text: str, name: str = "", wait_time: float = 4.0) -> bool:
        """单句版本（原版 ``confirm_if_popup``）。"""
        return self.confirm_popup((text,), name, wait_time)

    def confirm_preset_popup(self, wait_time: float = 3.0) -> bool:
        """配装冲突提示「该预设中的配装已被其他角色装备，是否继续使用」。"""
        return self.confirm_popup(PRESET_POPUP_TEXTS, "配装冲突确认", wait_time)

    def confirm_battle_popup(self, wait_time: float = 3.0) -> bool:
        """战前提示「源器或智壳空位未装载，是否确定进入战斗」。"""
        return self.confirm_popup(BATTLE_POPUP_TEXTS, "源器空位确认", wait_time)
