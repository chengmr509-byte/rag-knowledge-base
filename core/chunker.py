"""RAG 知识中台 - Parent-Child 双层切块器。

- 子块（child）：约 200 字，用于向量检索精确召回。
- 父块（parent）：约 800 字，保存在子块 metadata.parent_content 中，返回给 LLM 作上下文。
- Markdown：先按标题拆分，再递归字符切分，保留标题链路。
- 表格行：已是完整语义单元，不做二次字符切分。
"""

from __future__ import annotations

import re
from typing import Any

from core.config import get_logger, get_settings
from core.utils import stable_hash

logger = get_logger(__name__)

# 中英文混排分隔符，按粒度从大到小
CHINESE_SEPARATORS = [
    "\n\n",
    "\n",
    "。", "！", "？", "；",
    ";", ".", "!", "?",
    "，", ",",
    " ",
    "",
]

DocDict = dict[str, Any]  # {"page_content": str, "metadata": dict}


# --------------------------------------------------------------------------- #
# 轻量递归切分器（不依赖 LangChain）                                           #
# --------------------------------------------------------------------------- #

def _split_text(text: str, chunk_size: int, chunk_overlap: int) -> list[str]:
    """递归按 CHINESE_SEPARATORS 切分文本。

    先用最大粒度分隔符切，若片段仍超长，再递归用更小粒度切。
    最终每个片段 <= chunk_size（尽力保证，极端情况下单词不可切时允许超长）。
    chunk_overlap 指后一块重叠前一块的字符数。
    """
    if len(text) <= chunk_size:
        return [text] if text.strip() else []

    for sep in CHINESE_SEPARATORS:
        if sep == "":
            # 最后手段：强行按 chunk_size 切
            chunks = []
            start = 0
            while start < len(text):
                end = min(start + chunk_size, len(text))
                chunk = text[start:end]
                if chunk.strip():
                    chunks.append(chunk)
                start = end - chunk_overlap if end < len(text) else end
            return chunks

        parts = text.split(sep)
        if len(parts) <= 1:
            continue

        # 将短片段合并到 chunk_size 以内
        chunks: list[str] = []
        current = ""
        for part in parts:
            candidate = (current + sep + part) if current else part
            if len(candidate) <= chunk_size:
                current = candidate
            else:
                if current.strip():
                    # 若当前块仍过长，递归处理
                    if len(current) > chunk_size:
                        chunks.extend(_split_text(current, chunk_size, chunk_overlap))
                    else:
                        chunks.append(current)
                current = part
        if current.strip():
            if len(current) > chunk_size:
                chunks.extend(_split_text(current, chunk_size, chunk_overlap))
            else:
                chunks.append(current)

        if chunks:
            # 加入 overlap：后一块前面拼上前一块的最后 chunk_overlap 字符
            if chunk_overlap > 0:
                overlapped: list[str] = [chunks[0]]
                for i in range(1, len(chunks)):
                    suffix = chunks[i - 1][-chunk_overlap:]
                    overlapped.append(suffix + chunks[i])
                return overlapped
            return chunks

    return [text]


# --------------------------------------------------------------------------- #
# Markdown 标题解析                                                             #
# --------------------------------------------------------------------------- #

_MD_HEADER_RE = re.compile(r"^(#{1,3})\s+(.+)$", re.MULTILINE)


def _split_markdown_by_headers(text: str) -> list[DocDict]:
    """按 H1/H2/H3 标题将 Markdown 分段，每段携带标题链路 metadata。"""
    segments: list[DocDict] = []
    last_end = 0
    header_stack: list[tuple[int, str]] = []  # (level, title)

    matches = list(_MD_HEADER_RE.finditer(text))
    for match in matches:
        # 把上一段的内容（到本 header 之前）收集
        body = text[last_end : match.start()].strip()
        if body and header_stack:
            meta = _build_header_meta(header_stack)
            segments.append({"page_content": body, "metadata": meta})
        last_end = match.end()

        level = len(match.group(1))
        title = match.group(2).strip()
        # 维护标题栈：弹出同级或更低级的
        header_stack = [(l, t) for l, t in header_stack if l < level]
        header_stack.append((level, title))

    # 最后一段
    body = text[last_end:].strip()
    if body:
        meta = _build_header_meta(header_stack)
        segments.append({"page_content": body, "metadata": meta})

    if not segments:
        # 没有标题，整体当一段
        segments.append({"page_content": text, "metadata": {}})

    return segments


def _build_header_meta(stack: list[tuple[int, str]]) -> dict[str, str]:
    meta: dict[str, str] = {}
    for level, title in stack:
        key = {1: "h1", 2: "h2", 3: "h3"}.get(level, f"h{level}")
        meta[key] = title
    return meta


# --------------------------------------------------------------------------- #
# 主切块函数                                                                   #
# --------------------------------------------------------------------------- #

def split_documents(
    documents: list[DocDict],
    scenario_id: str = "",
    doc_id: str = "",
) -> tuple[list[DocDict], list[str]]:
    """对文档列表执行 Parent-Child 双层切块。

    Args:
        documents: load_file() 返回的 DocDict 列表。
        scenario_id: 知识库场景 ID，用于 chunk_id 计算。
        doc_id: 文档唯一 ID（通常为 file_fingerprint），用于 chunk_id 计算。

    Returns:
        (chunks, ids)：子块列表与对应 chunk_id 列表，长度相同。
    """
    settings = get_settings()
    parent_size = settings.parent_chunk_size
    parent_overlap = settings.parent_chunk_overlap
    child_size = settings.child_chunk_size
    child_overlap = settings.child_chunk_overlap

    chunks: list[DocDict] = []
    ids: list[str] = []

    for doc in documents:
        content: str = (doc.get("page_content") or "").strip()
        base_meta: dict[str, Any] = dict(doc.get("metadata") or {})
        file_type = str(base_meta.get("file_type", "")).lower()

        if not content:
            continue

        # ------------------------------------------------------------------- #
        # 表格行：禁止二次字符切分，直接作为一个 chunk                        #
        # ------------------------------------------------------------------- #
        if base_meta.get("content_type") == "table_row":
            parent_id = stable_hash(
                scenario_id, doc_id,
                base_meta.get("table_id"), base_meta.get("sheet_name"),
                base_meta.get("row_number"), content,
            )
            chunk_id = stable_hash(parent_id, content)
            meta = dict(base_meta)
            meta.update(
                {
                    "scenario_id": scenario_id,
                    "doc_id": doc_id,
                    "parent_id": parent_id,
                    "parent_content": content,
                    "chunk_id": chunk_id,
                }
            )
            chunks.append({"page_content": content, "metadata": meta})
            ids.append(chunk_id)
            continue

        # ------------------------------------------------------------------- #
        # Markdown：先按标题分段，再递归切父块 -> 子块                        #
        # ------------------------------------------------------------------- #
        if file_type == ".md":
            md_sections = _split_markdown_by_headers(content)
            parent_docs: list[DocDict] = []
            for section in md_sections:
                sec_text = section["page_content"]
                sec_meta = {**base_meta, **section["metadata"]}
                for parent_text in _split_text(sec_text, parent_size, parent_overlap):
                    parent_docs.append(
                        {"page_content": parent_text, "metadata": sec_meta}
                    )
        else:
            parent_docs = [
                {"page_content": t, "metadata": dict(base_meta)}
                for t in _split_text(content, parent_size, parent_overlap)
            ]

        # ------------------------------------------------------------------- #
        # 生成 parent-child 对                                                #
        # ------------------------------------------------------------------- #
        for parent_doc in parent_docs:
            parent_text = parent_doc["page_content"]
            parent_meta = parent_doc["metadata"]
            parent_id = stable_hash(scenario_id, doc_id, parent_text)

            for child_text in _split_text(parent_text, child_size, child_overlap):
                child_text = child_text.strip()
                if not child_text:
                    continue
                chunk_id = stable_hash(parent_id, child_text)
                meta = dict(parent_meta)
                meta.update(
                    {
                        "scenario_id": scenario_id,
                        "doc_id": doc_id,
                        "parent_id": parent_id,
                        "parent_content": parent_text,
                        "chunk_id": chunk_id,
                    }
                )
                chunks.append({"page_content": child_text, "metadata": meta})
                ids.append(chunk_id)

    logger.debug("切块完成：输入 %d 文档，输出 %d chunks", len(documents), len(chunks))
    return chunks, ids
