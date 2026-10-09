"""RAG 知识中台 - 配置加载模块。

从 .env 文件加载所有配置项，提供集中式日志记录设置。
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

# 项目根目录
PROJECT_ROOT = Path(__file__).parent.parent
ENV_FILE = PROJECT_ROOT / ".env"

# 加载 .env 文件
load_dotenv(ENV_FILE)


def get_logger(name: str, level: Optional[str] = None) -> logging.Logger:
    """获取带统一格式的模块级 Logger。"""
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        fmt = logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s - %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler.setFormatter(fmt)
        logger.addHandler(handler)

    log_level = level or os.getenv("LOG_LEVEL", "INFO").upper()
    logger.setLevel(getattr(logging, log_level, logging.INFO))
    return logger


class Settings:
    """集中管理所有配置项，支持 .env 与环境变量覆盖。"""

    def __init__(self) -> None:
        # SiliconFlow API
        self.siliconflow_api_key: str = os.getenv("SILICONFLOW_API_KEY", "")
        self.siliconflow_base_url: str = os.getenv(
            "SILICONFLOW_BASE_URL", "https://api.siliconflow.cn/v1"
        )
        self.embedding_model: str = os.getenv(
            "EMBEDDING_MODEL", "BAAI/bge-m3"
        )
        self.rerank_model: str = os.getenv(
            "RERANK_MODEL", "BAAI/bge-reranker-v2-m3"
        )
        self.embedding_batch_size: int = int(os.getenv("EMBEDDING_BATCH_SIZE", "16"))
        self.embedding_dim: int = int(os.getenv("EMBEDDING_DIM", "1024"))

        # 存储路径（若为相对路径，一律相对于 PROJECT_ROOT 解析，防止在其他工作目录下运行时散落文件）
        def _resolve_project_path(env_key: str, default_rel: str) -> str:
            val = os.getenv(env_key)
            if not val:
                return str((PROJECT_ROOT / default_rel).resolve())
            p = Path(val)
            if p.is_absolute():
                return str(p.resolve())
            return str((PROJECT_ROOT / p).resolve())

        self.lance_db_dir: str = _resolve_project_path(
            "LANCE_DB_DIR", "data/lancedb"
        )
        self.manifest_db_path: str = _resolve_project_path(
            "MANIFEST_DB_PATH", "data/manifest.db"
        )
        self.raw_docs_dir: str = _resolve_project_path(
            "RAW_DOCS_DIR", "data/raw_docs"
        )

        # 切块参数
        self.parent_chunk_size: int = int(os.getenv("PARENT_CHUNK_SIZE", "800"))
        self.parent_chunk_overlap: int = int(os.getenv("PARENT_CHUNK_OVERLAP", "100"))
        self.child_chunk_size: int = int(os.getenv("CHILD_CHUNK_SIZE", "200"))
        self.child_chunk_overlap: int = int(os.getenv("CHILD_CHUNK_OVERLAP", "30"))

        # 检索参数
        self.default_top_k: int = int(os.getenv("DEFAULT_TOP_K", "5"))
        self.rerank_top_k: int = int(os.getenv("RERANK_TOP_K", "20"))

        # Mock 模式（无 API Key 时自动启用）
        self.mock_embedding: bool = (
            os.getenv("MOCK_EMBEDDING", "").lower() in ("1", "true", "yes")
            or not self.siliconflow_api_key
        )

        # HTTP 代理（可选）
        self.http_proxy: str = os.getenv("HTTP_PROXY", "")
        self.https_proxy: str = os.getenv("HTTPS_PROXY", "")


_settings: Optional[Settings] = None


def get_settings() -> Settings:
    """获取全局 Settings 单例。"""
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def reset_settings() -> None:
    """重置 Settings 单例（主要用于测试）。"""
    global _settings
    _settings = None
