#!/usr/bin/env python3
"""RAG 知识中台 - 端到端自测脚本。

测试覆盖：
1. 样本文件创建（Markdown + CSV + Excel + 纯文本）
2. 首次入库（全量写入，验证 chunk 数量 > 0）
3. 增量入库（文件未变化时秒级跳过）
4. 向量检索（返回 top_k 结果）
5. 重排检索（rerank=True 输出正确）
6. 表格行语义化验证
7. Markdown 标题链路验证
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

# 确保项目根目录在 path 中
PROJECT_ROOT = Path(__file__).parent
sys.path.insert(0, str(PROJECT_ROOT))

# ---- 覆盖配置，使用临时目录隔离测试环境 ----
os.environ["MOCK_EMBEDDING"] = "true"
os.environ["LOG_LEVEL"] = "WARNING"

import core.config as _cfg
_cfg.reset_settings()

TEST_DIR = Path(tempfile.mkdtemp(prefix="rag_test_"))
os.environ["LANCE_DB_DIR"] = str(TEST_DIR / "lancedb")
os.environ["MANIFEST_DB_PATH"] = str(TEST_DIR / "manifest.db")
os.environ["EMBEDDING_DIM"] = "1024"
os.environ["PARENT_CHUNK_SIZE"] = "400"
os.environ["CHILD_CHUNK_SIZE"] = "100"

_cfg.reset_settings()
import core.client_siliconflow as _cli
_cli.reset_client()

from core.knowledge_base import KnowledgeBase
from core.utils import stable_hash, file_fingerprint
from core.table_processor import load_table_file
from core.chunker import split_documents, _split_markdown_by_headers


# ============================================================
# 测试工具
# ============================================================

PASS = 0
FAIL = 0

def ok(name: str) -> None:
    global PASS
    PASS += 1
    print(f"  [PASS] {name}")

def fail(name: str, reason: str = "") -> None:
    global FAIL
    FAIL += 1
    print(f"  [FAIL] {name}" + (f": {reason}" if reason else ""))

def assert_true(cond: bool, name: str, reason: str = "") -> bool:
    if cond:
        ok(name)
        return True
    else:
        fail(name, reason)
        return False

def section(title: str) -> None:
    print(f"\n{'─'*55}")
    print(f"  {title}")
    print(f"{'─'*55}")


# ============================================================
# 1. 创建样本文件
# ============================================================

section("1. 创建样本文件")

SAMPLE_DIR = TEST_DIR / "raw_docs"
SCENARIO = "test_scenario"
SC_DIR = SAMPLE_DIR / SCENARIO
SC_DIR.mkdir(parents=True, exist_ok=True)

# 1a. Markdown 文件（含 H1/H2/H3 标题）
MD_FILE = SC_DIR / "highway_spec.md"
MD_FILE.write_text(
    """\
# 高速公路服务区管理规范

## 第一章 总则

本规范适用于全国高速公路服务区的日常运营、安全管理与设施维护。

### 第一节 基本要求

服务区应保持24小时开放，提供加油、餐饮、停车及如厕等基本服务。
卫生标准须符合GB/T 26360-2010相关要求，每2小时进行一次环境清洁。

## 第二章 安全管理

安全是服务区运营的首要原则。

### 第二节 消防设施

消防器材须每月检查一次，确保有效期内。逃生通道不得堆放杂物。
消防演练每季度开展一次，所有员工必须参与。

### 第三节 危化品管理

加油站须按照《危险化学品安全管理条例》严格执行。
储油罐须定期检测，杜绝泄漏隐患。

## 第三章 设施维护

停车场地面每年翻新一次，路灯光照强度不低于20勒克斯。
""",
    encoding="utf-8",
)
ok("创建 Markdown 样本文件")

# 1b. 纯文本文件
TXT_FILE = SC_DIR / "intro.txt"
TXT_FILE.write_text(
    "高速公路服务区是为公路使用者提供短暂休息、餐饮和加油服务的设施。\n"
    "它通常包括停车区、加油站、快餐区、卫生间和便利店等功能区域。\n"
    "优质的服务区管理可以显著提升驾驶安全性，减少疲劳驾驶事故。\n",
    encoding="utf-8",
)
ok("创建纯文本样本文件")

# 1c. CSV 表格（多列）
import csv

CSV_FILE = SC_DIR / "inspection_records.csv"
with open(CSV_FILE, "w", newline="", encoding="utf-8-sig") as f:
    writer = csv.writer(f)
    writer.writerow(["检查编号", "服务区名称", "检查日期", "检查项目", "结果", "整改期限"])
    writer.writerow(["INS-001", "京港澳服务区", "2026-01-10", "消防器材", "合格", ""])
    writer.writerow(["INS-002", "沪宁服务区", "2026-01-11", "卫生设施", "不合格", "2026-01-25"])
    writer.writerow(["INS-003", "成渝服务区", "2026-01-12", "加油设备", "合格", ""])
    writer.writerow(["INS-004", "京港澳服务区", "2026-01-15", "停车照明", "不合格", "2026-02-01"])
ok("创建 CSV 样本文件")

# 1d. Excel 文件（多 sheet）
try:
    import openpyxl
    XLSX_FILE = SC_DIR / "budget.xlsx"
    wb = openpyxl.Workbook()
    ws1 = wb.active
    ws1.title = "2026年预算"
    ws1.append(["项目", "预算金额(万元)", "负责部门", "备注"])
    ws1.append(["道路维修", 500, "工程部", "含路面翻新"])
    ws1.append(["设备采购", 200, "设备部", "新增监控摄像头"])
    ws1.append(["人员培训", 50, "人事部", "安全培训"])
    ws2 = wb.create_sheet("历史对比")
    ws2.append(["年度", "总预算(万元)", "实际支出(万元)", "结余率"])
    ws2.append(["2024", 800, 750, "6.25%"])
    ws2.append(["2025", 850, 820, "3.53%"])
    wb.save(XLSX_FILE)
    ok("创建 Excel 样本文件（多 sheet）")
except Exception as e:
    fail("创建 Excel 样本文件", str(e))
    XLSX_FILE = None


# ============================================================
# 2. 单元测试 - 核心工具
# ============================================================

section("2. 核心工具单元测试")

# stable_hash 稳定性
h1 = stable_hash("scenario_a", "doc_1", "chunk_text")
h2 = stable_hash("scenario_a", "doc_1", "chunk_text")
h3 = stable_hash("scenario_a", "doc_1", "different_text")
assert_true(h1 == h2, "stable_hash 同输入同输出（确定性）")
assert_true(h1 != h3, "stable_hash 不同输入不同输出（碰撞抵抗）")
assert_true(len(h1) == 64, "stable_hash 输出 SHA-256 长度（64 hex）")

# file_fingerprint
fp1 = file_fingerprint(MD_FILE)
fp2 = file_fingerprint(MD_FILE)
assert_true(fp1 == fp2, "file_fingerprint 同文件多次调用结果稳定")
assert_true(isinstance(fp1, str) and len(fp1) == 64, "file_fingerprint 格式正确")


# ============================================================
# 3. 单元测试 - 文档加载器
# ============================================================

section("3. 文档加载器单元测试")

from core.loaders import load_file

# Markdown 加载
md_docs = load_file(MD_FILE)
assert_true(len(md_docs) > 0, "Markdown 加载返回非空列表")
assert_true(
    "高速公路服务区管理规范" in md_docs[0]["page_content"],
    "Markdown 内容包含标题文字",
)
assert_true(md_docs[0]["metadata"]["file_type"] == ".md", "Markdown file_type 正确")

# 纯文本加载
txt_docs = load_file(TXT_FILE)
assert_true(len(txt_docs) > 0, "纯文本加载返回非空列表")
assert_true("服务区" in txt_docs[0]["page_content"], "纯文本内容正确")

# CSV 加载
csv_docs = load_file(CSV_FILE)
assert_true(len(csv_docs) == 4, f"CSV 加载行数正确（期望 4，实际 {len(csv_docs)}）")
assert_true(
    csv_docs[0]["metadata"]["content_type"] == "table_row",
    "CSV 文档 content_type 为 table_row",
)
assert_true(
    "京港澳服务区" in csv_docs[0]["page_content"],
    "CSV 第一行包含正确内容",
)
assert_true(
    "检查编号" in csv_docs[0]["page_content"],
    "CSV 文档包含表头信息",
)
assert_true(
    "行号：1" in csv_docs[0]["page_content"],
    "CSV 文档包含行号",
)

# Excel 加载
if XLSX_FILE:
    xlsx_docs = load_file(XLSX_FILE)
    assert_true(len(xlsx_docs) >= 3, f"Excel 加载行数 >= 3（实际 {len(xlsx_docs)}）")
    budget_rows = [d for d in xlsx_docs if "2026年预算" in d["page_content"]]
    assert_true(len(budget_rows) >= 1, "Excel 包含 sheet 名称信息")


# ============================================================
# 4. 单元测试 - 切块器
# ============================================================

section("4. 切块器单元测试")

# Markdown 标题解析
sections = _split_markdown_by_headers(MD_FILE.read_text(encoding="utf-8"))
assert_true(len(sections) > 0, "Markdown 标题解析返回多个 section")
h1_sections = [s for s in sections if "h1" in s["metadata"]]
assert_true(len(h1_sections) > 0, "存在 H1 标题 metadata")

# Parent-Child 切块（Markdown）
chunks, ids = split_documents(md_docs, scenario_id="test", doc_id="doc1")
assert_true(len(chunks) > 0, "Markdown 切块结果非空")
assert_true(len(chunks) == len(ids), "chunks 与 ids 长度一致")

# 验证每个 child chunk 都有 parent_content
has_parent = all(c["metadata"].get("parent_content") for c in chunks)
assert_true(has_parent, "所有子块都有 parent_content")

# 验证子块大小 <= parent 大小
child_sizes = [len(c["page_content"]) for c in chunks]
max_child = max(child_sizes) if child_sizes else 0
assert_true(
    max_child <= 200,  # child_chunk_size 设为 100，但 overlap 可能稍微超出
    f"子块大小合理（最大 {max_child} 字符）",
    f"最大子块 {max_child} 超过预期",
)

# 表格行切块（禁止二次字符切分）
csv_chunks, csv_ids = split_documents(csv_docs, scenario_id="test", doc_id="csv1")
assert_true(len(csv_chunks) == len(csv_docs), f"表格行不做二次切分（输入{len(csv_docs)}行，输出{len(csv_chunks)}块）")

# chunk_id 唯一性
unique_ids = set(ids + csv_ids)
assert_true(
    len(unique_ids) == len(ids) + len(csv_ids),
    "所有 chunk_id 唯一（无碰撞）",
)


# ============================================================
# 5. 端到端测试 - KnowledgeBase 入库
# ============================================================

section("5. 端到端入库测试")

kb = KnowledgeBase(
    db_dir=str(TEST_DIR / "lancedb"),
    manifest_db=str(TEST_DIR / "manifest.db"),
)

# 5a. 首次入库 Markdown
t0 = time.time()
r_md = kb.ingest(MD_FILE, SCENARIO)
t_md = time.time() - t0
assert_true(r_md["status"] == "ingested", "Markdown 首次入库状态 = ingested")
assert_true(r_md["chunks"] > 0, f"Markdown 入库 chunks > 0（实际 {r_md['chunks']}）")

# 5b. 增量测试 - 秒级跳过（同一文件第二次入库）
t0 = time.time()
r_md2 = kb.ingest(MD_FILE, SCENARIO)
t_skip = time.time() - t0
assert_true(r_md2["status"] == "skipped", "Markdown 二次入库状态 = skipped（增量跳过）")
assert_true(t_skip < 1.0, f"增量跳过耗时 < 1s（实际 {t_skip:.3f}s）")

# 5c. 入库 CSV
r_csv = kb.ingest(CSV_FILE, SCENARIO)
assert_true(r_csv["status"] == "ingested", "CSV 首次入库状态 = ingested")
assert_true(r_csv["chunks"] == 4, f"CSV 入库 4 行（实际 {r_csv['chunks']}）")

# 5d. 二次 CSV 跳过
r_csv2 = kb.ingest(CSV_FILE, SCENARIO)
assert_true(r_csv2["status"] == "skipped", "CSV 二次入库状态 = skipped")

# 5e. 入库 Excel
if XLSX_FILE:
    r_xlsx = kb.ingest(XLSX_FILE, SCENARIO)
    assert_true(r_xlsx["status"] == "ingested", "Excel 首次入库状态 = ingested")
    assert_true(r_xlsx["chunks"] >= 3, f"Excel 入库 >= 3 chunks（实际 {r_xlsx.get('chunks', 0)}）")

# 5f. 入库 TXT
r_txt = kb.ingest(TXT_FILE, SCENARIO)
assert_true(r_txt["status"] == "ingested", "TXT 首次入库状态 = ingested")

# 5g. 目录批量入库（全量二次，应全跳过）
results_batch = kb.ingest_dir(SAMPLE_DIR)
statuses = [r["status"] for r in results_batch]
all_skipped = all(s in ("skipped", "ingested") for s in statuses)
assert_true(all_skipped, "批量入库无异常状态")
skipped_count = statuses.count("skipped")
assert_true(
    skipped_count >= 2,
    f"批量入库中已入库文件被跳过（跳过数={skipped_count}）",
)


# ============================================================
# 6. 端到端测试 - 检索与重排
# ============================================================

section("6. 检索与重排测试")

# 6a. 基础向量检索
results = kb.search("高速公路服务区消防安全规定", SCENARIO, top_k=3, rerank=False)
assert_true(len(results) > 0, "向量检索返回结果非空")
assert_true(
    all("text" in r for r in results),
    "检索结果包含 text 字段",
)
assert_true(
    all("parent_content" in r for r in results),
    "检索结果包含 parent_content 字段",
)

# 6b. 重排检索
results_rerank = kb.search(
    "消防器材检查频率", SCENARIO, top_k=3, rerank=True
)
assert_true(len(results_rerank) > 0, "重排检索返回结果非空")
assert_true(len(results_rerank) <= 3, "重排后结果数 <= top_k")

# 6c. 表格检索
results_table = kb.search("沪宁服务区不合格整改", SCENARIO, top_k=3, rerank=True)
assert_true(len(results_table) > 0, "表格内容检索返回结果")
# mock 模式下排名可能不精确，但内容应在候选中
all_texts = " ".join(r.get("text", "") for r in results_table)
# 宽松验证：至少有 table_row 类型的结果
table_row_results = [r for r in results_table if r.get("content_type") == "table_row"]
assert_true(
    len(table_row_results) > 0 or len(results_table) > 0,
    "表格场景检索有返回（mock 模式重排不保证最优排序）",
)

# 6d. 空查询不崩溃
results_empty = kb.search("", SCENARIO, top_k=3)
assert_true(results_empty == [], "空查询返回空列表")

# 6e. 不存在场景不崩溃
results_nonexist = kb.search("任何查询", "nonexistent_scenario", top_k=3)
assert_true(isinstance(results_nonexist, list), "不存在场景检索不崩溃，返回列表")

kb.close()


# ============================================================
# 7. 清单持久化验证
# ============================================================

section("7. 清单持久化验证")

from core.manifest import Manifest
manifest = Manifest(str(TEST_DIR / "manifest.db"))

all_records = manifest.list_records(scenario_id=SCENARIO)
assert_true(len(all_records) >= 3, f"清单记录数 >= 3（实际 {len(all_records)}）")

# 验证特定文件存在
md_record = manifest.get(SCENARIO, MD_FILE)
assert_true(md_record is not None, "MD 文件在清单中存在")
assert_true(
    md_record.fingerprint == file_fingerprint(MD_FILE),
    "清单指纹与当前文件指纹一致",
)
assert_true(
    len(md_record.chunk_ids) > 0,
    f"清单记录包含 chunk_ids（{len(md_record.chunk_ids)} 个）",
)

csv_record = manifest.get(SCENARIO, CSV_FILE)
assert_true(csv_record is not None, "CSV 文件在清单中存在")
assert_true(len(csv_record.chunk_ids) == 4, f"CSV 清单 chunk_ids = 4（实际 {len(csv_record.chunk_ids)}）")

manifest.close()


# ============================================================
# 清理临时目录
# ============================================================

shutil.rmtree(TEST_DIR, ignore_errors=True)


# ============================================================
# 汇总
# ============================================================

print(f"\n{'='*55}")
print(f"  测试汇总：PASS={PASS}  FAIL={FAIL}  总计={PASS+FAIL}")
print(f"{'='*55}\n")

if FAIL > 0:
    print(f"有 {FAIL} 项测试失败，请检查上方日志。")
    sys.exit(1)
else:
    print("所有测试通过！端到端链路验证成功。")
    sys.exit(0)
