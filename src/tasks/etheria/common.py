"""伊瑟业务层共用件：读字、判页面、点、回主城。

只调用 BaseBD2Task 已经有的原语，不改外壳一行：

  capture_frame()         取一帧（BGR ndarray）
  ocr(frame=…, name=…)    ok 2.0.6 的 OCR，返回 Box 列表（name / x / y / width / height）
  click(x, y)             0<x<1 自动走相对坐标
  click(box)              点框中心
  wait_until(cond, time_out=…)
  press_and_confirm(…)    按一次 + 判据（src/utils/press_confirm.py）
  press_dismiss(x, y, …)  关弹窗的落点（同一处刚按过就不再按）
  sleep(sec) / tap_escape()

为什么业务层要自己判主城：BD2 的 recovery.recover_to_home、home_confirmation、
known_popups、field_battle 全是 BD2 的坐标与文案，伊瑟上会「永远到不了主城」
并按 BD2 坐标盲点。所以伊瑟任务一律 start_from_home=False、
recover_home_on_failure=False，进任务、回主城、关弹窗都由本层自己按伊瑟判定。
"""

from __future__ import annotations

import numpy as np

from src.utils.ocr_utils import normalize_ocr_text

# ---------------- 伊瑟主城（0–1 相对客户区） ----------------

# 主城四入口：任读中两处即判在主城（只读一处会被过场字/加载页误命中）
MAIN_TEXTS = ("主线", "挑战", "超链协会", "竞技之域")
MAIN_MIN_HITS = 2

# 侧边菜单铺开后独有的格子文案（主城里没有这几句，邮件页里也没有「邮件」）
MENU_HINTS = ("邮件", "通行证", "成就", "图鉴")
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
    """伊瑟业务的读字/判页面原语。混在 BD2OneTimeTask 前面用。"""

    # 外壳钩子：伊瑟不需要 BD2 的「开跑先回主城 / 失败后回主城」那套恢复流程
    start_from_home = False
    recover_home_on_failure = False

    # ---------------- 读字 ----------------

    def read_boxes(self, frame=None, area=None, name="伊瑟读字"):
        """一帧的 OCR 结果；``area`` = (x1, y1, x2, y2) 相对坐标，按框中心过滤。"""
        frame = frame if frame is not None else self.capture_frame()
        if frame is None:
            return []
        try:
            boxes = list(self.ocr(frame=frame, name=name, reread=False) or [])
        except Exception as error:  # 读字失败就是没读到，不往上抛
            self.log_info(f"{name}：读字失败 {error}")
            return []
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

    def has_exact(self, word, area=None, frame=None) -> bool:
        """整词相等（「领取」不能命中「一键领取」时用）。"""
        target = normalize_ocr_text(word)
        return any(name == target
                   for name in self.text_names(frame=frame, area=area, name=f"整词「{word}」"))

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

    def find_text(self, word, area=None, frame=None):
        """命中的第一个框（全帧坐标）；读不到返回 None。"""
        target = normalize_ocr_text(word)
        for box in self.read_boxes(frame=frame, area=area, name=f"找「{word}」"):
            if target and target in normalize_ocr_text(getattr(box, "name", "") or ""):
                return box
        return None

    def find_exact(self, word, area=None, frame=None):
        """整词命中的第一个框（「签到」不能命中「待签到」时用）。"""
        target = normalize_ocr_text(word)
        for box in self.read_boxes(frame=frame, area=area, name=f"整词找「{word}」"):
            if target and normalize_ocr_text(getattr(box, "name", "") or "") == target:
                return box
        return None

    def dump_texts(self, label: str) -> list[str]:
        names = self.text_names(name=label)
        self.log_info(f"{label}：{' / '.join(names) if names else '（一个都没读到）'}")
        return names

    # ---------------- 判页面 ----------------

    def is_main(self, frame=None) -> bool:
        """主城：四入口里至少读到两处，且侧边菜单没铺开。"""
        names = self.text_names(frame=frame, name="判主城")
        hits = sum(1 for word in MAIN_TEXTS
                   if any(normalize_ocr_text(word) in name for name in names))
        if hits < MAIN_MIN_HITS:
            return False
        return not any(normalize_ocr_text(hint) in name
                       for hint in MENU_HINTS for name in names)

    def menu_visible(self, frame=None) -> bool:
        """侧边菜单在不在：只认「邮件」二字（邮件页里也没有这两个字）。"""
        return self.has_text("邮件", frame=frame)

    def menu_open(self, frame=None) -> bool:
        """严格一档：命中「邮件」且命中任一菜单独有格（日志/兜底用）。"""
        return self.has_text("邮件", frame=frame) and self.has_any(MENU_HINTS[1:], frame=frame)

    # ---------------- 点 ----------------

    def click_rel(self, x: float, y: float, after_sleep: float = 0.4, name: str = "") -> bool:
        return bool(self.click(x, y, after_sleep=after_sleep, name=name))

    def pause_beat(self, gap: float = ACTION_GAP) -> None:
        """识别到 → 点击之间的人速闸。"""
        self.sleep(gap)

    def click_text(self, word: str, area=None, after_sleep: float = 0.4, name: str = "",
                   beat: bool = True) -> bool:
        """读得到就点框中心，读不到返回 False（坐标兜底由调用方决定）。

        ``beat=False`` 给「调用方已经先 pause_beat 过」的场景用，避免人速闸叠两次。
        """
        box = self.find_text(word, area=area)
        if box is None:
            return False
        if beat:
            self.pause_beat()
        return bool(self.click(box, after_sleep=after_sleep, name=name or word))

    def wait_found(self, check, time_out: float = 6.0) -> bool:
        """轮询判据（每次自己取新帧）；超时返回 False。"""
        result = self.wait_until(lambda: bool(check()), time_out=time_out)
        return bool(result)

    # ---------------- 回主城 ----------------

    def go_to_main_city(self) -> bool:
        """伊瑟版回主城：先关侧边菜单，再 ESC 逐级退，最后按四入口复核。"""
        for _ in range(MAIN_ESCAPES):
            if self.is_main():
                return True
            if self.menu_visible():
                self.pause_beat()
                self.click_rel(*MENU_CLOSE_POINT, after_sleep=0.4, name="关菜单")
                self.sleep(0.2)
                continue
            self.pause_beat(0.6)
            self.tap_escape(after_sleep=0.8)
        return self.is_main()

    def exit_to_main(self) -> bool:
        """收尾：菜单开着先关，页内先点返回，最后走 go_to_main_city。"""
        for _ in range(4):
            if self.menu_visible():
                self.pause_beat()
                self.click_rel(*MENU_CLOSE_POINT, after_sleep=0.4, name="关菜单")
                self.sleep(0.2)
                continue
            if self.is_main():
                return True
            self.pause_beat(0.6)
            self.tap_escape(after_sleep=0.8)
        if not self.is_main():
            self.log_info("点返回没回到主城，改用 ESC 兜底")
            return self.go_to_main_city()
        return True
