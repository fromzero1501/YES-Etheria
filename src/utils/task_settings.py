"""每个账号各有一套脚本设置（任务的参数文件）。

共享的：应用设置（Basic Options）、界面、热键、设备与捕获、自动停止、窗口大小、
游戏启动快捷方式。跟着账号走的：注册表里每个任务的配置文件，以及一键日常的执行
顺序（见 ``src/tasks/etheria/one_key_order.py``）。

账号 1 的脚本设置仍放在原来的 ``configs/<Task>.json``，老安装不需要迁移；别的账号
放在 ``configs/accounts/<id>/<Task>.json``，和它自己的记录文件同目录。

切号在界面线程、且没有任务在跑（``data.switch_account`` 遇到忙就拒绝）的时候做，
所以不会有定时器在切换途中的某一刻把旧账号的值写进新账号的文件：一次调用里
「先把旧账号落盘 → 再换指向 → 再读回来」，中间不让出线程。
"""

from __future__ import annotations

from pathlib import Path

from ok.util.config import Config
from ok.util.file import get_relative_path, read_json_file, write_json_file

from src.utils import accounts


def _configs(tasks) -> list:
    """(task, config) —— 只认 ok 的 Config，别的东西一概不碰。"""
    pairs = []
    for task in tasks:
        config = getattr(task, "config", None)
        if isinstance(config, Config):
            pairs.append((task, config))
    return pairs


def base_path(task) -> Path:
    """账号 1 存这个任务设置的地方；文件名就是 ``Config`` 用的那个名字。"""
    return Path(get_relative_path(Config.config_folder, f"{type(task).__name__}.json"))


def scoped_path(task, account_id: str) -> Path:
    """这个任务在指定账号下存哪：账号 1 是原文件，别的账号在它自己的文件夹里。"""
    return Path(accounts.scoped(base_path(task), account_id))


def flush(tasks) -> None:
    """把内存里的值写回它自己所属账号的文件。"""
    for _task, config in _configs(tasks):
        config.save_file()


def apply(account_id: str, tasks) -> None:
    """让每个任务都指向 ``account_id`` 的文件，并把值读进来。

    还没有文件的账号，以「上一个账号当前这套」为起点（新账号拿到的是能直接用的
    设置，不是出厂默认值）。中途任何一步失败，所有指向和值都放回原处再往上抛。
    """
    pairs = _configs(tasks)
    saved = [(config, str(config.config_file), dict(config)) for _task, config in pairs]
    try:
        for task, config in pairs:
            target = scoped_path(task, account_id)
            if not target.exists():
                write_json_file(str(target), dict(config))
            config.config_file = str(target)
            raw = read_json_file(str(target))
            if not isinstance(raw, dict):
                # 读不出来（被占用、内容坏了）就当刚写进去的那份为准，别丢设置。
                write_json_file(str(target), dict(config))
                continue
            values = dict(config.default)
            values.update(raw)
            before = dict(config)
            dict.clear(config)
            dict.update(config, values)
            if dict(config) != before:
                config.save_file()
    except (OSError, ValueError):
        for config, path, values in saved:
            config.config_file = path
            dict.clear(config)
            dict.update(config, values)
        raise
