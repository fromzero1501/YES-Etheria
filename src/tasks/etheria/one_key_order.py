"""一键完成日常的执行顺序：任务设定页上拖出来的先后。

只存「谁在谁前面」，不存别的：文件是类名数组，落在 configs/etheria_one_key_order.json。

谁读它：
- 任务设定页（src/ui/shell/etheria_task_page.py）按它排左列表，所以「照左边的顺序跑」是真的；
- 一键日常（EtheriaDailyBatchTask）按它排要跑的任务。

文件不存在、内容坏掉、或者为空，都当成「没排过」：此时完全按注册顺序
（也就是 src/config.py 里 onetime_tasks 的书写顺序），行为和加这个文件之前一致。
"""

import json
from pathlib import Path

#: src/tasks/etheria/one_key_order.py -> 项目根
ROOT = Path(__file__).resolve().parents[3]

#: 顺序文件。删掉它就回到注册顺序。
PATH = ROOT / "configs" / "etheria_one_key_order.json"


def path() -> Path:
    """这个账号的顺序表在哪：账号 1 就是 ``PATH``，别的账号在自己文件夹里。

    脚本设置跟着账号走（见 ``src/utils/task_settings.py``），顺序也算脚本设置，
    所以按 ``accounts.scoped`` 的规矩落盘。
    """
    from src.utils import accounts

    return Path(accounts.scoped(PATH))



def key_of(task) -> str:
    """任务在顺序表里的名字：类名（和勾选键用的是同一个）。"""
    return type(task).__name__


def load() -> list:
    """读保存的顺序；读不出来就是空表。"""
    try:
        raw = json.loads(path().read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(raw, list):
        return []
    return [str(name) for name in raw if isinstance(name, str)]


def save(names) -> list:
    """写顺序，顺手去重去空；返回真正写下去的那份。"""
    kept = []
    for name in names:
        name = str(name)
        if name and name not in kept:
            kept.append(name)
    try:
        target = path()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(kept, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        return load()
    return kept


def apply(tasks) -> list:
    """按保存的顺序重排；没写过的任务按传进来的顺序补到末尾。"""
    tasks = list(tasks)
    order = load()
    if not order:
        return tasks
    rank = {name: index for index, name in enumerate(order)}
    head = [task for task in tasks if key_of(task) in rank]
    tail = [task for task in tasks if key_of(task) not in rank]
    head.sort(key=lambda task: rank[key_of(task)])
    return head + tail
