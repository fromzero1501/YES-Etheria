"""操作耗时监控：把每个原语的耗时按段收起来，下次点击前汇总一行。

为什么要它：日志里只有「left_click」和「截图方式」，看不出两次点击之间那 2 秒
到底花在抓帧、读屏还是睡眠上。这里在业务 mixin 上包一层（不改宿主），
每次点击前把上一段清零并打一行：

    动作段 2080 ms（最慢「抓帧」1680）｜抓帧 8×1680、读屏 6×135、睡眠 12×48、点击 1×12

开关是 ``EtheriaTaskMixin.DIAG_TALLY``（默认 True）；关掉只留原日志。

只记业务原语，不记宿主内部：``capture_frame`` 覆写后包住整段（里面含
``next_frame``），``read_boxes`` 包住一次裁图识别，``click`` 包住一次点击，
``sleep`` 包住业务层的每一次睡眠。
"""

import time


class Tally:
    """按原语名收集耗时；报告用整数毫秒，够看。"""

    __slots__ = ("spans", "since")

    def __init__(self):
        self.spans = {}
        self.since = time.perf_counter()

    def add(self, kind, ms):
        self.spans.setdefault(kind, []).append(ms)

    def reset(self):
        self.spans = {}
        self.since = time.perf_counter()

    def report(self):
        """一行汇总；这一段没有记录时返回空串。"""
        if not self.spans:
            return ""
        total = 0.0
        parts = []
        slowest_kind, slowest_ms = "", 0.0
        for kind, values in self.spans.items():
            spent = sum(values)
            total += spent
            if spent > slowest_ms:
                slowest_kind, slowest_ms = kind, spent
            parts.append(f"{kind} {len(values)}×{spent:.0f}")
        wall = (time.perf_counter() - self.since) * 1000.0
        return (f"动作段 {wall:.0f} ms（最慢「{slowest_kind}」{slowest_ms:.0f}）｜"
                + "、".join(parts))
