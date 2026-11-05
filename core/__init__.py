"""爬虫核心：调度、抓取、抽取、落盘。

对外只需要 `run()` 和 `Adapter`。
"""

from .adapter import Adapter
from .fetch import Fetcher, FetchError, decode
from .runner import preview, run
from .storage import CsvSink, Dedupe

__all__ = ["Adapter", "Fetcher", "FetchError", "decode", "run", "preview", "CsvSink", "Dedupe"]
__version__ = "0.1.0"
