"""RAG 知识中台 - 硅基流动 API 客户端。

封装：
- BAAI/bge-m3 向量化（批处理 batch=16，指数退避重试）
- BAAI/bge-reranker-v2-m3 重排打分

若无 API Key 或 mock_embedding=True，自动降级为 mock 模式（随机/零向量），
支持纯本地单元测试无需网络。
"""

from __future__ import annotations

import hashlib
import os
import random
import time
from typing import Optional

import requests

from core.config import get_logger, get_settings

logger = get_logger(__name__)


# --------------------------------------------------------------------------- #
# Mock 向量（本地自测用）                                                      #
# --------------------------------------------------------------------------- #

def _mock_embedding(text: str, dim: int) -> list[float]:
    """基于文本内容哈希生成确定性伪向量，同文本产生同向量。"""
    seed = int(hashlib.md5(text.encode("utf-8")).hexdigest(), 16) % (2**32)
    rng = random.Random(seed)
    vec = [rng.gauss(0, 1) for _ in range(dim)]
    # L2 归一化
    norm = sum(x * x for x in vec) ** 0.5 or 1.0
    return [x / norm for x in vec]


def _mock_rerank_score(query: str, text: str) -> float:
    """简单基于词重叠估计相关性（mock 模式）。"""
    q_words = set(query.lower().split())
    t_words = set(text.lower().split())
    if not q_words:
        return 0.0
    overlap = len(q_words & t_words) / len(q_words)
    return min(overlap + 0.1, 1.0)


# --------------------------------------------------------------------------- #
# 真实 API 调用                                                                #
# --------------------------------------------------------------------------- #

class SiliconFlowClient:
    """硅基流动 API 轻量封装，支持 mock 降级。"""

    def __init__(self) -> None:
        self._settings = get_settings()
        self._session = requests.Session()
        if self._settings.http_proxy:
            self._session.proxies = {
                "http": self._settings.http_proxy,
                "https": self._settings.https_proxy or self._settings.http_proxy,
            }

    @property
    def mock_mode(self) -> bool:
        return self._settings.mock_embedding

    # ------------------------------------------------------------------ #
    # 向量化                                                               #
    # ------------------------------------------------------------------ #

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """批量向量化文本列表，返回与输入等长的向量列表。

        自动按 batch_size 分批，网络错误时指数退避重试 3 次。
        mock 模式直接返回伪向量。
        """
        if not texts:
            return []
        if self.mock_mode:
            dim = self._settings.embedding_dim
            return [_mock_embedding(t, dim) for t in texts]

        batch_size = self._settings.embedding_batch_size
        results: list[list[float]] = []
        for i in range(0, len(texts), batch_size):
            batch = texts[i : i + batch_size]
            results.extend(self._embed_batch(batch))
        return results

    def embed_query(self, query: str) -> list[float]:
        """单条查询向量化（检索时调用）。"""
        return self.embed_texts([query])[0]

    def _embed_batch(
        self, texts: list[str], max_retries: int = 3
    ) -> list[list[float]]:
        """调用 /embeddings 端点，失败时指数退避重试。"""
        url = f"{self._settings.siliconflow_base_url}/embeddings"
        headers = {
            "Authorization": f"Bearer {self._settings.siliconflow_api_key}",
            "Content-Type": "application/json",
        }
        payload = {"model": self._settings.embedding_model, "input": texts}

        for attempt in range(1, max_retries + 1):
            try:
                resp = self._session.post(url, json=payload, headers=headers, timeout=60)
                resp.raise_for_status()
                data = resp.json()
                # 按 index 排序确保顺序正确
                items = sorted(data["data"], key=lambda x: x["index"])
                return [item["embedding"] for item in items]
            except Exception as exc:
                wait = 2**attempt
                if attempt == max_retries:
                    raise RuntimeError(
                        f"Embedding API 连续失败 {max_retries} 次：{exc}"
                    ) from exc
                logger.warning(
                    "Embedding 第 %d 次失败，%ds 后重试：%s", attempt, wait, exc
                )
                time.sleep(wait)

        return []  # unreachable

    # ------------------------------------------------------------------ #
    # 重排                                                                 #
    # ------------------------------------------------------------------ #

    def rerank(
        self,
        query: str,
        documents: list[str],
        top_n: Optional[int] = None,
    ) -> list[tuple[int, float]]:
        """对候选文档重排打分，返回 [(original_index, score), ...] 按分降序。

        mock 模式使用词重叠估计。
        """
        if not documents:
            return []
        if self.mock_mode:
            scored = [
                (i, _mock_rerank_score(query, doc))
                for i, doc in enumerate(documents)
            ]
            scored.sort(key=lambda x: x[1], reverse=True)
            return scored[:top_n] if top_n else scored

        url = f"{self._settings.siliconflow_base_url}/rerank"
        headers = {
            "Authorization": f"Bearer {self._settings.siliconflow_api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": self._settings.rerank_model,
            "query": query,
            "documents": documents,
            "top_n": top_n or len(documents),
            "return_documents": False,
        }
        max_retries = 3
        for attempt in range(1, max_retries + 1):
            try:
                resp = self._session.post(url, json=payload, headers=headers, timeout=60)
                resp.raise_for_status()
                data = resp.json()
                results = data.get("results", [])
                scored = [(r["index"], r["relevance_score"]) for r in results]
                scored.sort(key=lambda x: x[1], reverse=True)
                return scored[:top_n] if top_n else scored
            except Exception as exc:
                wait = 2**attempt
                if attempt == max_retries:
                    raise RuntimeError(
                        f"Rerank API 连续失败 {max_retries} 次：{exc}"
                    ) from exc
                logger.warning(
                    "Rerank 第 %d 次失败，%ds 后重试：%s", attempt, wait, exc
                )
                time.sleep(wait)

        return []


# 全局单例
_client: Optional[SiliconFlowClient] = None


def get_client() -> SiliconFlowClient:
    """获取 SiliconFlowClient 全局单例。"""
    global _client
    if _client is None:
        _client = SiliconFlowClient()
    return _client


def reset_client() -> None:
    """重置客户端单例（测试用）。"""
    global _client
    _client = None
