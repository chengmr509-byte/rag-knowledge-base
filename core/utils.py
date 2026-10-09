"""RAG 知识中台 - 通用工具函数。

提供 stable_hash、文件指纹、文本清洗等工具，被其他模块复用。
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path


def stable_hash(*parts: object) -> str:
    """根据任意值创建稳定的 SHA-256 十六进制摘要。

    用于生成 chunk_id、doc_id、manifest key 等所有需要确定性 ID 的场景。
    None 值统一映射为空字符串，分隔符使用 '||' 避免歧义。
    """
    raw = "||".join("" if part is None else str(part) for part in parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def file_fingerprint(path: str | Path) -> str:
    """根据路径、修改时间（纳秒）和文件大小生成本地文件指纹。

    用于增量入库时判断文件是否发生变化，避免重复处理未更改文件。
    """
    p = Path(path)
    stat = p.stat()
    return stable_hash(str(p.resolve()), stat.st_mtime_ns, stat.st_size)


def clean_text(text: str) -> str:
    """对文本做基础清洗：规范化 Unicode、去掉控制字符、合并多余空白行。

    不对中文分词或截断，保留原有换行结构。
    """
    # Unicode NFC 规范化，统一全半角、合字等
    text = unicodedata.normalize("NFC", text)
    # 移除 ASCII 控制字符（保留 \n \r \t）
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    # 合并超过两个连续空行
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def utc_now() -> str:
    """返回当前 UTC 时间的 ISO 格式字符串，用于 manifest 时间戳。"""
    return datetime.now(timezone.utc).isoformat()


def ensure_dir(path: str | Path) -> Path:
    """确保目录存在，不存在时递归创建，返回 Path 对象。"""
    p = Path(path)
    p.mkdir(parents=True, exist_ok=True)
    return p
