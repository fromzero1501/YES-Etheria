"""伊瑟（Etheria）业务层：照 ok-Etheria 的脚本重写，只住在这一个包里。

外壳（BaseEtheriaTask / compat / ui / utils / 30 个 Etheria 业务任务）一律不改；
本包只调用 BaseEtheriaTask 已有的原语（ocr、click、wait_until、press_and_confirm、
press_dismiss、capture_frame、sleep、tap_escape…）和 src.utils 里的框架件。
"""
