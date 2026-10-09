"""RAG 知识中台 - SQLite 增量清单。

记录每个已入库文件的路径、内容指纹、scenario_id 和生成的 chunk_ids。
支持 is_unchanged 比对，实现增量入库秒级跳过已处理文件。

v2 改进：
- 新增 quark_path 字段：记录文件在夸克网盘的原始路径
- 新增 quark_fingerprint 字段：记录网盘文件的唯一标识（etag/hash/size+mtime），
  用于下次扫描网盘时直接比对，避免重复下载大文件
- make_key 支持 quark_path 作为主键来源（云端模式下本地路径为暂存临时路径）
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from core.config import get_logger, get_settings
from core.utils import stable_hash, utc_now

logger = get_logger(__name__)


# --------------------------------------------------------------------------- #
# 数据模型                                                                     #
# --------------------------------------------------------------------------- #

@dataclass
class ManifestRecord:
    """清单中的一条文件记录。"""

    key: str
    scenario_id: str
    file_path: str
    fingerprint: str
    chunk_ids: list[str] = field(default_factory=list)
    updated_at: str = ""
    # v2 新增：网盘元信息（云端源文件存储，本地零死重）
    quark_path: str = ""          # 网盘原始路径，如 /夸克网盘/05_知识库资料/公路工程/xxx.pdf
    quark_fingerprint: str = ""   # 网盘文件唯一标识（etag 或 size+modified 组合 hash）

    def to_row(self) -> dict[str, Any]:
        return {
            "manifest_key": self.key,
            "scenario_id": self.scenario_id,
            "file_path": self.file_path,
            "fingerprint": self.fingerprint,
            "chunk_ids_json": json.dumps(self.chunk_ids, ensure_ascii=False),
            "updated_at": self.updated_at,
            "quark_path": self.quark_path,
            "quark_fingerprint": self.quark_fingerprint,
        }

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "ManifestRecord":
        chunk_ids = json.loads(row["chunk_ids_json"] or "[]")
        if not isinstance(chunk_ids, list):
            chunk_ids = []
        # 兼容旧库（无 quark_path/quark_fingerprint 列）
        try:
            quark_path = row["quark_path"] or ""
        except (IndexError, KeyError):
            quark_path = ""
        try:
            quark_fingerprint = row["quark_fingerprint"] or ""
        except (IndexError, KeyError):
            quark_fingerprint = ""
        return cls(
            key=row["manifest_key"],
            scenario_id=row["scenario_id"],
            file_path=row["file_path"],
            fingerprint=row["fingerprint"],
            chunk_ids=[str(x) for x in chunk_ids],
            updated_at=row["updated_at"],
            quark_path=quark_path,
            quark_fingerprint=quark_fingerprint,
        )


# --------------------------------------------------------------------------- #
# SQLite Manifest                                                              #
# --------------------------------------------------------------------------- #

class Manifest:
    """SQLite 文件清单，支持增量比对与批量查询。"""

    _DDL = """
    CREATE TABLE IF NOT EXISTS kb_manifest (
        manifest_key      TEXT PRIMARY KEY,
        scenario_id       TEXT NOT NULL,
        file_path         TEXT NOT NULL,
        fingerprint       TEXT NOT NULL,
        chunk_ids_json    TEXT NOT NULL DEFAULT '[]',
        updated_at        TEXT NOT NULL,
        quark_path        TEXT NOT NULL DEFAULT '',
        quark_fingerprint TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX IF NOT EXISTS idx_manifest_scenario
        ON kb_manifest (scenario_id);
    CREATE INDEX IF NOT EXISTS idx_manifest_path
        ON kb_manifest (file_path);
    CREATE INDEX IF NOT EXISTS idx_manifest_quark_path
        ON kb_manifest (quark_path);
    """

    # 旧库迁移：为已存在的表添加新列（幂等）
    _MIGRATE_DDL = [
        "ALTER TABLE kb_manifest ADD COLUMN quark_path TEXT NOT NULL DEFAULT '';",
        "ALTER TABLE kb_manifest ADD COLUMN quark_fingerprint TEXT NOT NULL DEFAULT '';",
        "CREATE INDEX IF NOT EXISTS idx_manifest_quark_path ON kb_manifest (quark_path);",
    ]

    def __init__(self, db_path: Optional[str] = None) -> None:
        settings = get_settings()
        self._db_path = Path(db_path or settings.manifest_db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn: Optional[sqlite3.Connection] = None
        self._ensure_schema()

    # ------------------------------------------------------------------ #
    # 连接管理                                                             #
    # ------------------------------------------------------------------ #

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
        return self._conn

    def _ensure_schema(self) -> None:
        conn = self._get_conn()
        # 1. 先尝试幂等迁移（旧库新增列），避免 executescript 中 CREATE TABLE
        #    遇到旧库已有同名表但缺少新列时出错
        for stmt in self._MIGRATE_DDL:
            try:
                conn.execute(stmt)
                conn.commit()
            except sqlite3.OperationalError:
                # 列/索引已存在，忽略
                pass
        # 2. 执行完整 DDL（CREATE TABLE IF NOT EXISTS 是幂等的）
        conn.executescript(self._DDL)
        conn.commit()

    def close(self) -> None:
        if self._conn:
            self._conn.close()
            self._conn = None

    # ------------------------------------------------------------------ #
    # 主键生成                                                             #
    # ------------------------------------------------------------------ #

    @staticmethod
    def make_key(scenario_id: str, file_path: str | Path) -> str:
        """生成清单主键（scenario + 绝对路径 → SHA-256）。

        本地模式：file_path 为本地绝对路径。
        云端模式：file_path 传入网盘路径（quark_path），保证跨机器唯一性。
        """
        return stable_hash(scenario_id, str(file_path))

    @staticmethod
    def make_key_for_quark(scenario_id: str, quark_path: str) -> str:
        """为网盘文件生成清单主键（与本地路径无关）。

        用于云端同步模式：本地暂存文件删除后，下次扫描网盘仍能通过
        quark_path 找到已入库记录，避免重复下载。
        """
        return stable_hash(scenario_id, "quark://", quark_path)

    # ------------------------------------------------------------------ #
    # 核心接口                                                             #
    # ------------------------------------------------------------------ #

    def get(
        self, scenario_id: str, file_path: str | Path
    ) -> Optional[ManifestRecord]:
        """查询单条记录（按本地路径），未入库返回 None。"""
        key = self.make_key(scenario_id, file_path)
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM kb_manifest WHERE manifest_key = ?", (key,)
        ).fetchone()
        return ManifestRecord.from_row(row) if row else None

    def get_by_quark_path(
        self, scenario_id: str, quark_path: str
    ) -> Optional[ManifestRecord]:
        """通过网盘路径查询已入库记录（云端模式核心接口）。

        下次扫描网盘时，用此接口判断某网盘文件是否已入库，
        避免重复下载大文件。
        """
        key = self.make_key_for_quark(scenario_id, quark_path)
        conn = self._get_conn()
        row = conn.execute(
            "SELECT * FROM kb_manifest WHERE manifest_key = ?", (key,)
        ).fetchone()
        return ManifestRecord.from_row(row) if row else None

    def is_unchanged(
        self, scenario_id: str, file_path: str | Path, fingerprint: str
    ) -> bool:
        """检查文件指纹是否与清单一致（用于增量跳过）。"""
        record = self.get(scenario_id, file_path)
        return bool(record and record.fingerprint == fingerprint)

    def is_quark_unchanged(
        self, scenario_id: str, quark_path: str, quark_fingerprint: str
    ) -> bool:
        """检查网盘文件指纹是否与清单一致（云端模式增量跳过核心）。

        Args:
            scenario_id: 知识库场景。
            quark_path: 网盘文件路径（如 /夸克网盘/05_知识库资料/公路工程/xxx.pdf）。
            quark_fingerprint: 网盘文件指纹（由 size + modified 组合 hash 生成）。

        Returns:
            True 表示网盘文件未变化，直接跳过下载；False 表示需要重新拉取。
        """
        record = self.get_by_quark_path(scenario_id, quark_path)
        return bool(record and record.quark_fingerprint == quark_fingerprint)

    def upsert(
        self,
        scenario_id: str,
        file_path: str | Path,
        fingerprint: str,
        chunk_ids: list[str],
        *,
        quark_path: str = "",
        quark_fingerprint: str = "",
    ) -> None:
        """插入或更新清单记录。

        云端模式：同时传入 quark_path 和 quark_fingerprint，
        以便下次扫描时可通过网盘路径快速比对。
        """
        # 云端模式：主键基于 quark_path 以保证跨机器唯一
        if quark_path:
            key = self.make_key_for_quark(scenario_id, quark_path)
            stored_file_path = quark_path  # file_path 字段存网盘路径
        else:
            key = self.make_key(scenario_id, file_path)
            stored_file_path = str(Path(file_path).resolve())

        record = ManifestRecord(
            key=key,
            scenario_id=scenario_id,
            file_path=stored_file_path,
            fingerprint=fingerprint,
            chunk_ids=chunk_ids,
            updated_at=utc_now(),
            quark_path=quark_path,
            quark_fingerprint=quark_fingerprint,
        )
        conn = self._get_conn()
        conn.execute(
            """
            INSERT INTO kb_manifest
                (manifest_key, scenario_id, file_path, fingerprint,
                 chunk_ids_json, updated_at, quark_path, quark_fingerprint)
            VALUES
                (:manifest_key, :scenario_id, :file_path, :fingerprint,
                 :chunk_ids_json, :updated_at, :quark_path, :quark_fingerprint)
            ON CONFLICT(manifest_key) DO UPDATE SET
                scenario_id       = excluded.scenario_id,
                file_path         = excluded.file_path,
                fingerprint       = excluded.fingerprint,
                chunk_ids_json    = excluded.chunk_ids_json,
                updated_at        = excluded.updated_at,
                quark_path        = excluded.quark_path,
                quark_fingerprint = excluded.quark_fingerprint
            """,
            record.to_row(),
        )
        conn.commit()
        label = quark_path or Path(file_path).name if file_path else stored_file_path
        logger.debug("清单已更新：%s [%s]", label, scenario_id)

    def delete(self, scenario_id: str, file_path: str | Path) -> Optional[ManifestRecord]:
        """删除清单记录并返回旧记录（用于重建时清理旧 chunks）。"""
        record = self.get(scenario_id, file_path)
        if record:
            conn = self._get_conn()
            conn.execute(
                "DELETE FROM kb_manifest WHERE manifest_key = ?", (record.key,)
            )
            conn.commit()
        return record

    def delete_by_quark_path(
        self, scenario_id: str, quark_path: str
    ) -> Optional[ManifestRecord]:
        """通过网盘路径删除清单记录（云端模式）。"""
        record = self.get_by_quark_path(scenario_id, quark_path)
        if record:
            conn = self._get_conn()
            conn.execute(
                "DELETE FROM kb_manifest WHERE manifest_key = ?", (record.key,)
            )
            conn.commit()
        return record

    def list_records(
        self, scenario_id: Optional[str] = None
    ) -> list[ManifestRecord]:
        """列出清单所有记录，可按 scenario_id 过滤。"""
        conn = self._get_conn()
        if scenario_id:
            rows = conn.execute(
                "SELECT * FROM kb_manifest WHERE scenario_id = ? ORDER BY updated_at DESC",
                (scenario_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM kb_manifest ORDER BY updated_at DESC"
            ).fetchall()
        return [ManifestRecord.from_row(r) for r in rows]
