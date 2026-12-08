from __future__ import annotations

import importlib
import ntpath
from functools import wraps

from src.game_path import get_launch_game_id, get_launcher_exe_names

_PATCH_MARKER = "_ok_etheria_starter_uri_enabled"


def starter_launch_uri() -> str:
    """伊瑟没有启动器协议，保留空实现以兼容旧调用。"""
    return ""


def starter_launch_arguments(game_cmd: object, arguments: str | None = None) -> str | None:
    """伊瑟没有启动器：原样返回调用方给的参数。"""
    command_path = str(game_cmd or "").strip().strip('"')
    launcher_names = {name.casefold() for name in get_launcher_exe_names() if name}
    if ntpath.basename(command_path).casefold() not in launcher_names:
        return arguments

    launch_uri = starter_launch_uri()
    if not launch_uri:
        return arguments
    return f'"{launch_uri}" {arguments}' if arguments else f'"{launch_uri}"' 


def enable_starter_launch_uri() -> None:
    """保留接线：伊瑟没有启动器，包装后参数不变。"""
    start_controller = importlib.import_module("ok.core.start_controller")
    current_execute = start_controller.execute
    if getattr(current_execute, _PATCH_MARKER, False):
        return

    start_controller.execute = wrap_starter_execute(current_execute)


def wrap_starter_execute(current_execute):
    """包装 ok-script 的 execute，不改变任何实际启动参数。"""

    @wraps(current_execute)
    def execute_with_starter_uri(game_cmd, arguments=None, start_method="start"):
        return current_execute(
            game_cmd,
            arguments=starter_launch_arguments(game_cmd, arguments),
            start_method=start_method,
        )

    setattr(execute_with_starter_uri, _PATCH_MARKER, True)
    return execute_with_starter_uri
