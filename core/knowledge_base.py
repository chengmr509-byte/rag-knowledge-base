"""RAG 知识中台 - 统一业务门面 KnowledgeBase。

三大核心知识库：
  - qingtian  (青田交建)：内部制度、红头文件、工程技术交底、计量台账、合同
  - standards (通用规范)：JTG规范、GB/GBT国标、图集、工法、部颁定额
  - personal  (个人专属)：投资研报、ETF波段策略、量化回测、个人笔记

提供：
- ingest(file_path, scenario)：单文件增量入库
- ingest_dir(dir_path, scenario)：目录批量入库
- search(query, scenario, top_k, rerank)：单库检索与重排
- search_multi(query, scenarios, top_k, rerank)：多库联合检索与重排
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Optional

from core.config import get_logger, get_settings
from core.utils import file_fingerprint
from core.loaders import load_file, SUPPORTED_SUFFIXES
from core.chunker import split_documents
from core.manifest import Manifest
from core.client_siliconflow import get_client
from core.vector_store import VectorStore

logger = get_logger(__name__)


class KnowledgeBase:
    """统一知识库门面，协调 加载 -> 切块 -> 向量化 -> 存储 的完整链路。"""

    def __init__(
        self,
        db_dir: Optional[str] = None,
        manifest_db: Optional[str] = None,
    ) -> None:
        self._settings = get_settings()
        self._manifest = Manifest(manifest_db)
        self._vector_store = VectorStore(db_dir)
        self._client = get_client()

    # ------------------------------------------------------------------ #
    # 入库                                                                 #
    # ------------------------------------------------------------------ #

    def ingest(
        self,
        file_path: str | Path,
        scenario: str,
        *,
        group: Optional[str] = None,
        force: bool = False,
        quark_path: str = "",
        quark_fingerprint: str = "",
    ) -> dict[str, Any]:
        """将单个文件增量入库到指定 scenario。

        Args:
            file_path: 本地文件路径（可以是 staging_cache/ 中的临时文件）。
            scenario: 知识库场景 ID。
            group: 可选显式指定的一级大类名（青田交建/通用规范/个人专属）。
            force: 强制重入库，忽略指纹比对。
            quark_path: 文件在网盘的原始路径（云端模式必填）。
                        如 /夸克网盘/05_知识库资料/公路工程/xxx.pdf
                        入库成功后记录到 metadata 和 manifest，
                        后续本地临时文件删除不影响溯源。
            quark_fingerprint: 网盘文件唯一指纹（size+modified hash）。
                               用于下次扫描网盘时比对是否变化，避免重复下载。

        Returns:
            状态字典：{"status": "skipped"|"ingested", "chunks": int, ...}
        """
        path = Path(file_path).resolve()
        if not path.exists():
            raise FileNotFoundError(f"文件不存在：{path}")

        fingerprint = file_fingerprint(path)
        cloud_mode = bool(quark_path)

        # ── 增量比对 ──────────────────────────────────────────────────────
        if not force:
            if cloud_mode:
                # 云端模式：按网盘路径 + 网盘指纹比对，无需看本地文件路径
                if quark_fingerprint and self._manifest.is_quark_unchanged(
                    scenario, quark_path, quark_fingerprint
                ):
                    logger.info(
                        "[跳过] 网盘文件未变化：%s [%s]", quark_path, scenario
                    )
                    return {
                        "status": "skipped",
                        "file": quark_path,
                        "scenario": scenario,
                        "chunks": 0,
                        "quark_path": quark_path,
                    }
            else:
                # 本地模式：按本地文件指纹比对
                if self._manifest.is_unchanged(scenario, path, fingerprint):
                    logger.info("[跳过] 文件未变化：%s [%s]", path.name, scenario)
                    return {
                        "status": "skipped",
                        "file": str(path),
                        "scenario": scenario,
                        "chunks": 0,
                    }

        display_name = quark_path or str(path)
        logger.info("[入库] %s → scenario=%s", Path(display_name).name, scenario)

        # 加载文档
        docs = load_file(path)
        if not docs:
            logger.warning("文件加载结果为空：%s", path.name)
            return {
                "status": "empty",
                "file": display_name,
                "scenario": scenario,
                "chunks": 0,
            }

        # 添加公共 metadata（含网盘来源信息）
        doc_id = fingerprint
        for doc in docs:
            doc["metadata"].setdefault("source", display_name)
            doc["metadata"].setdefault("file_name", Path(quark_path or path).name)
            doc["metadata"].setdefault("file_type", path.suffix.lower())
            if quark_path:
                # 云端模式：记录网盘原始路径，方便溯源
                doc["metadata"]["quark_path"] = quark_path

        # 切块
        chunks, chunk_ids = split_documents(docs, scenario_id=scenario, doc_id=doc_id)
        if not chunks:
            logger.warning("切块结果为空：%s", path.name)
            return {
                "status": "empty",
                "file": display_name,
                "scenario": scenario,
                "chunks": 0,
            }

        # 向量化
        texts = [c["page_content"] for c in chunks]
        vectors = self._client.embed_texts(texts)

        # 准备写入数据
        rows = []
        for chunk, vector, cid in zip(chunks, vectors, chunk_ids):
            row = {
                "chunk_id": cid,
                "text": chunk["page_content"],
                "metadata": chunk["metadata"],
                "vector": vector,
                "page_content": chunk["page_content"],
            }
            rows.append(row)

        # 清理旧 chunks（文件被修改时）
        if cloud_mode:
            old_record = self._manifest.get_by_quark_path(scenario, quark_path)
        else:
            old_record = self._manifest.get(scenario, path)
        if old_record and old_record.chunk_ids:
            self._vector_store.delete_chunks(scenario, old_record.chunk_ids, group=group)

        # 写入向量库
        written = self._vector_store.add_chunks(scenario, rows, group=group)

        # 更新清单（云端模式额外记录网盘指纹）
        self._manifest.upsert(
            scenario,
            path,
            fingerprint,
            chunk_ids,
            quark_path=quark_path,
            quark_fingerprint=quark_fingerprint,
        )

        logger.info(
            "[完成] %s → %d chunks 写入 [%s]（向量库新增 %d）",
            Path(display_name).name, len(chunk_ids), scenario, written,
        )
        result: dict[str, Any] = {
            "status": "ingested",
            "file": display_name,
            "scenario": scenario,
            "chunks": len(chunk_ids),
            "written": written,
        }
        if quark_path:
            result["quark_path"] = quark_path
        return result

    def ingest_dir(
        self,
        dir_path: str | Path,
        scenario: Optional[str] = None,
        *,
        force: bool = False,
    ) -> list[dict[str, Any]]:
        """扫描目录并批量入库。

        scenario 优先级：
        1. 显式传入 scenario
        2. 子目录名（data/raw_docs/<scenario>/file.txt）
        3. 默认值 "default"
        """
        root = Path(dir_path).resolve()
        if not root.is_dir():
            raise NotADirectoryError(f"不是目录：{root}")

        results: list[dict[str, Any]] = []
        for file_path in sorted(root.rglob("*")):
            if not file_path.is_file():
                continue
            if file_path.suffix.lower() not in SUPPORTED_SUFFIXES:
                continue
            if file_path.name.startswith("."):
                continue

            # 自动推断 scenario
            if scenario:
                sc = scenario
            else:
                # 相对于 root 的第一级子目录名作为 scenario
                try:
                    rel = file_path.relative_to(root)
                    sc = rel.parts[0] if len(rel.parts) > 1 else "default"
                except ValueError:
                    sc = "default"

            try:
                result = self.ingest(file_path, sc, force=force)
                results.append(result)
            except Exception as exc:
                logger.error("入库失败：%s - %s", file_path.name, exc)
                results.append(
                    {"status": "error", "file": str(file_path), "scenario": sc,
                     "chunks": 0, "error": str(exc)}
                )

        return results

    # ------------------------------------------------------------------ #
    # 检索                                                                 #
    # ------------------------------------------------------------------ #

    def search(
        self,
        query: str,
        scenario: str,
        top_k: int = 5,
        *,
        group: Optional[str] = None,
        rerank: bool = True,
        return_parent: bool = True,
    ) -> list[dict[str, Any]]:
        """向量检索 + 可选重排，返回 top_k 结果。

        Args:
            query: 查询文本。
            scenario: 检索的知识库场景。
            top_k: 最终返回结果数。
            group: 可选显式指定一级知识库大类。
            rerank: 是否启用重排（默认 True）。
            return_parent: 是否在结果中返回父块上下文（默认 True）。

        Returns:
            结果列表，每条包含 text, parent_content, score, metadata 等。
        """
        if not query.strip():
            return []

        # 检索候选数（rerank 时多取一些）
        recall_k = self._settings.rerank_top_k if rerank else top_k

        # 向量化查询
        query_vector = self._client.embed_query(query)

        # 向量检索
        raw_results = self._vector_store.search(scenario, query_vector, top_k=recall_k, group=group)
        if not raw_results:
            return []

        # 重排
        if rerank and len(raw_results) > 1:
            candidate_texts = [r.get("text", "") or r.get("parent_content", "") for r in raw_results]
            scored = self._client.rerank(query, candidate_texts, top_n=top_k)
            reranked = [raw_results[idx] for idx, _ in scored[:top_k]]
            scores = {idx: score for idx, score in scored}
        else:
            reranked = raw_results[:top_k]
            scores = {}

        # 格式化输出
        output: list[dict[str, Any]] = []
        for i, row in enumerate(reranked):
            item: dict[str, Any] = {
                "rank": i + 1,
                "text": row.get("text", ""),
                "score": scores.get(
                    raw_results.index(row) if row in raw_results else i, 0.0
                ),
                "file_name": row.get("file_name", ""),
                "file_type": row.get("file_type", ""),
                "scenario": row.get("scenario_id", scenario),
                "chunk_id": row.get("chunk_id", ""),
                "content_type": row.get("content_type", "text"),
            }
            if return_parent:
                item["parent_content"] = row.get("parent_content", "")

            # 解析 extra_json
            try:
                extra = json.loads(row.get("extra_json") or "{}")
                item["extra"] = extra
            except Exception:
                item["extra"] = {}

            output.append(item)

        return output

    def search_multi(
        self,
        query: str,
        scenarios: list[str],
        top_k: int = 5,
        *,
        rerank: bool = True,
        return_parent: bool = True,
    ) -> list[dict[str, Any]]:
        """多知识库联合检索 + 可选重排，返回全局 top_k 结果。

        策略：
          1. 对每个 scenario 各召回 recall_k 条候选
          2. 合并所有候选
          3. 若 rerank=True，使用 reranker 对合并候选重排取 top_k
          4. 若 rerank=False，按向量相似度分数降序取 top_k

        Args:
            query: 查询文本。
            scenarios: 要联合检索的知识库场景列表，如 ["qingtian", "standards"]。
            top_k: 最终返回结果数。
            rerank: 是否启用重排（默认 True）。
            return_parent: 是否在结果中返回父块上下文（默认 True）。

        Returns:
            结果列表，每条包含 text, parent_content, score, scenario, metadata 等。
        """
        if not query.strip() or not scenarios:
            return []

        recall_k = self._settings.rerank_top_k if rerank else top_k

        # 向量化查询（只计算一次）
        query_vector = self._client.embed_query(query)

        # 从每个 scenario 各召回候选
        all_raw: list[dict[str, Any]] = []
        for sc in scenarios:
            raw = self._vector_store.search(sc, query_vector, top_k=recall_k)
            # 标记来源 scenario
            for r in raw:
                r.setdefault("scenario_id", sc)
            all_raw.extend(raw)

        if not all_raw:
            return []

        # 重排
        if rerank and len(all_raw) > 1:
            candidate_texts = [r.get("text", "") or r.get("parent_content", "") for r in all_raw]
            scored = self._client.rerank(query, candidate_texts, top_n=top_k)
            reranked = [all_raw[idx] for idx, _ in scored[:top_k]]
            scores = {idx: score for idx, score in scored}
        else:
            # 按向量相似度降序排列（假设 vector_store 已按分数排序，合并后重排）
            reranked = all_raw[:top_k]
            scores = {}

        # 格式化输出
        output: list[dict[str, Any]] = []
        for i, row in enumerate(reranked):
            item_scenario = row.get("scenario_id", scenarios[0] if scenarios else "")
            item: dict[str, Any] = {
                "rank": i + 1,
                "text": row.get("text", ""),
                "score": scores.get(
                    all_raw.index(row) if row in all_raw else i, 0.0
                ),
                "file_name": row.get("file_name", ""),
                "file_type": row.get("file_type", ""),
                "scenario": item_scenario,
                "chunk_id": row.get("chunk_id", ""),
                "content_type": row.get("content_type", "text"),
            }
            if return_parent:
                item["parent_content"] = row.get("parent_content", "")

            # 解析 extra_json
            try:
                extra = json.loads(row.get("extra_json") or "{}")
                item["extra"] = extra
            except Exception:
                item["extra"] = {}

            output.append(item)

        return output

    def close(self) -> None:
        """关闭数据库连接（可选调用）。"""
        self._manifest.close()
