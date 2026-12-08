"""批任务用到的几个界面选项与配置键。

它们原本长在 Etheria 的 ``DailyBatchTask`` 里。Etheria 业务已经搬到软件外的
``etheria-reference``，但主页、确认框、定时启动这些共享页面仍要读写同一批字符串，
所以在这里留一份：页面不再 import 任何业务模块，存档里的旧值也照旧读得出来。
"""

#: 跑法：全跑 / 只跑没做的。
RUN_MODE_ALL = "all"
RUN_MODE_INCOMPLETE = "incomplete"

#: 「打开就自动跑」在哪儿跑。
AUTO_WHERE_KEY = "打开就跑在哪"
AUTO_WHERE_HERE = "在桌面跑"
AUTO_WHERE_CLONE = "在桌面分身跑"
AUTO_WHERE_OPTIONS = (AUTO_WHERE_HERE, AUTO_WHERE_CLONE)

#: 跑完什么时候关游戏。
CLOSE_WHEN_CLEAN = "全部成功才关"
CLOSE_WHEN_ALWAYS = "跑失败也关"
CLOSE_WHEN_OPTIONS = (CLOSE_WHEN_CLEAN, CLOSE_WHEN_ALWAYS)

#: 跑完关不关游戏、分身怎么关。
CLOSE_GAME_KEY = "完成日常后关闭游戏"
CLOSE_GAME_WHEN_KEY = "关闭游戏时机"
CLOSE_CLONE_KEY = "完成日常后关闭分身"
CLOSE_CLONE_HOW_KEY = "关闭分身方式"
CLOSE_CLONE_KEEP = "不关"
CLOSE_CLONE_JUST = "关闭游戏"
CLOSE_CLONE_MOVE = "在桌面重开"
CLOSE_CLONE_HOW_OPTIONS = (CLOSE_CLONE_JUST, CLOSE_CLONE_MOVE)
