"""回主城的框架回调（伊瑟）。

``BaseEtheriaTask._recovery_attr`` 从 ``src.tasks.recovery`` 取 ``home_now`` /
``recover_to_home``，取不到就给恒 False 的空实现 —— 旧业务的实现搬出去之后
一直走的就是这条空实现。这里按伊瑟自己的原语补回来：

  - 判「在不在主城」直接用 ``EtheriaTaskMixin.is_main()``（四入口读到两处）；
  - 退回去用 ``exit_to_main()``（关菜单 -> ESC 逐级退 -> 复核），没有 mixin 的任务
    退化成纯 ESC 兜底。

没有新增坐标、没有新增模板；删掉本文件即回到「取不到就跳过」的原状。
"""

from __future__ import annotations

# 没有 EtheriaTaskMixin 的调用方（理论上只有 Etheria 遗留任务）用 ESC 兜底的轮数
ESCAPE_ROUNDS = 6


def home_now(task) -> bool:
    """现在就站在主城。"""
    judge = getattr(task, "is_main", None)
    if not callable(judge):
        return False
    try:
        return bool(judge())
    except Exception:
        return False


def in_game_page(task) -> bool:
    """在游戏内的某个界面：主城、侧边菜单、或任意带底部导航的页面。

    只用来回答「要不要恢复」，判据取的都是业务包里已有的词，不新增模板。
    """
    if home_now(task):
        return True
    menu = getattr(task, "menu_visible", None)
    if callable(menu):
        try:
            if menu():
                return True
        except Exception:
            pass
    reader = getattr(task, "screen_texts", None)
    if not callable(reader):
        return False
    try:
        names = reader() or []
    except Exception:
        return False
    hits = 0
    for word in IN_GAME_HINTS:
        if any(word in str(name) for name in names):
            hits += 1
    return hits >= 2


def recover_to_home(task, attempts: int = 3) -> bool:
    """从任意界面退回主城；已经在主城就直接返回 True。"""
    if home_now(task):
        return True
    exit_main = getattr(task, "exit_to_main", None)
    if callable(exit_main):
        try:
            return bool(exit_main())
        except Exception:
            return False
    # 没有 mixin：纯 ESC 兜底，宁可多按几次也不要停在半路
    escape = getattr(task, "tap_escape", None)
    if not callable(escape):
        return False
    for _ in range(max(1, int(attempts)) * ESCAPE_ROUNDS):
        if home_now(task):
            return True
        try:
            escape(after_sleep=0.8)
        except Exception:
            return False
    return home_now(task)


# 底部导航 / 主页上稳定出现的词，用来判「已经在游戏里」
IN_GAME_HINTS = ("挑战", "超链", "竞技", "商店", "活动", "邮件", "通行证", "成就", "图鉴", "异格")
