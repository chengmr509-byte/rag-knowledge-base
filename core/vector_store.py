"""RAG 知识中台 - LanceDB 向量存储封装。

两级真实物理目录隔离架构：
  data/lancedb/
  ├── 青田交建/        <-- 一级知识库目录（对应 LanceDB 连接目录或子 DB）
  │   ├── kb_qingtian_finance.lance
  │   ├── kb_qingtian_engineering.lance
  │   └── ...
  ├── 通用规范/        <-- 一级知识库目录
  │   ├── kb_standards_engineering.lance
  │   ├── kb_standards_law.lance
  │   └── ...
  └── 个人专属/        <-- 一级知识库目录
      ├── kb_personal_investment.lance
      └── ...

支持根据一级大类（或根据 scenario 推导一级大类）分发到对应的 data/lancedb/<一级大类>/ 子目录中连接 LanceDB。
支持获取/创建对应一级大类目录下的二级物理分表。
提供优雅的数据迁移逻辑或自适应逻辑：如果 data/lancedb/ 下有遗留的 kb_*.lance，自动将其安全移动至对应一级大类目录下。
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import Any, Optional

import pyarrow as pa

from core.config import get_logger, get_settings

logger = get_logger(__name__)

# LanceDB 表名前缀
_TABLE_PREFIX = "kb_"

# 合法表名字符（字母数字下划线）
_SAFE_NAME_RE = re.compile(r"[^a-zA-Z0-9_]")

# 默认的三大一级知识库大类
MAIN_GROUPS = ("青田交建", "通用规范", "个人专属")

# 场景 ID 前缀与默认一级大类的映射规则
_PREFIX_GROUP_MAP = {
    "qingtian": "青田交建",
    "standards": "通用规范",
    "personal": "个人专属",
}


def _table_name(scenario_id: str) -> str:
    """将 scenario_id 映射为合法 LanceDB 表名（小写，非法字符替换为 _）。"""
    # 如果已经以 kb_ 开头，避免双重前缀
    sc = scenario_id.lower()
    if sc.startswith(_TABLE_PREFIX):
        sc = sc[len(_TABLE_PREFIX):]
    safe = _SAFE_NAME_RE.sub("_", sc)
    return f"{_TABLE_PREFIX}{safe}"


def resolve_group_and_table(scenario_id: str, group: Optional[str] = None) -> tuple[str, str]:
    """根据 scenario_id 和可选的 group 解析出一级知识库大类名和二级物理表名。

    Args:
        scenario_id: 场景标识符，如 'standards_law', 'qingtian_finance', '05_试验检测' 等。
        group: 可选显式指定的一级大类名，如 '青田交建'。

    Returns:
        (group_name, table_name)
    """
    clean_sc = scenario_id.strip()

    # 1. 如果显式指定了 group，直接使用
    if group:
        tname = _table_name(clean_sc)
        return group, tname

    # 2. 如果 clean_sc 包含斜杠（例如 '青田交建/05_试验检测' 或 '青田交建/kb_qingtian_safety'）
    if "/" in clean_sc:
        parts = clean_sc.split("/", 1)
        g = parts[0]
        t = parts[1]
        return g, _table_name(t)

    # 3. 按 scenario 前缀推导
    lower_sc = clean_sc.lower()
    for prefix, grp in _PREFIX_GROUP_MAP.items():
        if lower_sc.startswith(prefix):
            return grp, _table_name(clean_sc)

    # 4. 兜底策略：如果场景名本身就是一级大类名之一
    if clean_sc in MAIN_GROUPS:
        return clean_sc, _table_name(clean_sc)

    # 5. 最终兜底：归入通用规范
    return "通用规范", _table_name(clean_sc)



# --------------------------------------------------------------------------- #
# Arrow Schema                                                                 #
# --------------------------------------------------------------------------- #

def _build_schema(embedding_dim: int) -> pa.Schema:
    """构建 LanceDB 表的 Arrow Schema。"""
    return pa.schema(
        [
            pa.field("chunk_id", pa.string()),
            pa.field("parent_id", pa.string()),
            pa.field("scenario_id", pa.string()),
            pa.field("doc_id", pa.string()),
            pa.field("text", pa.string()),
            pa.field("parent_content", pa.string()),
            pa.field("file_name", pa.string()),
            pa.field("file_type", pa.string()),
            pa.field("source", pa.string()),
            pa.field("content_type", pa.string()),
            pa.field("extra_json", pa.string()),  # 其他 metadata 序列化为 JSON
            pa.field(
                "vector",
                pa.list_(pa.float32(), embedding_dim),
            ),
        ]
    )


# --------------------------------------------------------------------------- #
# VectorStore                                                                  #
# --------------------------------------------------------------------------- #

class VectorStore:
    """LanceDB 本地持久化向量库，支持两级物理目录隔离与动态自适应建表。
    
    结构：
      data/lancedb/
      ├── 青田交建/        <-- 一级知识库目录（对应 LanceDB 连接目录或子 DB）
      │   ├── kb_qingtian_finance.lance
      │   └── ...
      ├── 通用规范/        <-- 一级知识库目录
      │   ├── kb_standards_law.lance
      │   └── ...
      └── 个人专属/        <-- 一级知识库目录
          └── kb_personal_investment.lance
    """

    def __init__(self, db_dir: Optional[str] = None) -> None:
        import lancedb  # type: ignore

        settings = get_settings()
        self._base_dir = Path(db_dir or settings.lance_db_dir).resolve()
        self._base_dir.mkdir(parents=True, exist_ok=True)
        self._embedding_dim = settings.embedding_dim

        # 子库连接缓存：group_name -> lancedb connection
        self._group_conns: dict[str, Any] = {}
        # 表对象缓存：(group_name, table_name) -> table
        self._tables: dict[tuple[str, str], Any] = {}

        # 确保默认一级大类目录存在
        for g in MAIN_GROUPS:
            (self._base_dir / g).mkdir(parents=True, exist_ok=True)

        # 检查并自动执行平滑迁移逻辑（如 base_dir 下遗留的 kb_*.lance 安全移入对应一级目录）
        self._auto_migrate_legacy_tables()

    def _auto_migrate_legacy_tables(self) -> None:
        """平滑迁移逻辑：如果 base_dir 根目录下有遗留的 kb_*.lance，自动安全移动到对应一级大类子目录下。"""
        if not self._base_dir.exists():
            return

        for item in list(self._base_dir.iterdir()):
            if item.is_dir() and item.name.startswith(_TABLE_PREFIX) and item.name.endswith(".lance"):
                # 提取表名对应的 scenario
                # 例：kb_standards_law.lance -> standards_law
                sc_name = item.name[:-len(".lance")]
                if sc_name.startswith(_TABLE_PREFIX):
                    raw_sc = sc_name[len(_TABLE_PREFIX):]
                else:
                    raw_sc = sc_name

                group, tname = resolve_group_and_table(raw_sc)
                target_dir = self._base_dir / group
                target_dir.mkdir(parents=True, exist_ok=True)
                target_path = target_dir / item.name

                if not target_path.exists():
                    logger.info("检测到未迁移的旧向量表：%s，正在安全迁移至 %s ...", item, target_path)
                    shutil.move(str(item), str(target_path))
                    logger.info("迁移完成：%s -> %s", item.name, target_path)

    def _get_group_conn(self, group: str) -> Any:
        """获取指定一级大类子目录的 LanceDB 连接。"""
        import lancedb  # type: ignore

        if group not in self._group_conns:
            group_dir = self._base_dir / group
            group_dir.mkdir(parents=True, exist_ok=True)
            self._group_conns[group] = lancedb.connect(str(group_dir))
        return self._group_conns[group]

    # ------------------------------------------------------------------ #
    # 表管理                                                               #
    # ------------------------------------------------------------------ #

    def _get_or_create_table(self, scenario_id: str, group: Optional[str] = None) -> Any:
        grp, tname = resolve_group_and_table(scenario_id, group=group)
        cache_key = (grp, tname)
        if cache_key in self._tables:
            return self._tables[cache_key]

        conn = self._get_group_conn(grp)
        existing = conn.table_names()
        if tname in existing:
            tbl = conn.open_table(tname)
        else:
            schema = _build_schema(self._embedding_dim)
            tbl = conn.create_table(tname, schema=schema)
            logger.info("已在一级知识库 [%s] 下创建 LanceDB 表：%s", grp, tname)

        self._tables[cache_key] = tbl
        return tbl

    def table_names(self, group: Optional[str] = None) -> list[str]:
        """获取表名列表。
        
        如果指定 group，返回该一级大类下的表名列表；
        如果不指定，返回所有已知一级大类目录下的表名合集（兼容现有单层调用）。
        """
        if group:
            conn = self._get_group_conn(group)
            return conn.table_names()

        all_tables: list[str] = []
        # 扫描 base_dir 下的所有子目录
        for item in self._base_dir.iterdir():
            if item.is_dir() and not item.name.startswith("."):
                try:
                    conn = self._get_group_conn(item.name)
                    all_tables.extend(conn.table_names())
                except Exception:
                    pass
        return sorted(list(set(all_tables)))

    def get_table_location(self, scenario_id: str, group: Optional[str] = None) -> tuple[str, str]:
        """返回给定 scenario 所在的一级大类和物理表名。"""
        return resolve_group_and_table(scenario_id, group=group)

    # ------------------------------------------------------------------ #
    # 写入                                                                 #
    # ------------------------------------------------------------------ #

    def add_chunks(
        self,
        scenario_id: str,
        chunks: list[dict[str, Any]],  # {"text", "metadata", "vector"}
        group: Optional[str] = None,
    ) -> int:
        """批量追加 chunks 到对应一级大类目录下的 scenario 二级表，返回实际写入数量。

        若 chunk_id 已存在则跳过（基于 upsert 逻辑）。
        """
        if not chunks:
            return 0

        grp, tname = resolve_group_and_table(scenario_id, group=group)
        tbl = self._get_or_create_table(scenario_id, group=grp)

        # 查询已存在的 chunk_ids
        chunk_ids = [c["chunk_id"] for c in chunks]
        try:
            existing_ids: set[str] = set()
            id_list = ", ".join(f"'{cid}'" for cid in chunk_ids)
            existing = tbl.search().where(
                f"chunk_id IN ({id_list})", prefilter=True
            ).select(["chunk_id"]).limit(len(chunk_ids)).to_list()
            existing_ids = {r["chunk_id"] for r in existing}
        except Exception:
            existing_ids = set()

        new_chunks = [c for c in chunks if c["chunk_id"] not in existing_ids]
        if not new_chunks:
            logger.debug("所有 %d chunks 已存在，跳过写入", len(chunks))
            return 0

        rows = [_chunk_to_row(c, self._embedding_dim) for c in new_chunks]
        tbl.add(rows)
        logger.debug("写入 %d chunks 到 [%s/%s]", len(rows), grp, tname)
        return len(rows)

    def delete_chunks(self, scenario_id: str, chunk_ids: list[str], group: Optional[str] = None) -> None:
        """按 chunk_id 列表删除向量（用于重建时清理旧数据）。"""
        if not chunk_ids:
            return
        try:
            grp, tname = resolve_group_and_table(scenario_id, group=group)
            tbl = self._get_or_create_table(scenario_id, group=grp)
            id_list = ", ".join(f"'{cid}'" for cid in chunk_ids)
            tbl.delete(f"chunk_id IN ({id_list})")
            logger.debug("已删除 %d chunks from [%s/%s]", len(chunk_ids), grp, tname)
        except Exception as exc:
            logger.warning("删除 chunks 失败：%s", exc)

    # ------------------------------------------------------------------ #
    # 检索                                                                 #
    # ------------------------------------------------------------------ #

    def search(
        self,
        scenario_id: str,
        query_vector: list[float],
        top_k: int = 20,
        group: Optional[str] = None,
    ) -> list[dict[str, Any]]:
        """向量相似度检索，返回 top_k 结果，每条包含 chunk 全字段 + _distance。"""
        try:
            grp, tname = resolve_group_and_table(scenario_id, group=group)
            # 如果没有显式传 group，且表可能在其它组，先看当前推导组是否存在该表
            conn = self._get_group_conn(grp)
            if tname not in conn.table_names():
                # 检查其它一级目录是否有该表
                found_grp = None
                for candidate_grp in self._base_dir.iterdir():
                    if candidate_grp.is_dir() and not candidate_grp.name.startswith("."):
                        try:
                            c_conn = self._get_group_conn(candidate_grp.name)
                            if tname in c_conn.table_names():
                                found_grp = candidate_grp.name
                                break
                        except Exception:
                            pass
                if found_grp:
                    grp = found_grp

            tbl = self._get_or_create_table(scenario_id, group=grp)
            results = (
                tbl.search(query_vector)
                .limit(top_k)
                .to_list()
            )
            return results
        except Exception as exc:
            logger.error("向量检索失败 [%s]: %s", scenario_id, exc)
            return []


# --------------------------------------------------------------------------- #
# 辅助函数                                                                     #
# --------------------------------------------------------------------------- #

def _chunk_to_row(chunk: dict[str, Any], dim: int) -> dict[str, Any]:
    """将 chunk dict 转换为 LanceDB 行字典，vector 补齐/截断到 dim。"""
    import json

    meta = chunk.get("metadata") or {}
    vector = chunk.get("vector") or []

    # 补齐维度（不应该发生，防御性处理）
    if len(vector) < dim:
        vector = list(vector) + [0.0] * (dim - len(vector))
    vector = [float(x) for x in vector[:dim]]

    # 把不在 schema 里的 metadata 字段序列化到 extra_json
    schema_keys = {
        "chunk_id", "parent_id", "scenario_id", "doc_id",
        "file_name", "file_type", "source", "content_type", "parent_content",
    }
    extra = {k: v for k, v in meta.items() if k not in schema_keys}

    return {
        "chunk_id": str(chunk.get("chunk_id") or meta.get("chunk_id") or ""),
        "parent_id": str(meta.get("parent_id") or ""),
        "scenario_id": str(meta.get("scenario_id") or ""),
        "doc_id": str(meta.get("doc_id") or ""),
        "text": str(chunk.get("text") or chunk.get("page_content") or ""),
        "parent_content": str(meta.get("parent_content") or ""),
        "file_name": str(meta.get("file_name") or ""),
        "file_type": str(meta.get("file_type") or ""),
        "source": str(meta.get("source") or ""),
        "content_type": str(meta.get("content_type") or "text"),
        "extra_json": json.dumps(extra, ensure_ascii=False, default=str),
        "vector": vector,
    }
