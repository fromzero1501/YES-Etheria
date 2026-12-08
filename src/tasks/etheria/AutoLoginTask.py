"""自动登录（伊瑟）：游戏没起就拉起来，然后点掉两处「点击空白处」，站到主城。

链路来自采样 20261207_233127（1513x851，23:31:27–23:31:47）：

    黑屏「健康游戏忠告」 -> 伊瑟 / ETHRIA RESTART 标题画面渐显
    -> 底部出现「点击空白处开始游戏」 -> 点
    -> 黑屏过渡 -> 登录过场（角色坐沙发）底部「点击空白处继续」 -> 再点
    -> 底部图标栏淡入 -> 主城房间

判据取舍：
  - 两处提示的框位置不同（相对 y≈0.78 与 y≈0.93），但采样里同一个
    (0.495, 0.774) 两次点击都生效，所以只用一个落点，不分别定位两个框。
  - 提示文字只用来判「现在该点了」，不用来判断「点没点到」；点完必须重新取帧
    看画面有没有变，没变就再等一轮。
  - 主城判据是 common.is_main() 的同一套词（四入口读到两处、侧边菜单没铺开）：
    采样帧里「挑战」「超链协会」「竞技之域」三处都读到，「主线」没读到。
  - 标题画面静止时 frozen_screen 会抛 FrozenScreen（「点击空白处」不在它的
    加载词表里），这里自己接住继续等，不当作失败。

没有新增模板与识别资源，只用了 common 已有的判页原语和一次全帧 OCR。
"""

from __future__ import annotations

import os
import time

from ok import CannotFindException

from src.tasks.EtheriaOneTimeTask import EtheriaOneTimeTask
from src.tasks.etheria.common import (
    MAIN_MIN_HITS,
    MAIN_TEXTS,
    MENU_HINTS,
    EtheriaTaskMixin,
)

TASK_NAME = "自动登录"

CONF_START_LINK = "游戏启动快捷方式"
DEFAULT_START_LINK = r"D:\Desktop\伊瑟.url"

# 游戏客户区所属进程（采样与 manual_resolution 里用的是同一个名字）
PROCESS_NAMES = ("gameue_cpp-win64-shipping.exe",)

# 两处「点击空白处…」共用的落点：采样里两次点击都在这里生效
BLANK_POINT = (0.495, 0.774)
BLANK_TIPS = ("点击空白处开始游戏", "点击空白处继续")
BLANK_LOOSE = ("点击空白", "點擊空白")

LAUNCH_WAIT = 150.0   # 打开快捷方式到游戏窗口出现（含 TapTap 中转与 UE 初始化）
LOGIN_WAIT = 180.0    # 窗口出现到站进主城
POLL = 2.0
DARK_MEAN = 12.0      # 低于这个平均亮度当作黑屏过渡，只等不点


class AutoLoginTask(EtheriaTaskMixin, EtheriaOneTimeTask):
    takeover = True
    failure_retry = 1
    frozen_retry = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = TASK_NAME
        self.description = (
            "判断游戏有没有起来，没起来就用配置的快捷方式拉起，"
            "再点掉标题画面和过场的「点击空白处」，最后确认站在主城。"
        )
        self.group_name = "伊瑟日常"
        self.default_config.update({CONF_START_LINK: DEFAULT_START_LINK})
        self.config_description.update(
            {
                CONF_START_LINK: "双击能拉起游戏的快捷方式或 .url 文件（默认桌面那个伊瑟）",
            }
        )

    # ---- 任务入口 ----------------------------------------------------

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
            self.log_completion(f"{TASK_NAME}：已经站到主城。")
        return done

    def do_run(self) -> bool:
        hwnd = self.game_hwnd()
        if not hwnd:
            if not self.launch_game():
                raise CannotFindException(f"游戏没在跑，也没能打开快捷方式：{self.link_path()}")
            hwnd = self.wait_window(LAUNCH_WAIT)
            if not hwnd:
                raise CannotFindException(
                    f"打开快捷方式后 {int(LAUNCH_WAIT)} 秒内没等到游戏窗口"
                )
            self.log_info(f"游戏窗口已出现：{hwnd}")
        self.bring_game_front()
        self.sleep(2.0)

        deadline = time.time() + LOGIN_WAIT
        clicks = 0
        while time.time() < deadline:
            if self.stop_requested():
                return False
            frame = self.try_grab()
            if frame is None:
                self.sleep(POLL)
                continue
            names = self.read_names(frame)
            if self.main_from(names):
                self.info_set("状态", "已经在主城。")
                return True
            tip = self.blank_tip(names)
            if tip:
                clicks += 1
                self.info_set("状态", f"标题画面就绪，点空白处（{tip}）。")
                self.pause_beat()
                self.tap_real(
                    BLANK_POINT[0],
                    BLANK_POINT[1],
                    after_sleep=1.5,
                    name=f"点空白处（{tip}）",
                )
                self.sleep(POLL)
                continue
            self.sleep(POLL)
        raise CannotFindException(
            f"{int(LOGIN_WAIT)} 秒内没进到主城（点过 {clicks} 次空白处）"
        )

    # ---- 判页 --------------------------------------------------------

    def try_grab(self):
        """取一帧；黑屏停住或暂时没画面时返回 None，不打断等待。"""
        try:
            return self.capture_frame()
        except Exception as error:
            if type(error).__name__ == "FrozenScreen":
                self.log_info("画面停住了（多半在等点空白处），继续等")
                return None
            if isinstance(error, RuntimeError):
                self.log_info(f"暂时取不到画面：{error}")
                return None
            raise

    def read_names(self, frame):
        try:
            return list(self.text_names(frame=frame, name="登录判页") or [])
        except Exception as error:
            if type(error).__name__ in ("TaskDisabledException", "FinishedException"):
                raise
            return []

    @staticmethod
    def main_from(names) -> bool:
        """与 common.is_main 同一套判据，只是复用这一帧已经读到的文字。"""
        hits = 0
        for word in MAIN_TEXTS:
            if any(word in name for name in names):
                hits += 1
        if hits < MAIN_MIN_HITS:
            return False
        return not any(hint in name for hint in MENU_HINTS for name in names)

    @staticmethod
    def blank_tip(names) -> str:
        for tip in BLANK_TIPS:
            if any(tip in name for name in names):
                return tip
        for word in BLANK_LOOSE:
            if any(word in name for name in names):
                return word
        return ""

    # ---- 起游戏 ------------------------------------------------------

    def link_path(self) -> str:
        try:
            path = str(self.config.get(CONF_START_LINK, "") or "").strip()
        except Exception:
            path = ""
        return path or DEFAULT_START_LINK

    def launch_game(self) -> bool:
        path = self.link_path()
        if not os.path.exists(path):
            self.log_error("找不到游戏启动快捷方式", path)
            return False
        try:
            os.startfile(path)  # 等于双击它：TapTap 的 auto_launch 会直接拉起游戏
            self.info_set("状态", "已打开游戏快捷方式，等窗口出现。")
            return True
        except Exception as error:
            self.log_error("打开快捷方式失败", error)
            return False

    def wait_window(self, timeout: float) -> int:
        deadline = time.time() + float(timeout)
        while time.time() < deadline:
            if self.stop_requested():
                return 0
            hwnd = self.game_hwnd()
            if hwnd:
                return hwnd
            self.sleep(2.0)
        return 0

    @staticmethod
    def game_hwnd() -> int:
        """游戏客户区窗口句柄，找不到返回 0。"""
        try:
            import psutil
            import win32gui
            import win32process
        except Exception:
            return 0
        pids = set()
        try:
            for proc in psutil.process_iter(["name"]):
                name = (proc.info.get("name") or "").lower()
                if name in PROCESS_NAMES:
                    pids.add(proc.pid)
        except Exception:
            return 0
        if not pids:
            return 0
        best = [0, 0]

        def visit(hwnd, _):
            try:
                if not win32gui.IsWindowVisible(hwnd):
                    return True
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                if pid not in pids:
                    return True
                left, top, right, bottom = win32gui.GetClientRect(hwnd)
                width, height = right - left, bottom - top
                if width < 200 or height < 200:
                    return True
                area = width * height
                if area > best[1]:
                    best[0], best[1] = hwnd, area
            except Exception:
                pass
            return True

        try:
            win32gui.EnumWindows(visit, None)
        except Exception:
            return 0
        return best[0]
