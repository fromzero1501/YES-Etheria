"""框架回城回调的入口（伊瑟）。

``BaseEtheriaTask._recovery_attr`` 只从 ``src.tasks.recovery`` 取
``home_now`` / ``recover_to_home``，取不到就给恒 False 的空实现。实现放在
业务包 ``src.tasks.etheria.recovery`` 里，这里只做一行转发 —— 框架的调用点
和业务的实现分开，业务以后怎么改都不用碰宿主。

删掉本文件即回到「取不到就跳过」的原状。
"""

from src.tasks.etheria.recovery import home_now, in_game_page, recover_to_home

__all__ = ["home_now", "in_game_page", "recover_to_home"]
