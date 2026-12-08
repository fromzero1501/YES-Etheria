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
import sys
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
DEFAULT_START_LINK = ""   # 留空即自动探测桌面快捷方式
# 早先版本把这个路径当默认值写进了配置，遇到时按「没设」处理
LEGACY_START_LINKS = (r"D:\Desktop\伊瑟.url",)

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

# 桌面快捷方式：.url 与 .lnk 都能被 os.startfile 直接双击
SHORTCUT_SUFFIXES = (".url", ".lnk")
SHORTCUT_WORDS = ("伊瑟",)
# 名字里带 etheria 但其实是工具自己（桌面上的提权快捷方式等）的，不算游戏
SHORTCUT_FALLBACK_WORDS = ("etheria",)
SHORTCUT_EXCLUDE = ("ok-", "ok_", "admin", "yesetheria", "启动", "launcher")


def desktop_dirs() -> list[str]:
    """桌面目录：注册表重定向 > OneDrive > 用户 > 公共，去重保序。

    桌面被搬到别的盘时（如 D 盘的 Desktop 目录），注册表里的 Desktop 才是真实位置。
    """
    found: list[str] = []
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders",
            ) as key:
                raw, _ = winreg.QueryValueEx(key, "Desktop")
            found.append(os.path.expandvars(str(raw)))
        except (OSError, ImportError, ValueError):
            pass
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        root = os.environ.get(name)
        if root:
            found.append(os.path.join(root, "Desktop"))
    profile = os.environ.get("USERPROFILE")
    if profile:
        found.append(os.path.join(profile, "Desktop"))
    public = os.environ.get("PUBLIC")
    if public:
        found.append(os.path.join(public, "Desktop"))

    unique: list[str] = []
    seen: set[str] = set()
    for path in found:
        if not path:
            continue
        key = os.path.normcase(os.path.abspath(path))
        if key in seen or not os.path.isdir(path):
            continue
        seen.add(key)
        unique.append(path)
    return unique


def desktop_shortcuts(folder: str) -> list[str]:
    """桌面这一层的 .url / .lnk（不递归），按名字排序保证结果稳定。"""
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return []
    paths: list[str] = []
    for name in names:
        stem, suffix = os.path.splitext(name)
        if suffix.lower() not in SHORTCUT_SUFFIXES:
            continue
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            paths.append(path)
    return paths


def find_game_shortcut() -> str:
    """在桌面找游戏的快捷方式，找不到返回空串。

    第一轮只认名字里的「伊瑟」；第二轮才看 etheria，且排掉工具自己的
    提权快捷方式（``ok-Etheria (Admin).lnk`` 这类）。
    """
    folders = desktop_dirs()
    for folder in folders:
        for path in desktop_shortcuts(folder):
            stem = os.path.splitext(os.path.basename(path))[0]
            if any(word in stem for word in SHORTCUT_WORDS):
                return path
    for folder in folders:
        for path in desktop_shortcuts(folder):
            stem = os.path.splitext(os.path.basename(path))[0].casefold()
            if not any(word in stem for word in SHORTCUT_FALLBACK_WORDS):
                continue
            if any(bad in stem for bad in SHORTCUT_EXCLUDE):
                continue
            return path
    return ""


def game_exe_path() -> str:
    """游戏本体路径（快捷方式也找不到时的兜底启动方式）。"""
    try:
        from src.game_path import resolve_game_exe_path

        return resolve_game_exe_path(None) or ""
    except Exception:
        return ""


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
                CONF_START_LINK: "双击能拉起游戏的快捷方式（.url/.lnk）。留空自动在桌面找「伊瑟」；找不到就直接启动游戏本体。",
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
        """配置值优先（存在才算），否则自动探测桌面，最后空串。"""
        try:
            path = str(self.config.get(CONF_START_LINK, "") or "").strip()
        except Exception:
            path = ""
        if path and path not in LEGACY_START_LINKS and os.path.exists(path):
            return path
        found = find_game_shortcut()
        if found:
            if path:
                self.log_info("配置的快捷方式不存在，改用桌面探测到的", found)
            return found
        return ""

    def launch_game(self) -> bool:
        path = self.link_path()
        if path:
            try:
                os.startfile(path)  # 等于双击它：TapTap 的 auto_launch 会直接拉起游戏
                self.info_set("状态", f"已打开 {os.path.basename(path)}，等窗口出现。")
                return True
            except Exception as error:
                self.log_error("打开快捷方式失败", error)
        # 桌面没有快捷方式：直接跑游戏本体，不再依赖写死的路径
        exe = game_exe_path()
        if exe:
            try:
                os.startfile(exe)
                self.info_set("状态", f"已直接启动 {os.path.basename(exe)}，等窗口出现。")
                return True
            except Exception as error:
                self.log_error("启动游戏本体失败", error)
        self.log_error("找不到可用的启动方式（桌面快捷方式与游戏本体都没有）", path or "")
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
