#!/usr/bin/env python3
"""自测验证脚本：两级真实物理目录隔离架构与动态新建文件夹自适应入库。

验证点：
a. 验证现有 494M 法律法规平移到 通用规范/ 后，无需重算即能通过 query 检索出《民法典》违约责任。
b. 验证动态新建文件夹功能：在 raw_docs/青田交建/ 下新建一个从未见过的目录 05_试验检测与材料/ 并放入测试文档，
   ingest_direct 能自动推导并在 data/lancedb/青田交建/ 下动态创建新的独立物理表，且能检索召回。
c. 验证三大库及各二级表之间的严格物理隔离。
"""

from __future__ import annotations

import os
import shutil
import sys
import unittest
from pathlib import Path

# 加入项目根目录
PROJECT_ROOT = Path(__file__).parent.resolve()
sys.path.insert(0, str(PROJECT_ROOT))

from core.config import get_settings
from core.vector_store import VectorStore, resolve_group_and_table
from core.knowledge_base import KnowledgeBase
from ingest_direct import DirectIngestPipeline, SCENARIO_META, derive_dynamic_scenario


class TestTwoTierDynamicLanceDB(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.settings = get_settings()
        cls.lancedb_root = Path(cls.settings.lance_db_dir).resolve()
        cls.raw_docs_root = Path(cls.settings.raw_docs_dir).resolve()

    def test_01_standards_law_migration_and_query(self):
        """验证点 a: 现有 494M 法律法规平移到 通用规范/ 后无需重算即能精准检索。"""
        print("\n[测试 a] 验证 494M 法律法规平移与检索...")
        target_path = self.lancedb_root / "通用规范" / "kb_standards_law.lance"
        self.assertTrue(target_path.exists(), f"物理表不存在：{target_path}")

        # 使用 KnowledgeBase 直接检索
        kb = KnowledgeBase()
        results = kb.search("民法典 违约责任", scenario="standards_law", top_k=3, rerank=True)
        kb.close()

        self.assertGreater(len(results), 0, "应能从通用规范/kb_standards_law 检索出结果")
        print(f"  ✓ 检索成功，召回 {len(results)} 条记录")
        found_law = any("民法典" in r["text"] or "民法典" in r.get("parent_content", "") or "民法典" in r["file_name"] for r in results)
        self.assertTrue(found_law, "检索结果应包含《民法典》相关内容")
        print("  ✓ 确认命中文档：《" + results[0]["file_name"] + "》")

    def test_02_dynamic_folder_and_table_creation(self):
        """验证点 b: 在 raw_docs/青田交建/ 下新建未见过目录 05_试验检测与材料/，动态推导并创建独立二级物理表。"""
        print("\n[测试 b] 验证动态新建文件夹与自适应创建二级物理表...")
        custom_folder_name = "05_试验检测与材料"
        custom_dir = self.raw_docs_root / "青田交建" / custom_folder_name
        custom_dir.mkdir(parents=True, exist_ok=True)

        test_file = custom_dir / "沥青混合料马歇尔试验规程.txt"
        test_content = (
            "【青田交建试验检测专项】沥青混合料马歇尔稳定度试验规程："
            "本规程适用于马歇尔稳定度试验以配合比设计与沥青路面施工质量检验。"
            "马歇尔试件标准高度为 63.5mm ± 1.3mm，击实温度与稳定度测定指标应严格执行JTGE20标准。"
        )
        test_file.write_text(test_content, encoding="utf-8")

        # 动态推导测试
        scenario_id, meta = derive_dynamic_scenario("青田交建", custom_folder_name)
        print(f"  ✓ 动态推导 scenario: {scenario_id}, company: {meta['company']}, category: {meta['category']}")
        self.assertTrue(scenario_id.startswith("qingtian_"))
        self.assertEqual(meta["company"], "青田交建")

        # 通过 DirectIngestPipeline 执行真实入库
        pipeline = DirectIngestPipeline()
        res = pipeline.run(test_file, force=True)
        pipeline.close()

        self.assertEqual(res["status"], "ingested")
        self.assertGreater(res["chunks"], 0)
        print(f"  ✓ 动态入库成功，生成 {res['chunks']} 个切片")

        # 验证物理分表在 data/lancedb/青田交建/ 下创建
        expected_table_dir = self.lancedb_root / "青田交建" / f"kb_{scenario_id}.lance"
        self.assertTrue(expected_table_dir.exists(), f"动态物理分表未在青田交建目录下创建：{expected_table_dir}")
        print(f"  ✓ 真实二级物理表已创建: {expected_table_dir}")

        # 验证能从该动态表中检索召回
        kb = KnowledgeBase()
        search_res = kb.search("马歇尔稳定度试验 试件高度", scenario=scenario_id, top_k=2)
        kb.close()

        self.assertGreater(len(search_res), 0)
        self.assertIn("63.5mm", search_res[0]["text"])
        print(f"  ✓ 动态表检索召回验证通过: {search_res[0]['text'][:60]}...")

        # 清理测试生成的文档与物理表（保持环境整洁）
        if test_file.exists():
            test_file.unlink()
        if custom_dir.exists():
            try:
                custom_dir.rmdir()
            except Exception:
                pass
        if expected_table_dir.exists():
            shutil.rmtree(expected_table_dir, ignore_errors=True)
        print("  ✓ 测试临时数据清理完毕")

    def test_03_physical_isolation_between_tiers_and_tables(self):
        """验证点 c: 验证三大库及各二级表之间的严格物理隔离。"""
        print("\n[测试 c] 验证三大库及各二级表之间的严格物理隔离...")
        vs = VectorStore()

        # 检查一级大类物理目录
        for group in ["青田交建", "通用规范", "个人专属"]:
            grp_dir = self.lancedb_root / group
            self.assertTrue(grp_dir.exists() and grp_dir.is_dir(), f"一级大类目录 {group} 必须存在")

        # 根目录下不应存在散落的 kb_*.lance
        loose_tables = [
            p.name for p in self.lancedb_root.iterdir()
            if p.is_dir() and p.name.startswith("kb_") and p.name.endswith(".lance")
        ]
        self.assertEqual(len(loose_tables), 0, f"根目录下不应存在散落的表: {loose_tables}")

        # 验证通用规范下的表
        std_tables = vs.table_names("通用规范")
        self.assertIn("kb_standards_law", std_tables)

        # 验证青田交建下的表不包含通用规范的表
        qt_tables = vs.table_names("青田交建")
        self.assertNotIn("kb_standards_law", qt_tables)

        # 验证路径解析函数
        grp1, t1 = resolve_group_and_table("standards_law")
        self.assertEqual(grp1, "通用规范")
        self.assertEqual(t1, "kb_standards_law")

        grp2, t2 = resolve_group_and_table("qingtian_finance")
        self.assertEqual(grp2, "青田交建")
        self.assertEqual(t2, "kb_qingtian_finance")

        grp3, t3 = resolve_group_and_table("personal_investment")
        self.assertEqual(grp3, "个人专属")
        self.assertEqual(t3, "kb_personal_investment")

        print("  ✓ 路径解析与物理目录隔离校验全部通过！")


if __name__ == "__main__":
    suite = unittest.TestLoader().loadTestsFromTestCase(TestTwoTierDynamicLanceDB)
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    if not result.wasSuccessful():
        sys.exit(1)
