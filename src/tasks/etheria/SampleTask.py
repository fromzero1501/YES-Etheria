"""界面采样：只截图 + 只记录点击/拖拽/按键，不 OCR、不主动点击、不抢焦点。

照 ok-Etheria `src/tasks/SampleTask.py` 原样移植（2026-12-07），只改四处：
  1) 基类换成工作区的 `EtheriaTaskMixin + EtheriaOneTimeTask`；
  2) 采样目录从 `os.getcwd()/screenshots/samples` 改为项目内的
     `yesEtheria-main/screenshots/samples`（启动时的 cwd 不稳定，不能吃 cwd）；
  3) `run()` 不再调 `super().run()`——工作区 EtheriaOneTimeTask 的 run 只会写一条
     「伊瑟基础检查已执行」的假完成日志；
  4) `grab_once` 在 `self.frame` 取空时回落到 `capture_frame()`。

用法：点 ▶ 后自己手动把流程玩一遍（例如：启动器 → 登录页 → 进游戏主页），点终止结束。
采样阶段只做四件事：取帧存盘、记录鼠标左键点击、记录鼠标左键拖拽、记录按键（ESC/F9 等），
CPU 占用很低，因此可以 0.3 秒一张。

记录点击/拖拽用的是全局监听（pynput 的 Listener，不带 suppress），只旁听，不拦截、不改变你的操作。
拖拽的做法是：按下时登记起点，按住期间的每次移动都收进轨迹，松开时用「终点 - 起点」判位移——
位移达到「拖拽判定像素」就写一条拖拽记录，否则仍按点击记录。因此一次拖拽既能拿到起终点和总时长，
也能拿到中间轨迹（降采样后写盘）。

每次点 ▶ 都新开一个会话目录 screenshots/samples/<YYYYMMDD_HHMMSS>/，帧、manifest.jsonl、
clicks.jsonl、drags.jsonl、wheels.jsonl 全写在这个目录里；根目录下旧会话的帧与清单原地不动，互不混线。
日志开头会打印本次的会话目录，离线分析就按那个目录取。

坐标系：clicks/drags/wheels 里的 rel_x / rel_y 是「游戏客户区 0–1 相对坐标」，与任务里
`click_relative` 用的是同一套；rect 是当时量到的客户区屏幕矩形（left, top, right, bottom）。

停止之后再离线做三件事（由开发者跑脚本完成，不在本任务里）：
1) 按 manifest.jsonl 里的 md5 去掉重复帧；
2) 只对剩下的唯一帧做 OCR，得到「哪一屏有哪些字」；
3) 把 clicks.jsonl / drags.jsonl / wheels.jsonl 的时间与帧时间对齐，得到「在第几张图上点了哪里 /
   从哪里拖到哪里 / 滚了几格（滚轮记录带 dy 与当时指针位置，可对照前后两帧量列表位移）」。
"""

import hashlib
import json
import os
import threading
import time
from datetime import datetime

import cv2
import numpy as np

from ok import TaskDisabledException

from src.tasks.EtheriaOneTimeTask import EtheriaOneTimeTask
from src.tasks.etheria.common import EtheriaTaskMixin

CONF_MINUTES = "采样时长(分钟)"
CONF_INTERVAL = "截图间隔(秒)"
CONF_MAX_SHOTS = "最多截图数"
CONF_QUALITY = "JPEG 质量"
CONF_DRAG_MIN_PX = "拖拽判定像素"

# 项目根 = src/tasks/etheria/ 上溯三级，落到 yesEtheria-main；不吃 cwd（bat 启动时 cwd 可能是别处）
_HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(_HERE)))
SAMPLE_ROOT = os.path.join(PROJECT_ROOT, "screenshots", "samples")

DRAG_MIN_PX_DEFAULT = 30  # 起终点位移达到这个像素数才算拖拽，否则算点击（低于 30 多为误触）
TRACK_LIMIT = 400  # 按住期间最多保留的原始移动点，防长按拖拽爆内存
TRACK_KEEP = 32  # 写盘时轨迹降采样到这个点数


def stamp(ts):
    """time.time() → 本地时间字符串，与帧清单同一格式。"""
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


def to_rel(x, y, rect):
    """屏幕坐标 → 客户区 0–1 相对坐标；rect 无效时返回 None。

    rect 是 (left, top, right, bottom) 的客户区屏幕矩形，与任务里 click_relative 的坐标系一致。
    """
    if not rect:
        return None
    left, top, right, bottom = rect
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0:
        return None
    return round((x - left) / width, 4), round((y - top) / height, 4)


def downsample(points, keep=TRACK_KEEP):
    """等间隔抽点并保住首尾，用于把长轨迹压到固定点数。"""
    if len(points) <= keep:
        return list(points)
    if keep <= 2:
        return list(points[:keep])
    step = (len(points) - 1) / (keep - 1)
    return [points[round(i * step)] for i in range(keep)]


def build_drag_record(press, release, track, rect_press, rect_up, min_px=DRAG_MIN_PX_DEFAULT):
    """把一次「按下 → 移动 → 松开」装配成拖拽记录；位移不足 min_px 返回 None（按点击处理）。

    press / release: {'ts': float, 't': str, 'x': int, 'y': int, 'file': str}
    track: [(ts, x, y)]，只收按下期间的移动点
    返回的记录含：屏幕起终点、0–1 相对起终点、位移、时长（毫秒）、原始点数、降采样轨迹。
    """
    x0, y0 = press["x"], press["y"]
    x1, y1 = release["x"], release["y"]
    dx, dy = x1 - x0, y1 - y0
    dist = (dx * dx + dy * dy) ** 0.5
    if dist < min_px:
        return None

    begin = press["ts"]
    end = release["ts"]
    record = {
        "t": press["t"],
        "t_up": release["t"],
        "kind": "drag",
        "x": x0,
        "y": y0,
        "x2": x1,
        "y2": y1,
        "dx": int(dx),
        "dy": int(dy),
        "dist": round(dist, 1),
        "duration_ms": int(round((end - begin) * 1000)),
        "points": len(track),
        "file": press.get("file") or "",
        "file_up": release.get("file") or "",
    }
    rel0 = to_rel(x0, y0, rect_press)
    rel1 = to_rel(x1, y1, rect_up)
    if rel0:
        record["rel_x"], record["rel_y"] = rel0
    if rel1:
        record["rel_x2"], record["rel_y2"] = rel1
    if rel0 or rel1:
        record["rect"] = rect_press or rect_up
    if rel1:
        record["rect_up"] = rect_up

    sampled = []
    for ts, x, y in downsample(track):
        rel = to_rel(x, y, rect_press)
        if not rel:
            continue
        sampled.append([rel[0], rel[1], int(round((ts - begin) * 1000))])
    if sampled:
        record["track"] = sampled
    return record


class SampleTask(EtheriaTaskMixin, EtheriaOneTimeTask):
    # 采样本身就是让玩家自己操作游戏（登录、点界面）：
    # src/tasks/takeover.py 的 _running_task 见到这个属性就不把玩家输入当接管。
    player_plays_along = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "界面采样(截图+点击/拖拽记录)"
        self.description = ("只截图、只旁听你的点击/拖拽与按键：你手动玩一遍，"
                            "停止后离线去重 + OCR + 对齐操作")
        self.group_name = "学习"
        self.default_config.update({
            CONF_MINUTES: 10,
            CONF_INTERVAL: 0.3,
            CONF_MAX_SHOTS: 3000,
            CONF_QUALITY: 90,
            CONF_DRAG_MIN_PX: DRAG_MIN_PX_DEFAULT,
        })
        self.config_type.update({
            CONF_MINUTES: {"min": 1, "max": 120},
            CONF_INTERVAL: {"min": 0.1, "max": 5},
            CONF_MAX_SHOTS: {"min": 100, "max": 20000},
            CONF_QUALITY: {"min": 60, "max": 100},
            CONF_DRAG_MIN_PX: {"min": 2, "max": 100},
        })
        self.config_description.update({
            CONF_MINUTES: "最长采样多久，到点自动结束",
            CONF_INTERVAL: "每隔多久截一张（0.3 秒约等于每秒 3 张）",
            CONF_MAX_SHOTS: "最多存多少张，防止长时间采样塞满硬盘",
            CONF_QUALITY: "JPEG 质量，90 通常够 OCR 用",
            CONF_DRAG_MIN_PX: "左键按下到松开的位移达到多少像素算拖拽，小于它算点击",
        })
        self._count = 0
        self._dup = 0
        self._drag_count = 0
        self._last_hash = None
        self._last_file = None
        self._listeners = []
        self._hwnd = 0
        self._session = ""
        self._dir = ""
        self._manifest = ""
        self._clicks = ""
        self._drags = ""
        self._wheels = ""
        self._wheel_count = 0
        self._press = None
        self._track = []
        self._stop = threading.Event()
        self._outside = 0

    # ---------------- 入口 ----------------

    def run(self, *args, **kwargs):
        self._stop.clear()
        try:
            self.capture()
        except TaskDisabledException:
            raise
        except Exception as e:
            self.record_failure(e)
            self.log_error("采样任务异常结束", e)
        finally:
            self.flush_press()
        return True

    def request_stop(self):
        """让正在跑的采样循环退出。

        ok 框架的「停止自动化 / 停止当前任务」只调 task.disable()，它只摘队列、
        不打断已经在 run() 里的循环（exit_is_set() 是应用级退出事件）。所以这里
        自己提供一个任务级停止信号，并覆盖 disable() 让框架那条路径也能生效。
        """
        self._stop.set()
        self.flush_press()
        return True

    def disable(self):
        self._stop.set()
        return super().disable()

    def capture(self):
        minutes = float(self.config.get(CONF_MINUTES, 10))
        interval = float(self.config.get(CONF_INTERVAL, 0.3))
        max_shots = int(self.config.get(CONF_MAX_SHOTS, 3000))
        quality = int(self.config.get(CONF_QUALITY, 90))

        self._count = 0
        self._dup = 0
        self._drag_count = 0
        self._wheel_count = 0
        self._outside = 0
        self._last_hash = None
        self._last_file = None
        self._press = None
        self._track = []
        self._open_session()
        deadline = time.time() + minutes * 60
        self.start_record()
        self.log_info(f"开始截图：间隔 {interval}s、上限 {max_shots} 张、会话目录 {self._dir}；现在请手动操作游戏")
        try:
            while time.time() < deadline and not self.exit_is_set() and not self._stop.is_set():
                if self._count >= max_shots:
                    self.log_info(f"已达截图上限 {max_shots} 张，自动结束")
                    break
                try:
                    self.grab_once(self._session, quality)
                except Exception as e:
                    self.log_warning(f"单次截图失败：{e}")
                self._nap(interval)
        finally:
            self.stop_record()

        if self._stop.is_set():
            self.log_info("收到停止请求，采样结束")
        self.log_info(f"截图结束：存 {self._count} 张、跳过重复 {self._dup} 张、拖拽 {self._drag_count} 次、"
                      f"滚轮 {self._wheel_count} 次、过滤窗口外 {self._outside} 次，会话目录 {self._dir}")

    def _nap(self, seconds):
        """分段睡：停止请求最多 0.1 秒内响应（截图间隔上限可到 5 秒）。"""
        end = time.time() + max(0.0, float(seconds))
        while not self._stop.is_set() and not self.exit_is_set():
            left = end - time.time()
            if left <= 0:
                return
            self.sleep(min(0.1, left))

    def _open_session(self):
        """建本次会话目录；同名已存在就加序号，绝不与旧会话混写。"""
        os.makedirs(SAMPLE_ROOT, exist_ok=True)
        base = datetime.now().strftime("%Y%m%d_%H%M%S")
        name = base
        serial = 1
        while os.path.exists(os.path.join(SAMPLE_ROOT, name)):
            serial += 1
            name = f"{base}_{serial}"
        path = os.path.join(SAMPLE_ROOT, name)
        os.makedirs(path)
        self._session = name
        self._dir = path
        self._manifest = os.path.join(path, "manifest.jsonl")
        self._clicks = os.path.join(path, "clicks.jsonl")
        self._drags = os.path.join(path, "drags.jsonl")
        self._wheels = os.path.join(path, "wheels.jsonl")

    # ---------------- 单张 ----------------

    def grab_once(self, session, quality):
        frame = self.frame
        if frame is None:
            frame = self.capture_frame()
        if frame is None:
            return
        array = frame if isinstance(frame, np.ndarray) else np.array(frame)
        raw = array.tobytes()
        digest = hashlib.md5(raw).hexdigest()
        now = datetime.now()
        stamp_text = now.strftime("%H%M%S_%f")[:-3]

        if digest == self._last_hash:
            self._dup += 1
            self.append_manifest({
                "t": now.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                "dup": True,
                "hash": digest,
            })
            return

        self._last_hash = digest
        self._count += 1
        name = f"{self._count:05d}_{stamp_text}.jpg"
        path = os.path.join(self._dir, name)
        ok, buffer = cv2.imencode(".jpg", array, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        if not ok:
            self._count -= 1
            return
        buffer.tofile(path)  # cv2.imwrite 在中文路径下会失败
        self.append_manifest({
            "t": now.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
            "dup": False,
            "hash": digest,
            "file": name,
        })
        self._last_file = name
        if self._count % 50 == 0:
            self.log_info(f"已截图 {self._count} 张（跳过重复 {self._dup} 张）")

    # ---------------- 点击/拖拽/按键记录（只旁听，不拦截） ----------------

    def start_record(self):
        try:
            from pynput import keyboard, mouse
        except Exception as e:
            self.log_warning(f"无法启用点击记录（pynput 不可用）：{e}")
            return
        try:
            self._listeners.append(mouse.Listener(on_click=self.on_click, on_move=self.on_move,
                                                  on_scroll=self.on_scroll))
            self._listeners.append(keyboard.Listener(on_press=self.on_key))
            for listener in self._listeners:
                listener.daemon = True
                listener.start()
            self.log_info(f"已开始记录鼠标左键点击/拖拽、滚轮与按键 → {self._clicks}、{self._drags}、{self._wheels}")
        except Exception as e:
            self.log_warning(f"点击记录启动失败：{e}")

    def stop_record(self):
        try:
            self.flush_press()
        except Exception:
            pass
        for listener in self._listeners:
            try:
                listener.stop()
            except Exception:
                pass
        self._listeners = []

    def game_rect(self):
        """游戏客户区在屏幕上的矩形 (left, top, right, bottom)，取不到就 None。

        ok 3.0.17 的 executor 上没有 hwnd 属性，所以按进程名找窗口；客户区而非整窗，
        这样点击/拖拽换算出来的 0–1 相对坐标与任务里用的坐标系一致。
        """
        try:
            import win32gui
        except Exception:
            return None
        hwnd = self._hwnd
        if not hwnd or not win32gui.IsWindow(hwnd):
            hwnd = self._find_game_hwnd()
            self._hwnd = hwnd
        if not hwnd:
            return None
        try:
            left, top = win32gui.ClientToScreen(hwnd, (0, 0))
            _, _, width, height = win32gui.GetClientRect(hwnd)
            if width <= 0 or height <= 0:
                return None
            return [left, top, left + width, top + height]
        except Exception:
            return None

    def _find_game_hwnd(self):
        try:
            import psutil
            import win32gui
            import win32process
        except Exception:
            return 0
        try:
            pids = {p.pid for p in psutil.process_iter(["name"])
                    if (p.info.get("name") or "").lower() == "gameue_cpp-win64-shipping.exe"}
        except Exception:
            return 0
        if not pids:
            return 0

        found = []

        def enum(hwnd, _):
            try:
                if not win32gui.IsWindowVisible(hwnd):
                    return True
                _, pid = win32process.GetWindowThreadProcessId(hwnd)
                if pid in pids:
                    _, _, width, height = win32gui.GetClientRect(hwnd)
                    if width > 200 and height > 200:
                        found.append((width * height, hwnd))
            except Exception:
                pass
            return True

        try:
            win32gui.EnumWindows(enum, None)
        except Exception:
            return 0
        if not found:
            return 0
        return max(found)[1]

    def on_click(self, x, y, button, pressed):
        """左键按下登记起点，松开收尾；位移够大就落成一条拖拽。"""
        try:
            from pynput.mouse import Button
            if button != Button.left:
                return
        except Exception:
            return
        try:
            if pressed:
                self.begin_press(int(x), int(y))
            else:
                self.end_press(int(x), int(y))
        except Exception:
            pass  # 回调里抛异常会杀掉监听线程，吞掉并在采样里体现为缺记录

    def on_move(self, x, y):
        """只在按住期间收集移动点，作为轨迹形状的参考（重放只用起终点与时长）。"""
        try:
            if self._press is None or len(self._track) >= TRACK_LIMIT:
                return
            self._track.append((time.time(), int(x), int(y)))
        except Exception:
            pass

    def on_scroll(self, x, y, dx, dy):
        """滚轮：记格数（dy）与当时的指针位置，供离线算「滚一下列表走多远」。

        pynput 的 dy 是「格」：向上为正、向下为负，一格通常是 1（部分鼠标/驱动会给 ±120 之类的原始值，
        原样记录，判读时看数值分布即可）。同时记住滚动瞬间最近的那张截图，
        离线只要取这一帧和下一帧做列表特征对齐，就能量出「滚 N 格 = 位移多少像素」。
        """
        try:
            now = time.time()
            rect = self.game_rect()
            record = {
                "t": stamp(now),
                "ts": now,
                "kind": "wheel",
                "x": int(x),
                "y": int(y),
                "dx": int(dx),
                "dy": int(dy),
                "file": self._last_file or "",
            }
            rel = to_rel(int(x), int(y), rect)
            if rel:
                record["rel_x"], record["rel_y"] = rel
                record["rect"] = rect
                if not (0.0 <= rel[0] <= 1.0 and 0.0 <= rel[1] <= 1.0):
                    # 指针在游戏客户区外滚动：照记，但标出来，离线统计「游戏内滚动」时要剔除
                    record["outside"] = True
                    self._outside += 1
            self._wheel_count += 1
            self.append_wheels(record)
            if self._wheel_count == 1 or self._wheel_count % 10 == 0:
                self.log_info(f"滚轮 #{self._wheel_count}：dy={int(dy)}，指针 ({int(x)},{int(y)})"
                              + ("（游戏窗口外）" if record.get("outside") else ""))
        except Exception:
            pass  # 回调里抛异常会杀掉监听线程

    def begin_press(self, x, y):
        now = time.time()
        rect = self.game_rect()
        rel = to_rel(x, y, rect)
        if rel is not None and not (0.0 <= rel[0] <= 1.0 and 0.0 <= rel[1] <= 1.0):
            # 按下点明确落在游戏客户区之外：这一下与游戏无关，整次按下-松开都不记，
            # 否则窗口外的点击会在 clicks.jsonl 里留下负坐标脏点。
            # rect 取不到（rel is None）时无法判定内外，照常记录，避免误丢真实点击。
            self._outside += 1
            self._press = None
            self._track = []
            return
        self._press = {
            "ts": now,
            "t": stamp(now),
            "x": x,
            "y": y,
            "rect": rect,
            "file": self._last_file or "",
        }
        self._track = []

    def end_press(self, x, y):
        press, self._press = self._press, None
        track, self._track = self._track, []
        if not press:
            return
        now = time.time()
        release = {"ts": now, "t": stamp(now), "x": x, "y": y, "file": self._last_file or ""}
        rect_up = self.game_rect()
        min_px = int(self.config.get(CONF_DRAG_MIN_PX, DRAG_MIN_PX_DEFAULT) or DRAG_MIN_PX_DEFAULT)

        record = build_drag_record(press, release, track, press.get("rect"), rect_up, min_px=min_px)
        if record:
            self._drag_count += 1
            self.append_drags(record)
            self.log_info(
                f"拖拽 #{self._drag_count}：屏幕 ({record['x']},{record['y']}) → ({record['x2']},{record['y2']})，"
                f"相对 {record.get('rel_x')},{record.get('rel_y')} → {record.get('rel_x2')},{record.get('rel_y2')}，"
                f"位移 {record['dist']}px，{record['duration_ms']}ms，轨迹 {record['points']} 点"
            )
            return

        click = {
            "t": press["t"],
            "t_up": release["t"],
            "kind": "click",
            "x": press["x"],
            "y": press["y"],
            "duration_ms": int(round((now - press["ts"]) * 1000)),
            "text": "",
            "file": press.get("file") or "",
            "file_up": release.get("file") or "",
        }
        rect = press.get("rect") or rect_up
        rel = to_rel(press["x"], press["y"], rect)
        if rel:
            click["rel_x"], click["rel_y"] = rel
            click["rect"] = rect
        self.append_clicks(click)

    def flush_press(self):
        """停止采样时左键还按着（没等到松开）：按按下点补一条点击，标 incomplete。"""
        press, self._press = self._press, None
        self._track = []
        if not press:
            return
        now = time.time()
        click = {
            "t": press["t"],
            "t_up": stamp(now),
            "kind": "click",
            "x": press["x"],
            "y": press["y"],
            "duration_ms": int(round((now - press["ts"]) * 1000)),
            "text": "",
            "incomplete": True,
            "file": press.get("file") or "",
            "file_up": self._last_file or "",
        }
        rel = to_rel(press["x"], press["y"], press.get("rect"))
        if rel:
            click["rel_x"], click["rel_y"] = rel
            click["rect"] = press.get("rect")
        self.append_clicks(click)

    def on_key(self, key):
        name = ""
        try:
            name = getattr(key, "name", None) or getattr(key, "char", None) or str(key)
        except Exception:
            name = str(key)
        record = {
            "t": stamp(time.time()),
            "kind": "key",
            "x": 0,
            "y": 0,
            "text": str(name),
            "file": self._last_file,
        }
        self.append_clicks(record)

    # ---------------- 落盘 ----------------

    def append_clicks(self, record):
        self._append_jsonl(self._clicks, record)

    def append_drags(self, record):
        self._append_jsonl(self._drags, record)

    def append_wheels(self, record):
        self._append_jsonl(self._wheels, record)

    def _append_jsonl(self, path, record):
        record["session"] = self._session
        try:
            with open(path, "a", encoding="utf-8") as fp:
                fp.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception:
            pass

    def append_manifest(self, record):
        self._append_jsonl(self._manifest, record)
