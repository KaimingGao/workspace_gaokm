"""测试包导入时隔离新闻库，避免 unittest 打进 data/store/news.db。"""

import os
import tempfile

# 同一进程里先 import torch 再 import lightgbm 会加载两份 libomp。
from core.libomp_pin import pin_lightgbm_libomp

pin_lightgbm_libomp(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("QUANTLAB_NEWS_ARCHIVE_POLL", "0")
os.environ.setdefault("QUANTLAB_NEWS_ARCHIVE_INTERVAL", "0")
os.environ.setdefault(
    "QUANTLAB_NEWS_ARCHIVE_DIR",
    tempfile.mkdtemp(prefix="ql-news-archive-"),
)
