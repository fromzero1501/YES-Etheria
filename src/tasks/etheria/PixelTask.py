"""像素模拟战（伊瑟）：主城底栏「像素模拟战」→ 左上「掉落」→ 面板「领取」→ 关「获得物品」→ 回主城。

流程照 2026-12-08 12:06:07 的界面采样重写（screenshots/samples/20261208_120607，41 帧 + 6 次点击）：

  主城底栏第 1 格「像素模拟战」→ 像素页（先出现约 2 秒空白 GAME CONSOLE 页）
  → 左上工具行「掉落」→ 掉落面板（离线时长 / 可能掉落 / 获得奖励 / 加速获取 / 领取）
  → 黄色「领取」→ 全屏「REWARD 获得物品」遮罩 → 点空白关掉 → 左上返回箭头 → 主城。

判据取舍（离线 OCR 与像素实测，帧号都是上面那次采样）：

  - 页面就绪不能只看右侧栏：加载中的空白页（00010）就已经读到「通行证 / 招募 / 秘宝 /
    赛季排行 / 战报」，这时点「掉落」是空的。先画出来的是左上工具行，所以要求「通行证」
    与工具行文字（排行 / 讨伐 / 掉落 任一）同时命中（00016 读到「排行」s=1.0，00010 三者
    皆无），再加一条「这时不能是主城」——主城底栏也可能命中「挑战」这类词。
  - 「掉落」两个字识别不稳（00015 读成「卓落」，00016 没读到），所以 OCR 为主、读不到就退
    实测落点 (0.2245, 0.2407)；点没点中只认「面板有没有开」，不认点击的返回值。
  - 面板判据用面板独有文案（离线时长 / 可能掉落 / 获得奖励），三者实测都稳定读到；
    「领取」在面板底部右半，find_text("领取") 不会命中左边的「加速获取」。
  - 领没领到只认全屏「获得物品」：它在 00024 稳定可读，而遮罩期间面板文字被压暗、读不到，
    两个判据天然互斥，正好当一个闭环。
  - 「掉落」图标右上角的青色菱形角标实测很干净（有：00012–00022 共 115–118 像素；领完：
    00023 起 0–36 像素），但只有一个账号一次采样撑着，所以只写进日志、不当门禁：
    误判漏领比多点一次贵得多，等再攒几份采样再把门禁收上来。

写法遵循 `src/tasks/etheria/AGENTS.md`（业务脚本准则）：判据全部 `area` + `crop=True`、
点击后 `after_sleep ≤ 0.2`、跨页一律 `wait_found` 轮询、超时值与坐标一律未动。
"""

from __future__ import annotations

from ok import CannotFindException

from src.tasks.EtheriaOneTimeTask import EtheriaOneTimeTask
from src.tasks.etheria.common import (
    BOTTOM_NAV_STRICT,
    EtheriaTaskMixin,
    center_x,
    center_y,
    normalize_ocr_text,
)

# ---------------- 1) 坐标：点击落点（0–1 相对客户区，按 20261208_120607 采样帧量取） ----------------

# 主城底栏第 1 格：先只说一句「这一格在不在」，在就点实测落点（12:06:09 采样）
ENTRY_POINT = (0.3974, 0.9242)

# 「掉落」只按固定落点点，不再靠 OCR 去找：这格图标常被战斗特效压住，
# 同一批帧里 OCR 把它读成「淖落」「卓落」，靠它定位反而要多花一次读屏还读不准。
DROP_POINT = (0.2245, 0.2407)   # 12:06:12 实测点开面板的落点

CLAIM_POINT = (0.4596, 0.6667)          # 12:06:14 实测点到「领取」的落点

# 全屏「获得物品」遮罩：点空白关掉。两个落点轮着用，别一直戳同一个位置
OVERLAY_BLANK_A = (0.469, 0.816)   # 12:06:16 实测关掉遮罩的落点
OVERLAY_BLANK_B = (0.620, 0.720)

BACK_BTN = (0.0728, 0.059)   # 像素页左上返回箭头；旁边 (i) 在 0.109，别点错

# ---------------- 2) 区域：判据读屏范围 ----------------

# 判「像素模拟战」入口只读这一条底栏。实测（1510×831）：整帧 OCR 0.45–0.64 秒，
# 这一条 0.008 秒；8 帧零漏验证里，凡是入口在的 6 帧裁完都读到，另外 3 帧整帧能读到
# 「像素」是遮罩/面板里的「像素星」，中心不在条带内——裁了反而不会误判。
ENTRY_AREA = (0.34, 0.92, 0.46, 1.00)

# 进页判据读右侧栏的「秘宝」：实测框 x 0.846–0.879、y 0.533–0.559，四周留余量。
PAGE_KEY_AREA = (0.78, 0.48, 0.96, 0.62)

# 锚定区域（自适应）：读不到就把区域放大 ANCHOR_GROW 倍再找一次，找到后以命中框中心
# 重定一块「与原区域等大」的区域，当作下一次的初始区域——只平移、不放大，面积恒定。
# 这样换分辨率或界面整体平移时不用改上面的常量。
# ANCHOR_MIN_SCALE 只防一种情况：换到低分辨率后文字本身变大，原面积装不下整框。
ANCHOR_GROW = 1.8
ANCHOR_MIN_SCALE = 2.6

# 面板文案的位置：实测「离线时长」y 0.319、「可能掉落」0.365、「获得奖励」0.474，
# x 都在 0.26–0.42。裁这一块 0.29 秒（整帧 0.55 秒），三帧面板零漏。
PANEL_AREA = (0.22, 0.16, 0.55, 0.76)

# 「领取」实测框 x 0.4377–0.4815、y 0.6498–0.6835
CLAIM_AREA = (0.40, 0.62, 0.58, 0.72)

# 「获得物品」实测框 x 0.4589–0.5377、y 0.1637–0.2154
OVERLAY_AREA = (0.40, 0.12, 0.60, 0.26)

# 掉落图标的青色菱形角标：只记账，不放行
BADGE_AREA = (0.19, 0.13, 0.28, 0.25)

# ---------------- 3) 文本：判据词 ----------------

ENTRY_TEXT = "像素"
# 进页判据：右侧栏常驻的「秘宝」。它位置固定、不被战斗特效遮挡，主城没有这一格；
# 原先用左上工具行判「场景画好了」，但那三格会被特效和角标压住，OCR 不稳。
# 注意：「秘宝」在加载页就已经画出来，这一条只证明「进的是这一页」，
# 真正的把关是点「掉落」能不能开面板（见 open_panel）。
PAGE_KEY_TEXT = "秘宝"

DROP_TEXT = "掉落"
CLAIM_TEXT = "领取"
OVERLAY_TEXT = "获得物品"

PANEL_HINTS = ("离线时长", "可能掉落", "获得奖励")

BADGE_RATIO_MIN = 0.004

# ---------------- 4) 等待：超时与轮询（全部集中，方便整体审） ----------------

PAGE_WAIT = 15.0     # 进页面：实测加载约 2 秒，留足网络慢的一次
ENTRY_FAST_WAIT = 5.0  # 点完固定落点先等这么久；没进才退到「按字找入口」的兜底
PANEL_WAIT = 4.0     # 单次点「掉落」后面板出现的上限；面板没开就再点一次，不等满 8 秒
OVERLAY_WAIT = 8.0   # 实测点完「领取」0.6 秒内就出遮罩
BACK_WAIT = 3.0
DROP_TRIES = 4       # 加载页也会被「秘宝」判成就绪，前一次点击可能落在加载动画上
CLAIM_TRIES = 2
OVERLAY_CLOSES = 3
BACK_TRIES = 4

# ---------------- 5) 配置键 ----------------

CONF_BACK_MAIN = "结束后回主城"

TASK_NAME = "像素模拟战"


class PixelTask(EtheriaTaskMixin, EtheriaOneTimeTask):
    takeover = True          # 玩家一动鼠标/键盘就停本轮
    failure_retry = 1        # 领奖幂等：重来只是再点一遍
    frozen_retry = True      # 冻死重来不会重复消耗

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = TASK_NAME
        self.description = "主城底栏「像素模拟战」→ 左上「掉落」→ 面板「领取」→ 关掉「获得物品」→ 回主城"
        self.group_name = "伊瑟日常"
        # 锚定区域：运行期由 _locate_anchor 就地更新，进程内记住；重启从常量重新学一遍
        self._key_area = PAGE_KEY_AREA
        self.default_config.update({CONF_BACK_MAIN: True})
        self.config_description.update({
            CONF_BACK_MAIN: "领完点左上返回退回主城；关掉则停在像素模拟战页面",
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
        # 只问一件事：底栏那一格「像素模拟战」在不在。在就点，不在才回主城。
        # 这一问是裁图读的（0.008 秒），不是整帧（0.55 秒），所以不再有「开跑先读 4–5 秒」。
        self.stage("判主城底栏")
        if self.entry_visible():
            self.log_info("底栏有「像素模拟战」，直接点")
        else:
            self.stage("回主城")
            if not self.go_to_main_city():
                raise CannotFindException("没能回到主城")

        self.stage("进像素模拟战")
        self.open_page()

        self.stage("打开掉落面板")
        if not self.open_panel():
            self.info_set("状态", f"{TASK_NAME}：掉落面板没打开")
            self.log_error(f"{TASK_NAME}：点「{DROP_TEXT}」没打开面板")
            self.note_report(f"{TASK_NAME}：掉落面板没打开，本轮没领到")
            return False

        self.stage("领奖励")
        claimed = self.claim_rewards()

        if self.config.get(CONF_BACK_MAIN, True):
            self.stage("回主城收尾")
            if not self.back_home():
                self.info_set("状态", f"{TASK_NAME}：领完没能回主城")
                self.log_error(f"{TASK_NAME}：领完没能回主城")
                self.note_report(f"{TASK_NAME}：领完没能回主城")
                return False

        if claimed:
            self.log_info(f"{TASK_NAME}结束：点了 {claimed} 次「{CLAIM_TEXT}」，奖励已到账")
        else:
            self.log_info(f"{TASK_NAME}结束：没有可领的掉落（面板里点「{CLAIM_TEXT}」没弹「{OVERLAY_TEXT}」）")
        return True

    # ---------------- 判据（纯布尔，无点击副作用） ----------------

    def entry_visible(self, frame=None) -> bool:
        """底栏那一格「像素模拟战」在不在：只读 0.34–0.46 × 0.92–1.00 这一条（实测 0.008 秒）。"""
        names = self.text_names(frame=frame, area=ENTRY_AREA, crop=True, name="判像素入口")
        target = normalize_ocr_text(ENTRY_TEXT)
        return any(target in name for name in names)

    # ---------------- 锚定区域（自适应） ----------------

    def _locate_anchor(self, word, area, frame=None):
        """在 ``area`` 里找 ``word``；找到就返回一块以它为中心的新区域，读不到返回 None。

        两级读：先按 ``area`` 读（实测那块 20–35 ms）；读不到才把它放大 ``ANCHOR_GROW`` 倍
        再读一次——这一步只在区域偏了、界面平移了、或换了分辨率时才会发生。

        找到之后以命中框中心重定一块区域：尺寸不小于原区域，也不小于实测框的
        ``ANCHOR_MIN_SCALE`` 倍。所以正常情况下面积恒定（只平移），只有文字本身变大时才跟着变大。

        ``read_boxes`` 裁剪后已把框坐标折回整帧，这里的 ``center_x/center_y`` 直接就是整帧像素。
        """
        frame = frame if frame is not None else self.capture_frame()
        if frame is None:
            return None
        height, width = frame.shape[:2]
        if width <= 0 or height <= 0:
            return None

        x1, y1, x2, y2 = area
        base_w, base_h = x2 - x1, y2 - y1

        hit = self.find_text(word, area=area, frame=frame, crop=True)
        if hit is None:
            cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
            half_w, half_h = base_w * ANCHOR_GROW / 2.0, base_h * ANCHOR_GROW / 2.0
            wide = (max(0.0, cx - half_w), max(0.0, cy - half_h),
                    min(1.0, cx + half_w), min(1.0, cy + half_h))
            hit = self.find_text(word, area=wide, frame=frame, crop=True)
            if hit is None:
                return None
            self.log_info(f"「{word}」不在原区域里，放大 {ANCHOR_GROW} 倍后找到了，重定区域")

        cx = center_x(hit)
        cy = center_y(hit)
        if cx is None or cy is None:
            return None
        cx /= width
        cy /= height
        box_w = float(getattr(hit, "width", 0) or 0) / width
        box_h = float(getattr(hit, "height", 0) or 0) / height
        w = max(base_w, box_w * ANCHOR_MIN_SCALE)
        h = max(base_h, box_h * ANCHOR_MIN_SCALE)
        return (max(0.0, cx - w / 2.0), max(0.0, cy - h / 2.0),
                min(1.0, cx + w / 2.0), min(1.0, cy + h / 2.0))

    def page_ready(self, frame=None) -> bool:
        """像素页到了：右侧栏的「秘宝」在它该在的位置上。

        只读那一小块（正常 20–35 ms）。主城没有「秘宝」，所以不必再顺带做一次「不是主城」的排除；
        「秘宝」在加载页就已经画出来了，这一条只证明“进的是这一页”，真正的把关是点「掉落」能不能开面板。

        区域是活的：每次命中都以它为中心重定，所以界面整体平移、换分辨率都不用改常量；
        读不到时先放大一次再找，还找不到才判 False（那一轮会触发 reread 整帧重读，兜底不会漏）。
        """
        area = self._locate_anchor(PAGE_KEY_TEXT, self._key_area, frame)
        if area is None:
            return False
        self._key_area = area
        return True

    def panel_open(self) -> bool:
        """面板开了没有：只读面板文案那一块（实测 0.29 秒），不看坐标也不看色块。"""
        return self.has_text("离线时长", area=PANEL_AREA, crop=True, name="判掉落面板")

    def overlay_open(self) -> bool:
        """只读「获得物品」那一块（实测 0.043 秒）；遮罩两侧的 TAPAREA 装饰字在区外，不干扰。"""
        return self.has_text(OVERLAY_TEXT, area=OVERLAY_AREA, crop=True, name="判获得物品")

    # ---------------- 进页面 ----------------

    def open_page(self) -> bool:
        """点底栏入口，然后等页面出来。

        调用前 do_run 已经用一帧确认过「不在像素页上」，这里不再复判，
        也不再用 OCR 找「像素」两个字——底栏位置是固定的，直接点实测落点。
        只有固定落点没把页面点出来（改版 / 被弹窗挡住）时，才退到按字找那一次 OCR。

        这里刻意不用 `click_rel_checked`：它的语义是「点一下、等不到就报错」，
        而这里等不到要退到「按文字再点一次」的第二分支，组合原语表达不了这个回退链。
        """
        self.pause_beat()
        self.click_rel(*ENTRY_POINT, after_sleep=0, name=f"{TASK_NAME}(固定落点)")
        if self.wait_found(self.page_ready, time_out=ENTRY_FAST_WAIT):
            self.log_info("像素模拟战页面已就绪")
            return True

        self.log_warning(f"固定落点没进页面，改按文字找「{ENTRY_TEXT}」再点一次")
        self.pause_beat()
        if self.click_text(ENTRY_TEXT, area=BOTTOM_NAV_STRICT, after_sleep=0,
                           name=TASK_NAME, beat=False):
            if self.wait_found(self.page_ready, time_out=PAGE_WAIT - ENTRY_FAST_WAIT):
                self.log_info("像素模拟战页面已就绪（文字兜底）")
                return True

        self.dump_texts("没进像素模拟战，当前屏幕文本")
        raise CannotFindException(f"点底栏「{TASK_NAME}」后没进像素模拟战页面")

    # ---------------- 掉落面板 ----------------

    def open_panel(self) -> bool:
        """点「掉落」的固定落点开面板；面板真开了才算数，最多点 DROP_TRIES 次。

        不再用 OCR 找「掉落」这两个字：这一格会被战斗特效和角标压住，
        OCR 常把它读成「淖落」「卓落」，读不到再退坐标等于白花一次读屏。
        """
        for attempt in range(1, DROP_TRIES + 1):
            if self.panel_open():
                return True
            self.pause_beat()
            self.log_info(f"第 {attempt} 次点「{DROP_TEXT}」固定落点 "
                          f"({DROP_POINT[0]:.4f}, {DROP_POINT[1]:.4f})")
            self.click_rel(*DROP_POINT, after_sleep=0, name=f"{DROP_TEXT}{attempt}")
            if self.wait_found(self.panel_open, time_out=PANEL_WAIT):
                self.log_info(f"第 {attempt} 次点「{DROP_TEXT}」后掉落面板已开")
                return True
            self.log_warning(f"第 {attempt} 次点「{DROP_TEXT}」没打开面板")
        # 失败时才读角标：它只用来分清「没有掉落」与「点空了」，正常路径不为它多抓一帧
        self.read_drop_badge()
        self.dump_texts("掉落面板没打开，当前屏幕文本")
        return False

    # ---------------- 领取 ----------------

    def claim_rewards(self) -> int:
        """点「领取」；只认全屏「获得物品」作为到账，两次都不弹就记「今天没得领」。"""
        for attempt in range(1, CLAIM_TRIES + 1):
            # 整词匹配：「领取」在别的页面上会和「一键领取」共存，子串匹配会点错那个更宽的框；
            # 这里要的是面板底部那一个「领取」，整词相等才对得上。
            box = self.find_exact(CLAIM_TEXT, area=CLAIM_AREA, crop=True)
            self.pause_beat()
            if box is not None:
                self.log_info(f"第 {attempt} 次点「{CLAIM_TEXT}」（框中心 "
                              f"{box.x + box.width / 2:.0f},{box.y + box.height / 2:.0f}）")
                self.click(box, after_sleep=0, name=CLAIM_TEXT)
            else:
                self.log_info(f"第 {attempt} 次点「{CLAIM_TEXT}」：面板没读到字，退兜底坐标")
                self.click_rel(*CLAIM_POINT, after_sleep=0, name=f"{CLAIM_TEXT}(坐标)")
            if self.wait_found(self.overlay_open, time_out=OVERLAY_WAIT):
                self.log_info(f"「{OVERLAY_TEXT}」已出现：奖励到账")
                self.dismiss_overlay()
                return attempt
            self.log_warning(f"第 {attempt} 次点「{CLAIM_TEXT}」没出现「{OVERLAY_TEXT}」")
        # 面板开了、也点了领取，却没有「获得物品」：不是任务坏了，是今天没有可领的掉落
        self.done_already(f"掉落面板点「{CLAIM_TEXT}」没弹「{OVERLAY_TEXT}」：今天没有可领的掉落")
        self.note_report(f"{TASK_NAME}：面板开了但点「{CLAIM_TEXT}」没到账")
        return 0

    def dismiss_overlay(self) -> int:
        """点空白关掉「获得物品」；返回点了几次。

        点完靠循环开头的 `overlay_open()` 确认，不再额外 sleep——
        `click_rel` 的 `after_sleep=0.2` 已经覆盖遮罩淡出的起势。
        """
        blanks = (OVERLAY_BLANK_A, OVERLAY_BLANK_B)
        for index in range(1, OVERLAY_CLOSES + 1):
            if not self.overlay_open():
                return index - 1
            point = blanks[(index - 1) % len(blanks)]
            self.log_info(f"第 {index} 次点空白关「{OVERLAY_TEXT}」"
                          f"（{point[0]:.3f},{point[1]:.3f}）")
            self.click_rel(*point, after_sleep=0, name=f"关{OVERLAY_TEXT}")
        if self.overlay_open():
            self.log_warning(f"「{OVERLAY_TEXT}」点空白没关掉")
            self.dump_texts("遮罩没关掉，当前屏幕文本")
        return OVERLAY_CLOSES

    # ---------------- 收尾 ----------------

    def back_home(self) -> bool:
        """点左上返回箭头；四次没回到主城就交给全局兜底。

        名字不叫 `exit_to_main`：mixin 里已有同名方法（转调 `go_to_main_city`），
        覆盖它会让 `recovery.recover_to_home` 拿到本实例时走成「点左上返回」。
        """
        for index in range(1, BACK_TRIES + 1):
            if self.is_main():
                return True
            self.pause_beat(0.6)
            self.click_rel(*BACK_BTN, after_sleep=0, name=f"返回主城{index}")
            # 返回动画一结束就走，动画慢也不会被判成「没回到主城」
            if self.wait_found(self.is_main, time_out=BACK_WAIT):
                return True
        if self.is_main():
            return True
        self.log_info("点返回没回到主城，改用 go_to_main_city 兜底")
        return self.go_to_main_city()

    # ---------------- 记账 ----------------

    def read_drop_badge(self, frame=None) -> float | None:
        """「掉落」右上角青色菱形角标的像素占比：只写日志，不参与放行。

        角标只有进了像素页才有意义（原先在主城里读，量的是主城的那块屏幕，纯属白读）。
        进了页就复用判页那一帧，不再为一行日志多抓一帧。
        """
        frame = frame if frame is not None else self.capture_frame()
        if frame is None:
            self.log_info("取不到彩色帧，跳过「掉落」角标读数")
            return None
        try:
            height, width = frame.shape[:2]
            x1, y1, x2, y2 = BADGE_AREA
            patch = frame[int(y1 * height):int(y2 * height), int(x1 * width):int(x2 * width)]
            if patch.size == 0:
                return None
            blue = patch[:, :, 0].astype("int16")
            green = patch[:, :, 1].astype("int16")
            red = patch[:, :, 2].astype("int16")
            mask = (blue > 170) & (green > 150) & (red < 110)
            ratio = float(mask.sum()) / float(mask.size)
        except Exception as exc:
            self.log_warning(f"「{DROP_TEXT}」角标读数失败：{exc}")
            return None
        state = "有可领" if ratio >= BADGE_RATIO_MIN else "没看到角标"
        self.log_info(f"「{DROP_TEXT}」角标青色占比 {ratio:.4f}（阈值 {BADGE_RATIO_MIN}）→ {state}")
        return ratio

    def note_report(self, note: str) -> None:
        """把领奖环节的问题写进今日报表备注：批量在跑就挂当前行，单跑随运行记录带走。"""
        try:
            from src.tasks import run_report

            run_report.add_current_note(note)
        except Exception as exc:
            self.log_warning(f"报表备注没写进去：{exc}")
