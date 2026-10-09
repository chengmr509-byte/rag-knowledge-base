#!/usr/bin/env python3
"""自测脚本：验证全面本地化存储管道、分表隔离、待整理流转与 import_laws 流程。

验证项：
  a. 向待整理目录或直接向 ingest_direct 输入测试文件，能正确落盘本地 raw_docs，保留源文件不删除。
  b. 正确写入对应的 LanceDB 物理隔离表，并能通过 query/search 检索出内容。
  c. 从 00_待整理 扫描并自动归档移动入库的功能正常。
  d. import_laws.py 本地保存到对应分类目录并成功入库 kb_standards_law.lance。
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

# 项目根目录加入 sys.path
PROJECT_ROOT = Path(__file__).parent
sys.path.insert(0, str(PROJECT_ROOT))

# 启用 Mock 模式，避免消耗 API key 并提升测试速度
os.environ["MOCK_EMBEDDING"] = "true"
os.environ["LOG_LEVEL"] = "WARNING"

import core.config as _cfg
_cfg.reset_settings()

import core.client_siliconflow as _cli
_cli.reset_client()

from core.knowledge_base import KnowledgeBase
from ingest_direct import DirectIngestPipeline, DirectAutoClassifier, SCENARIO_META
import import_laws

PASS_COUNT = 0
FAIL_COUNT = 0


def _assert(cond: bool, msg: str, detail: str = "") -> None:
    global PASS_COUNT, FAIL_COUNT
    if cond:
        PASS_COUNT += 1
        print(f"  [PASS] {msg}")
    else:
        FAIL_COUNT += 1
        print(f"  [FAIL] {msg} -> {detail}")


def run_tests() -> None:
    temp_dir = Path(tempfile.mkdtemp(prefix="test_local_storage_"))
    try:
        raw_docs_dir = temp_dir / "raw_docs"
        lancedb_dir = temp_dir / "lancedb"
        manifest_db = str(temp_dir / "manifest.db")

        # 初始化待整理和三大库目录
        (raw_docs_dir / "00_待整理" / "青田交建").mkdir(parents=True, exist_ok=True)
        (raw_docs_dir / "00_待整理" / "通用规范").mkdir(parents=True, exist_ok=True)
        (raw_docs_dir / "00_待整理" / "个人专属").mkdir(parents=True, exist_ok=True)

        print("=" * 64)
        print("  开始自测：文件本地化存储与知识库管道")
        print("=" * 64)

        pipeline = DirectIngestPipeline(
            raw_docs_root=raw_docs_dir,
            db_dir=str(lancedb_dir),
            manifest_db=manifest_db,
        )

        # -------------------------------------------------------------
        # 测试 1: 直接向 ingest_direct 输入测试文件（自动分类）
        # -------------------------------------------------------------
        print("\n[测试用例 1] ingest_direct 自动分类、落盘且不删除源文件")
        src_file1 = temp_dir / "青田交建财务报销管理制度.md"
        src_file1.write_text("# 青田交建财务报销管理制度\n严格按发票和资金预算执行差旅费报销审批流程。", encoding="utf-8")

        res1 = pipeline.run(src_file1)
        _assert(res1["status"] == "ingested", "入库状态应为 ingested")
        _assert(res1["scenario"] == "qingtian_finance", "自动分类应为 qingtian_finance", f"实际: {res1['scenario']}")
        _assert(src_file1.exists(), "本地源文件必须完整保留，严禁删除")
        
        target_path1 = Path(res1["stored_path"])
        _assert(target_path1.exists(), "正式目标目录中应存在落盘文件")
        _assert("青田交建/01_内部规章与财务" in str(target_path1), "目标路径应在 01_内部规章与财务 目录")

        # -------------------------------------------------------------
        # 测试 2: 检索验证物理分表与内容检索
        # -------------------------------------------------------------
        print("\n[测试用例 2] LanceDB 物理隔离表写入与搜索检索")
        kb = KnowledgeBase(db_dir=str(lancedb_dir), manifest_db=manifest_db)
        hits = kb.search("差旅费报销", scenario="qingtian_finance", top_k=2)
        _assert(len(hits) > 0, "qingtian_finance 物理表中应能检索到入库切片")
        if hits:
            _assert("报销" in hits[0].get("text", "") or "报销" in hits[0].get("parent_content", ""), "检索到的切片应包含相关内容")

        # 验证隔离性：其他表没有该内容
        hits_other = kb.search("差旅费报销", scenario="standards_law", top_k=2)
        _assert(len(hits_other) == 0, "standards_law 物理表中不应包含青田财务数据 (物理隔离)")

        # -------------------------------------------------------------
        # 测试 3: 暂存至 00_待整理 目录
        # -------------------------------------------------------------
        print("\n[测试用例 3] 暂存到 00_待整理 目录")
        src_pending = temp_dir / "待整理施工技术交底记录.txt"
        src_pending.write_text("施工技术交底记录：安全检查与现场防护措施，请旁站监理签字确认。", encoding="utf-8")

        stage_res = pipeline.run(
            src_pending,
            is_pending=True,
            pending_group="青田交建",
        )
        _assert(stage_res["status"] == "staged", "状态应为 staged")
        staged_path = Path(stage_res["stored_path"])
        _assert(staged_path.exists(), "待整理目录中文件应存在")
        _assert("00_待整理/青田交建" in str(staged_path), "文件应存放在 00_待整理/青田交建")
        _assert(src_pending.exists(), "源文件仍保留")

        # -------------------------------------------------------------
        # 测试 4: 扫描 00_待整理 目录并自动流转移动入库
        # -------------------------------------------------------------
        print("\n[测试用例 4] 扫描 00_待整理 并自动移动归档入库")
        scan_results = pipeline.scan_pending(group_filter="青田交建")
        _assert(len(scan_results) == 1, "应扫描并处理 1 个待整理文件")
        if scan_results:
            sc_res = scan_results[0]
            _assert(sc_res["status"] == "ingested", "扫描处理后状态应为 ingested")
            _assert(sc_res["scenario"] == "qingtian_safety", "自动识别应为 qingtian_safety", f"实际: {sc_res.get('scenario')}")
            # 待整理中的文件已被移动到正式目录
            _assert(not staged_path.exists(), "待整理原文件应已移动离开")
            moved_path = Path(sc_res["stored_path"])
            _assert(moved_path.exists(), "正式目标目录应存在该文件")
            _assert("青田交建/03_技术交底与安全" in str(moved_path), "正式路径应在 03_技术交底与安全 目录")

        # -------------------------------------------------------------
        # 测试 5: import_laws 本地化入库逻辑测试
        # -------------------------------------------------------------
        print("\n[测试用例 5] import_laws.py 本地化保存与写入 kb_standards_law.lance")
        laws_staging = temp_dir / "mock_laws_repo"
        (laws_staging / "民法典").mkdir(parents=True, exist_ok=True)
        sample_law = laws_staging / "民法典" / "中华人民共和国民法典_合同编.md"
        sample_law.write_text("# 中华人民共和国民法典 合同编\n第四百六十四条 合同是民事主体之间设立、变更、终止民事法律关系的协议。", encoding="utf-8")

        laws_dest_base = raw_docs_dir / "通用规范" / "02_法律法规与司法解释"
        import_stats = import_laws.run_import(
            limit=5,
            category_filter="02_民法与民商法典",
            staging_dir=laws_staging,
            base_dest_dir=laws_dest_base,
            db_dir=str(lancedb_dir),
            manifest_db=manifest_db,
        )

        _assert(import_stats["ingested"] == 1, "import_laws 应成功入库 1 篇法规")
        law_dest_file = laws_dest_base / "02_民法与民商法典" / "中华人民共和国民法典_合同编.md"
        _assert(law_dest_file.exists(), "法规文件应持久化保存在本地通用规范子目录下")

        # 检验 kb_standards_law.lance 检索
        kb_law = KnowledgeBase(db_dir=str(lancedb_dir), manifest_db=manifest_db)
        law_hits = kb_law.search("民事主体 设立 协议", scenario="standards_law", top_k=2)
        _assert(len(law_hits) > 0, "kb_standards_law 物理表中应能检索到民法典内容")

        pipeline.close()
        kb.close()
        kb_law.close()

    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    print("\n" + "=" * 64)
    print(f"测试完成: PASS={PASS_COUNT}, FAIL={FAIL_COUNT}")
    print("=" * 64)
    if FAIL_COUNT > 0:
        sys.exit(1)


if __name__ == "__main__":
    run_tests()
