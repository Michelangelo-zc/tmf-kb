"""日志初始化。

约定：**所有诊断信息走 stderr，stdout 只留给人看的结果**。
这样 `tmfkb doctor > report.txt` 得到的是干净的报表，日志不会混进去；
后面把抓取结果管道给别的程序时也不会被日志污染。

正式运行时日志还会同时写 <data_dir>/logs/，第 2 步接入。
"""

from __future__ import annotations

import logging
import sys

_FORMAT = "%(asctime)s %(levelname)-5s %(name)s | %(message)s"


def setup_logging(verbose: bool = False) -> None:
    root = logging.getLogger()

    # 可重复调用（测试里会连续调），先清掉旧的 handler
    for handler in list(root.handlers):
        root.removeHandler(handler)

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(_FORMAT, datefmt="%H:%M:%S"))
    root.addHandler(handler)
    root.setLevel(logging.DEBUG if verbose else logging.INFO)

    # requests/urllib3 在 DEBUG 下会吐出整段连接日志，噪声太大，压到 WARNING
    for noisy in ("urllib3", "requests"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
