"""超异象狂潮：进副本 → 按规则挑 boss → 用同名预设阵容 → 打 N 次。

移植自 ok-Etheria ``src/tasks/DungeonTask.py``，流程、判据词、坐标、阈值全部保留；
只把「宿主私有原语」换成宿主已有的等价物（见 ``common.EtheriaTaskMixin`` 的兼容层）：
``tap_real / tap_box_real / key_real / hold_key_until / post_swipe / wait_value /
screen_texts / stage / stop_requested / click_popup_confirm`` 在 common 里实现，
``wheel_client_real`` 与 ``drag_client`` 直接用 BaseEtheriaTask 的。

流程（采样标定，不是猜的）：
  主城 → 底栏「挑战」→ 页签「限时活动」→ 卡片「超异象狂潮」
  → 首页「开始」→ 协战页（左列「世界发现」是 boss 列表）
  → 点列表某行选 boss → 右下「挑战」→ 选择编队 → 同名预设「使用」→「确定」
  → 右下「战斗」→ 等结算「获得战绩」→「点击空白处返回」回到协战页

挑 boss 的规则（用户 2026-12-03 口述）：
  1) 右下角「剩余分数/总分」，剩余分数必须 ≥ 800；
  2) 「本关可用相性」图标：
     - 无图标（「仅能上阵同相性异格者」）→ 单属性 → 用「纯暗」；
     - 两个属性 → 必须含「暗」→ 用「纯暗」（含暗就算纯暗，特殊指定的「纯暗」也命中）；不含「暗」→ 换下一个；
     - 三个属性 → 必须是 {火水暗}/{火水草}/{水草暗}/{火草暗} 之一 → 用同名预设；
  3) 列表可以上下滑，符合的没有就继续看，滑到底再往回滑。
"""

from __future__ import annotations

import json
import os
import re
import time

import cv2
import numpy as np

from ok import CannotFindException, TaskDisabledException

from src.tasks.EtheriaOneTimeTask import EtheriaOneTimeTask
from src.tasks.etheria.attrs import cut_band, detect_attributes
from src.tasks.etheria.common import EtheriaTaskMixin

CONF_TAB = "页签"
CONF_DUNGEON = "副本名称"
CONF_COOP_TARGET = "今日协战目标"          # 名字别带「次数」：面板会隐藏含该词的行
LEGACY_KEYS = {"协战次数": CONF_COOP_TARGET}   # 旧键名迁移，读旧配置时自动搬到新键
CONF_TIMEOUT = "单场超时(秒)"
CONF_MIN_REMAIN = "最低剩余分数"                 # 其它总分（非 1000 / 2000）用这一条
CONF_MIN_REMAIN_1000 = "1000分boss最低剩余分数"
CONF_MIN_REMAIN_2000 = "2000分boss最低剩余分数"
CONF_STAMINA_LIMIT = "体力可打上限"
CONF_AUTO_REFILL = "自动买体力"
CONF_DOUBLE = "2.5倍强攻"
CONF_SKIP_NAMES = "不打的boss名单"
CONF_ALLOWED_THREE = "允许的三属性组合"
CONF_EXCLUDES = "特殊排除"
CONF_SCORE_FLOOR = "战绩排除阈值"
# 今日第 31–50 次协战，结算页显示的战绩只有一半（游戏机制），读到的数要乘回来
SCORE_HALF_FROM = 31
SCORE_HALF_TO = 50
LOW_PENDING_FILE = "dungeon_low_pending.json"
BOSS_TIER_FILE = "boss_tiers.json"       # boss 名 → 积分档（1000 / 2000），选中时记下，之后只看名字定档
LOW_PENDING_MAX = 20
CONF_MIN_RATIO = "剩余积分下限(%)"
CONF_FORCE = "特殊指定"
CONF_PRIORITY = "优先打的boss"
CONF_CLAIM_AFTER = "结束后领战绩与通行证"

# 收工领奖：几何来自采样 20261206_171032（客户区 1414x794）
RECORD_BTN_POINT = (0.416, 0.867)        # 协战页底栏「战绩」（助战 0.333 / 战绩 0.416 / 特化 0.50 / 商店 0.582 / 战报 0.665）
RECORD_CLAIM_AREA = (0.72, 0.24, 0.90, 0.92)   # 战绩页右侧「领取」那一列
RECORD_CLAIM_SETTLE = 0.35      # 领掉一条后列表会上移一段；不等它停稳就读，会读到滑动中的按钮位置
RECORD_CLAIM_STUCK = 2          # 「领取」连着这么多次停在同一个 y，就是点空了（读到的框在滑、点下去落在两条之间）
RECORD_CLAIM_SHIFT = 20         # 一条上移约 140 px；位移小于这个就当没动（OCR 抖动 + 动画未停稳）
RECORD_BACK_POINT = (0.069, 0.053)       # 左上返回箭头
PASS_ENTRY_POINT = (0.907, 0.326)        # 活动页右侧「异象通行证」
PASS_TAB_TASK = (0.804, 0.268)           # 通行证页签「讨伐任务」
PASS_TAB_REWARD = (0.507, 0.266)         # 通行证页签「讨伐奖励」
PASS_CLAIM_TRIES = 3                     # 每个页签最多点几下「一键领取」

# 裁图识别区：只给热点判据用（crop=True），不打开全局 crop_reads，免得读数区被裁掉
POPUP_TIP_AREA = (0.43, 0.81, 0.57, 0.96)    # 「点击空白处继续」两种出现高度都盖住（采样 5 帧实测）
ABYSS_PASS_AREA = (0.84, 0.28, 0.98, 0.38)   # 活动页「异象通行证」入口（采样 15 帧位置一致）
RECORD_PAGE_AREA = (0.06, 0.21, 0.16, 0.40)  # 战绩页左列「异象战绩」「好友战绩」（采样 20261208_035342 共 14 帧）
PASS_CLAIM_AREA = (0.84, 0.79, 0.93, 0.87)   # 通行证页「一键领取」（采样 20261208_035342 共 22 帧）

# 页面区域（0–1 相对客户区）
BOTTOM_NAV = (0.0, 0.85, 1.0, 1.0)       # 底栏（挑战 / 竞技之域 …）
TAB_AREA = (0.55, 0.06, 0.99, 0.22)      # 挑战页的三个页签（右上角那一条，约占全幅 7%）
START_AREA = (0.8419, 0.7920, 0.9394, 0.9001)   # 副本首页右下「开始」大按钮
LIST_HEAD_AREA = (0.03, 0.13, 0.22, 0.22)        # 协战页左上「世界发现」
RIGHT_BOTTOM = (0.55, 0.70, 1.0, 1.0)    # 右下按钮（挑战 / 战斗）

TABS = ("日常挑战", "试炼挑战", "限时活动")

# 协战页 boss 列表（左列「世界发现」）：行中心与行距，来自截图量取
LIST_ROW_X = 0.10
LIST_ROW_Y0 = 0.66
LIST_ROW_STEP = 0.09
# 选中 boss 的纵向落点：行高约 0.09，三点都落在卡片主体里，从标题下方试到卡片下沿
ROW_CLICK_OFFSETS = (0.0, 0.035, 0.06)
LIST_ROWS = 2
LIST_MAX_PAGES = 8
LIST_SCROLL_X = 0.16
LIST_SCROLL_Y = 0.72
LIST_DRAG_X = 0.15
LIST_DRAG_Y_BOTTOM = 0.80
LIST_DRAG_Y_TOP = 0.66
LIST_DRAG_DURATION = 0.6
WHEEL_ONE_ROW = 5           # 一行 boss 卡 = 5 格（实测：相邻两次点击之间正好 5 格）
WHEEL_ONE_SCREEN = 40       # 一屏约 41 格（794px 高 / 19.5px 一格）
BOSS_WHEEL_ROWS = 5          # boss 列表一次滚 5 行（用户口径：「一次滚 5 行」）
BOSS_WHEEL_CLICKS = WHEEL_ONE_ROW * BOSS_WHEEL_ROWS   # = 25 格
BOSS_WHEEL_SETTLE = 0.35     # 滚完等列表停稳再判动没动（实测 0.3 秒起跳、0.35 稳）
BOSS_POINT = (0.160, 0.674)   # 世界发现第 1 行的中心（自身发现那行在 y≈0.22–0.32，不点它）
BOSS_SWEEP_CLICKS = 5       # 单程点几个 boss，然后反向
BOSS_POINT_TAPS = 3         # 同一个落点最多点几次（刚进页面/战斗回来，头一两下会被吞）
WHEEL_SETTLE = 0.12        # 滚完等画面稳定
CLICK_ROW_SETTLE = 0.35    # 点完一行等详情刷新
BOSS_REREAD_DELAY = 0.25   # 名字没读到时的重读间隔
WHEEL_NOTCH_GAP = 0.02      # 连发单格滚轮之间的间隔
AVATAR_X0 = 0.035          # 行头像左边（列表行里只有头像，没有名字文字）
AVATAR_X1 = 0.085
AVATAR_HALF_H = 0.030
AVATAR_DIFF_THRESHOLD = 10.0   # 头像块平均像素差超过它才算列表动了（头像会呼吸动画）
LIST_AREA = (0.02, 0.55, 0.36, 0.95)
PRESET_AREA = (0.02, 0.02, 0.36, 0.98)

# 右侧详情面板
DETAIL_NAME_AREA = (0.70, 0.14, 1.0, 0.32)
SCORE_AREA = (0.70, 0.33, 1.0, 0.45)
RIGHT_DETAIL_AREA = (0.66, 0.10, 1.0, 0.56)  # 右侧详情整块（一次 OCR 覆盖名字/分数/相性）
ATTR_AREA = (0.70, 0.30, 1.0, 0.54)
SCORE_RE = re.compile(r"(\d+)\s*/\s*(\d+)")
ATTR_LABEL_RE = re.compile(r"相性")

# 挑 boss 的规则
MIN_REMAIN_DEFAULT = 800          # 其他总分；2000 分的关卡原来也用它，现在拆出去了
MIN_REMAIN_1000_DEFAULT = 400     # 1000 分的关卡：默认按 40% 对齐（原来 902 等于要 90%，太严）
MIN_REMAIN_2000_DEFAULT = 800     # 2000 分的关卡：沿用老的 800（=40%）
SINGLE_PRESET = {"暗"}
TWO_ATTR_PRESET = {"暗"}
ALLOWED_THREE = [
    {"火", "水", "暗"},
    {"火", "水", "草"},
    {"水", "草", "暗"},
    {"火", "草", "暗"},
]
ATTR_CHARS = set("火水草光暗")
ATTR_ORDER = ("火", "水", "草", "光", "暗")

BLANK_CLICK = (0.82, 0.78)

# 允许的三属性组合（可在面板里改）；特殊排除是「boss名=组合」的黑名单
ALLOWED_THREE_DEFAULT = "火水暗\n火水草\n水草暗\n火草暗"
EXCLUDES_DEFAULT = ""

# 「不打的 boss」名单：按详情页读到的 boss 名字跳过（头像比对在白发角色间会误报）
SKIP_NAMES_DEFAULT = "皮耶娜"

# ---------------- 协战页「世界发现」列表：不滚轮，直接读积分条 + 头像 ----------------
# 坐标全部来自实测（采样 screenshots/samples/20261208_002643，客户区 1513x851）：
#   行积分条 y = 244/348/452/556/660，条左端恒在 x=166，轨道末端 x=315（宽 149）
#   行点击点比积分条高 48px；行头像 x 72..143，底边贴积分条上沿、高 70px
MIN_RATIO_DEFAULT = 30
FORCE_DEFAULT = ""
PRIORITY_DEFAULT = ""
LIST_HEAD_POINT = (0.075, 0.163)            # 「世界发现」标题旧坐标（新布局会漂移，只作兜底）
LIST_HEAD_AREA = (0.02, 0.06, 0.35, 0.99)   # 找「世界发现」标题：左侧整列（5 行布局时贴顶 ~0.17）   # 找「世界发现」标题的搜索区：左侧这一列
LIST_CLICK_X = 0.165                        # 点行用的横坐标（落在卡片的文字区，不点头像）
LIST_BAR_CLICK_DY = 0.0564                  # 点击点比积分条高这么多（48px / 851px）
LIST_BAR_WARM = (150, 90, 60)               # 橙色判据：r>150 且 r-b>90 且 g>60
LIST_BAR_X0 = 0.1097                        # 轨道左端占屏宽（166 / 1513）
LIST_BAR_TRACK_W = 0.0985                   # 轨道宽度占屏宽（149 / 1513）
LIST_POINT_YS = (0.2362, 0.3572, 0.4794, 0.6016, 0.7239)   # 5 行的固定点击位（＝积分条 y − 44px）
LIST_POINT_DY = 0.0517                      # 点击位到积分条 y 的距离（44px / 851px）
LIST_TEXT_ROWS = ("协战人数", "协战人教", "协战人")   # 数「这一屏有几行」用的文字（每行一个，OCR 常把数读错）
LIST_SCAN_AREA = (0.02, 0.12, 0.34, 0.92)   # 定位 boss 行：左侧这一列（含头像、文字）
AVATAR_ROW_DY = 0.0                         # 行卡中心即头像中心（实测三图 15 行：橙色条中心 − 37.5 px 与行位重合，无需再修正）
LIST_ROW_OFFSET = 0.072                      # 标题中心 → 首行行中心（实测：0.163→0.235、0.619→0.691）
LIST_ROW_OFFSET_TOP = 0.0779                 # 贴顶布局（标题 0.168、5 行）：标题 → 首行
LIST_ROW_STEP_TOP = 0.1217                    # 贴顶布局的行距（实测 1510×831 与 1513×851 各 5 行，橙条间距 101.2 / 101.8 px）
LIST_ROW_OFFSET_LOW = 0.072                  # 被上方分组挤下来（标题 0.619、2 行）：标题 → 首行
LIST_ROW_STEP_LOW = 0.121                    # 该布局行距（实测 101 px）
LIST_OPEN_HEAD_Y = 0.30                      # 标题贴到上半屏才算完全展开（5 行全露出来）
LIST_ROW_STEP = 0.121                        # 行距（实测 105 px / 831）
LIST_ROW_MAX = 5                             # 最多看几行
LIST_ROW_MAX_Y = 0.92                        # 屏幕有效区的下沿（下方是助战/战绩等按钮，别点进去）                       # 超过屏幕有效区的点不点
LIST_BAR_MIN_PX = 8                         # 少于这么多像素的暖色段当「这行一点积分都没有」
AVATAR_BOX_X = (0.0476, 0.0945)             # 行头像横向范围（相对屏宽）
AVATAR_BOX_H = 0.0842                       # 行头像高度（相对屏高），底边贴积分条
AVATAR_FP_SIZE = 32                         # 头像指纹边长
AVATAR_FP_MATCH = 12.0
AVATAR_CY_SHIFTS = (0.0, -0.012, 0.012, -0.024, 0.024)  # 行位是推算的，滚动不整行对齐时按这几个偏移找不裁偏的窗口
AVATAR_FP_BAND_RATIO = 0.55  # 指纹中间两条带比两端暗到这个比例，就是裁到了行间黑缝（正常 12 只最低 0.62）
AVATAR_AUTO_LEARN = False  # 头像库改由人工按截图维护（2026-12-09 用户要求），软件不再自己采集/覆盖
AVATAR_FP_MARGIN = 6.0   # 最近与次近至少要差这么多，否则当成「分不清」（库里两只太像）                      # 指纹平均绝对差小于它算同一只（同素材实测 0.0，异 boss 52+）
AVATARS_FILE = "boss_avatars.json"          # 头像库文件名（与任务配置同目录，全局共享）
NAME_AREA = (0.74, 0.19, 1.0, 0.33)  # 详情右侧的大字 boss 名
NAME_AREA_WIDE = (0.66, 0.10, 1.0, 0.42)  # 名字带特效时放宽再读一次
NAME_SKIP_WORDS = ("剩余时间", "分钟", "相性", "挑战", "战斗", "商店", "排行", "战绩")
LIST_LABEL_WORDS = ("发现", "协战", "剩余", "时间", "人数", "暂无", "请前往", "追查")
NAME_SEPARATORS_RE = re.compile(r"[,，、;；\s]+")

# boss 被打掉后直接换一个，不再问用户；只留一个内部硬上限防死循环
MAX_BOSS_MISS = 8
# 一屏 5 个位置都点遍、没有能打的 boss 时，不立刻放弃——等新 boss 刷出来再看。
# 120 秒是「协战列表换一轮」的量级：剩余时间最短的常是 1~2 分钟，够它换掉一两只。
NO_BOSS_WAIT = 120.0
NO_BOSS_POLL = 6.0
# 点「挑战」后，游戏可能提示 boss 已经没了（列表没及时刷新）
BOSS_GONE_RE = re.compile(r"首领已失效|已被击杀|BOSS\s*不存在|异象\s*BOSS"
                          r"|异象\s*已?\s*不存在|异象[^，。\n]{0,4}不存在|首领[^，。\n]{0,4}不存在")

# 点「挑战」后等编队页：总等待与「先给 4 秒再判是否还停在协战页」的宽限
LINEUP_GRACE = 2.5  # 点完「挑战」到编队页出现通常 1~2 秒，2.5 秒还没动静就复读确认
LINEUP_HARD_WAIT = 120.0     # 等编队页的硬上限
LINEUP_RETRY_WAIT = 2.0      # 补点「挑战」等按钮出现的时间（旧值 5 秒：boss 被打掉时按钮已消失，白等）
LINEUP_MARKERS = ("可上阵人数", "助战上阵", "快捷战斗", "快速战斗", "选择编队", "波次", "今日特化")
LINEUP_BACK_POINT = (0.069, 0.052)       # 编队页左上返回箭头（别用结算页空白落点，会点到角色卡）
PRESET_ICON_X = 0.943
PRESET_ICON_Y = 0.733
# 拖拽的落点必须避开卡片上的角色头像：从头像上按下，游戏当成拖卡片而不是滚列表。
# 面板右缘在 0.338 附近、卡片右缘 0.307，取两者之间的空白带。
PRESET_DRAG_X = 0.325
PRESET_DRAG_Y_BOTTOM = 0.88
# 上端从 0.28 抬到 0.34：一次拖动 0.60 屏会把最后一组卡的**组名**顶到面板上沿外侧
# （真机截图里「纯暗」两个字被裁掉，只剩头像和按钮），一次只拖 0.54 屏，
# 组名仍留在可视区内；少滑的那点由下一次拖动补上，不影响能否翻到底。
PRESET_DRAG_Y_TOP = 0.34
# 参数照搬 PigTask 的 LIST_DRAG_*（真机验证过的那一套）：放慢到每步约 41 px，
# 游戏才有机会采样到中间位移。post_swipe 只发窗口消息，实测只滑一小段。
PRESET_DRAG_DURATION = 0.62  # 0.85 时一次翻页白等 0.23 秒；boss 列表 0.45 就能拖动，这里留余量
PRESET_DRAG_STEPS = 12
PRESET_ABS_STEPS = 60
PRESET_SLOW_STEPS = 200
PRESET_SLOW_GAP = 0.016
# 只留绝对坐标注入这一种（用户实测有效，其余三种不需要）。
PRESET_DRAG_METHODS = ("abs",)
PRESET_MAX_PAGES = 6
PRESET_USE_MAX_DY = 0.30  # 旧的上限，仅留作参考；现在按「下一张卡的上沿」定边界
PRESET_SCROLL_SETTLE = 0.30  # 预设栏拖完等一下动画
PRESET_CONFIRM_WAIT = 3.0  # 点「使用」后等确认框的上限（实测最晚 2.5 秒才出，上限只升不降）
PRESET_APPLY_WAIT = 3.0   # 点完「使用」等「冲突弹窗出现 → 点确定 → 面板收起」的总上限
PRESET_CONFIRM_RETRY = 0.8   # 点过「确定」后弹窗还在，隔这么久再补点一次确定
PRESET_READY_WAIT = 3.0    # 点完预设图标等面板真的出来（实测 1.5~2 秒；3 秒没出就补点）
PRESET_READY_DELAY = 0.9   # 点完图标先等这么久再开始读：面板滑入要 1.5~2 秒，前面几轮读到的必然是空的
PRESET_SETTLE_CHECK = 1.2  # 面板出现后这么久内才复核「卡片还在滑入、位置在变」；过了这个窗口不再多读整块
PRESET_COOP_CHECK_GAP = 1.8  # 等面板时，多久判一次「已经被踢回 boss 选择页」（这一次整帧读约 0.9 秒，太密会把它自己等成超时）
PRESET_READY_POLL = 0.15
PRESET_POPUP_AREA = (0.28, 0.44, 0.72, 0.55)   # 配装冲突弹窗的问题那一行（真帧实测）
PRESET_TITLE_AREA = (0.04, 0.035, 0.12, 0.085)  # 面板顶部「选择编队」四个字（真帧 1510×831：px 60–181 / 29–71，占全幅 0.4%）
PRESET_TITLE_ANCHOR = "选择编队"                # 面板在不在，只问这一个词：收起后编队页没有这四个字
START_BATTLE_SETTLE = 0.30    # 点「战斗」后不等固定时长，交给 wait_battle_start 轮询
DOUBLE_AREA = (0.818, 0.772, 0.862, 0.822)   # 「2.5倍强攻」菱形所在小片（相对坐标）
DOUBLE_POINT = (0.8396, 0.7972)               # 菱形中心，点一下切换
DOUBLE_RED_RATIO = 0.005                      # 菱形里红勾的像素占比：关=0.0000、开=0.0391
DOUBLE_TOGGLE_TRIES = 2                       # 点不开最多再补一下，不无限点

# 右上角体力读数（右上角「X/100」）
STAMINA_AREA = (0.74, 0.01, 1.0, 0.13)
STAMINA_RE = re.compile(r"(\d+)\s*/\s*(\d+)")
STAMINA_PER_BATTLE = 30

# 左上角「今日协战 N」：今天已经协战过的次数，也是本任务的收工判据
COOP_AREA = (0.16, 0.12, 0.32, 0.20)
COOP_RE = re.compile(r"今日协战\s*(\d+)")
# 只框数字、把右边的 ⓘ 挡在外面：整带 1x 读「23 ⊕」时偶尔会粘成 123
COOP_NUMBER_AREA = (0.222, 0.130, 0.300, 0.196)
# 判断「已经在 boss 选择页」用「剩余时间」：每行一个、滚动后仍在，编队页/战斗页没有。
# 区域要盖住整个列表高度——列表一滚，「协战人数/剩余时间」会落在 0.24~0.83 的任意一行；
# 面积 10%×71% = 7.1%，仍在 15% 以内。
COOP_LIST_AREA = (0.09, 0.19, 0.19, 0.90)

# boss 列表翻页（用户口径「一次最多翻一屏，然后就往回滑，来回滑」）
BOSS_DRAG_X = 0.16            # 列表中间，避开左缘滚动条
BOSS_DRAG_Y_BOTTOM = 0.78     # 从下往上滑 = 往后翻（看更下面的 boss）
BOSS_DRAG_Y_TOP = 0.42        # 单次拖 0.36 屏：列表有惯性，松手后还会再滑一段（约 1.5 倍），
                              # 0.40 屏仍偏长，按用户口径落到 0.36 屏 = 一屏 5 行
BOSS_DRAG_DURATION = 0.45
BOSS_DRAG_STEPS = 24
BOSS_DRAG_SETTLE = 0.35

# 买体力（清空异常值）：点右上角「−」→ 弹「异常值清理 / 请选择使用道具」→ 点「确定」
STAMINA_MINUS = (0.939, 0.050)
MINUS_AREA = (0.86, 0.005, 1.0, 0.10)
MINUS_BRIGHT = 190
MINUS_WIDTH_RANGE = (0.020, 0.055)
MINUS_HEIGHT_RANGE = (0.020, 0.070)
REFILL_PANEL_TEXTS = ("异常值清理", "请选择使用道具")
REFILL_CONFIRM_AREA = (0.38, 0.66, 0.62, 0.80)
REFILL_ITEM_COUNT_AREA = (0.42, 0.49, 0.50, 0.55)
REFILL_DIAMOND_POINT = (0.548, 0.450)

# 战后战绩：结算页左上「获得战绩」下面那个数
RESULT_SCORE_AREA = (0.03, 0.27, 0.34, 0.42)
RESULT_MARKERS = ("获得战绩", "异常排除", "点击空白处返回", "剩余血量", "异格者提升")
RESULT_BLANK_POINTS = ((0.50, 0.93), (0.20, 0.93), (0.82, 0.78))
RESULT_LABEL_RE = re.compile(r"获得战绩\s*(\d{3,6})")
SCORE_ONLY_RE = re.compile(r"^\s*(\d{3,6})\s*$")
SCORE_FLOOR_DEFAULT = 16000
HISTORY_FILE = "battle_history.jsonl"


class BossInterrupted(CannotFindException):
    """选预设途中被打断：boss 被杀掉或配对超时，已经回到 boss 选择页。"""


class DungeonTask(EtheriaTaskMixin, EtheriaOneTimeTask):
    takeover = True
    failure_retry = 1
    frozen_retry = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.name = "超异象狂潮"
        self.description = "按相性与剩余分数挑 boss，用同名预设阵容打满设定次数"
        self.group_name = "伊瑟日常"
        self.current_boss = ""
        self.current_boss_attrs = frozenset()
        self.current_boss_remain = None
        self._dead_bosses = []
        self._head_pos = None          # 「世界发现」标题位置缓存（每次展开后刷新）
        self._collapsed = False        # 左侧还能看到「自身发现」＝列表没收起干净
        self._row_had_boss = False     # 上一次点行是否真点到了 boss（决定第二遍要不要重点）
        self._last_reading = None      # 上一次详情读数 (名字, 剩余分)，用来识别「详情还没刷新」
        self.current_preset = ""
        self.default_config.update({
            CONF_TAB: "限时活动",
            CONF_DUNGEON: "超异象狂潮",
            CONF_MIN_REMAIN_1000: MIN_REMAIN_1000_DEFAULT,
            CONF_MIN_REMAIN_2000: MIN_REMAIN_2000_DEFAULT,
            CONF_MIN_REMAIN: MIN_REMAIN_DEFAULT,
            CONF_COOP_TARGET: 40,
            CONF_TIMEOUT: 1200,
            CONF_STAMINA_LIMIT: 70,
            CONF_AUTO_REFILL: True,
            CONF_DOUBLE: True,
            CONF_SKIP_NAMES: SKIP_NAMES_DEFAULT,
            CONF_ALLOWED_THREE: ALLOWED_THREE_DEFAULT,
            CONF_EXCLUDES: EXCLUDES_DEFAULT,
            CONF_SCORE_FLOOR: SCORE_FLOOR_DEFAULT,
            CONF_MIN_RATIO: MIN_RATIO_DEFAULT,
            CONF_FORCE: FORCE_DEFAULT,
            CONF_PRIORITY: PRIORITY_DEFAULT,
            CONF_CLAIM_AFTER: True,
        })
        self.config_type.update({
            CONF_TAB: {"type": "drop_down", "options": list(TABS)},
            CONF_MIN_REMAIN_1000: {"min": 0, "max": 1000},
            CONF_MIN_REMAIN_2000: {"min": 0, "max": 2000},
            CONF_MIN_REMAIN: {"min": 0, "max": 2000},
            CONF_COOP_TARGET: {"min": 1, "max": 50},
            CONF_TIMEOUT: {"min": 120, "max": 3600},
            CONF_STAMINA_LIMIT: {"min": 0, "max": 100},
            CONF_SCORE_FLOOR: {"min": 0, "max": 100000},
            CONF_MIN_RATIO: {"min": 0, "max": 100},
        })
        self.config_description.update({
            CONF_TAB: "副本所在的挑战页签",
            CONF_DUNGEON: "要刷的副本名称（按 OCR 匹配）",
            CONF_MIN_REMAIN_1000: "1000 分 boss 的「剩余分数」低于这个值就跳过（默认 400，填 0 表示这一档不卡绝对分）",
            CONF_MIN_REMAIN_2000: "2000 分 boss 的「剩余分数」低于这个值就跳过（默认 800，填 0 表示这一档不卡绝对分）",
            CONF_MIN_REMAIN: "其他总分（非 1000 / 2000）的 boss 用这一条；总分没读到也用它（默认 800）",
            CONF_COOP_TARGET: "左上角「今日协战」打到这个累计值就停；读不到读数时退化为「打这么多场」",
            CONF_TIMEOUT: "单场最长等多久，超时算失败",
            CONF_STAMINA_LIMIT: "右上角体力读数超过这个值就结束本任务（打一场 -30，上限 100，70 是最后一次机会）",
            CONF_AUTO_REFILL: "体力超过可打上限时，点右上角减号用 1 个抑制剂清空异常值",
            CONF_DOUBLE: "选中 boss 后检查「2.5倍强攻」是否已勾上，没勾就点一下菱形（全局开关，一局只查一次）",
            CONF_SKIP_NAMES: "不打的 boss 名字，多个用逗号或空格隔开；命中「特殊指定」的会跳过这份名单",
            CONF_ALLOWED_THREE: "三属性 boss 里允许打的组合，一行一个，顺序随意（如 火水暗）",
            CONF_EXCLUDES: "特殊排除：一行一条「boss名=三属性组合」，多条可用空格或逗号隔开",
            CONF_SCORE_FLOOR: "打完一场后读「获得战绩」，低于这个值就把这组「boss+阵容」自动写进特殊排除",
            CONF_MIN_RATIO: "列表里那只 boss 的橙色积分条占比低于这个百分比就不打（列表上一眼能看出来，默认 30）",
            CONF_FORCE: "特殊指定：一行一条「boss名」或「boss名=组合」，多条可用空格或逗号隔开；组合写「暗」或「纯暗」表示该关是纯暗（单属性、或两属性里含暗都算），配对都选「纯暗」；命中就必打（不看排除名单与积分下限）",
            CONF_PRIORITY: "优先打的boss：多个用逗号或空格隔开；列表里认出来的会先点它。只影响点的先后，不影响打不打的判定",
        })
        self._load_task_config()

    # ---------------- 入口 ----------------

    def run(self, *args, **kwargs):
        try:
            self.do_run()
        except TaskDisabledException:
            self.log_info("任务被手动停止")
            raise
        except CannotFindException as error:
            self.log_error(f"超异象狂潮中断：{error}")
            return False
        except Exception as error:
            self.log_error("超异象狂潮任务异常结束", error)
            return False
        self.log_completion("超异象狂潮任务完成")
        return True

    def do_run(self):
        self.stage(type(self).__name__ + " · 开始")
        dungeon = str(self.config.get(CONF_DUNGEON, "超异象狂潮")).strip()
        tab = str(self.config.get(CONF_TAB, "限时活动")).strip()
        target = int(self.config.get(CONF_COOP_TARGET, 40) or 40)
        timeout = float(self.config.get(CONF_TIMEOUT, 1200) or 1200)
        stamina_limit = int(self.config.get(CONF_STAMINA_LIMIT, 70) or 0)

        # 阵容记录只在本次执行内有效：每次开跑都从 0 开始记
        self._preset_team = None
        self._double_checked = False
        # 「已失效 boss」名单同理：只记本次执行，重启脚本就清空（不能让下次把刷新的 boss 永久拉黑）
        self._dead_bosses = []
        # 正在打的是今日第几次协战（结算页战绩减半就靠它判）
        self._round_index = None
        self.log_info(f"开始：副本「{dungeon}」，页签「{tab}」，协战次数目标 {target}，体力可打上限 {stamina_limit}")
        # 带前台点击的脚本先亮窗口：第一发物理点击若还要自己抢前台，抢的那一瞬光标一跳，
        # 游戏会当成「按住 + 位移」把卡片拖一下。
        self.bring_game_front()
        self.go_to_main_city()
        # 先站到协战页再读次数：主城/挑战页没有「今日协战」，早读必然返回 None
        self.enter_dungeon(dungeon, tab)

        start_coop = self.read_coop_count()
        if start_coop is None:
            rounds = target
            self.log_info(f"读不到左上角「今日协战」，按场次执行：打 {rounds} 场")
        else:
            rounds = max(0, target - start_coop)
            self.log_info(f"今日协战已 {start_coop} 次，目标 {target} 次 → 本次打 {rounds} 场")
        if rounds <= 0:
            self.done_already(f"今日协战已达目标（{start_coop} ≥ {target}），无需再打")
            return

        finished = 0
        failure_streak = 0
        while finished < rounds and not self.stop_requested():
            if not self.check_stamina(stamina_limit):
                break  # 没体力就收工

            # 第一次取次数时直接复用进场前读过的那一份：进副本这一刻页面已经换到协战页，
            # 立刻再读一次等于白花一屏（实测这一屏 0.8 秒，用户能感觉到「进来半天才动」）。
            if finished == 0 and start_coop is not None:
                coop_now = start_coop
            else:
                coop_now = self.read_coop_count()
            if coop_now is not None and coop_now >= target:
                self.log_info(f"今日协战已达 {coop_now}/{target}，收工")
                break
            # 这一场打完，今日协战就会变成 coop_now + 1
            self._round_index = (coop_now + 1) if coop_now is not None else None

            preset_chars = None
            miss = 0
            # 刚进副本、或刚打完一场从结算退回来时，页面就在协战页，不必再读一屏确认；
            # 一旦某一轮里出过异常（被判死、被踢回、放弃），下一次进来时会重新确认。
            coop_known = True
            while not self.stop_requested():
                if not coop_known and not self.on_coop_page():
                    self.enter_dungeon(dungeon, tab)
                coop_known = False
                preset_chars = self.pick_boss()
                self.log_info(f"本场预设属性：{'/'.join(sorted(preset_chars))}")
                try:
                    self.open_lineup()
                    break
                except CannotFindException as error:
                    # boss 被别人打掉时游戏会弹「首领已失效或被击杀」，这是正常流转
                    miss += 1
                    self.log_info(f"换下一个 boss（第 {miss} 次）：{error}")
                    self.close_popup()
                    self.back_to_coop_page()
                    preset_chars = None
                    if miss >= MAX_BOSS_MISS:
                        self.dump_texts(f"本轮已连续判死 {miss} 只 boss，当前屏幕文本")
                        raise CannotFindException(
                            f"本轮连续 {miss} 只 boss 都选不进战斗（多半都被别人打掉了），本场放弃")
                    continue

            if preset_chars is None:
                self.log_error("没能确定预设属性，任务结束")
                break

            try:
                self.apply_preset(preset_chars)
                self.start_battle()
                self.wait_result(timeout)
                shown = self.read_result_score()
                score = shown
                if self._score_halved():
                    score = shown * 2
                    self.log_info(
                        "这是今日第 {} 次协战（第 {}–{} 次战绩减半），结算页面显示 {}，"
                        "按 {} 记录".format(self._round_index, SCORE_HALF_FROM, SCORE_HALF_TO, shown, score))
                self.record_battle(score, shown)
                self.maybe_auto_exclude(score, preset_chars)
                self.back_to_coop_page()
                finished += 1
                failure_streak = 0
                self.log_info(f"完成 {finished}/{rounds} 场")
                coop_after = self.read_coop_count()
                if coop_after is not None:
                    self.log_info(f"打完第 {finished} 场，今日协战 {coop_after}/{target}")
                    if coop_after >= target:
                        self.log_info(f"今日协战已达 {coop_after}/{target}，收工")
                        break
            except BossInterrupted as error:
                self.mark_boss_dead(f"被踢回协战页（{error}）")
                self.log_info(f"第 {finished + 1} 场被外部打断：{error}（回协战页重新选 boss）")
                self.close_popup()
                self.back_to_coop_page()
                continue
            except CannotFindException as error:
                # 单场失败不结束任务。回协战页重来；连续 3 场都起不来才判定这轮打不动。
                self.dump_texts(f"第 {finished + 1} 场失败，当前屏幕文本")
                self.log_error(f"第 {finished + 1} 场中断：{error}")
                failure_streak += 1
                if failure_streak >= 3:
                    self.log_error(f"连续 {failure_streak} 场都没打起来，这轮先停下")
                    break
                self.log_info(f"换下一个 boss 继续（连续失败 {failure_streak}/3）")
                self.back_to_coop_page()
                self.sleep(0.5)
                continue

        self.log_info(f"任务结束：完成 {finished}/{rounds} 场")
        if self.config.get(CONF_CLAIM_AFTER, True):
            self.claim_after_battle(dungeon, tab)
        self.go_to_main_city()

    # ---------------- 收工领奖：异象战绩 / 异象通行证 ----------------

    def on_battle_record_page(self):
        return self.has_text("异象战绩", area=RECORD_PAGE_AREA, crop=True)

    def close_popup(self):
        """关掉当前压着的弹窗（结算 / 提示）。"""
        if self.has_text("点击空白处继续", area=POPUP_TIP_AREA, crop=True):
            box = self.find_text("点击空白处继续", area=POPUP_TIP_AREA, crop=True)
            if box is not None:
                self.click(box, after_sleep=0, name="关提示弹窗")
                return True
        return False

    def claim_battle_records(self):
        """领「异象战绩」里每条战报的奖励。

        用户口径：领战绩**不用滚动**——领掉一条下面那条自己会上去，所以一直点「领取」就行。
        """
        if not self.on_battle_record_page():
            self.click_rel(RECORD_BTN_POINT[0], RECORD_BTN_POINT[1], after_sleep=0, name="底栏「战绩」")
            if not self.wait_until(self.on_battle_record_page, time_out=8.0):
                raise CannotFindException("点了底栏「战绩」没进异象战绩页")
        claimed = 0
        last_y = None
        same_spot = 0
        while not self.stop_requested():
            box = self.find_exact("领取", area=RECORD_CLAIM_AREA, crop=True)
            if box is None:
                break
            # 领掉一条，下面的会往上顶一段。读到的「领取」还停在原处，说明上一枪点空了
            # （屏幕正在滑，框是滑动中的位置，点下去正好落在两条按钮之间的空隙上，
            # 被游戏当成按住拖列表——真机就是这样「一直往下拽」而没领到东西）。
            if last_y is not None and abs(box.y - last_y) < RECORD_CLAIM_SHIFT:
                same_spot += 1
                if same_spot >= RECORD_CLAIM_STUCK:
                    self.log_warning(f"「领取」连着 {same_spot + 1} 次停在 y={int(box.y)} 没动，"
                                     f"这一条点空了，先收手")
                    self.dump_texts()
                    break
            else:
                same_spot = 0
            self.click(box, after_sleep=0, name=f"领取战绩({claimed + 1})")
            last_y = box.y
            claimed += 1
            self.sleep(RECORD_CLAIM_SETTLE)
            self.close_record_popup()
            if claimed % 10 == 0:
                self.log_info(f"异象战绩：已领 {claimed} 次，继续点")
        for _ in range(3):
            if self.on_coop_page():
                break
            self.click_rel(RECORD_BACK_POINT[0], RECORD_BACK_POINT[1], after_sleep=0, name="战绩页返回")
        self.log_info(f"异象战绩：点了 {claimed} 次「领取」")
        return claimed

    def close_record_popup(self):
        """领奖后可能弹「获得物品 / 点击空白处继续」，出现就点掉。"""
        if not self.has_text("点击空白处继续", area=POPUP_TIP_AREA, crop=True):
            return False
        box = self.find_text("点击空白处继续", area=POPUP_TIP_AREA, crop=True)
        if box is not None:
            self.click(box, after_sleep=0, name="关奖励弹窗")
        else:
            self.click_rel(0.50, 0.90, after_sleep=0, name="关奖励弹窗(点空白)")
        return True

    def claim_abyss_pass(self):
        """退回「超异象狂潮」页 →「异象通行证」→ 两个页签各点「一键领取」。"""
        for _ in range(4):
            if self.has_text("异象通行证", area=ABYSS_PASS_AREA, crop=True):
                break
            self.click_rel(RECORD_BACK_POINT[0], RECORD_BACK_POINT[1], after_sleep=0, name="退回活动页")
        if not self.has_text("异象通行证", area=ABYSS_PASS_AREA, crop=True):
            raise CannotFindException("没退到「超异象狂潮」页，读不到「异象通行证」入口")
        self.click_rel(PASS_ENTRY_POINT[0], PASS_ENTRY_POINT[1], after_sleep=0, name="异象通行证")
        if not self.wait_screen(("一键领取", "讨伐奖励", "讨伐任务"), time_out=8, area=(0.7000, 0.7600, 0.9800, 0.9400), crop=True):
            raise CannotFindException("点了「异象通行证」没进通行证页")
        total = 0
        for tab, point in (("讨伐任务", PASS_TAB_TASK), ("讨伐奖励", PASS_TAB_REWARD)):
            self.click_rel(point[0], point[1], after_sleep=0, name=f"通行证页签 {tab}")
            hits = 0
            for index in range(PASS_CLAIM_TRIES):
                if self.stop_requested():
                    raise TaskDisabledException()
                box = self.find_text("一键领取", area=PASS_CLAIM_AREA, crop=True)
                if box is None:
                    break
                self.click(box, after_sleep=0, name=f"{tab} 一键领取({index + 1})")
                hits += 1
                total += 1
                self.close_record_popup()
            self.log_info(f"{tab}：点了 {hits} 次「一键领取」")
        for _ in range(3):
            if self.has_text("异象通行证", area=ABYSS_PASS_AREA, crop=True) and not self.has_text("一键领取", area=PASS_CLAIM_AREA, crop=True):
                break
            self.click_rel(RECORD_BACK_POINT[0], RECORD_BACK_POINT[1], after_sleep=0, name="通行证页返回")
        return total

    def claim_after_battle(self, dungeon, tab):
        """协战达标后领奖：先战绩、再异象通行证。任一步走不通只告警。"""
        if not self.on_coop_page():
            try:
                self.enter_dungeon(dungeon, tab)
            except CannotFindException as error:
                self.log_warning(f"领奖前没回到协战页：{error}（这次不领了）")
                return 0
        claimed = 0
        try:
            claimed += self.claim_battle_records()
        except CannotFindException as error:
            self.log_warning(f"领异象战绩没走完：{error}（接着试通行证）")
        try:
            claimed += self.claim_abyss_pass()
        except CannotFindException as error:
            self.log_warning(f"领异象通行证没走完：{error}")
        self.log_info(f"收工领奖：合计点了 {claimed} 次领取")
        return claimed

    # ---------------- 战后战绩 ----------------

    def read_result_score(self):
        """读结算页左上「获得战绩」的数字；读不到返回 0。"""
        best = 0
        for box in self.read_boxes(area=RESULT_SCORE_AREA, name="读本场战绩", crop=True) or []:
            text = (box.name or "").strip()
            found = RESULT_LABEL_RE.search(text)
            if found:
                return int(found.group(1))
            found = SCORE_ONLY_RE.match(text)
            if found:
                best = max(best, int(found.group(1)))
        return best

    def _score_halved(self):
        """这一场的结算战绩是不是被游戏减半（今日第 31–50 次协战）。

        轮次来自每一轮开头读到的「今日协战 N」，这一场就是第 N+1 次；
        读不到次数（``_round_index`` 为 None）时按没减半处理。
        """
        index = getattr(self, "_round_index", None)
        if not isinstance(index, int):
            return False
        return SCORE_HALF_FROM <= index <= SCORE_HALF_TO

    def record_battle(self, score, shown=None):
        """把本场的 boss、阵容、获得战绩追加到 logs/battle_history.jsonl。

        ``score`` 是真实战绩（减半的场次已经乘回 2），``shown`` 是结算页面上那个数。
        """
        record = {
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "boss": self.current_boss,
            "boss_attrs": "".join(ch for ch in ATTR_ORDER if ch in self.current_boss_attrs),
            "preset": self.current_preset,
            "score": score,
            "round": getattr(self, "_round_index", None),
        }
        if shown is not None and shown != score:
            record["shown"] = shown
        path = os.path.join(os.getcwd(), "logs", HISTORY_FILE)
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8") as fp:
                fp.write(json.dumps(record, ensure_ascii=False) + "\n")
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_info(f"战绩记录写入失败（{error}）")
        self.log_info(f"本场战绩：boss「{self.current_boss}」 阵容「{self.current_preset}」 获得战绩 {score}")

    def low_pending_path(self):
        """「第一次低分」的待定表，跟当前账号的配置文件放同一目录。"""
        folder = os.path.dirname(self.config_path()) or os.path.join(os.getcwd(), "configs")
        return os.path.join(folder, LOW_PENDING_FILE)

    def load_low_pending(self):
        path = self.low_pending_path()
        try:
            with open(path, "r", encoding="utf-8-sig") as fp:
                data = json.load(fp) or {}
        except TaskDisabledException:
            raise
        except Exception:
            return {}
        return data if isinstance(data, dict) else {}

    def save_low_pending(self, data):
        path = self.low_pending_path()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fp:
                json.dump(data, fp, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_info(f"低分待定表写入失败（{error}）")

    def maybe_auto_exclude(self, score, chars):
        """战绩低于阈值时的处理：**同一 boss、同一组合连着两次低分**才写进「特殊排除」。

        口径（用户 2026-12-08）：出低分先把「boss=组合」记进待定表；下次再打这同一组
        还是低分就排除；下次不是低分就解除这个标记。中间打别的 boss 不算打断，
        待定表按「boss=组合」各记各的。
        """
        floor = int(self.config.get(CONF_SCORE_FLOOR, SCORE_FLOOR_DEFAULT) or 0)
        if not score or not chars or floor <= 0:
            return
        name = (self.current_boss or "").strip()
        if not name:
            if score < floor:
                self.log_info(f"战绩 {score} < {floor}，但没读到 boss 名字，本次不写特殊排除")
            return
        combo = "".join(ch for ch in ATTR_ORDER if ch in chars)
        key = f"{name}={combo}"
        pending = self.load_low_pending()
        if score >= floor:
            if pending.pop(key, None) is not None:
                self.save_low_pending(pending)
                self.log_info(f"战绩 {score} ≥ {floor}，{key} 解除低分标记（不用排除）")
            return
        if self.is_excluded(name, chars):
            if pending.pop(key, None) is not None:
                self.save_low_pending(pending)
            self.log_info(f"战绩 {score} < {floor}，{key} 已经在特殊排除里")
            return
        if key in pending:
            pending.pop(key, None)
            self.save_low_pending(pending)
            old = str(self.config.get(CONF_EXCLUDES, EXCLUDES_DEFAULT) or "")
            line = f"{name}={combo}"
            new = (old.rstrip("\n") + "\n" + line) if old.strip() else line
            self.config[CONF_EXCLUDES] = new
            self.save_task_config(CONF_EXCLUDES, new)
            self.log_info(f"战绩 {score} < {floor}，{key} 连着两次低分，已加入特殊排除（下次不打这组）")
            return
        pending[key] = time.strftime("%Y-%m-%d %H:%M:%S")
        if len(pending) > LOW_PENDING_MAX:
            for stale in sorted(pending, key=lambda k: pending[k])[:len(pending) - LOW_PENDING_MAX]:
                pending.pop(stale, None)
        self.save_low_pending(pending)
        self.log_info(f"战绩 {score} < {floor}，先记下 {key}；下次这同一组还是低分才排除")

    def config_path(self):
        """这个任务的配置文件真实路径。

        跟着账号走：``Config`` 的 ``config_file`` 就是当前账号的文件（见
        ``src/utils/task_settings.py``），别再拿 ``configs/<类名>.json`` 硬拼，
        否则切到别的账号时会把元数据写进账号 1 的文件。
        """
        current = getattr(getattr(self, "config", None), "config_file", "")
        if current:
            return str(current)
        return os.path.join(os.getcwd(), "configs", type(self).__name__ + ".json")

    def save_task_config(self, key, value):
        """把单个配置项写回 configs/DungeonTask.json（下次构造时读回来）。"""
        path = self.config_path()
        data = {}
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8-sig") as fp:
                    data = json.load(fp) or {}
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_info(f"读配置失败（{error}），这次只改内存")
        data[key] = value
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fp:
                json.dump(data, fp, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_info(f"写配置失败（{error}），这次只改内存（重启后会丢）")

    def _load_task_config(self):
        """上一次运行写下的「特殊排除 / 不打的 boss」在本任务构造时读回来。"""
        path = self.config_path()
        if not os.path.exists(path):
            return
        try:
            with open(path, "r", encoding="utf-8-sig") as fp:
                data = json.load(fp) or {}
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_info(f"读历史配置失败（{error}），本次用默认值")
            return
        if not isinstance(data, dict):
            return
        for old_name, new_name in LEGACY_KEYS.items():
            if old_name in data and new_name in self.default_config:
                try:
                    self.default_config[new_name] = int(data[old_name])
                except (TypeError, ValueError):
                    pass
        for key, value in data.items():
            if key in self.default_config and value not in (None, ""):
                self.default_config[key] = value

    # ---------------- 体力 ----------------

    def read_coop_count(self):
        """读左上角「今日协战 N」；读不到返回 None。

        两次读数：整带（带标签）一次、右边纯数字带一次；两次不一致就取小的 ——
        宁可继续打，也不能把 23 误读成 123 而「达标收工」。
        """
        boxes = self.read_boxes(area=COOP_AREA, name="读今日协战", crop=True) or []
        wide = self.parse_coop(boxes)
        narrow = self.parse_coop_digits()
        if narrow is not None and narrow != wide:
            if wide is not None:
                self.log_info(f"协战次数两次读数不一致：整带 {wide}，纯数字带 {narrow}，取小的 {min(wide, narrow)}")
            return narrow if wide is None else min(wide, narrow)
        return wide if wide is not None else narrow

    def parse_coop_digits(self):
        """只读右边那段纯数字（把 ⓘ 图标挡在框外）。"""
        for box in self.read_boxes(area=COOP_NUMBER_AREA, name="读协战数字", crop=True) or []:
            found = re.search(r"\d+", (box.name or "").strip())
            if found:
                return int(found.group(0))
        return None

    def parse_coop(self, boxes):
        """从左下角这批 OCR 框里取协战次数。

        「今日协战」和数字是两个独立的框，数字框还粘着信息图标（`31④`），
        所以先用正则抢，抢不到再退化为「标签右边最近的那个数字框」。
        """
        label = None
        numbers = []
        for box in boxes:
            text = (box.name or "").strip()
            found = COOP_RE.search(text)
            if found:
                return int(found.group(1))
            if "今日协战" in text:
                label = box
            digits = re.search(r"\d+", text)
            if digits:
                numbers.append((box, int(digits.group(0))))
        if label is not None and numbers:
            near = [item for item in numbers
                    if item[0].x > label.x and abs(item[0].y - label.y) <= max(24, label.height * 1.5)]
            if near:
                near.sort(key=lambda item: item[0].x)
                return near[0][1]
        if label is None and len(numbers) == 1:
            return numbers[0][1]
        return None

    def check_stamina(self, stamina_limit):
        """体力不够打下一场时**结束本任务**（用户口径：「没有体力就结束，这个没有问题」）。"""
        stamina = self.read_stamina()
        if not stamina or len(stamina) < 2 or stamina[0] is None:
            return True  # 读不到体力就不拦，让后面的流程自己去撞
        used, cap = stamina
        if used <= stamina_limit:
            return True
        self.log_info(f"体力 {used}/{cap}：不够打下一场（可打上限 {stamina_limit}）")
        if bool(self.config.get(CONF_AUTO_REFILL, True)) and self.refill_stamina((used, cap)):
            self.sleep(1.0)
            stamina = self.read_stamina()
            if not stamina or len(stamina) < 2 or stamina[0] is None:
                return True
            used, cap = stamina
            if used <= stamina_limit:
                self.log_info(f"买体力后 {used}/{cap}，继续打")
                return True
        self.log_info(f"体力 {used}/{cap} 仍不够（可打上限 {stamina_limit}），这一轮到此为止")
        return False

    def read_stamina(self):
        """读右上角「已用/上限」的体力数字；读不到返回 None。"""
        for box in self.read_boxes(area=STAMINA_AREA, name="读体力", crop=True) or []:
            found = STAMINA_RE.search(box.name or "")
            if found:
                return int(found.group(1)), int(found.group(2))
        return None

    def minus_point(self):
        """在右上角找白色「−」按钮的中心（相对坐标）；找不到返回 None。

        判据是「一条从右往左的连续亮列、宽度落在按钮尺寸范围内、高度也像按钮」，
        不认绝对坐标——窗口缩放后写死的点会落到按钮外。
        """
        frame = self.grab()
        if frame is None:
            return None
        height, width = frame.shape[:2]
        x1, y1, x2, y2 = MINUS_AREA
        left_px, top_px = int(x1 * width), int(y1 * height)
        crop = frame[top_px:int(y2 * height), left_px:int(x2 * width)]
        if crop.size == 0:
            return None
        gray = crop if crop.ndim == 2 else crop[:, :, :3].mean(axis=2)
        bright = gray >= MINUS_BRIGHT
        columns = bright.sum(axis=0)

        spans = []
        start = None
        for index, count in enumerate(columns):
            if count > 0 and start is None:
                start = index
            elif count == 0 and start is not None:
                spans.append((start, index - 1))
                start = None
        if start is not None:
            spans.append((start, len(columns) - 1))

        for left, right in reversed(spans):          # 按钮是这一条带里最靠右的亮块
            span_w = right - left + 1
            if not (MINUS_WIDTH_RANGE[0] * width <= span_w <= MINUS_WIDTH_RANGE[1] * width):
                continue
            rows = bright[:, left:right + 1].sum(axis=1)
            solid = [index for index, value in enumerate(rows) if value >= span_w * 0.6]
            if not solid:
                continue
            span_h = solid[-1] - solid[0] + 1
            if not (MINUS_HEIGHT_RANGE[0] * height <= span_h <= MINUS_HEIGHT_RANGE[1] * height):
                continue
            center_x = left_px + (left + right) / 2
            center_y = top_px + (solid[0] + solid[-1]) / 2
            return (center_x / width, center_y / height)
        return None

    def pick_refill_item(self):
        """左边「抑制剂」数量为 0 时改点右边的「海德拉晶钻」。

        数量文本形如「1/0」：取 / 后面那个数；读不到或为 0 都按「没有抑制剂」处理。
        """
        owned = None
        for box in self.read_boxes(area=REFILL_ITEM_COUNT_AREA, name="读抑制剂数量", crop=True) or []:
            found = re.search(r"/\s*(\d+)", getattr(box, "name", "") or "")
            if found:
                owned = int(found.group(1))
                break
        if owned:
            self.log_info(f"买体力：左边抑制剂还有 {owned} 个，直接用它清空")
            return True
        self.log_info(f"买体力：左边抑制剂数量为 {owned if owned is not None else '读不到'}，改点右边的海德拉晶钻")
        self.click_rel(REFILL_DIAMOND_POINT[0], REFILL_DIAMOND_POINT[1], after_sleep=0, name="选择海德拉晶钻")
        if self.has_text("晶钻", area=(0.0000, 0.0000, 0.3200, 0.1200), crop=True):
            self.log_info("买体力：已切到海德拉晶钻")
            return True
        self.log_warning("买体力：点了右边道具，但提问行里没看到「晶钻」，照常点确定（要花钱也照点）")
        return False

    def refill_stamina(self, before=None):
        """点右上角「−」→「异常值清理」面板 →「确定」，用 1 个抑制剂把体力清零。"""
        if before is None:
            before = self.read_stamina()
        point = self.minus_point()
        source = "画面里找到的按钮中心"
        if point is None:
            point = STAMINA_MINUS
            source = "没找到按钮，用兜底点"
        self.log_info(f"买体力：点击右上角减号（当前 {before}）｜落点 ({point[0]:.3f}, {point[1]:.3f})，{source}")
        self.click_rel(point[0], point[1], after_sleep=0, name="体力减号")
        if point != STAMINA_MINUS and not self.wait_screen(REFILL_PANEL_TEXTS, time_out=8, area=(0.4100, 0.1800, 0.5900, 0.3900), crop=True):
            self.log_warning(f"点 {point} 没弹出面板，换兜底点 {STAMINA_MINUS} 再点一次")
            self.click_rel(STAMINA_MINUS[0], STAMINA_MINUS[1], after_sleep=0, name="体力减号(兜底点)")
        if not self.wait_screen(REFILL_PANEL_TEXTS, time_out=8, area=(0.4100, 0.1800, 0.5900, 0.3900), crop=True):
            self.dump_texts("点减号后没看到异常值清理面板")
            return False

        self.pick_refill_item()

        confirm = self.find_exact("确定", area=REFILL_CONFIRM_AREA, crop=True)
        if confirm is not None:
            self.click(confirm, after_sleep=0, name="确定清空异常值")
        else:
            self.click_rel(0.50, 0.726, after_sleep=0, name="确定(坐标兜底)")

        for _ in range(10):
            self.sleep(0.5)
            if not self.has_text("请选择使用道具", area=(0.4200, 0.2800, 0.5800, 0.3800), crop=True):
                break
        after = self.read_stamina()
        if after and before and after[0] < before[0]:
            self.log_info(f"买体力成功：{before[0]} → {after[0]}")
            return True
        self.log_info(f"买体力后读数没下降（{before} → {after}），可能抑制剂不够")
        self.close_popup()
        return False

    # ---------------- 「不打的 boss」名单 ----------------

    def skip_names(self):
        raw = self.config.get(CONF_SKIP_NAMES, SKIP_NAMES_DEFAULT) or ""
        return [name.strip() for name in NAME_SEPARATORS_RE.split(str(raw)) if name.strip()]

    def parse_combo(self, text):
        """把「火水暗」这类写法解析成属性集合；空文本返回 None。"""
        return frozenset(ch for ch in str(text or "") if ch in ATTR_CHARS) or None

    def allowed_three(self):
        """面板里配置的允许三属性组合；配置为空或全非法时回落到默认四种。"""
        raw = str(self.config.get(CONF_ALLOWED_THREE, ALLOWED_THREE_DEFAULT) or "")
        combos = []
        for line in NAME_SEPARATORS_RE.split(raw.replace("\n", " ")):
            combo = self.parse_combo(line)
            if combo and len(combo) == 3 and combo not in combos:
                combos.append(combo)
        return combos or [frozenset("火水暗"), frozenset("火水草"),
                          frozenset("水草暗"), frozenset("火草暗")]

    @staticmethod
    def _split_entries(raw):
        """把一个配置项拆成条目：换行、分号、逗号、空格都能当分隔。

        先把比较符两侧的空格吃掉（「莎朗 = 火水草」→「莎朗=火水草」），
        再按 换行 / 逗号 / 顿号 / 分号 / 空格 切；# 开头的整行仍算注释。
        """
        entries = []
        for line in str(raw or "").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            line = re.sub(r"\s*([=＝:：])\s*", r"\1", line)
            for chunk in re.split(r"[,，、;；\s]+", line):
                chunk = chunk.strip()
                if chunk:
                    entries.append(chunk)
        return entries

    def special_excludes(self):
        """特殊排除表：{boss名: 属性集合}。"""
        raw = str(self.config.get(CONF_EXCLUDES, EXCLUDES_DEFAULT) or "")
        table = {}
        for line in self._split_entries(raw):
            for sep in ("=", "＝", ":", "："):
                if sep in line:
                    name, combo_text = line.split(sep, 1)
                    combo = self.parse_combo(combo_text)
                    if name.strip() and combo:
                        table[name.strip()] = combo
                    break
        return table

    def excluded_combo(self, name, preset, alt=None):
        """名字 + 这个组合同时命中特殊排除表才算排除（preset 是本场要用的属性集合）。

        alt 是这一关的「另一种写法」：两属性含暗的关卡，排除表里写「纯暗」或写「水暗」
        都不该漏，否则会出现「明明排除了还是去打」。
        """
        if not name or not preset:
            return False
        wanted = {frozenset(preset)}
        if alt:
            wanted.add(frozenset(alt))
        for skip_name, skip_combo in self.special_excludes().items():
            if not skip_name:
                continue
            if (name == skip_name or skip_name in name or name in skip_name) and skip_combo in wanted:
                return True
        return False
        combo = frozenset(preset)
        for skip_name, skip_combo in self.special_excludes().items():
            if not skip_name:
                continue
            if (name == skip_name or skip_name in name or name in skip_name) and skip_combo == combo:
                return True
        return False

    def is_excluded(self, name, attrs):
        """兼容旧调用：按读到的属性集合判断。"""
        return self.excluded_combo(name, attrs)

    def is_skipped_name(self, name):
        if not name:
            return False
        for skip in self.skip_names():
            if skip and (skip == name or skip in name or name in skip):
                return True
        return False

    # ---------------- 挑 boss ----------------

    def double_attack_on(self):
        """「2.5倍强攻」是否已勾上：菱形里出现红色对勾就是开着。

        实测（1414x794 真帧）：关着时该片红像素占比 0.0000，开着时 0.0391，
        所以用「红勾占比」判，不用 OCR。
        """
        frame = self.grab()
        if frame is None:
            return None
        height, width = frame.shape[:2]
        x0, y0 = int(DOUBLE_AREA[0] * width), int(DOUBLE_AREA[1] * height)
        x1, y1 = int(DOUBLE_AREA[2] * width), int(DOUBLE_AREA[3] * height)
        patch = frame[y0:y1, x0:x1]
        if getattr(patch, "size", 0) == 0:
            return None
        blue = patch[:, :, 0].astype(int)
        green = patch[:, :, 1].astype(int)
        red = patch[:, :, 2].astype(int)
        hits = int(((red > 120) & (red - np.maximum(green, blue) > 60)).sum())
        return hits / float(patch.shape[0] * patch.shape[1]) >= DOUBLE_RED_RATIO

    def ensure_double_attack(self):
        """「2.5倍强攻」是全局开关：本次执行只查一次，失败也不打断战斗，只告警。"""
        if getattr(self, "_double_checked", False):
            return True
        self._double_checked = True
        if not self.config.get(CONF_DOUBLE, True):
            self.log_info("「2.5倍强攻」配置里是关的，跳过检查")
            return False
        state = self.double_attack_on()
        if state is None:
            self.log_warning("读不到屏幕，跳过「2.5倍强攻」检查")
            return False
        if state:
            self.log_info("「2.5倍强攻」已经是开启状态")
            return True
        for index in range(1, DOUBLE_TOGGLE_TRIES + 1):
            self.click_rel(DOUBLE_POINT[0], DOUBLE_POINT[1], after_sleep=0, name="2.5倍强攻")
            state = self.double_attack_on()
            if state:
                self.log_info(f"「2.5倍强攻」已点开（第 {index} 下，菱形里出现红色对勾）")
                return True
            self.log_info(f"点了第 {index} 下「2.5倍强攻」，菱形里还没看到对勾")
        self.log_warning("「2.5倍强攻」点不开（菱形里一直没对勾），这次照常打，只是没有加成")
        return False

    # ---------------- 协战页「世界发现」：不滚轮，按积分条 + 头像直接判读 ----------------

    def avatars_path(self):
        """头像库与任务配置同目录（跟着账号走）；库本身所有账号共用同一份。"""
        return os.path.join(os.path.dirname(self.config_path()), AVATARS_FILE)

    def load_avatars(self):
        path = self.avatars_path()
        try:
            if not os.path.exists(path):
                return {}
            with open(path, "r", encoding="utf-8-sig") as fp:
                data = json.load(fp) or {}
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_info(f"读头像库失败（{error}），本次按「都不认识」处理")
            return {}
        bosses = data.get("bosses") if isinstance(data, dict) else None
        return bosses if isinstance(bosses, dict) else {}

    def save_avatars(self, bosses):
        path = self.avatars_path()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fp:
                json.dump({"version": 1, "bosses": bosses}, fp, ensure_ascii=False)
            os.replace(tmp, path)
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_info(f"写头像库失败（{error}），这次只记在内存")

    @staticmethod
    def _avatar_patch(frame, cy_rel):
        """按「相对屏幕高的中心 cy_rel」裁这一行的头像，返回 32x32 灰度指纹。"""
        height, width = frame.shape[:2]
        x0 = int(AVATAR_BOX_X[0] * width)
        x1 = max(x0 + 1, int(AVATAR_BOX_X[1] * width))
        half = AVATAR_BOX_H * height / 2.0
        cy = float(cy_rel) * height
        y0 = max(0, int(round(cy - half)))
        y1 = min(height, int(round(cy + half)))
        patch = frame[y0:y1, x0:x1]
        if patch.size == 0:
            return None
        gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
        gray = cv2.GaussianBlur(gray, (3, 3), 0)   # 先糊一下：OCR 框抖 1-2 px 时同只 boss 仍能对上
        small = cv2.resize(gray, (AVATAR_FP_SIZE, AVATAR_FP_SIZE),
                           interpolation=cv2.INTER_AREA)
        return [int(value) for value in small.reshape(-1)]

    def avatar_fp(self, frame, row_y):
        """裁这一行的头像（以行中心对称，70 px 高），缩成 32x32 灰度指纹。

        行位是「标题 + 固定行距」推算出来的，列表滚动很少正好整行对齐，
        所以按推算中心裁常常切到行与行之间的黑缝（实测纳伽兰/玄骐/闪萝就这样进了库）。
        这里在推算中心上下按 ``AVATAR_CY_SHIFTS`` 依次试，返回第一个不裁偏的窗口；
        都不行就用最接近推算位置的那张。偏移是确定的顺序，同一行两次裁出来结果一致。
        """
        if frame is None:
            return None
        base = float(row_y) + AVATAR_ROW_DY
        fallback = None
        for shift in AVATAR_CY_SHIFTS:
            fp = self._avatar_patch(frame, base + shift)
            if fp is None:
                continue
            if fallback is None:
                fallback = fp
            if not self.avatar_fp_broken(fp):
                return fp
        return fallback
    @staticmethod
    def fp_diff(left, right):
        """两张头像指纹的平均绝对差；缺失或长度不符按「完全不像」处理。"""
        if not left or not right or len(left) != len(right):
            return 999.0
        return sum(abs(a - b) for a, b in zip(left, right)) / float(len(left))

    def avatar_name(self, fp, bosses=None):
        """按头像指纹查名字，返回 (名字 or None, 最小差)。

        两条判据缺一不可：最近邻要够近（``AVATAR_FP_MATCH``），
        最近与次近还要差得够开（``AVATAR_FP_MARGIN``）。
        只比最近邻时，库里两条都像就会随便挑一个——实测把海因里希认成玄骊、
        把另一只也认成什炎，都是这么来的。分不清时返回 None，交给详情名字纠正。
        """
        if not fp:
            return None, 999.0
        table = self.load_avatars() if bosses is None else bosses
        scored = []
        for name, item in table.items():
            ref = item.get("fp") if isinstance(item, dict) else None
            scored.append((self.fp_diff(fp, ref), name))
        scored.sort(key=lambda pair: pair[0])
        if not scored:
            return None, 999.0
        close = [(diff, name) for diff, name in scored if diff <= AVATAR_FP_MATCH]
        if not close:
            return None, scored[0][0]
        best_diff, best = close[0]
        for diff, _name in close[1:]:
            if diff - best_diff < AVATAR_FP_MARGIN:
                return None, best_diff
        return best, best_diff

    @staticmethod
    def name_looks_broken(name):
        """这个名字像不像 OCR 乱码：同一个字反复出现把整串占满。

        实测「闪萝」被读成「女女女女女」、又被读成「女女女女」。
        这种名字一旦进了头像库，之后头像永远认出这个假名，和详情里的真名对不上，
        这一行就会被反复判成「点空白」跳过。宁可这一轮不入库，也不留脏数据。
        """
        text = (name or "").strip()
        if len(text) < 4:
            return False
        counted = {}
        for ch in text:
            counted[ch] = counted.get(ch, 0) + 1
        return max(counted.values()) >= max(3, len(text) - 1)

    @staticmethod
    def avatar_fp_broken(fp):
        """这一帧的头像是不是裁偏了（裁到行与行之间的黑缝）。

        真实头像在 32×32 里上下四条带的亮度是平滑的，相邻带比在 0.7–1.3；
        裁偏时中间某条带会骤暗——实测纳伽兰 0.37、玄骐 0.43、闪萝 0.15，
        而库里 12 条正常指纹最低也有 0.62。命中就拒绝入库：
        宁可这一帧不用，也别拿裁偏的图把原来那条好指纹覆盖掉。
        """
        if not fp or len(fp) != AVATAR_FP_SIZE * AVATAR_FP_SIZE:
            return False
        step = AVATAR_FP_SIZE // 4 * AVATAR_FP_SIZE
        bands = []
        for index in range(4):
            chunk = fp[index * step:(index + 1) * step]
            bands.append(sum(chunk) / float(len(chunk)))
        edges = max(bands[0], bands[3])
        middle = min(bands[1], bands[2])
        return edges > 0 and middle < edges * AVATAR_FP_BAND_RATIO

    def learn_avatar(self, fp, name):
        """把「头像 → 名字」记进库；同一只重复学到相同指纹就不落盘。

        默认**不写盘**：头像库已由人工按用户截图逐图裁好（橙条锚定、新框），
        软件自己采集会攒出裁偏帧、把库弄脏。要恢复旧行为把 AVATAR_AUTO_LEARN 改回 True。
        """
        if not AVATAR_AUTO_LEARN:
            return
        name = (name or "").strip()
        if not fp or not name:
            return
        if self.name_looks_broken(name):
            self.log_info(f"名字「{name}」看着是 OCR 乱码，不往头像库里记")
            return
        if self.avatar_fp_broken(fp):
            self.log_info(f"头像「{name}」这一帧裁偏了（中间带比两端暗过 {AVATAR_FP_BAND_RATIO:.0%}），"
                          f"不覆盖库里那条")
            return
        bosses = self.load_avatars()
        near = []
        for other, item in bosses.items():
            if other == name:
                continue
            ref = item.get("fp") if isinstance(item, dict) else None
            diff = self.fp_diff(fp, ref)
            if diff < AVATAR_FP_MATCH:
                near.append((diff, other))
        if near:
            diff, other = min(near)
            self.log_warning(
                "头像入库「{}」跟库里「{}」太像（差 {:.1f}），"
                "可能是同一只被读成两个名字，先不入库".format(name, other, diff))
            return
        old = bosses.get(name)
        if isinstance(old, dict) and self.fp_diff(fp, old.get("fp")) <= 2.0:
            return
        bosses[name] = {"fp": fp, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        self.save_avatars(bosses)
        self.log_info(f"头像入库：「{name}」（库内共 {len(bosses)} 只）")

    def bar_rows(self, frame=None):
        """扫左列，按「积分条轨道」定位每一行，返回 [{y, ratio}]（从上到下）。

        判据是轨道那条暗灰色横线（灰阶 38–78、几乎无饱和）：不管这一行剩多少积分，轨道都在，
        所以能稳定数出「这屏有几只 boss」。填了橙色的那一段单独量长度，就是剩余积分占比；
        一点橙色都没有的空轨，占比就是 0。行与行之间的空隙没有轨道，自然不算一行。
        """
        frame = self.grab() if frame is None else frame
        if frame is None:
            return []
        height, width = frame.shape[:2]
        if not height or not width:
            return []
        x0 = int(LIST_BAR_X0 * width)
        track = max(1, int(LIST_BAR_TRACK_W * width))
        x1 = min(width, x0 + track)
        if x1 - x0 < 8:
            return []
        r_min, rb_min, g_min = LIST_BAR_WARM

        def grey_ratio(line):
            red = line[:, 2].astype("int16")
            green = line[:, 1].astype("int16")
            blue = line[:, 0].astype("int16")
            top = np.maximum(np.maximum(red, green), blue)
            low = np.minimum(np.minimum(red, green), blue)
            return float(((top >= 38) & (top <= 78) & ((top - low) <= 14)).mean())

        def fill_right(line):
            """左端起橙色填充的右端坐标（px）。不从最左端开始的一律不算。"""
            red = line[:, 2].astype("int16")
            green = line[:, 1].astype("int16")
            blue = line[:, 0].astype("int16")
            orange = (red > r_min) & ((red - blue) > rb_min) & (green > g_min)
            idx = np.flatnonzero(orange)
            if idx.size == 0 or int(idx[0]) > 3:
                return 0
            breaks = np.flatnonzero(np.diff(idx) > 2)
            return int(np.split(idx, breaks + 1)[0][-1]) + 1

        def bar_at(line):
            """这一行是不是积分条：是则返回填充比例（0..1），不是则 None。

            真条有两个特征之一：①左端起有一段橙色，且橙色右边紧接着灰轨；
            ②整条都是灰（空轨，或橙段之外全是灰）。选中卡片底部的红色渐变虽然够暖，
            但右边既不是灰轨、也不够满条，两个条件都不满足，因此不会被当成一行。
            """
            filled = fill_right(line)
            if filled >= LIST_BAR_MIN_PX:
                if filled >= track * 0.85:          # 几乎满条，右端没有灰轨也正常
                    return 1.0
                if grey_ratio(line[filled:]) >= 0.5:
                    return min(1.0, filled / float(track))
                return None
            if grey_ratio(line) >= 0.90:
                return 0.0
            return None

        hits = []
        for y in range(int(0.12 * height), int(0.92 * height)):
            if bar_at(frame[y, x0:x1]) is not None:
                hits.append(y)
        bands, band = [], []
        for y in hits:
            if band and y - band[-1] <= 2:
                band.append(y)
            else:
                if band:
                    bands.append(band)
                band = [y]
        if band:
            bands.append(band)
        rows = []
        for band in bands:
            if len(band) > 8:           # 太厚的一定是别的东西（整块暗色区域），不是轨道
                continue
            mid = band[len(band) // 2]
            line = frame[mid, x0:x1]
            ratio = bar_at(line)
            rows.append({"y": (mid + 0.5) / float(height), "ratio": 0.0 if ratio is None else ratio})
        rows.sort(key=lambda item: item["y"])
        return rows[:5]

    def list_rows_seen(self):
        """这一屏能读到几行 boss（按「协战人数」的出现次数数，每行一次）。"""
        try:
            texts = self.screen_texts()
        except TaskDisabledException:
            raise
        except Exception:
            return 0
        return sum(1 for text in texts
                   if any(word in str(text) for word in LIST_TEXT_ROWS))

    def list_open(self):
        """列表是不是已经展开到顶：左侧还挂着「自身发现」就是没有。

        展开到位时上面「自身发现 / 好友发现」两块会被顶掉，只剩「世界发现」+ 5 行；
        它们还在（不管是 2 行还是更少），就说明列表被压在下面，必须先点标题。
        """
        pos = self.world_head_pos(refresh=True)
        if getattr(self, "_collapsed", False):
            return False
        if pos is not None:
            return pos[1] <= LIST_OPEN_HEAD_Y
        return self.list_rows_seen() >= 3
    def world_head_pos(self, refresh=False):
        """「世界发现」标题的 (x, y)（相对坐标）；读不到返回 None。

        只读一次并缓存：列表展开后标题位置就固定了，不必每次点都重新 OCR。
        返回 None 的几种情况（列表收起、被遮挡）由调用方决定兜底坐标。
        """
        if not refresh and getattr(self, "_head_pos", None) is not None:
            return self._head_pos
        frame = self.grab()
        pos = None
        collapsed = False
        if frame is not None:
            try:
                height, width = frame.shape[:2]
                # 零漏验证：两个样本 101 帧里全帧能读到「世界发现」29 帧、「自身发现」5 帧，
                # 裁到 LIST_HEAD_AREA（外扩 3%）后 34/34 全部仍能读到（足迹 x 0.060–0.069、
                # y 0.165–0.606）。裁图后单次读屏 ~0.8 s → ~0.1 s。
                for box in self.read_boxes(frame=frame, area=LIST_HEAD_AREA,
                                           crop=True, name="找「世界发现」"):
                    label = str(getattr(box, "name", "") or "")
                    if "自身发现" in label:
                        collapsed = True      # 这两个分组还在，说明列表没被顶上去
                    if "世界发现" not in label:
                        continue
                    cand = ((box.x + box.width / 2.0) / float(width),
                            (box.y + box.height / 2.0) / float(height))
                    if pos is None or cand[1] < pos[1]:
                        pos = cand        # 有多个候选时取最靠上的那个
            except TaskDisabledException:
                raise
            except Exception as error:
                self.log_warning("找「世界发现」标题失败：{}".format(error))
        self._head_pos = pos
        self._collapsed = collapsed
        return pos

    def click_world_head(self):
        """点「世界发现」标题：按 OCR 读到的框中心点，读不到才用旧坐标兜底。

        标题会随上面「自身发现 / 好友发现」两个分组的高度上下漂（实测 0.163 ↔ 0.619），
        写死坐标必然点到空白——这就是之前「点了没反应」的原因。
        """
        pos = self.world_head_pos()      # list_open 刚读过，直接用缓存，不再白读一屏
        if pos is not None:
            cx, cy = pos
            self.log_info("「世界发现」标题在 {:.3f},{:.3f}，点它".format(cx, cy))
            # 后台消息点在这类可展开容器上会被吞（日志实测：点击、补按、Esc 全没反应，
            # 最后靠真鼠标才生效，白花三四秒），所以和列表行一样直接走前台真鼠标。
            return self.tap_quick(cx, cy, after_sleep=CLICK_ROW_SETTLE, name="展开「世界发现」")
        self.log_warning("没读到「世界发现」标题，用旧坐标 {:.3f},{:.3f} 兜底".format(*LIST_HEAD_POINT))
        return self.click_row(LIST_HEAD_POINT[0], LIST_HEAD_POINT[1], name="展开「世界发现」")
    def open_world_list(self, time_out=4.0):
        """点「世界发现」标题把列表顶到上半屏；已经贴顶就不点（再点会收起来）。

        点过「挑战」之后不管怎么回来，列表都是收起的，所以每一轮选 boss 都先经过这里。
        """
        if self.list_open():
            return True
        self.click_world_head()
        deadline = time.time() + time_out
        while time.time() < deadline:
            if self.stop_requested():
                return False
            pos = self.world_head_pos(refresh=True)
            if not getattr(self, "_collapsed", False) and pos is not None and pos[1] <= LIST_OPEN_HEAD_Y:
                return True
            self.sleep(0.25)
        self.log_warning("点了「世界发现」标题还是没顶到上半屏，照样按当前标题位置试")
        return False
    def list_row_spots(self, frame=None, head_y=None):
        """这一屏的点击位：标题下方固定偏移起、按固定行距排，超出屏幕的丢掉。

        不为每一行做 OCR——行距是死的，标题定位一次就够。两套几何按标题高度自动选：
        贴顶（标题 ~0.17，5 行，偏移 0.079 / 行距 0.124）、被挤下来（标题 ~0.62，2 行，
        偏移 0.072 / 行距 0.121）。
        """
        if head_y is None:
            pos = getattr(self, "_head_pos", None) or self.world_head_pos()
            head_y = pos[1] if pos else None
        if head_y is None:
            head_y = LIST_HEAD_POINT[1]
            self.log_warning("没读到标题，按旧坐标 {:.3f} 推算行位".format(head_y))
        if head_y <= LIST_OPEN_HEAD_Y:
            offset, step = LIST_ROW_OFFSET_TOP, LIST_ROW_STEP_TOP
        else:
            offset, step = LIST_ROW_OFFSET_LOW, LIST_ROW_STEP_LOW
        spots = []
        for index in range(LIST_ROW_MAX):
            y = head_y + offset + index * step
            if y > LIST_ROW_MAX_Y:
                break
            spots.append((round(y, 4), round(y, 4)))
        if not spots:
            return [(y, y + LIST_POINT_DY) for y in LIST_POINT_YS]
        self.log_info("行位按标题 {:.3f} 推算 {} 行：{}".format(
            head_y, len(spots), " / ".join("{:.3f}".format(y) for y, _ in spots)))
        return spots
    def scan_list(self):
        """判读这一屏的每一行（不点击）：头像指纹、已入库的名字、积分占比。

        行的位置来自 ``list_row_spots``（OCR 定位，布局变了也跟得上），不再写死。
        """
        frame = self.grab()
        if frame is None:
            return []
        bosses = self.load_avatars()
        bars = self.bar_rows(frame) or []
        rows = []
        for index, (click_y, bar_y) in enumerate(self.list_row_spots(frame)):
            fp = self.avatar_fp(frame, bar_y)
            name, diff = self.avatar_name(fp, bosses)
            ratio, nearest = None, None
            for bar in bars:
                gap = abs(bar["y"] - click_y)
                if nearest is None or gap < nearest:
                    nearest, ratio = gap, bar["ratio"]
            if nearest is None or nearest > 0.06:
                ratio = None                    # 这一行没读到积分条，别拿别行的比例顶替
            rows.append({
                "idx": index,
                "y": click_y,
                "click_y": click_y,
                "ratio": ratio,
                "fp": fp,
                "name": name,
                "diff": diff,
            })
        known = sum(1 for row in rows if row["name"])
        self.log_info("列表判读 {} 行：{}｜头像库命中 {}/{}".format(
            len(rows),
            "；".join("{}%{}".format(
                "--" if row["ratio"] is None else "{:.0f}".format(row["ratio"] * 100.0),
                ("/" + row["name"] + "({:.1f})".format(row["diff"])) if row["name"] else "/?")
                for row in rows),
            known, len(rows)))
        return rows
    def priority_names(self):
        """「优先打的boss」：名字列表，按配置文件里写的先后排。"""
        raw = str(self.config.get(CONF_PRIORITY, PRIORITY_DEFAULT) or "")
        return [text for text in self._split_entries(raw) if text]

    def priority_rank(self, name):
        """这个名字在「优先打的boss」里的位置（0 开始）；不在表里返回 None。"""
        name = (name or "").strip()
        if not name:
            return None
        for index, item in enumerate(self.priority_names()):
            if self.boss_name_gap(name, item) <= 1:
                return index
        return None

    def sort_by_priority(self, rows):
        """把「优先打的boss」挪到最前面。只改顺序，不改打不打的判定。"""
        if not self.priority_names():
            return rows
        ranked, others = [], []
        for row in rows:
            rank = self.priority_rank(row.get("name"))
            if rank is None:
                others.append(row)
            else:
                ranked.append((rank, row))
        if not ranked:
            return rows
        ranked.sort(key=lambda item: item[0])
        for rank, row in ranked:
            self.log_info("第 {} 行「{}」命中「优先打的boss」（第 {} 位），先点它".format(
                row["idx"] + 1, row.get("name") or "", rank + 1))
        return [row for _, row in ranked] + others

    def force_specs(self):
        """「特殊指定」：{boss名: [属性集合, ...]}；空列表 = 这只不管什么组合都打。"""
        raw = str(self.config.get(CONF_FORCE, FORCE_DEFAULT) or "")
        table = {}
        for text in self._split_entries(raw):
            name, combo_text = text, ""
            for sep in ("=", "＝", ":", "："):
                if sep in text:
                    name, combo_text = text.split(sep, 1)
                    break
            name = name.strip()
            if not name:
                continue
            combo = self.parse_combo(combo_text)
            entry = table.setdefault(name, [])
            if combo:
                entry.append(combo)
        return table

    def _force_key(self, name, table):
        if name in table:
            return name
        for key in table:
            if self.boss_name_gap(name, key) <= 1:
                return key
        return None

    def force_hit(self, name, preset=None):
        """名字（允许差一个字）命中「特殊指定」即必打；带组合的还要求组合对上。"""
        name = (name or "").strip()
        if not name:
            return False
        table = self.force_specs()
        if not table:
            return False
        key = self._force_key(name, table)
        if key is None:
            return False
        combos = table[key]
        if not combos:
            return True
        if not preset:
            return False
        return frozenset(preset) in combos

    def row_worth_trying(self, row, min_ratio):
        """光看列表就能判掉的行：命中特殊指定必试，其余按排除名单 / 本轮判死 / 积分下限筛。"""
        name = (row.get("name") or "").strip()
        # 这里只看名字：带组合的条目要等点开读到相性才知道对不对得上，
        # 但「名字命中就一定要点开看一眼」——名单与积分门槛都不该拦在它前面。
        if name and self._force_key(name, self.force_specs()) is not None:
            self.log_info(f"第 {row['idx'] + 1} 行「{name}」命中「特殊指定」，优先打（组合点开再确认）")
            return True
        if name:
            if self.is_skipped_name(name):
                self.log_info(f"第 {row['idx'] + 1} 行「{name}」在「不打的boss名单」里，跳过")
                return False
            for dead in self._dead_bosses:
                if self.boss_name_gap(name, (dead.get("name") or "").strip()) <= 1:
                    self.log_info(f"第 {row['idx'] + 1} 行「{name}」本轮已经判死过"
                                  f"（{dead.get('why') or '挑战失败'}），跳过")
                    return False
        ratio = row.get("ratio")
        if min_ratio > 0 and ratio is not None and ratio * 100.0 < min_ratio:
            self.log_info("第 {} 行{}积分条只剩 {:.0f}%（< {:.0f}%），跳过".format(
                row["idx"] + 1, "「{}」".format(name) if name else "",
                ratio * 100.0, min_ratio))
            return False
        return True

    def try_row(self, row, min_remain):
        """点开这一行 → 读详情 → 顺手把头像入库 → 按 judge 判要不要打。"""
        label = f"列表第 {row['idx'] + 1} 行"
        self._row_had_boss = False
        self.click_row(LIST_CLICK_X, row["click_y"], name=label)
        info = self.read_boss_for_row(row)
        boss = (info.get("name") or "").strip()
        if not boss:
            self.log_warning(f"{label}点开后右侧没有 boss 信息（点到空白了），跳过")
            return None
        self._row_had_boss = True
        expect = (row.get("name") or "").strip()
        if expect and self.boss_name_gap(boss, expect) > 1:
            # 读到「上一只」说明详情还没刷新，跳过；读到第三只说明详情已经刷新，
            # 是头像认错了——以详情为准，否则这一行会一直被跳过（海因里希被认成玄骊）。
            last = getattr(self, "_last_reading", None)
            last_name = (last[0] if last else "") or ""
            if last_name and self.boss_name_gap(boss, last_name) <= 1:
                self.log_warning(f"{label}点开后读到「{boss}」，跟头像认的「{expect}」对不上，"
                                 f"而且正是上一次点开的「{last_name}」（详情还没刷新），先跳过这一行")
                return None
            self.log_warning(f"{label}点开后读到「{boss}」，跟头像认的「{expect}」对不上，"
                             f"但「{boss}」不是上一次点开的那一只（详情已刷新，头像认错了），"
                             f"以详情为准，顺手把这一行的头像改成「{boss}」")
            expect = boss
            row = dict(row, name=boss)
        if row.get("fp"):
            self.learn_avatar(row["fp"], boss)
        self._last_reading = (boss, info.get("remain"))
        dead = self.boss_is_dead(info)
        if dead is not None:
            self.log_info(f"{label}是「{boss}」——本轮已经判死过"
                          f"（{dead.get('why') or '挑战失败'}），跳过")
            return None
        ok, chars, reason = self.judge(info, min_remain, ratio=row.get("ratio"))
        self.log_info("检查 {}：{}｜积分条 {} → {}".format(
            label, info,
            "--" if row.get("ratio") is None else "{:.0f}%".format(row["ratio"] * 100.0),
            "可用" if ok else reason))
        if not ok:
            return None
        self.current_boss = boss
        self.current_boss_attrs = frozenset(info.get("attrs") or ())
        self.current_boss_remain = info.get("remain")
        self.ensure_double_attack()
        return chars

    def pick_boss(self):
        """展开「世界发现」→ 按 5 个固定点位从上到下点一遍，再从下到上点一遍。

        行位是固定的，点开一行右侧没有 boss 信息就说明点到空白了，跳过继续点下一行；
        不靠颜色找行，也不滚轮。走两遍是为了自愈：第一遍如果因为列表其实收着而全部点空，
        第二遍开头会再点一次「世界发现」，把展开/收起的状态翻过来。

        两遍都点遍、确实没有能打的（全在名单里／积分不够／都被打掉了）时**不放弃**：
        协战列表会随别人打掉和新刷出而变，等 ``NO_BOSS_POLL`` 秒再扫一遍，
        直到 ``NO_BOSS_WAIT`` 用完才抛 ``CannotFindException`` 交给上层记一次 miss。
        """
        min_ratio = float(self.config.get(CONF_MIN_RATIO, MIN_RATIO_DEFAULT) or 0)
        min_remain = int(self.config.get(CONF_MIN_REMAIN, 0) or 0)
        deadline = time.time() + NO_BOSS_WAIT
        flip = 1            # 翻页方向：1 往后（看下面），-1 往前；两向都翻不动才认「到底了」
        drag_broken = 0     # 连续几次拖不动（取不到画面/注入失败）；两次就彻底放弃翻页，只等新 boss
        stuck = 0           # 连续几次拖了但列表没变（两个方向都不动 = 列表不足一屏）
        while True:
            tried = set()       # 每一轮重扫，行号对应的 boss 可能已经换了
            for direction in (1, -1):
                self.open_world_list()
                rows = self.scan_list()
                if direction > 0 and rows:
                    rows = self.sort_by_priority(rows)   # 优先打的排前面（只改顺序）
                order = rows if direction > 0 else list(reversed(rows))
                for row in order:
                    if self.stop_requested():
                        raise TaskDisabledException("用户已停止")
                    if row["idx"] in tried:
                        continue
                    if not self.row_worth_trying(row, min_ratio):
                        continue
                    chars = self.try_row(row, min_remain)
                    if chars:
                        return chars
                    if getattr(self, "_row_had_boss", False):
                        tried.add(row["idx"])   # 这一行确实点到了 boss，第二遍不用再点
            left = deadline - time.time()
            if left <= 0:
                raise CannotFindException(
                    f"等了 {NO_BOSS_WAIT:.0f} 秒也没有能打的 boss（这一屏 5 个位置都点遍了），本场放弃")
            # 这一屏 5 个点位都点遍了：**每次只翻一屏，方向交替** —— 这一轮往下、下一轮往上，
            # 就这么来回（用户口径：「向下滑一次，就向上滑一次，以此循环」）。
            # 不再一轮里连拖两下：那会让列表跳过一整屏，正好把中间那屏能打的 boss 漏掉。
            sig = self.rows_signature(rows)
            if drag_broken < 2:
                if not self.list_open():
                    self.open_world_list()
                if not self.wheel_boss_list(flip, why="这一屏都点遍了"):
                    drag_broken += 1
                    flip = -flip
                    if drag_broken >= 2:
                        self.log_warning("拖动 boss 列表连续两次没成功（取不到画面或注入失败），"
                                         "这次不再翻页，只等新 boss 刷出来")
                    continue
                drag_broken = 0
                again = self.scan_list()
                moved = self.rows_signature(again) != sig
                flip = -flip          # 翻不翻得动都换向：这次往下，下次就往上
                if moved:
                    stuck = 0
                    self.log_info(f"翻了一屏，列表变了（{len(again)} 行），接着扫")
                    continue
                stuck += 1
                if stuck < 2:
                    self.log_info("这一下没翻动（到顶/到底/列表不足一屏），反向再试")
                    continue
                stuck = 0
            wait = min(NO_BOSS_POLL, max(1.0, left))
            self.log_info(f"这一屏没有能打的 boss，等 {wait:.0f} 秒再看"
                          f"（新 boss 会刷出来｜还剩 {left:.0f} 秒）")
            self.sleep(wait)
            flip = -flip
            stuck = 0


    def wait_list_ready(self, time_out=8.0):
        """【旧流程，新流程已不再调用】等 boss 列表真的出来再点。

        刚进协战页、或战斗结束回到这里时，左侧列表是逐个刷出来的：这时候点下去
        只会激活列表、右侧没有详情，用户看到的就是「第一次点选不中」。
        """
        if self.wait_until(lambda: self.has_text("协战人数", area=(0.0851, 0.1986, 0.1885, 0.5124), crop=True), time_out=time_out):
            return True
        self.log_warning(f"等了 {time_out:.0f} 秒还没看到 boss 列表，照样往下点（点不中会补点）")
        return False

    def check_point(self, min_remain):
        """【旧流程，新流程已不再调用】点固定落点选中一个 boss，再按右侧详情判要不要打。

        选中回执是右侧详情出现名字；没出现就同一个点再点一下（第一下常常只是激活列表）。
        """
        before = getattr(self, "_last_reading", None)
        info = {"name": "", "remain": None, "total": None, "attrs": []}
        taps = 0
        for index in range(1, BOSS_POINT_TAPS + 1):
            name = "列表固定落点" if index == 1 else f"列表固定落点(同点第 {index} 下)"
            self.click_row(BOSS_POINT[0], BOSS_POINT[1], name=name)
            taps = index
            info = self.read_boss_settled()
            if (info.get("name") or "").strip():
                break
        boss = (info.get("name") or "").strip()
        if not boss:
            self.log_warning(f"固定落点连点 {taps} 下都没打开 boss 详情"
                             f"（({BOSS_POINT[0]:.3f}, {BOSS_POINT[1]:.3f})），这一格跳过")
            return None
        if taps > 1:
            self.log_info(f"这一格点了 {taps} 下才选中「{boss}」（刚进页面或战斗回来，头一两下会被吞）")
        self._last_reading = (boss, info.get("remain"))
        dead = self.boss_is_dead(info)
        if dead is not None:
            self.log_info(f"这一格是「{boss}」——本轮已经判死过"
                          f"（{dead.get('why') or '挑战失败'}，{dead.get('at', '')}），跳过换下一个")
            return None
        if self.same_boss(info, before):
            self.log_info(f"这一格还是「{boss}」，往返重复经过，跳过不重复判")
            return None
        ok, chars, reason = self.judge(info, min_remain)
        self.log_info(f"检查 boss：{info} → {'可用' if ok else reason}")
        if ok:
            self.current_boss = boss
            self.current_boss_attrs = frozenset(info.get("attrs") or ())
            self.current_boss_remain = info.get("remain")
            # 选中 boss、右下「挑战」出现之后才能真正点到「2.5倍强攻」
            self.ensure_double_attack()
            return chars
        return None

    def scan_rows(self, checked, limit, min_remain):
        """扫当前这一屏的每一行；返回 (命中的属性集合 or None, 已检查数)。"""
        for row in self.list_rows():
            if checked >= limit or self.stop_requested():
                return None, checked
            chars, checked = self.check_row(row, checked, min_remain)
            if chars:
                return chars, checked
        return None, checked

    def tap_quick(self, rel_x, rel_y, after_sleep=0.0, name=""):
        """真鼠标直接点，跳过「送游戏点击 → 补按 → Esc」那条阶梯。

        日志实测：这条阶梯在超异象狂潮页面上**每次**都走满——「送给游戏的点击、补按和
        Esc 都没反应，改用真鼠标点一下」，单次白花 1.2–1.5 秒。一轮选 boss 要点 5 行，
        光这一项就是 6～7 秒。这里先确保游戏在前台，再用 pynput 直接按（与拖拽同一输入族），
        取不到画面或 pynput 不可用时 ``tap_hard`` 会如实退回 ``tap_real``。
        """
        self.ensure_foreground()
        return self.tap_hard(rel_x, rel_y, after_sleep=after_sleep, name=name)

    def click_row(self, rel_x, rel_y, name="列表某一行"):
        """选中一行：走前台真鼠标点击。

        行列表和挑战页的卡片是同一类可滚容器，后台消息点上去会被吞，
        表现就是「点了没换 boss」。这里直接用真鼠标，不再先送一遍注定失败的点击。
        """
        self.tap_quick(rel_x, rel_y, after_sleep=CLICK_ROW_SETTLE, name=name)

    def read_boss_settled(self):
        """读右侧 boss 详情；名字没读到就再等一下读一次。"""
        info = self.read_boss()
        if not (info.get("name") or "").strip() or self.name_looks_broken(info.get("name")):
            self.sleep(BOSS_REREAD_DELAY)
            info = self.read_boss()
        return info

    def read_boss_for_row(self, row, tries=3):
        """点开某一行之后读详情，并用「头像认出的名字」核对，防止读到上一只。

        右侧详情有刷新延迟（点完 0.35 秒内常常还是上一次那只）。头像指纹是稳定的，
        所以拿列表上头像认出的名字当基准：名字对不上，就按「详情还没刷新」再等一帧重读。

        头像还没入库（没有基准）时不能只凭「读到名字」就算这一行有 boss——点到空白
        右侧照样挂着上一只的详情。这时候改成比对点击前的名字：一直没变就判点空。
        """
        expect = (row.get("name") or "").strip()
        if expect and self.name_looks_broken(expect):
            # 库里可能已经存了「女女女女女」这种假名（旧版本学进去的），不能再拿它当基准，
            # 否则这一行永远「对不上」、永远跳过。
            self.log_info(f"头像库认出的「{expect}」是乱码名，这次不拿它当基准")
            expect = ""
        last = getattr(self, "_last_reading", None) or ("", None)
        # 判「有没有换了一只」不能只看名字：同一屏里常有两只同名 boss（实测第 2、3 行
        # 都是「莉拉姆」），只看名字会把真 boss 判成「还是上一只 → 点到空白」，
        # 白白重读三次、还把唯一能打的那只跳过。名字 + 剩余分数一起比才分得开。
        before = ((last[0] or "").strip(), last[1] if len(last) > 1 else None)
        info = {}
        same_seen = 0
        for _attempt in range(tries):
            info = self.read_boss(reread_name=not expect)
            boss = (info.get("name") or "").strip()
            if not boss and expect and self.boss_reading_seen(info):
                # 头像已经认出这一行是谁，右侧那串艺术字就不必强求了：
                # 相性/分数读到了，说明详情确实切到了这一只，名字用列表上的。
                # 真机案例：什炎那行三次读都只有相性没有名字，被当成「点到空白」整行丢掉。
                info["name"] = expect
                info["name_from_row"] = True
                self.log_info(f"详情名字没读到，用头像认出的「{expect}」（相性 {info.get('attrs') or ('单属性' if info.get('single') else '无')}）")
                return info
            if not boss:
                self.sleep(BOSS_REREAD_DELAY)
                continue
            if expect and self.boss_name_gap(boss, expect) <= 1:
                return info
            now = (boss, info.get("remain"))
            if not expect and now != before:
                return info                 # 没基准时说得出「换了一只」才算数
            if not expect and now == before:
                # 连着两次都还是点击前那一只：这一行就是空的。
                # 原来要读满三次（约 3 秒），点空一次就白等两秒。
                same_seen += 1
                if same_seen >= 2:
                    break
            self.sleep(BOSS_REREAD_DELAY)
        boss = (info.get("name") or "").strip()
        if not expect and boss and (boss, info.get("remain")) == before:
            self.log_info("这一行读到的还是上一只「{}」，判成点到了空白".format(boss))
            return {"name": "", "remain": None, "total": None, "attrs": []}
        return info

    @staticmethod
    def boss_reading_seen(info):
        """详情区到底有没有内容：名字、相性图标、单属性提示、剩余分数，任一读到就算。

        点到空白行时右侧是空的（真机日志：那一帧连「相性图标」都不打），
        而点开了只是名字漏读的，相性一定在——用它区分「点开了」和「点空了」。
        """
        if not info:
            return False
        return bool((info.get("name") or "").strip()
                    or info.get("attrs")
                    or info.get("single")
                    or info.get("remain"))

    @staticmethod
    def boss_name_gap(a, b):
        """两个 boss 名差几个字：0 = 同一串或前缀包含，1 = 等长只差一个字，99 = 认作不同。

        实测 OCR 会把同一只「玄骐」读成「玄琪」、把「纳伽兰」读成「纳伽」：
        旧判据只认全等/前缀包含，名字抖一个字就当成另一只 boss，
        于是同一只已经被别人打掉的 boss 会被反复选中、反复点挑战。
        """
        a = (a or "").strip()
        b = (b or "").strip()
        if not a or not b:
            return 99
        if a == b or a.startswith(b) or b.startswith(a):
            return 0
        if len(a) != len(b):
            return 99
        return sum(1 for x, y in zip(a, b) if x != y)

    def same_boss(self, info, other):
        """和上一次是不是同一只。

        判据：剩余分数必须相同（不同分数不可能是同一只），名字差不超过一个字。
        名字抖一个字（玄骐/玄琪）也算同一只——宁可多滚一格，也不能把同一只死 boss
        当成新 boss 再点一次挑战。
        """
        if not other:
            return False
        name = (info.get("name") or "").strip()
        last_name, last_remain = other
        if info.get("remain") != last_remain:
            return False
        return self.boss_name_gap(name, last_name) <= 1

    def boss_is_dead(self, info):
        """这一只是不是本轮已经判死过的 boss（被别人打掉）。

        认同一只：名字差不超过一个字，且剩余分数相同（分数读不到时只按名字）。
        属性不参与认人——同属性组合的 boss 太多，拿它认会误杀好 boss。
        """
        name = (info.get("name") or "").strip()
        if not name:
            return None
        remain = info.get("remain")
        for item in getattr(self, "_dead_bosses", None) or []:
            if remain is not None and item.get("remain") is not None and remain != item["remain"]:
                continue
            if self.boss_name_gap(name, item.get("name") or "") <= 1:
                return item
        return None

    def mark_boss_dead(self, why=""):
        """把当前选中的 boss 记进「本轮已失效」名单（只存内存，本次执行内有效）。

        触发点：游戏提示「首领已失效 / 异象BOSS不存在」，或点完挑战又退回协战页。
        记名只为一件：下次挑 boss 读到它就直接跳过，不再点挑战。
        """
        name = (self.current_boss or "").strip()
        if not name:
            return None
        remain = self.current_boss_remain
        attrs = "".join(ch for ch in ATTR_ORDER if ch in (self.current_boss_attrs or ()))
        dead = getattr(self, "_dead_bosses", None)
        if dead is None:
            self._dead_bosses = []
            dead = self._dead_bosses
        for item in dead:
            if item.get("remain") != remain:
                continue
            if self.boss_name_gap(name, item.get("name") or "") <= 1:
                return item
        record = {"name": name, "remain": remain, "attrs": attrs,
                  "why": why, "at": time.strftime("%H:%M:%S")}
        dead.append(record)
        self.log_info(f"把 boss「{name}」（剩余 {remain}，相性 {attrs}）记进本轮失效名单："
                      f"{why or '挑战失败'}｜名单现有 {len(dead)} 只")
        return record

    def check_row(self, row, checked, min_remain):
        """选中一行并判读；返回 (命中的属性集合 or None, 已检查数)。

        「点了一下」不等于「选中了」：右侧详情读不到名字就是没点到 boss 身上，
        这一行按几个纵向落点补枪，三枪都空就跳过，不拿空数据去判。
        """
        rel_x, rel_y = row
        before = getattr(self, "_last_reading", None)
        checked += 1
        info = {"name": "", "remain": None, "total": None, "attrs": []}
        for index, dy in enumerate(ROW_CLICK_OFFSETS):
            if self.stop_requested():
                raise TaskDisabledException("用户已停止")
            point_y = min(0.93, rel_y + dy)
            name = "列表某一行" if index == 0 else f"列表某一行(第{index + 1}枪)"
            self.click_row(rel_x, point_y, name=name)
            info = self.read_boss_settled()
            if not (info.get("name") or "").strip():
                # 第一下往往只是把列表激活（没有选中框），同一个点再点一下
                self.click_row(rel_x, point_y, name="列表某一行(同点第 2 下)")
                info = self.read_boss_settled()
            if not (info.get("name") or "").strip():
                self.log_info(f"第 {checked} 行第 {index + 1} 枪没打开详情（({rel_x:.3f}, {point_y:.3f})），换下一个落点")
                continue
            if self.same_boss(info, before):
                continue
            break

        if not (info.get("name") or "").strip():
            self.log_warning(f"第 {checked} 行点了没打开 boss 详情（没选中），这一行跳过")
            return None, checked

        self._last_reading = ((info.get("name") or "").strip(), info.get("remain"))
        if self.same_boss(info, before):
            self.log_warning(f"第 {checked} 行点了没换 boss（还是「{self._last_reading[0]}」），这一行跳过")
            return None, checked
        ok, chars, reason = self.judge(info, min_remain)
        self.log_info(f"检查第 {checked} 个 boss：{info} → {'可用' if ok else reason}")
        if ok:
            self.current_boss = (info.get("name") or "").strip()
            self.current_boss_attrs = frozenset(info.get("attrs") or [])
            return chars, checked
        return None, checked

    def same_reading(self, info):
        """和上一次读到的完全一样（名字 + 剩余分数），说明这一下没选中新行。"""
        last = getattr(self, "_last_reading", None)
        if not last:
            return False
        return last == ((info.get("name") or "").strip(), info.get("remain"))

    def list_rows(self):
        """用 OCR 定位列表里每一行的真实位置，返回 [(相对x, 相对y)]。

        固定 0.66/0.75 只在列表停在顶部时成立；一旦滚过，行会整体上移，
        点固定坐标就会落到上一行或空白处。
        """
        rows = []
        _width, height = self.frame_size()
        if not height:
            return [(LIST_ROW_X, LIST_ROW_Y0), (LIST_ROW_X, LIST_ROW_Y0 + LIST_ROW_STEP)]
        for box in self.read_boxes(area=LIST_AREA, name="读boss列表行", crop=True) or []:
            text = (box.name or "").strip()
            if "协战人数" not in text and "剩余时间" not in text:
                continue
            rel_y = max(0.56, min(0.94, box.y / float(height)))
            if all(abs(rel_y - y) > 0.04 for _, y in rows):
                rows.append((LIST_ROW_X, rel_y))
        rows.sort(key=lambda item: item[1])
        if not rows:
            rows = [(LIST_ROW_X, LIST_ROW_Y0), (LIST_ROW_X, LIST_ROW_Y0 + LIST_ROW_STEP)]
        return rows

    def row_patch(self, rel_y):
        """行头像的 8x8 灰度块（float）。行里没有名字文字，只能靠图像判断。"""
        frame = self.grab()
        if frame is None:
            return None
        height, width = frame.shape[:2]
        center = int(rel_y * height)
        half = int(AVATAR_HALF_H * height)
        x0 = int(AVATAR_X0 * width)
        x1 = int(AVATAR_X1 * width)
        patch = frame[max(0, center - half):min(height, center + half), x0:x1]
        if patch.size == 0:
            return None
        small = cv2.resize(cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY), (8, 8),
                           interpolation=cv2.INTER_AREA)
        return small.astype("float32")

    def list_signature(self):
        """列表签名 = 每一行头像的灰度块（不取文字，行内没有 boss 名，倒计时又每秒变）。"""
        return [self.row_patch(rel_y) for _, rel_y in self.list_rows()]

    def signature_diff(self, before, after):
        """两份签名之间的最大平均像素差；行数变了直接判为大差异。"""
        before = [item for item in (before or []) if item is not None]
        after = [item for item in (after or []) if item is not None]
        if len(before) != len(after):
            return 999.0
        if not before:
            return 0.0
        return max(float(np.abs(x - y).mean()) for x, y in zip(before, after))

    def click_list_row(self, row):
        y = LIST_ROW_Y0 + LIST_ROW_STEP * row
        self.click_rel(LIST_ROW_X, y, after_sleep=0, name=f"列表第 {row + 1} 行")

    def wheel_real(self, clicks):
        """物理滚轮：在列表中心滚几格（落点/间隔/复位都在宿主原语里）。"""
        return self.wheel_client_real((LIST_SCROLL_X, LIST_SCROLL_Y), clicks,
                                      interval=WHEEL_NOTCH_GAP, after_sleep=WHEEL_SETTLE)

    def drag_list(self, direction=1):
        """在左侧 boss 栏里拖动列表：direction=1 往后翻（手指上滑），-1 往前翻。"""
        if direction > 0:
            y_from, y_to = LIST_DRAG_Y_BOTTOM, LIST_DRAG_Y_TOP
        else:
            y_from, y_to = LIST_DRAG_Y_TOP, LIST_DRAG_Y_BOTTOM
        self.post_swipe(LIST_DRAG_X, y_from, LIST_DRAG_X, y_to,
                        duration=LIST_DRAG_DURATION, settle_time=0.3)
        self.log_info(f"列表{'上滑(往后翻)' if direction > 0 else '下滑(往前翻)'}")

    @staticmethod
    def rows_signature(rows):
        """这一屏的内容签名：行号 + 头像认出的名字 + 积分条（量化到 10%）。

        只用来判「翻页后列表到底动没动」，不参与选 boss，所以宁可粗一点。
        """
        sig = []
        for row in rows or []:
            ratio = row.get("ratio")
            sig.append((row.get("idx"), (row.get("name") or "?").strip(),
                        None if ratio is None else int(round(ratio * 10))))
        return tuple(sig)

    def drag_boss_list(self, direction=1, why="翻一屏"):
        """【已停用】拖 boss 列表：位移不稳定（带惯性、同位移翻 4–6 行），改用 wheel_boss_list。

        direction=1 往后翻（手指上滑），-1 往前翻。

        走绝对坐标注入（和预设栏同一套，日志已证明它能拖动这类列表）；落点固定在
        列表中间竖直线上，按下-移动-松开，不会触发卡片点击。
        """
        if direction > 0:
            y_from, y_to = BOSS_DRAG_Y_BOTTOM, BOSS_DRAG_Y_TOP
        else:
            y_from, y_to = BOSS_DRAG_Y_TOP, BOSS_DRAG_Y_BOTTOM
        self.log_info(f"拖动 boss 列表（{why}）：({BOSS_DRAG_X:.2f},{y_from:.2f})→"
                      f"({BOSS_DRAG_X:.2f},{y_to:.2f})")
        self.ensure_foreground()
        return bool(self.drag_abs(BOSS_DRAG_X, y_from, BOSS_DRAG_X, y_to,
                                  duration=BOSS_DRAG_DURATION, steps=BOSS_DRAG_STEPS,
                                  settle_time=BOSS_DRAG_SETTLE))

    def wheel_boss_list(self, direction=1, why="滚 5 行"):
        """在 boss 列表上滚一次前台物理滚轮：一次 5 行，不拖。

        拖动在同一次会话里位移不稳定（同样的手指位移时而翻 4 行、时而翻 6 行，
        还会带惯性），滚轮按格计数、行高固定（``WHEEL_ONE_ROW`` = 5 格一行），
        每次位移一致，可预期。

        direction=1 往后翻（画面往下走），-1 往前翻。返回「列表真的动了」。
        """
        before = self.list_signature()
        self.log_info(f"滚 boss 列表（{why}）：{'下' if direction > 0 else '上'}滚 "
                      f"{BOSS_WHEEL_CLICKS} 格（{BOSS_WHEEL_ROWS} 行）")
        self.ensure_foreground()
        try:
            # 正数=向上滚；往列表后面翻要传负数
            self.wheel_real(-BOSS_WHEEL_CLICKS * direction)
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_info(f"前台滚轮异常（{error!r}），这一次不算滚过")
            return False
        self.sleep(BOSS_WHEEL_SETTLE)
        difference = self.signature_diff(before, self.list_signature())
        moved = difference >= AVATAR_DIFF_THRESHOLD
        if not moved:
            self.log_info(f"滚了 {BOSS_WHEEL_CLICKS} 格列表没动（头像差 {difference:.1f}），"
                          "可能已经到列表头/尾")
        return moved

    def scroll_list(self, direction=1, to_top=False, one_row=False):
        """翻 boss 列表：只用前台物理滚轮。

        一次没动不等于滚轮没用：可能是滚得少，也可能列表已经到头。所以按
        1 屏 → 2 屏 → 3 屏 递增量再试，三次都没动才按「已到列表头/尾」处理。
        """
        before = self.list_signature()
        step = -1 if to_top else direction
        unit = WHEEL_ONE_ROW if one_row else WHEEL_ONE_SCREEN
        amounts = (unit,) if one_row else (unit, unit * 2, unit * 3)
        rounds = 1
        self.ensure_foreground()
        for _ in range(rounds):
            for amount in amounts:
                if self.stop_requested():
                    return False
                # 正数=向上滚；往列表后面翻要传负数
                clicks = -amount * step
                try:
                    self.wheel_real(clicks)
                except TaskDisabledException:
                    raise
                except Exception as error:
                    self.log_info(f"前台滚轮异常（{error!r}）")
                    continue
                self.sleep(0.35)
                difference = self.signature_diff(before, self.list_signature())
                if difference >= AVATAR_DIFF_THRESHOLD:
                    if getattr(self, "_scroll_method", None) != "前台滚轮":
                        self._scroll_method = "前台滚轮"
                        self.log_info(f"翻页用前台滚轮（头像差 {difference:.1f}）")
                    return True
            if not to_top:
                break
        side = "头" if step < 0 else "尾"
        self.log_info(f"滚轮滚了 {len(amounts)} 次（最多 {amounts[-1]} 格），列表都没动，按已到列表{side}处理"
                      f"｜现场：{self.game_input_facts_words((LIST_SCROLL_X, LIST_SCROLL_Y))}")
        return False

    def read_boss_name(self):
        """读详情页右侧的 boss 名字。

        实测 rec 会把英文视觉字与中文名连成一个框（`Sommin莎朗`），整串不是纯中文，
        旧过滤直接丢 → 名字读成空。这里改成「先把框里的汉字抠出来」，
        再按字高挑最大的那个，并挡掉「剩余时间：25分钟56秒」这类 UI 文案。
        """
        for area in (NAME_AREA, NAME_AREA_WIDE):
            candidates = []
            for box in self.read_boxes(area=area, name="读boss名", crop=True) or []:
                text = (box.name or "").strip()
                cjk = "".join(ch for ch in text if "\u4e00" <= ch <= "\u9fff" or ch in "·-—")
                if len(cjk) < 2 or len(cjk) > 8:
                    continue
                if any(word in cjk for word in NAME_SKIP_WORDS):
                    continue
                candidates.append((box.height, len(cjk), cjk))
            if candidates:
                candidates.sort(reverse=True)
                return candidates[0][2]
        return ""

    def read_boss(self, reread_name=True):
        """读右侧详情：boss 名字、剩余分数、总分、相性属性。**整块只识别一次**。

        旧实现按 分数 / 相性 / 名字 / 放宽名字 分四次 ``read_boxes``，而 ``crop_reads`` 没开时
        每次都是「重拍一帧 + 整帧 OCR」（单次实测约 0.9 秒），于是一只 boss 光读详情就要
        3～4 秒——用户实测「不能打的要 3 秒、能打的 6～7 秒」主要就是这里。
        现在拍一帧、读一次，再在本地按区域把分数 / 相性 / 名字分派出去。
        """
        remain, total = 0, 0
        attrs, single, name = [], False, ""
        frame = self.grab()
        # 这里**不裁图**：行为级验证（76 帧）确实零差异，但同一帧上量出来的耗时是
        # 整帧 268 ms、裁剪 409 ms——``read_boxes`` 走裁剪时会带 ``reread=True``，
        # 右侧详情小字多、一旦读空就放大重读两次，反而比整帧慢。保持整帧。
        boxes = self.read_boxes(frame=frame, area=RIGHT_DETAIL_AREA, name="读boss详情", crop=True) or []
        height, width = (frame.shape[:2] if frame is not None else (1, 1))
        height = height or 1
        width = width or 1

        def rel_center(box):
            return ((box.x + box.width / 2.0) / float(width),
                    (box.y + box.height / 2.0) / float(height))

        for box in boxes:
            found = SCORE_RE.search(box.name or "")
            if not found:
                continue
            cx, cy = rel_center(box)
            if SCORE_AREA[0] <= cx <= SCORE_AREA[2] and SCORE_AREA[1] <= cy <= SCORE_AREA[3]:
                remain, total = int(found.group(1)), int(found.group(2))
                break

        # 「仅能上阵同相性异格者」这句里也含「相性」两个字：它说明这一关是单属性关卡，
        # 图标一条都不会画；拿它当图标标签会去它下面裁一条空带，把单属性关卡误读成
        # 「相性读不到」而全部跳过。
        # 用整句「同相性异格者」而不是「同相性」：这区里还有「本关可用相性」这类字样，
        # 三个字太容易在 OCR 切分时凑出来，凑出来就把三属性关卡当单属性配成「纯暗」。
        single = any("同相性异格者" in (box.name or "") for box in boxes)
        # 排除项必须是整句「同相性异格者」，不能是「同相性」三个字：三属性关卡里还有一句
        # 「同相性最多上阵 2 人」，它也含「同相性」，按三个字排除就会把这一行也扔掉 →
        # 没有标签就不切带 → 相性读成空 → 整只 boss 被当成「相性读不到」跳过
        # （真机案例：23:06 什炎 1581/2000 本该打，详情区只读到「同相性最多上阵2人」）。
        labels = [box for box in boxes
                  if ATTR_LABEL_RE.search(box.name or "")
                  and "同相性异格者" not in (box.name or "")]
        if labels and frame is not None:
            label = labels[0]
            band = cut_band(frame, (label.x, label.y, label.x + label.width, label.y + label.height))
            attrs, details = detect_attributes(band)
            if details:
                self.log_info(f"相性图标：{details}")
        if single and attrs:
            # 单属性关卡一条相性图标都不画。既然读到了图标，就说明刚才判到的是误读
            # （真机案例：西尔维娅被配成「纯暗」，实际是三属性关卡），以图标为准。
            single = False
            self.log_info(f"读到「同相性异格者」但也读到了相性图标 {attrs}，按图标为准当多属性关卡")
        if single:
            self.log_info("这一关是单属性关卡（仅能上阵同相性异格者），配对用「纯暗」")
        elif not attrs:
            # 相性读不到 = 这一只不知道配什么，只能不打。把这一帧读到的文字打出来，
            # 下次真机就能看出是「标签没读到」还是「整块详情都没刷新」。
            texts = [(box.name or "").strip() for box in boxes]
            texts = [t for t in texts if t]
            self.log_info(f"没读到相性：这一帧详情区读到 {len(texts)} 段文字"
                          f"（{' / '.join(texts)[:200]}）")

        candidates = []
        for box in boxes:
            text = (box.name or "").strip()
            cjk = "".join(ch for ch in text if "\u4e00" <= ch <= "\u9fff" or ch in "·-—")
            if len(cjk) < 2 or len(cjk) > 8:
                continue
            if any(word in cjk for word in NAME_SKIP_WORDS):
                continue
            cx, cy = rel_center(box)
            if NAME_AREA[0] <= cx <= NAME_AREA[2] and NAME_AREA[1] <= cy <= NAME_AREA[3]:
                candidates.append((box.height, len(cjk), cjk))
        if not candidates:
            # 名字带特效时严格框读不到，放宽到 NAME_AREA_WIDE 再挑一次（同一批框，不再 OCR）
            for box in boxes:
                text = (box.name or "").strip()
                cjk = "".join(ch for ch in text if "\u4e00" <= ch <= "\u9fff" or ch in "·-—")
                if len(cjk) < 2 or len(cjk) > 8:
                    continue
                if any(word in cjk for word in NAME_SKIP_WORDS):
                    continue
                cx, cy = rel_center(box)
                if NAME_AREA_WIDE[0] <= cx <= NAME_AREA_WIDE[2] and NAME_AREA_WIDE[1] <= cy <= NAME_AREA_WIDE[3]:
                    candidates.append((box.height, len(cjk), cjk))
        if candidates:
            candidates.sort(reverse=True)
            name = candidates[0][2]
        if reread_name and not name and frame is not None:
            # 整块读的时候名字经常漏：艺术字 + 描边，两字名（如「什炎」）尤其容易整串读不出来，
            # 而相性、分数都读到了 —— 于是被当成「点开空白」丢掉这一行。单独裁名字区再读一次。
            name = self.reread_boss_name(frame)

        return {"name": name, "remain": remain, "total": total,
                "attrs": attrs, "single": single}

    def reread_boss_name(self, frame=None):
        """单独裁名字区补读一次 boss 名。

        整块 `RIGHT_DETAIL_AREA` 一次 OCR 虽然省时间，但名字是艺术字、带描边，
        两字名被整串漏读的概率明显更高（真机日志：什炎那行三次读都只有相性没有名字，
        于是被判成「点到空白」跳过）。名字区小、字占比大，单独读一次才看得见。
        """
        for area, tag in ((NAME_AREA, "名字区"), (NAME_AREA_WIDE, "名字区(放宽)")):
            boxes = self.read_boxes(frame=frame, area=area, crop=True, name=f"补读{tag}") or []
            picked = []
            for box in boxes:
                text = (box.name or "").strip()
                cjk = "".join(ch for ch in text
                              if "\u4e00" <= ch <= "\u9fff" or ch in "·-—")
                if len(cjk) < 2 or len(cjk) > 8:
                    continue
                if any(word in cjk for word in NAME_SKIP_WORDS):
                    continue
                picked.append((box.height, len(cjk), cjk))
            if picked:
                picked.sort(reverse=True)
                found = picked[0][2]
                self.log_info(f"整块没读到 boss 名字，{tag}补读到「{found}」")
                return found
        return ""

    def boss_tier_path(self):
        """boss 名 → 积分档的对照表，跟配置、低分待定表放同一个目录。"""
        folder = os.path.dirname(self.config_path()) or "configs"
        return os.path.join(folder, BOSS_TIER_FILE)

    def load_boss_tiers(self):
        path = self.boss_tier_path()
        if not os.path.exists(path):
            return {}
        try:
            with open(path, "r", encoding="utf-8") as fp:
                data = json.load(fp)
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_info(f"boss 积分档表读不出来（{error}），这次当空的用")
            return {}
        bosses = data.get("bosses") if isinstance(data, dict) else None
        return bosses if isinstance(bosses, dict) else {}

    def save_boss_tiers(self, bosses):
        path = self.boss_tier_path()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8", newline="") as fp:
                json.dump({"version": 1, "bosses": bosses}, fp, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
        except TaskDisabledException:
            raise
        except Exception as error:
            self.log_info(f"boss 积分档表写入失败（{error}）")

    def boss_tier(self, name):
        """靠名字（通常是头像认出来的）查这只 boss 是 1000 档还是 2000 档；没记过返回 None。"""
        name = (name or "").strip()
        if not name:
            return None
        item = self.load_boss_tiers().get(name)
        if isinstance(item, dict):
            item = item.get("total")
        try:
            total = int(item or 0)
        except (TypeError, ValueError):
            return None
        return total if total > 0 else None

    def remember_boss_tier(self, name, total):
        """选中 boss、读到总分时记下「名字 → 档位」。

        好处：下次详情区没刷新、只靠头像认出名字，也能按对的档取阈值，
        不会因为 total 没读到就退回老的「最低剩余分数」。脏名字（重复字）不记。
        """
        name = (name or "").strip()
        try:
            total = int(total or 0)
        except (TypeError, ValueError):
            return
        if not name or total <= 0 or self.name_looks_broken(name):
            return
        bosses = self.load_boss_tiers()
        old = bosses.get(name)
        old_total = old.get("total") if isinstance(old, dict) else old
        if old_total == total:
            return                       # 没变就不写盘
        bosses[name] = {"total": total, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        self.save_boss_tiers(bosses)
        self.log_info(f"记下「{name}」是 {total} 分的 boss（以后只看名字就能定档）")

    def min_remain_for(self, total, fallback=None, name=None):
        """按 boss **总分**取「最低剩余分数」：1000 分与 2000 分各有一个配置项。

        1000 分的关卡一条命只有 1000 分、2000 分的关卡分数翻倍，用同一个绝对分去卡，
        前者就变成「几乎要满血才打」（902/1000 = 90%，而 902/2000 只有 45%），所以拆成两档。

        总分不是 1000 / 2000（或没读到）时：先按 **名字** 查 ``boss_tiers.json``
        （选中 boss 时记下的档位），查得到就按那一档；查不到才用调用方传进来的
        ``fallback``（老的「最低剩余分数」），再退回该键的默认值。
        """
        try:
            total = int(total or 0)
        except (TypeError, ValueError):
            total = 0
        if total not in (1000, 2000) and name:
            total = int(self.boss_tier(name) or 0)      # 详情没读到总分，用记住的档
        if total == 1000:
            return int(self.config.get(CONF_MIN_REMAIN_1000, MIN_REMAIN_1000_DEFAULT) or 0)
        if total == 2000:
            return int(self.config.get(CONF_MIN_REMAIN_2000, MIN_REMAIN_2000_DEFAULT) or 0)
        if fallback is not None:
            return int(fallback or 0)
        return int(self.config.get(CONF_MIN_REMAIN, MIN_REMAIN_DEFAULT) or 0)

    def judge(self, info, min_remain, ratio=None):
        """返回 (是否可用, 预设属性集合, 不可用原因)。

        优先级：「积分下限」>「特殊指定」>「不打的boss名单」>「特殊排除」/ 允许组合。
        同一个 boss 既在名单里又被特殊指定时，按特殊指定打；但特殊指定若写了组合、
        实际相性又对不上，那就不算命中，名单照旧生效。
        特殊指定只免名单与排除表，**不免积分下限**：残积分的 boss 再被指定也不打。

        特殊排除按「本场实际要用的预设」判断，不按读到的相性图标判：
        图标经常读不到（席琳丝 attrs 为空、按「暗」上阵拿了 2820 分，写进排除表后下一场仍被选中），
        attrs 为空时旧逻辑 `is_excluded` 直接放行。

        `ratio` 是列表上量到的积分条占比（0–1），`min_remain` 是详情区读到的绝对剩余分。
        两条阈值**同时生效**、取更严的那个：比例低于「剩余积分下限(%)」，或绝对分低于
        「最低剩余分数」，任一命中都不打。绝对分按**总分分档**取：1000 分的关卡用
        「1000分boss最低剩余分数」、2000 分的用「2000分boss最低剩余分数」，其它总分用
        老的「最低剩余分数」（见 ``min_remain_for``）。
        """
        remain = info["remain"]
        attrs = list(info["attrs"] or [])
        name = (info.get("name") or "").strip()
        min_ratio = float(self.config.get(CONF_MIN_RATIO, MIN_RATIO_DEFAULT) or 0)
        # 选中 boss 时顺手把「名字 → 积分档」记下来（详情没刷新时也能按名字定档）；
        # 再按这一只的档取阈值——1000 / 2000 各一条，混用会把 1000 分的要求成倍抬高。
        total = info.get("total")
        if name and total:
            self.remember_boss_tier(name, total)
        min_remain = self.min_remain_for(total, fallback=min_remain, name=name)

        # 单属性关卡（「仅能上阵同相性异格者」）本来就不写属性，配对用「纯暗」；
        # 除它之外只要读不到相性，就一律不打——不知道配什么时点「挑战」等于白掉一次。
        if not attrs:
            if not info.get("single"):
                return False, None, "相性读不到（也没看到「仅能上阵同相性异格者」），不打"
            preset = SINGLE_PRESET
            key = frozenset(SINGLE_PRESET)

        # ① 先把「特殊指定」和本场预设算出来，后面每一步都要看它
        table = self.force_specs()
        force_key = self._force_key(name, table) if name else None
        combos = (table.get(force_key) or []) if force_key is not None else []

        # key 是「这一关的属性限制」，判特殊指定用；preset 是实际要点的预设。
        # 单属性关卡不管暗/光/火，点的都是「纯暗」预设，但 key 必须留真实属性，
        # 否则「莉拉姆=纯暗」会连光属性关卡一起命中。
        # alt_key 是「另一种也算命的写法」：两属性含暗的关卡既是纯暗、也仍是那两个属性，
        # 面板上写「=纯暗」还是「=水暗」都该命中，不让用户去猜该写哪个。
        alt_key = None
        if not attrs or len(attrs) == 1:
            preset = SINGLE_PRESET
            key = frozenset(attrs[:1]) if attrs else frozenset(SINGLE_PRESET)
        elif len(attrs) == 2:
            if "暗" not in attrs:
                return False, None, f"两个属性 {attrs} 不含暗"
            preset = TWO_ATTR_PRESET
            # 两属性含暗 = 纯暗（用户口径）：配对就是「纯暗」，特殊指定写「纯暗」也命中
            key = frozenset(SINGLE_PRESET)
            alt_key = frozenset(attrs)
        else:
            key = frozenset(attrs[:3])
            preset = set(key)

        if force_key is None:
            forced = False
        elif not combos:
            forced = True                       # 只写了名字：命中就打
        else:
            forced = key in combos or (alt_key is not None and alt_key in combos)

        # ② 名单：只在「没被特殊指定真正命中」时才拦
        if not name:
            # 读不到名字只影响黑名单判断；为了不把整轮卡死，这里放行（代价只是可能多打一次）
            self.log_info(f"读不到 boss 名字（剩余 {remain}），按相性规则继续判断")
        elif forced:
            if self.is_skipped_name(name):
                self.log_info(f"「{name}」在「不打的boss名单」里，但命中「特殊指定」，按指定打")
        elif self.is_skipped_name(name):
            return False, None, f"名字「{info.get('name')}」在「不打的boss」名单里"

        # ③ 积分：特殊指定只免「不打的boss名单」，下限照样要过
        # （用户口径：「特殊指定只是忽视不打的 Boss，积分限制还是要遵循的」）
        # 详情区的 remain/total 是读出来的硬数字，列表积分条是像素量出来的占比，
        # 两者冲突时取更保守的那个：22:20:32 罗魍 remain=241/1000（24%），
        # 积分条却量成 100%，只按条放行 → 打下去只得 4820 分。
        total = info.get("total")
        ratio_detail = (float(remain) / float(total)) if (remain and total) else None
        worst = ratio
        if ratio_detail is not None and (worst is None or ratio_detail < worst):
            worst = ratio_detail
        # 两条阈值同时生效，谁不过都拒（用户 2026-12-08 22:45 选 A）。
        # 旧写法是 if/elif：只要积分条量到了比例就只按比例判，「最低剩余分数」
        # 从来没生效过（逆翎 514/1000、条 43%、阈值 902，却被放行打了 10280 分）。
        if min_ratio > 0 and worst is not None and worst * 100.0 < min_ratio:
            return False, None, (f"积分只剩 {worst * 100.0:.0f}% < {min_ratio:.0f}%"
                                 f"（详情 {remain}/{total}，积分条 {ratio}）")
        if min_remain > 0 and remain is not None and remain < min_remain:
            extra = f"（占比 {worst * 100.0:.0f}%）" if worst is not None else ""
            return False, None, f"剩余分数 {remain} < {min_remain}{extra}"

        # ④ 组合白名单 / 特殊排除：特殊指定跳过
        if len(attrs) >= 3 and key not in self.allowed_three() and not forced:
            return False, None, f"三属性 {sorted(key)} 不在允许组合内"
        if not forced and self.excluded_combo(name, preset, alt_key):
            return False, None, (f"「{name}」+ {'/'.join(sorted(preset))} 命中特殊排除"
                                 f"（相性图标读到：{attrs or '无'}）")
        if forced:
            self.log_info(f"「{name}」命中「特殊指定」，跳过排除表按 "
                          f"{'/'.join(sorted(preset))} 打")
        return True, preset, ""

    # ---------------- 各步骤 ----------------

    def on_coop_page(self):
        """已经在 boss 选择页（协战页）：判据是左上角「今日协战」。

        这一页的形态随列表滚动位置变化：列表滚到顶时能看到「今日协战 / 自身发现」，
        滚下去之后这两行一起被滚出可视区，只剩世界发现的行——所以它们都不能当判据
        （「今日协战」只在最上面、「协战人数」会被 OCR 读成「协战人教」）。
        每行都有的「剩余时间」滚不掉、编队页也没有，配一块盖住整个列表高度的区域最稳。
        """
        return self.has_text("剩余时间", area=COOP_LIST_AREA, crop=True)

    def find_card(self, dungeon, time_out):
        """在当前页签里按名字找副本卡片；找不到返回 None，交给调用方决定要不要切页签。"""
        return self.wait_value(lambda: self.find_text(dungeon),
                               time_out=max(1.0, time_out), poll=0.5, label=f"副本卡「{dungeon}」")

    def enter_dungeon(self, dungeon, tab):
        if self.on_coop_page():
            return
        self.open_challenge()
        # 页签懒切：当前页签里已经有这张卡就别点页签——切页签会让列表重建、卡片滑一下
        # 只给 2 秒：这一屏没有这张卡就立刻切页签——原来给 6 秒，页签不对时白等 4 秒
        card = self.find_card(dungeon, 2.0)
        if card is None:
            self.select_tab(tab)
            card = self.find_card(dungeon, 10)
        if card is None:
            self.dump_texts(f"没看到副本「{dungeon}」，当前屏幕文本")
            raise CannotFindException(f"页面上没有副本「{dungeon}」")
        width, height = self.frame_size()
        if not width or not height:
            raise CannotFindException("取不到客户区尺寸，无法进入副本卡片")
        # 卡片是「可拖动」控件：后台合成点击会被当成拖动（列表横向滑一下再弹回），
        # 所以这里走前台真实鼠标。
        art_x = card.x / width
        art_y = max(0.2, (card.y - 110) / height)      # 卡片画面中部，避开标题文字
        self.tap_real(art_x, art_y, after_sleep=0, name=f"进入副本 {dungeon}（画面区）")
        if not self.wait_dungeon_home(time_out=10):
            # 兜底：再点一次，这次点标题框中心；两次都是前台物理点击
            self.tap_box_real(card, after_sleep=0, name=f"再点一次副本 {dungeon}（标题）")
            self.wait_dungeon_home(time_out=10)
        start_box = self.find_exact("开始", area=START_AREA, crop=True)
        if start_box is not None:
            self.click(start_box, after_sleep=0, name="开始")
        # 进 boss 选择页后有两种形态：有 boss 详情（右下「挑战」）与暂无发现（右下「追查异象」）。
        # 两者共用的恒定元素只有左上角「今日协战」，判据与区域都走 on_coop_page()。
        if not self.wait_value(self.on_coop_page, time_out=25, poll=0.3, label="协战页"):
            self.dump_texts("进副本失败，当前屏幕文本")
            raise CannotFindException("没有进入协战页（左上没读到「今日协战」）")

    def wait_dungeon_home(self, time_out=10):
        """等副本首页出现（「开始」大按钮），或已经进到协战页（「挑战」「世界发现」）。

        原来用 ``screen_texts()`` 整帧读屏（一次约 0.6 秒、还要按 poll 每 0.4 秒来一轮），
        现在三个判据各读一小块、合起来约 0.1 秒，轮询密度高一个量级。
        """
        def on_home():
            if self.find_exact("开始", area=START_AREA, crop=True) is not None:
                return True
            if self.find_exact("挑战", area=RIGHT_BOTTOM, crop=True) is not None:
                return True
            return self.find_exact("世界发现", area=LIST_HEAD_AREA, crop=True) is not None
        return bool(self.wait_value(on_home, time_out=max(2.0, time_out), poll=0.4, label="副本首页"))

    def open_challenge(self):
        if self.on_coop_page():
            return
        if self.has_text("日常挑战", area=TAB_AREA, crop=True):
            return
        self.click_text_wait("挑战", area=BOTTOM_NAV, time_out=10, after_sleep=0, name="底栏挑战")
        if not self.wait_screen(TABS, time_out=15, area=TAB_AREA, crop=True):
            raise CannotFindException("点击「挑战」后没看到挑战页签")

    def select_tab(self, tab):
        if not tab:
            return
        box = self.find_exact(tab, area=TAB_AREA, crop=True)
        if box is not None:
            self.click(box, after_sleep=0, name=f"页签 {tab}")

    def challenge_button_alive(self, confirm_missing=True):
        """右下角还有没有「挑战」按钮。

        boss 被别人打掉后，游戏把玩家退回协战页、右下按钮不再是「挑战」——
        这比「等满超时」快得多。读不到时再确认一帧，避免 OCR 抖一下误判。
        """
        if self.find_exact("挑战", area=RIGHT_BOTTOM, crop=True) is not None:
            return True
        if not confirm_missing:
            return False
        return self.find_exact("挑战", area=RIGHT_BOTTOM, crop=True) is not None

    def open_lineup(self):
        """点「挑战」进编队，一直等到真的看见编队页（不看总时长，也不乱点）。

        三次实测踩到的坑：
        1) 点完「挑战」到编队页出现有一段加载，慢的时候要 9–10 秒；
        2) 页面尺寸/版本不同，标题「选择编队」常常读不到，判据要靠「可上阵人数 / 助战上阵 / 波次」；
        3) boss 被别人打掉时玩家会被直接退回协战页，右下角「挑战」按钮同时消失——
           旧实现靠补点两次 + 两轮复读，日志实证白等 20 秒（00:14:53 → 00:15:13）。
        所以出口只有这几种：进了编队；屏幕上写了 boss 已失效；右下「挑战」已经不在。
        **只有游戏明说死了才记进本轮失效名单**（屏幕提示「首领已失效 / 异象BOSS不存在」）；
        「按钮没读到」「复读还停在协战页」这类判不准的情况只换下一个、不拉黑——
        打过的 boss 只要没死、积分够，后面还要能再打它。
        """
        if self.has_regex(BOSS_GONE_RE):
            self.mark_boss_dead("点挑战前屏幕写着 boss 已失效")
            raise CannotFindException("boss 已经不在了（点挑战前就看到「异象BOSS不存在」）")
        start = time.time()
        retried = 0
        stale = 0
        waited = 0.0
        # 只读一次、只点一次：``click_text_wait`` 会为了等按钮最多重读三秒，
        # 而「挑战」按钮的位置在这一帧里已经由 OCR 框给出来，直接按框中心点更快。
        clicked = False
        box = self.find_exact("挑战", area=RIGHT_BOTTOM, crop=True)
        if box is not None:
            width, height = self.frame_size()
            if width and height:
                clicked = self.tap_quick(
                    (box.x + box.width / 2.0) / width,
                    (box.y + box.height / 2.0) / height,
                    after_sleep=0, name="挑战")
        if not clicked:
            clicked = self.click_text_wait("挑战", area=RIGHT_BOTTOM, time_out=1.5,
                                          after_sleep=0, name="挑战")
        if not clicked and not self.challenge_button_alive():
            # 只是这一下没点到、按钮也没读到——没看到游戏提示，不能断定 boss 死了。
            # 用户口径：「打过的 boss 还是可以继续打的，只要没死，且积分符合要求」，
            # 所以这里不记进失效名单，换下一个 boss，下一轮重扫还能再试它。
            self.log_info("右下没读到「挑战」按钮：判不出是 boss 没了还是这一帧没渲染，不拉黑，换下一个")
            raise CannotFindException("没点到「挑战」：右下没有可挑战的按钮")
        while not self.stop_requested():
            names = self.screen_texts()      # 一次读屏判「进了编队 / boss 没了 / 还在协战页」
            if any(t in name for t in LINEUP_MARKERS for name in names):
                elapsed = time.time() - start
                if elapsed > 2.5:
                    self.log_info(f"编队页等了 {elapsed:.1f} 秒才出来（加载慢），接着配预设")
                return
            if any(BOSS_GONE_RE.search(name) for name in names):
                self.mark_boss_dead("屏幕提示「首领已失效 / 异象BOSS不存在」")
                raise CannotFindException("boss 已经不在了（屏幕提示「首领已失效」或「异象BOSS不存在」）")
            elapsed = time.time() - start
            on_coop = any(t in name for t in ("追查异象", "世界发现") for name in names)
            if on_coop and elapsed > LINEUP_GRACE:
                # 还在协战页：先看右下还有没有「挑战」。没有 = boss 已经被打掉，立刻换，不补点也不复读。
                if self.challenge_button_alive():
                    if retried < 1:
                        retried += 1
                        self.click_text_wait("挑战", area=RIGHT_BOTTOM, time_out=LINEUP_RETRY_WAIT,
                                             after_sleep=0, name=f"补点挑战({retried})")
                        continue
                    if self.back_on_coop_page():
                        stale += 1
                        if stale >= 2:
                            # 点不进去≠boss 死：没看到游戏提示就不拉黑（打过的 boss 只要没死、
                            # 积分够，后面还要能再打它）。
                            self.log_info("两次复读都还停在协战页：判不出是没点进去还是 boss 没了，"
                                          "不拉黑，换下一个")
                            raise CannotFindException("两次复读都还停在协战页")
                    else:
                        stale = 0
                else:
                    self.log_info("退回协战页且右下「挑战」已消失：没看到游戏提示，不拉黑，换下一个")
                    raise CannotFindException("退回协战页且右下「挑战」已消失")
            if elapsed >= LINEUP_HARD_WAIT:
                raise CannotFindException(
                    f"等编队页超过 {LINEUP_HARD_WAIT:.0f} 秒，最后停在不认识的画面（既不是协战页也不是编队页）")
            if elapsed - waited >= 5.0:
                waited = elapsed
                self.log_info(f"编队页还没出来（已 {elapsed:.0f} 秒），画面判不出在哪，继续等（不乱点）")
            self.sleep(0.35)

    def open_preset_panel(self):
        """编队页右侧那个只有图标的「预设」按钮，点开才出现预设列表。"""
        self.click_rel(PRESET_ICON_X, PRESET_ICON_Y, after_sleep=0, name="预设图标")

    def wait_preset_ready(self, time_out=PRESET_READY_WAIT):
        """等左侧预设面板真的画出来，返回这一帧读到的预设卡（空表 = 没出来）。

        实测面板要 1.5~2 秒才出；旧实现 0.45 秒就去找卡，于是点了没反应又补点。
        等的时候每 PRESET_COOP_CHECK_GAP 秒判一次「是不是已经被踢回 boss 选择页」：
        boss 被别人打掉时游戏会直接把玩家踢回协战页，再等满超时就是用户说的「卡很久」
        （日志实证：00:16:14 点预设图标 → 00:16:27 才收手，白等 13.8 秒）。
        """
        deadline = time.time() + max(0.5, float(time_out))
        # 面板滑入要 1.5~2 秒，点完立刻读必然是空的；先等一段再开始读，
        # 省掉前面两三次「读空 → 睡 0.2 → 再读空」的整块 OCR。
        self.sleep(min(PRESET_READY_DELAY, max(0.2, float(time_out) * 0.4)))
        next_coop_check = time.time() + PRESET_COOP_CHECK_GAP
        while not self.stop_requested():
            opened, boxes = self.preset_panel_state()
            if opened and boxes:
                self._preset_opened_at = time.time()
                return boxes
            now = time.time()
            if now >= deadline:
                return []
            if now >= next_coop_check:
                next_coop_check = now + PRESET_COOP_CHECK_GAP
                if self.back_on_coop_page():
                    raise BossInterrupted("等预设面板时已经被踢回 boss 选择页")
            self.sleep(0.2)
        return []

    def preset_popup_open(self):
        """中央那句「该预设中的配装已被其他角色装备，是否继续使用」在不在。

        必须先 next_frame()：宿主只在缓存为空时才重拍，点完一下之后同一个循环里
        反复读的都是**点完那一瞬**的旧帧 —— 弹窗晚 0.25 秒出现就会被判成「没弹窗」。
        """
        self.next_frame()
        return bool(self.find_text("是否继续使用", area=PRESET_POPUP_AREA, crop=True))

    def preset_panel_state(self, refresh=True):
        """一次读左侧面板，返回 (面板开着, 预设卡)。

        面板开着的判据是「使用」按钮——编队页左侧那一大片角色卡没有「使用」，
        只有属性字，拿属性字当「面板已打开」会在编队页上直接去找预设、然后徒劳地拖列表。
        """
        if refresh:
            self.next_frame()
        # 裁到左侧面板：真帧（1414×794，预设名「纯暗/火水暗/火水草/水草暗」）验证过
        # 4 个卡名、3 个「使用」在整帧与裁剪两侧完全一致，零漏。
        boxes = self.read_boxes(area=PRESET_AREA, crop=True, name="读预设面板") or []
        opened = any("使用" in (box.name or "") for box in boxes)
        cards = [box for box in boxes
                 if {c for c in (box.name or "") if c in ATTR_CHARS}]
        # 这一帧里的「使用」按钮顺手存下来：_use_button_for 原来会为了拿按钮
        # 再读一遍整块面板（约 0.4 秒），而答案就在这一帧里。
        self._use_buttons_cache = (sorted([box for box in boxes if "使用" in (box.name or "")],
                                          key=lambda box: box.y) if opened else None)
        return opened, cards

    def preset_panel_open(self):
        """左侧预设栏还在不在：只看面板顶部那条「选择编队」。

        原实现是 preset_panel_state()[0]，每问一次就读整块 PRESET_AREA
        （占全幅 34%，一次约 0.4 秒）。confirm_preset_applied 在等「点完确定面板收起」
        时每轮都要问一次，光这条判据就把套预设拖到 2 秒以上。
        改成顶部 0.4% 的小条（一次读屏约 0.03 秒），语义仍是「面板在不在」：
        面板收起后编队页上没有「选择编队」这四个字。
        """
        return self.has_text(PRESET_TITLE_ANCHOR, area=PRESET_TITLE_AREA, crop=True)

    def preset_boxes(self):
        return self.preset_panel_state(refresh=False)[1]

    def drag_presets(self, direction=1, method="abs", why="翻页"):
        """在左侧预设栏里拖动：direction=1 往后翻（手指上滑），-1 往前翻。

        只走绝对坐标注入（``drag_abs``，``MOUSEEVENTF_MOVE|ABSOLUTE`` 逐点走）：
        窗口消息通路实测只滑一小段，真实相对位移在这张列表上也不动。
        落点固定在面板右缘空白带，避开卡片上的角色头像——从头像按下会被当成拖卡片。

        日志必须在动手之前打：拖到一半抛异常也要留下「这次拖了」的证据。
        """
        if direction > 0:
            y_from, y_to = PRESET_DRAG_Y_BOTTOM, PRESET_DRAG_Y_TOP
        else:
            y_from, y_to = PRESET_DRAG_Y_TOP, PRESET_DRAG_Y_BOTTOM
        self.log_info(f"拖动预设栏（{why}｜{method}）：({PRESET_DRAG_X:.2f},{y_from:.2f})→"
                      f"({PRESET_DRAG_X:.2f},{y_to:.2f})")
        self.clear_pressed()  # 自己这一拖之前，先把上一枪可能残留的按下态清掉
        self.ensure_foreground()
        self.drag_abs(PRESET_DRAG_X, y_from, PRESET_DRAG_X, y_to,
                      duration=PRESET_DRAG_DURATION, steps=PRESET_ABS_STEPS)

    def scroll_presets(self, direction=1, boxes=None, why="翻页"):
        """拖动预设栏，直到列表内容真的变了；返回有没有变化。

        boxes 传进来就不再多读一次屏。

        只走绝对坐标注入（见 ``drag_presets``）。拖完列表没动就当成「已经到底」，
        由调用方收手。
        """
        before_boxes = self.preset_boxes() if boxes is None else boxes
        before = "|".join(box.name or "" for box in before_boxes)
        after_boxes = before_boxes
        self._use_buttons_cache = None      # 翻过页，「使用」按钮的位置全变了
        for method in PRESET_DRAG_METHODS:
            try:
                self.drag_presets(direction, method, f"{why}")
            except TaskDisabledException:
                raise
            except Exception as error:
                self.log_info(f"拖动预设栏失败（{method}：{error}）")
                continue
            self.sleep(PRESET_SCROLL_SETTLE)
            after_boxes = self.preset_boxes()
            after = "|".join(box.name or "" for box in after_boxes)
            if after != before:
                self.log_info(f"{method} 把预设列表拖动了")
                return True, after_boxes
            self.log_info(f"{method} 拖完预设列表没动，换下一种手法")
        self.log_warning("拖完预设列表没动：当成已经到底")
        return False, after_boxes

    def _use_button_for(self, name_box, boxes=None):
        """给一个预设名字框配它**自己那张卡**的「使用」。

        卡片竖向排列，按钮在名字下方 0.163 屏高处；最后一张卡的「使用」被下沿切掉时，
        「取上方最近的」会借到**上一张卡**的按钮，于是点下去套的是别人的阵容。
        所以只认「名字下方、下一张卡名字之前」的那个「使用」，配不到返回 None 由调用方下滚再看。
        """
        boxes = self.preset_boxes() if boxes is None else boxes
        # 同一屏里「使用」按钮的位置不会动：读过一次就存下来，后面配 again_boxes、
        # 配最后一张卡都直接复用，省掉每次一整块面板的 OCR。
        buttons = getattr(self, "_use_buttons_cache", None)
        if buttons is None:
            raw = self.read_boxes(area=PRESET_AREA, crop=True, name="读使用按钮") or []
            buttons = sorted(raw, key=lambda box: box.y)
            # 用「含」而不是「等于」：OCR 偶尔把按钮读成「使用 」或「使 用」。
            # 面板上没有别的词含「使用」，不会误配。
            buttons = [box for box in buttons if "使用" in (box.name or "")]
            self._use_buttons_cache = buttons
            if not buttons:
                seen = [box.name or "" for box in raw][:10]
                self.log_info(f"面板里没读到「使用」按钮｜这一屏读到的框名：{seen}")
        top = name_box.y
        _width, height = self.frame_size()
        # 只认名字**下方**的按钮：上一张卡的「使用」在名字上方，天然被排除，
        # 不会出现「最后一张卡借到上一张卡的按钮」那种套错阵容。
        # 上界不再用「下一张卡名字的 y」——卡片一滚动、间距一变，本卡的按钮就会被判到界外，
        # 真机日志里「预设「纯暗」选中了也没出现「使用」按钮」就是这么来的。
        # 改用距离：本卡按钮在名字下方约 0.163 屏高，下一张卡的按钮要再低一个行距（约 0.284），
        # 0.22 屏高正好把两者分开。
        limit = (height or 0) * 0.22
        near = [box for box in buttons
                if box.y > top - 1 and (not limit or box.y - top <= limit)]
        return min(near, key=lambda box: box.y - top) if near else None

    @staticmethod
    def _match_box(boxes, chars):
        for box in boxes or []:
            if {c for c in (box.name or "") if c in ATTR_CHARS} == chars:
                return box
        return None

    def find_preset(self, chars, boxes=None):
        """在可滚动的预设列表里找属性字集合等于 chars 的预设，返回 (名字框, 使用框)。

        面板刚打开时列表本来就在顶部，不再先「归位到顶部」白拖一次。
        只认同一张卡里的「使用」；最后一张卡的按钮被下沿切掉时下滚一格再看，
        绝不借上一张卡的按钮——借到了就会套错阵容。
        """
        boxes = self.preset_boxes() if boxes is None else boxes
        for page in range(PRESET_MAX_PAGES):
            # 每屏开始前确认还在配对页：翻页途中被打断就立刻收手，不把剩下几屏白翻完。
            # 第一屏免检——调用方刚确认过、wait_preset_ready 里也一直在查，多读这一屏纯浪费。
            if page:
                self.ensure_preset_alive(f"第 {page + 1} 屏开始前")
            if not boxes:
                boxes = self.preset_boxes()
            target = self._match_box(boxes, chars)
            if target is not None:
                button = self._use_button_for(target, boxes)
                if button is None and not [box for box in boxes if box.y > target.y + 1]:
                    self.log_info(f"预设「{target.name}」是最后一张卡，它的「使用」被下沿挡住了，往下滚一点再看")
                    moved, moved_boxes = self.scroll_presets(
                        1, boxes, why="目标卡是最后一张，往下滚一格看「使用」")
                    if moved:
                        # scroll_presets 已经把拖完那一屏读过了，这里不再重复读
                        boxes = moved_boxes or self.preset_boxes()
                        again = self._match_box(boxes, chars)
                        if again is not None:
                            target = again
                            button = self._use_button_for(target, boxes)
                if button is None:
                    self.log_info(f"第 {page + 1} 屏看到预设「{target.name}」（y={int(target.y)}），"
                                  f"没配到同一张卡的「使用」，先点一下这个名字把它选中")
                    self.click(target, after_sleep=0, name=f"选中预设 {target.name}")
                    boxes = self.preset_boxes()
                    again = self._match_box(boxes, chars)
                    if again is not None:
                        target = again
                        button = self._use_button_for(target, boxes)
                if button is not None:
                    # 只有面板刚出来那一两秒卡片才在滑入、位置会变；稳定之后再整块读一次纯属浪费
                    # （日志里 15:32:52 → 15:32:56 那 3.4 秒，有 0.4 秒就是这一次复核）。
                    if (time.time() - getattr(self, "_preset_opened_at", 0.0)) < PRESET_SETTLE_CHECK:
                        again_boxes = self.preset_boxes()
                        again = self._match_box(again_boxes, chars)
                        if again is not None and abs(again.y - target.y) > 12:
                            self.log_info(f"预设「{target.name}」y={int(target.y)}→{int(again.y)} 还在动"
                                          f"（面板刚弹出），等 0.25 秒重新配")
                            self.sleep(0.25)
                            target = again
                            button = self._use_button_for(target, again_boxes)
                            if button is None:
                                continue
                    self.log_info(f"第 {page + 1} 屏：预设「{target.name}」y={int(target.y)}，"
                                  f"配到「使用」y={int(button.y)}")
                    return target, button
                self.log_warning(f"第 {page + 1} 屏预设「{target.name}」选中了也没出现「使用」按钮，"
                                 f"这一屏先跳过（{page + 1}/{PRESET_MAX_PAGES}）")
            moved, moved_boxes = self.scroll_presets(1, boxes, why=f"第 {page + 1} 屏没找到目标预设")
            if not moved:
                break
            boxes = moved_boxes or self.preset_boxes()
        return None, None

    # ---------------- 阵容记忆（只在本次执行内有效） ----------------

    def load_preset_team(self):
        """本次执行里记下的阵容；没有就是 None（不跨次继承，只读内存）。"""
        return getattr(self, "_preset_team", None)

    @staticmethod
    def chars_text(chars):
        """按「火水草光暗」的游戏习惯顺序拼阵容名（sorted 会按码点排出 暗/水/火）。"""
        order = {c: n for n, c in enumerate("火水草光暗")}
        return "/".join(sorted(chars, key=lambda c: order.get(c, 99)))

    def save_preset_team(self, chars, preset):
        """只在「点下了确定 / 本来就不用确定」之后调用；只记内存，不落盘。"""
        record = {
            "chars": [c for c in self.chars_text(chars) if c in ATTR_CHARS],
            "preset": preset or "",
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        self._preset_team = record
        self.log_info(f"本次阵容记为：{self.chars_text(record['chars'])}"
                      f"（预设「{record['preset']}」，{record['at']}）")

    def preset_team_matched(self, chars):
        """同一次执行里、同一副阵容（属性集合相同）才跳过套用。"""
        record = self.load_preset_team()
        if not record:
            return None
        if set(record.get("chars") or []) != set(chars):
            return None
        return record

    def back_on_coop_page(self):
        """丢掉 OCR 缓存重读一帧，确认是不是已经回到 boss 选择页。

        选预设的全程都可能被打断（boss 被别人打掉、配对超时），这时所有「等屏幕出现某个词」
        的循环都会白等到超时，真机上表现就是「卡很久」。所以每次读不到东西，都先重读一次再判。
        """
        self.invalidate_ocr()
        return self.on_coop_page()

    def ensure_preset_alive(self, where):
        """选预设途中随时确认：还在配对页就返回，已经回到 boss 选择页就抛 BossInterrupted。"""
        if self.back_on_coop_page():
            self.log_warning(f"{where}：已经回到 boss 选择页（boss 被杀掉或配对超时），放弃这次套用")
            raise BossInterrupted(f"选预设时被打断了：{where} 时已回到 boss 选择页")

    def confirm_preset_popup_fast(self, time_out=PRESET_CONFIRM_WAIT):
        """点完「使用」之后：弹「是否继续使用」就点确定，面板自己关掉就放行。

        真帧：问题框在 0.25 秒内就出来，所以判据只读中间那一条；
        旧实现「点完 0.5 秒又整屏 OCR 判『使用』还在 → 同点补一枪」，补的那一枪可能落在别的卡上。
        """
        start = time.time()
        while not self.stop_requested():
            if self.preset_popup_open():
                self.click_popup_confirm("配装冲突确认")
                self.log_info("点了配装冲突弹窗的「确定」")
                return True
            if time.time() - start >= time_out:
                return False
            self.sleep(0.12)
        return False

    def wait_preset_popup_gone(self, time_out=3.0):
        """「是否继续使用？」弹窗消失才算套用生效——不信点击返回值，信屏幕。"""
        deadline = time.time() + time_out
        retried = False
        while time.time() < deadline:
            if not self.preset_popup_open():
                if self.back_on_coop_page():
                    raise BossInterrupted("关弹窗时已经回到 boss 选择页")
                return True
            if not retried:
                retried = True
                self.click_popup_confirm("配装冲突确认(补点)")
            self.sleep(0.12)
        return False

    def confirm_preset_applied(self, time_out=PRESET_APPLY_WAIT):
        """点完「使用」后确认真的套上：先等冲突弹窗，点确定，再等预设面板收起。

        用户口径（2026-12-08）：点「使用」必定弹「该预设中的配装已被其他角色装备，是否继续使用？」；
        点「取消」面板还在，点「确定」面板收起，点别处弹窗还在。所以：
        弹窗不来 = 那一枪没点到「使用」；点完确定面板不收起 = 确定没点中或点成了取消。
        """
        deadline = time.time() + max(1.0, float(time_out))
        popup_seen = False
        confirmed_at = 0.0
        while not self.stop_requested():
            now = time.time()
            if self.preset_popup_open():
                popup_seen = True
                # 点过确定 0.8 秒弹窗还在，多半那一枪被吞了，再补一次
                if not confirmed_at or (now - confirmed_at) >= PRESET_CONFIRM_RETRY:
                    self.click_popup_confirm("配装冲突确认")
                    confirmed_at = now
                    self.log_info("点了配装冲突弹窗的「确定」")
            elif popup_seen and not self.preset_panel_open():
                self.log_info("配装冲突弹窗已确认、预设面板已收起，确认套上")
                return True
            if now >= deadline:
                if not popup_seen:
                    self.log_info("点「使用」后一直没等到配装冲突弹窗")
                else:
                    self.log_info("点了「确定」但预设面板一直没收起")
                return False
            self.sleep(0.12)
        return False

    def apply_preset(self, chars):
        """套用属性匹配的预设；本次执行里同一副阵容已经确认套好，就直接跳过这一步。"""
        record = self.preset_team_matched(chars)
        if record:
            self.current_preset = record.get("preset") or ""
            self.log_info(f"本次执行已经套过这副阵容：{self.chars_text(chars)}"
                          f"（{record.get('at', '?')} 套用成功），跳过套用，直接战斗")
            return
        opened, boxes = self.preset_panel_state()
        if not opened:
            # 编队页左侧的角色卡上也写着属性字，读得到并不等于预设面板开着
            boxes = []
        if not boxes:
            self.open_preset_panel()
            self._use_buttons_cache = None
            boxes = self.wait_preset_ready()
            if not boxes:
                for attempt in range(2):
                    # 补点前先确认没被踢回协战页：已经被踢回时再点图标只会点在协战页上
                    self.ensure_preset_alive(f"预设面板没出来（{attempt + 1}/2）")
                    self.log_info(f"预设面板没出来，再点一次图标（{attempt + 1}/2）")
                    self.open_preset_panel()
                    boxes = self.wait_preset_ready(2.5)
                    if boxes:
                        break
            if not boxes:
                self.ensure_preset_alive("打开预设面板后没看到预设列表")
        self.ensure_preset_alive("准备找预设")
        for shot in range(2):
            if shot:
                # 第一枪没套上：面板可能还开着（点了取消）也可能已经收起，先看再决定开不开
                self.log_warning(f"预设「{self.current_preset}」第一枪没套上，补一枪")
                self._use_buttons_cache = None
                opened, boxes = self.preset_panel_state()
                if not opened:
                    self.open_preset_panel()
                    boxes = self.wait_preset_ready()
                if not boxes:
                    self.ensure_preset_alive("补枪时预设面板没出来")
            target, button = self.find_preset(chars, boxes)
            if target is None or button is None:
                self.ensure_preset_alive("没找到匹配的预设")
                self.dump_texts("没找到匹配的预设，当前屏幕文本")
                raise CannotFindException(f"预设列表里没有属性为 {sorted(chars)} 的预设")
            use_x = int(button.x + button.width / 2)
            use_y = int(button.y + button.height / 2)
            self.current_preset = (target.name or "").strip()
            self.click(use_x, use_y, after_sleep=0.0, name=f"使用预设 {self.current_preset}")
            # 弹窗/面板关闭都是即时反馈，不垫固定 sleep；「确定」由轮询里出现才点
            if self.confirm_preset_applied():
                self.save_preset_team(chars, self.current_preset)
                return
        self.log_warning(f"点了两枪「使用」，预设「{self.current_preset}」都没套上，这次不记录")
        self.dump_texts("使用预设没生效，当前屏幕文本")
        raise CannotFindException("点了「使用」但可上阵人数没满，阵容没套上，这次不记录")

    def wait_battle_begin(self, markers=("波次",), time_out=15.0):
        """等开战；期间顺手判「是不是已经被踢回 boss 选择页」，不等满超时。

        复用这一帧的文本（不额外多读一次屏）。被踢回时抛 BossInterrupted，
        交给 do_run 换 boss，并把这只 boss 记进本轮失效名单。
        """
        deadline = time.time() + max(1.0, float(time_out))
        while not self.stop_requested():
            names = self.screen_texts()
            if any(t in name for t in markers for name in names):
                return True
            if self.on_result_page(names):
                return True
            if any(t in name for t in ("追查异象", "世界发现") for name in names):
                raise BossInterrupted("点完「战斗」已经被踢回 boss 选择页")
            if time.time() >= deadline:
                return False
            self.sleep(0.3)
        return False

    def start_battle(self):
        # 动手前先处理掉可能还压着的配装冲突弹窗，否则这一下点在弹窗上
        if self.preset_popup_open():
            self.log_info("点「战斗」之前发现配装冲突弹窗还开着，先点掉它")
            self.click_popup_confirm("配装冲突确认(点战斗前)")
            self.wait_preset_popup_gone()
        self.click_rel(0.866, 0.872, after_sleep=START_BATTLE_SETTLE, name="战斗")
        if not self.wait_battle_begin(("波次", "获得战绩"), time_out=15):
            raise CannotFindException("点「战斗」后既没进战斗也没进结算")

    def wait_result(self, timeout):
        if not self.wait_until(lambda: self.on_result_page(), time_out=timeout):
            raise CannotFindException("等待战斗结算超时")
        self.sleep(0.3)

    def on_result_page(self, names=None):
        """是不是还停在结算页（获得战绩 / 异常排除 / 点击空白处返回 任一在）。"""
        names = self.screen_texts() if names is None else names
        return any(t in name for t in RESULT_MARKERS for name in names)

    def back_to_coop_page(self):
        """回到协战页。结算页连点点到回去；**在编队页就只点左上返回**，绝不在画面上乱点。

        用户口径：结算页点一次等 1 秒，一直点到返回协战页，不设总超时。
        之前不看页面就按结算页的空白落点连点，结果人还在编队页时把点全打在底部角色卡上。
        所以现在先判页面：
        - 编队页（可上阵人数 / 助战上阵 / 波次…）→ 只点左上返回箭头；
        - 结算页（点击空白处返回 / 获得战绩 / 异常排除…）→ 点那行字或三个空白落点；
        - 什么都判不出来 → 等一下再看，一下都不点。
        """
        tries = 0
        quiet = 0
        while not self.stop_requested() and tries < 12:
            self.invalidate_ocr()
            names = self.screen_texts()
            if any(("追查异象" in n) or ("世界发现" in n) for n in names):
                if tries:
                    self.log_info(f"结算页点了 {tries} 下，回到协战页")
                return
            if any(t in n for t in LINEUP_MARKERS for n in names):
                self.click_rel(LINEUP_BACK_POINT[0], LINEUP_BACK_POINT[1], after_sleep=0,
                               name=f"离开编队页({tries + 1}，点左上返回)")
                tries += 1
                # 点完等「编队页标记消失」，不再固定睡 1.3 秒（判据优先于时长）
                self.wait_until(
                    lambda: not any(t in n for t in LINEUP_MARKERS for n in self.screen_texts()),
                    time_out=3.0, settle_time=0)
                continue
            box = self.find_text("点击空白处返回", area=(0.2800, 0.7800, 0.7200, 0.9600), crop=True)
            on_result = any(m in n for m in RESULT_MARKERS for n in names)
            if box is not None:
                tries += 1
                self.click(box, after_sleep=0.0, name=f"点「点击空白处返回」({tries})")
            elif on_result:
                tries += 1
                point = RESULT_BLANK_POINTS[(tries - 1) % len(RESULT_BLANK_POINTS)]
                self.click_rel(point[0], point[1], after_sleep=0.0,
                               name=f"点空白返回({tries}，{point[0]:.2f},{point[1]:.2f})")
            else:
                quiet += 1
                if quiet % 5 == 1:
                    self.log_info("判不出当前页面（既不是编队也不是结算），先等一下，一下都不点")
                self.sleep(0.4)
                continue
            self.sleep(0.5)

        if tries >= 12:
            self.log_warning(f"回主页点了 {tries} 次还没有回主页，本轮先收工（S50）")
