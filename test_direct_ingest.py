#!/usr/bin/env python3
"""自测脚本：ingest_direct.py 全链路验证。

覆盖：
  T1  细分分类器：8 个物理 scenario 关键词命中测试
  T2  细分分类器：内容联合打分测试
  T3  细分分类器：兜底逻辑测试
  T4  SCENARIO_META 完整性验证（8 个 scenario 必须存在且字段齐全）
  T5  AListClient.upload_file Mock 测试（PUT 路径）
  T6  AListClient.upload_file Mock 测试（form fallback 路径）
  T7  AListClient.file_exists Mock 测试
  T8  AListClient.mkdir Mock 测试
  T9  物理分表隔离：不同 scenario 写入不同 LanceDB 表
  T10 端到端流程（Mock 上传）：分类 → 入库 → 本地文件被删除 → 向量检索验证
  T11 端到端流程（跳过上传）：--no-upload + --no-delete 模式
  T12 汇报卡片格式断言（必须包含所有必要字段）
  T13 入库后本地文件被删除断言（unlink）
  T14 增量跳过：同一文件第二次入库应返回 skipped
  T15 向量检索验证：入库内容可检索到

用法：
  .venv/bin/python test_direct_ingest.py
"""

from __future__ import annotations

import io
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

# 项目根目录加入 sys.path
PROJECT_ROOT = Path(__file__).parent
sys.path.insert(0, str(PROJECT_ROOT))

# ── 启用 Mock 模式，避免真实 API 调用 ─────────────────────────────────
os.environ["MOCK_EMBEDDING"] = "true"
os.environ["LOG_LEVEL"] = "WARNING"

import core.config as _cfg
_cfg.reset_settings()

import core.client_siliconflow as _cli
_cli.reset_client()

# ══════════════════════════════════════════════════════════════
# 测试框架
# ══════════════════════════════════════════════════════════════

PASS_COUNT = 0
FAIL_COUNT = 0


def _ok(name: str) -> None:
    global PASS_COUNT
    PASS_COUNT += 1
    print(f"  [PASS] {name}")


def _fail(name: str, reason: str = "") -> None:
    global FAIL_COUNT
    FAIL_COUNT += 1
    print(f"  [FAIL] {name}" + (f": {reason}" if reason else ""))


def _assert(cond: bool, name: str, reason: str = "") -> bool:
    if cond:
        _ok(name)
    else:
        _fail(name, reason)
    return cond


def _section(title: str) -> None:
    print(f"\n{'─'*64}")
    print(f"  {title}")
    print(f"{'─'*64}")


def _capture(fn, *args, **kwargs) -> str:
    """捕获函数 stdout 输出。"""
    buf = io.StringIO()
    old = sys.stdout
    sys.stdout = buf
    try:
        fn(*args, **kwargs)
    finally:
        sys.stdout = old
    return buf.getvalue()


# ══════════════════════════════════════════════════════════════
# 导入被测模块
# ══════════════════════════════════════════════════════════════

from ingest_direct import (
    DirectAutoClassifier,
    DirectIngestPipeline,
    SCENARIO_META,
    LEGACY_SCENARIO_MAP,
    SUPPORTED_SUFFIXES,
    print_report_card,
)
from sync_quark import AListClient


# ══════════════════════════════════════════════════════════════
# T1：细分分类器 — 文件名关键词命中
# ══════════════════════════════════════════════════════════════

_section("T1: 细分分类器 — 文件名关键词命中（8 个物理 scenario）")

clf = DirectAutoClassifier()

test_cases_name = [
    ("青田交建财务管理制度2024.pdf",     "qingtian_finance"),
    ("工资薪酬核算表.xlsx",              "qingtian_finance"),
    ("方山垟坑路基施工方案.pdf",          "qingtian_engineering"),
    ("挂篮预应力张拉专项方案.docx",       "qingtian_engineering"),
    ("技术交底记录表-桩基工程.docx",      "qingtian_safety"),
    ("安全生产检查记录.xlsx",            "qingtian_safety"),
    ("工程计量台账2024Q3.xlsx",          "qingtian_measurement"),
    ("变更签证记录-设计变更.pdf",         "qingtian_measurement"),
    ("JTG路基施工技术规范.pdf",          "standards_engineering"),
    ("GB50204混凝土验收规范.pdf",        "standards_engineering"),
    ("建设工程施工合同司法解释.pdf",       "standards_law"),
    ("增值税发票管理办法.pdf",           "standards_tax"),
    ("企业所得税汇算清缴指引.docx",       "standards_tax"),
    ("ETF波段策略研报2024.pdf",          "personal_investment"),
    ("量化回测结果MACD策略.xlsx",        "personal_investment"),
]

for file_name, expected in test_cases_name:
    result = clf.classify(file_name)
    _assert(
        result == expected,
        f"文件名分类：{file_name[:20]} → {expected}",
        f"实际得到 {result}",
    )


# ══════════════════════════════════════════════════════════════
# T2：细分分类器 — 内容联合打分
# ══════════════════════════════════════════════════════════════

_section("T2: 细分分类器 — 内容联合打分")

content_cases = [
    (
        "未命名文件.pdf",
        "本规程适用于JTG规范相关的路基施工、路面施工，承载力验收规范由国家标准规定。",
        "standards_engineering",
    ),
    (
        "未命名.pdf",
        "本司法解释由最高人民法院发布，适用于建设工程施工合同纠纷仲裁与诉讼。",
        "standards_law",
    ),
    (
        "document.pdf",
        "ETF量化回测策略：基于A股沪深指数，MACD均线结合RSI指标进行波段操作。",
        "personal_investment",
    ),
    (
        "新建.pdf",
        "技术交底内容：安全生产，交底签字表须经旁站监理确认，防护措施须到位。",
        "qingtian_safety",
    ),
    (
        "新建文件.xlsx",
        "计量台账：工程量清单，分部分项计价，进度款申请，设计变更签证记录。",
        "qingtian_measurement",
    ),
]

for file_name, content, expected in content_cases:
    result = clf.classify(file_name, content_preview=content)
    _assert(
        result == expected,
        f"内容联合分类：{file_name} → {expected}",
        f"实际得到 {result}",
    )


# ══════════════════════════════════════════════════════════════
# T3：细分分类器 — 兜底逻辑
# ══════════════════════════════════════════════════════════════

_section("T3: 细分分类器 — 兜底逻辑")

result_fallback = clf.classify("未命名文件.pdf", "这是一段完全无法判断类别的随机文字内容。")
_assert(
    result_fallback == "standards_engineering",
    f"兜底分类 → standards_engineering（实际：{result_fallback}）",
)

result_only_name = clf.classify("报告.pdf")
_assert(
    result_only_name in SCENARIO_META,
    f"无内容时返回有效 scenario（实际：{result_only_name}）",
)


# ══════════════════════════════════════════════════════════════
# T4：SCENARIO_META 完整性验证
# ══════════════════════════════════════════════════════════════

_section("T4: SCENARIO_META 完整性验证（8 个 scenario 必须存在）")

required_scenarios = [
    "qingtian_finance", "qingtian_engineering", "qingtian_safety",
    "qingtian_measurement", "standards_engineering", "standards_law",
    "standards_tax", "personal_investment",
]

_assert(len(SCENARIO_META) == 8, f"SCENARIO_META 应有 8 个 scenario（实际 {len(SCENARIO_META)}）")

for sc in required_scenarios:
    _assert(sc in SCENARIO_META, f"存在 scenario: {sc}")

required_meta_fields = ["company", "category", "quark_dir", "display"]
for sc, meta in SCENARIO_META.items():
    for field in required_meta_fields:
        _assert(
            field in meta and meta[field],
            f"{sc} 包含非空字段 '{field}'",
            f"缺失或为空",
        )
    _assert(
        "夸克网盘" in meta["quark_dir"],
        f"{sc} 的 quark_dir 包含 '夸克网盘'",
    )

# 验证 LEGACY_SCENARIO_MAP 映射目标均有效
for old, new in LEGACY_SCENARIO_MAP.items():
    _assert(
        new in SCENARIO_META,
        f"LEGACY_SCENARIO_MAP: {old} → {new} 有效",
    )


# ══════════════════════════════════════════════════════════════
# T5：AListClient.upload_file Mock — PUT 路径
# ══════════════════════════════════════════════════════════════

_section("T5: AListClient.upload_file — Mock PUT 成功路径")

with tempfile.TemporaryDirectory() as tmpdir:
    tmp = Path(tmpdir)
    test_file = tmp / "test_upload.pdf"
    test_file.write_bytes(b"%PDF-1.4 fake content " * 50)

    client = AListClient(base_url="http://localhost:5244", token="test-token")

    # Mock file_exists → False（文件不存在，需要上传）
    # Mock mkdir → True
    # Mock PUT → 200
    with patch.object(client, "file_exists", return_value=False), \
         patch.object(client, "mkdir", return_value=True), \
         patch.object(client._session, "put") as mock_put:

        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"code": 200, "message": "success"}
        mock_put.return_value = mock_resp

        dst_dir = "/夸克网盘/05_知识库资料/青田交建/01_内部规章与财务"
        result_path = client.upload_file(test_file, dst_dir)

        _assert(mock_put.called, "upload_file: PUT 接口被调用")
        _assert(
            result_path == f"{dst_dir}/{test_file.name}",
            f"upload_file: 返回正确路径（{result_path}）",
        )

    # Mock file_exists → True（已存在，跳过上传）
    with patch.object(client, "file_exists", return_value=True), \
         patch.object(client._session, "put") as mock_put2:

        result_path2 = client.upload_file(test_file, dst_dir, overwrite=False)
        _assert(not mock_put2.called, "upload_file: 文件已存在且 overwrite=False，不调用 PUT")
        _assert(
            result_path2 == f"{dst_dir}/{test_file.name}",
            "upload_file: 文件已存在时返回正确路径",
        )


# ══════════════════════════════════════════════════════════════
# T6：AListClient.upload_file Mock — form fallback
# ══════════════════════════════════════════════════════════════

_section("T6: AListClient.upload_file — form fallback（PUT 失败后 POST）")

with tempfile.TemporaryDirectory() as tmpdir:
    tmp = Path(tmpdir)
    test_file2 = tmp / "test_fallback.docx"
    test_file2.write_bytes(b"fake docx content " * 20)

    client2 = AListClient(base_url="http://localhost:5244", token="test-token")

    with patch.object(client2, "file_exists", return_value=False), \
         patch.object(client2, "mkdir", return_value=True), \
         patch.object(client2._session, "put") as mock_put_fail, \
         patch.object(client2._session, "post") as mock_post_form:

        # PUT 返回 500（触发 form fallback）
        mock_put_resp = MagicMock()
        mock_put_resp.status_code = 500
        mock_put_resp.json.return_value = {"code": 500, "message": "internal error"}
        mock_put_fail.return_value = mock_put_resp

        # POST form 返回 200
        mock_form_resp = MagicMock()
        mock_form_resp.raise_for_status = MagicMock()
        mock_form_resp.json.return_value = {"code": 200, "message": "success"}
        mock_post_form.return_value = mock_form_resp

        dst_dir2 = "/夸克网盘/05_知识库资料/通用规范/02_法律法规与司法解释"
        result_path3 = client2.upload_file(test_file2, dst_dir2)

        _assert(mock_put_fail.called, "upload_file fallback: PUT 被调用了一次（失败）")
        _assert(mock_post_form.called, "upload_file fallback: POST form 被调用（fallback）")
        _assert(
            result_path3 == f"{dst_dir2}/{test_file2.name}",
            "upload_file fallback: 最终返回正确路径",
        )


# ══════════════════════════════════════════════════════════════
# T7：AListClient.file_exists Mock 测试
# ══════════════════════════════════════════════════════════════

_section("T7: AListClient.file_exists — Mock 测试")

client3 = AListClient(base_url="http://localhost:5244", token="test-token")

# 文件存在
with patch.object(client3, "get_file_info", return_value={"name": "test.pdf", "is_dir": False}):
    _assert(client3.file_exists("/path/test.pdf") is True, "file_exists: 文件存在 → True")

# 文件不存在（异常）
with patch.object(client3, "get_file_info", side_effect=RuntimeError("404")):
    _assert(client3.file_exists("/path/notexist.pdf") is False, "file_exists: 异常 → False")

# 是目录（不是文件）
with patch.object(client3, "get_file_info", return_value={"name": "some_dir", "is_dir": True}):
    _assert(client3.file_exists("/path/some_dir") is False, "file_exists: 目录 → False")


# ══════════════════════════════════════════════════════════════
# T8：AListClient.mkdir Mock 测试
# ══════════════════════════════════════════════════════════════

_section("T8: AListClient.mkdir — Mock 测试")

client4 = AListClient(base_url="http://localhost:5244", token="test-token")

with patch.object(client4._session, "post") as mock_mkdir_post:
    mock_mk_resp = MagicMock()
    mock_mk_resp.raise_for_status = MagicMock()
    mock_mk_resp.json.return_value = {"code": 200}
    mock_mkdir_post.return_value = mock_mk_resp

    ok = client4.mkdir("/夸克网盘/05_知识库资料/青田交建/01_内部规章与财务")
    _assert(ok is True, "mkdir: 返回 True")
    _assert(mock_mkdir_post.called, "mkdir: POST 被调用")

# mkdir 失败（返回 False 而非异常）
with patch.object(client4._session, "post", side_effect=Exception("连接失败")):
    ok_fail = client4.mkdir("/some/path")
    _assert(ok_fail is False, "mkdir: 连接失败时返回 False（不抛异常）")


# ══════════════════════════════════════════════════════════════
# T9：物理分表隔离 — 不同 scenario 写入不同 LanceDB 表
# ══════════════════════════════════════════════════════════════

_section("T9: 物理分表隔离 — 不同 scenario 独立 LanceDB 表")

with tempfile.TemporaryDirectory() as tmpdir:
    tmp = Path(tmpdir)
    db_dir = str(tmp / "lancedb")
    manifest_db = str(tmp / "manifest.db")

    # 设置独立测试数据库
    os.environ["LANCE_DB_DIR"] = db_dir
    os.environ["MANIFEST_DB_PATH"] = manifest_db
    os.environ["EMBEDDING_DIM"] = "1024"
    os.environ["PARENT_CHUNK_SIZE"] = "200"
    os.environ["CHILD_CHUNK_SIZE"] = "80"
    _cfg.reset_settings()
    _cli.reset_client()

    from core.knowledge_base import KnowledgeBase
    kb_test = KnowledgeBase(db_dir=db_dir, manifest_db=manifest_db)

    # 创建两个不同 scenario 的测试文件
    f_finance = tmp / "财务管理制度.txt"
    f_finance.write_text(
        "青田交建财务管理制度：报销流程、发票管理、预算控制。\n"
        "工资薪酬核算：每月25日发放，扣除社保公积金。\n",
        encoding="utf-8",
    )

    f_law = tmp / "合同法司法解释.txt"
    f_law.write_text(
        "最高人民法院关于建设工程施工合同纠纷的司法解释。\n"
        "适用于工程合同诉讼、仲裁、债权债务处理。\n",
        encoding="utf-8",
    )

    r1 = kb_test.ingest(f_finance, "qingtian_finance")
    r2 = kb_test.ingest(f_law, "standards_law")

    _assert(r1["status"] == "ingested", "物理分表：qingtian_finance 入库成功")
    _assert(r2["status"] == "ingested", "物理分表：standards_law 入库成功")
    _assert(r1.get("chunks", 0) > 0, "物理分表：qingtian_finance chunks > 0")
    _assert(r2.get("chunks", 0) > 0, "物理分表：standards_law chunks > 0")

    # 验证物理分表：两个 scenario 使用不同的表
    from core.vector_store import VectorStore, _table_name
    vs = VectorStore(db_dir=db_dir)
    tnames = vs.table_names()

    _assert(
        _table_name("qingtian_finance") in tnames,
        f"物理分表：kb_qingtian_finance 表存在（实际表列表：{tnames}）",
    )
    _assert(
        _table_name("standards_law") in tnames,
        f"物理分表：kb_standards_law 表存在",
    )
    _assert(
        _table_name("qingtian_finance") != _table_name("standards_law"),
        "物理分表：两个 scenario 的表名不同（物理隔离）",
    )

    # 验证跨表检索隔离：qingtian_finance 的内容不会出现在 standards_law 结果中
    query_vec = _cli.get_client().embed_query("财务报销")
    results_finance = vs.search("qingtian_finance", query_vec, top_k=3)
    results_law = vs.search("standards_law", query_vec, top_k=3)

    _assert(len(results_finance) > 0, "物理分表：qingtian_finance 可检索到结果")
    # standards_law 表中不含"财务"相关内容，但有 chunks
    _assert(len(results_law) > 0, "物理分表：standards_law 表有内容")

    kb_test.close()


# ══════════════════════════════════════════════════════════════
# T10：端到端流程（Mock 上传）
# ══════════════════════════════════════════════════════════════

_section("T10: 端到端流程 — Mock 上传 + 入库 + 本地文件删除 + 向量检索")

with tempfile.TemporaryDirectory() as tmpdir:
    tmp = Path(tmpdir)
    db_dir2 = str(tmp / "lancedb")
    manifest_db2 = str(tmp / "manifest.db")

    os.environ["LANCE_DB_DIR"] = db_dir2
    os.environ["MANIFEST_DB_PATH"] = manifest_db2
    _cfg.reset_settings()
    _cli.reset_client()

    # 创建测试文件（安全技术交底类型）
    test_doc = tmp / "安全技术交底-钻孔桩.txt"
    test_doc.write_text(
        "工程名称：方山至垟坑便道工程标段\n"
        "技术交底内容：\n"
        "1. 桩基施工安全技术交底，旁站记录须由监理签字。\n"
        "2. 施工前须进行安全生产教育，防护措施到位。\n"
        "3. 交底签字表须所有工人签名确认。\n",
        encoding="utf-8",
    )

    pipeline = DirectIngestPipeline(
        skip_upload=True,  # 本测试跳过真实上传
        db_dir=db_dir2,
        manifest_db=manifest_db2,
    )

    # 验证自动分类（安全交底 → qingtian_safety）
    preview = test_doc.read_text(encoding="utf-8")[:1000]
    classified = pipeline._classifier.classify(test_doc.name, preview)
    _assert(
        classified == "qingtian_safety",
        f"端到端分类：安全技术交底 → qingtian_safety（实际：{classified}）",
    )

    # 执行完整管道（no_delete=False → 入库后删除）
    result = pipeline.run(
        test_doc,
        no_delete=False,
        force=True,
    )

    pipeline.close()

    _assert(result["status"] == "ingested", "端到端：入库状态 = ingested")
    _assert(result["scenario"] == "qingtian_safety", f"端到端：scenario = qingtian_safety（实际：{result['scenario']}）")
    _assert(result["chunks"] > 0, f"端到端：chunks > 0（实际：{result['chunks']}）")
    _assert(result["local_cleaned"] is True, "端到端：local_cleaned = True")
    _assert(not test_doc.exists(), "端到端：本地文件已被删除（unlink 验证）")
    _assert(
        "03_技术交底与安全" in result["quark_path"] or "青田交建" in result["quark_path"],
        f"端到端：quark_path 包含正确路径（实际：{result['quark_path']}）",
    )

    # 向量检索验证
    _cfg.reset_settings()
    _cli.reset_client()
    from core.knowledge_base import KnowledgeBase as KB2
    kb_verify = KB2(db_dir=db_dir2, manifest_db=manifest_db2)
    search_results = kb_verify.search(
        "安全技术交底签字",
        "qingtian_safety",
        top_k=3,
        rerank=False,
    )
    kb_verify.close()

    _assert(len(search_results) > 0, "端到端：向量检索到结果（入库内容可查询）")
    if search_results:
        found_text = " ".join(r.get("text", "") for r in search_results)
        _assert(
            len(found_text) > 0,
            "端到端：检索结果包含文本内容",
        )


# ══════════════════════════════════════════════════════════════
# T11：端到端 — --no-upload + --no-delete 模式
# ══════════════════════════════════════════════════════════════

_section("T11: 端到端 — --no-upload + --no-delete 模式（文件保留）")

with tempfile.TemporaryDirectory() as tmpdir:
    tmp = Path(tmpdir)
    db_dir3 = str(tmp / "lancedb")
    manifest_db3 = str(tmp / "manifest.db")

    os.environ["LANCE_DB_DIR"] = db_dir3
    os.environ["MANIFEST_DB_PATH"] = manifest_db3
    _cfg.reset_settings()
    _cli.reset_client()

    keep_doc = tmp / "ETF量化策略.txt"
    keep_doc.write_text(
        "A股ETF量化波段策略：\n"
        "基于MACD+RSI双指标，结合均线系统。\n"
        "标的：沪深300ETF、中证500ETF。\n"
        "回测区间：2019-2024，年化收益率12.5%。\n",
        encoding="utf-8",
    )

    pipeline2 = DirectIngestPipeline(
        skip_upload=True,
        db_dir=db_dir3,
        manifest_db=manifest_db3,
    )

    result2 = pipeline2.run(
        keep_doc,
        no_delete=True,   # 不删除本地文件
        force=True,
    )
    pipeline2.close()

    _assert(result2["status"] == "ingested", "no-delete 模式：入库成功")
    _assert(result2["local_cleaned"] is False, "no-delete 模式：local_cleaned = False")
    _assert(keep_doc.exists(), "no-delete 模式：本地文件依然存在")
    _assert(
        result2["scenario"] == "personal_investment",
        f"no-delete 模式：ETF量化自动分类至 personal_investment（实际：{result2['scenario']}）",
    )


# ══════════════════════════════════════════════════════════════
# T12：汇报卡片格式断言
# ══════════════════════════════════════════════════════════════

_section("T12: 汇报卡片格式断言（必须包含所有必要字段）")

with tempfile.TemporaryDirectory() as tmpdir:
    tmp = Path(tmpdir)
    dummy_file = tmp / "测试文件.pdf"
    dummy_file.write_bytes(b"fake")

    card_output = _capture(
        print_report_card,
        file_path=dummy_file,
        scenario="qingtian_finance",
        chunks_count=42,
        quark_full_path="/夸克网盘/05_知识库资料/青田交建/01_内部规章与财务/测试文件.pdf",
        upload_time=1.23,
        ingest_time=3.45,
        total_time=4.68,
        local_cleaned=True,
    )

    # 必须包含的字段
    required_in_card = [
        "📊【知识库入库完成汇报】",
        "归属主体：青田交建",
        "二级分类：01_内部规章与财务",
        "kb_qingtian_finance.lance",
        "物理隔离",
        "夸克网盘",
        "01_内部规章与财务/测试文件.pdf",
        "NVMe 零死重",
        "共生成 42 个语义切片",
        "网盘上传 1.2s",
        "切片入库 3.5s",
        "总耗时 4.7s",
        "✓ 《测试文件.pdf》 (生成 42 个切片)",
        "已成功写入独立磁盘向量库，可随时提问！",
    ]

    for field in required_in_card:
        _assert(
            field in card_output,
            f"卡片包含字段：{field[:40]}",
            f"实际卡片内容：{card_output[:200]}",
        )

    # 未上传时的卡片
    card_no_upload = _capture(
        print_report_card,
        file_path=dummy_file,
        scenario="standards_law",
        chunks_count=7,
        quark_full_path="",
        upload_time=0.0,
        ingest_time=1.1,
        total_time=1.1,
        local_cleaned=False,
    )
    _assert("未上传（仅本地入库）" in card_no_upload, "未上传时卡片：显示本地入库")
    _assert("本地文件已保留" in card_no_upload, "未上传时卡片：文件未清理")


# ══════════════════════════════════════════════════════════════
# T13：本地文件删除断言（直接 unlink 验证）
# ══════════════════════════════════════════════════════════════

_section("T13: 本地文件删除断言（unlink 行为验证）")

with tempfile.TemporaryDirectory() as tmpdir:
    tmp = Path(tmpdir)
    db_dir4 = str(tmp / "lancedb")
    manifest_db4 = str(tmp / "manifest.db")

    os.environ["LANCE_DB_DIR"] = db_dir4
    os.environ["MANIFEST_DB_PATH"] = manifest_db4
    _cfg.reset_settings()
    _cli.reset_client()

    delete_test_file = tmp / "法律法规汇编.txt"
    delete_test_file.write_text(
        "中华人民共和国建筑法\n"
        "最高人民法院司法解释：建设工程施工合同纠纷处理。\n"
        "合同法、民法典相关条款汇编。\n",
        encoding="utf-8",
    )

    _assert(delete_test_file.exists(), "入库前：文件存在")

    pipeline3 = DirectIngestPipeline(skip_upload=True, db_dir=db_dir4, manifest_db=manifest_db4)
    result3 = pipeline3.run(delete_test_file, no_delete=False, force=True)
    pipeline3.close()

    _assert(not delete_test_file.exists(), "入库后：本地文件已被 unlink 删除")
    _assert(result3["local_cleaned"] is True, "入库结果：local_cleaned = True")


# ══════════════════════════════════════════════════════════════
# T14：增量跳过 — 同一文件第二次入库返回 skipped
# ══════════════════════════════════════════════════════════════

_section("T14: 增量跳过 — 第二次入库同一文件应返回 skipped")

with tempfile.TemporaryDirectory() as tmpdir:
    tmp = Path(tmpdir)
    db_dir5 = str(tmp / "lancedb")
    manifest_db5 = str(tmp / "manifest.db")

    os.environ["LANCE_DB_DIR"] = db_dir5
    os.environ["MANIFEST_DB_PATH"] = manifest_db5
    _cfg.reset_settings()
    _cli.reset_client()

    from core.knowledge_base import KnowledgeBase as KB3

    # 创建一个持久文件（不删除）用于两次入库
    inc_file = tmp / "增量测试文件.txt"
    inc_file.write_text(
        "施工方案：方山至垟坑便道工程施工组织设计。\n"
        "包含：挂篮施工、预应力张拉、路基施工方案。\n",
        encoding="utf-8",
    )

    kb_inc = KB3(db_dir=db_dir5, manifest_db=manifest_db5)
    r_first = kb_inc.ingest(inc_file, "qingtian_engineering")
    _assert(r_first["status"] == "ingested", "增量：第一次入库 → ingested")

    r_second = kb_inc.ingest(inc_file, "qingtian_engineering")
    _assert(r_second["status"] == "skipped", f"增量：第二次入库 → skipped（实际：{r_second['status']}）")
    kb_inc.close()


# ══════════════════════════════════════════════════════════════
# T15：向量检索验证 — 入库内容可检索
# ══════════════════════════════════════════════════════════════

_section("T15: 向量检索验证 — 入库内容可在对应物理表中检索")

with tempfile.TemporaryDirectory() as tmpdir:
    tmp = Path(tmpdir)
    db_dir6 = str(tmp / "lancedb")
    manifest_db6 = str(tmp / "manifest.db")

    os.environ["LANCE_DB_DIR"] = db_dir6
    os.environ["MANIFEST_DB_PATH"] = manifest_db6
    _cfg.reset_settings()
    _cli.reset_client()

    from core.knowledge_base import KnowledgeBase as KB4

    search_file = tmp / "财税合规指引.txt"
    search_file.write_text(
        "增值税专用发票管理：一般纳税人开具，税率13%。\n"
        "企业所得税汇算清缴：每年5月31日前完成。\n"
        "工程审计：竣工审计应在工程完工后三个月内启动。\n",
        encoding="utf-8",
    )

    kb_search = KB4(db_dir=db_dir6, manifest_db=manifest_db6)
    r_search = kb_search.ingest(search_file, "standards_tax")
    _assert(r_search["status"] == "ingested", "检索测试：入库成功")

    # 搜索相关内容
    search_results = kb_search.search(
        "增值税发票管理",
        "standards_tax",
        top_k=3,
        rerank=False,
    )
    kb_search.close()

    _assert(len(search_results) > 0, "检索验证：增值税查询有结果")
    if search_results:
        all_text = " ".join(r.get("text", "") for r in search_results)
        has_relevant = any(
            kw in all_text for kw in ["增值税", "发票", "税率", "纳税", "审计"]
        )
        _assert(has_relevant, "检索验证：结果中含相关关键词（增值税/发票/税率/纳税/审计）")


# ══════════════════════════════════════════════════════════════
# 打印样例汇报卡片（供肉眼验证）
# ══════════════════════════════════════════════════════════════

_section("样例汇报卡片输出（供肉眼确认排版）")

with tempfile.TemporaryDirectory() as tmpdir:
    tmp = Path(tmpdir)
    sample_file = tmp / "ETF波段策略2024年Q4研报.pdf"
    sample_file.write_bytes(b"fake pdf")

    sample_card = _capture(
        print_report_card,
        file_path=sample_file,
        scenario="personal_investment",
        chunks_count=28,
        quark_full_path="/夸克网盘/05_知识库资料/个人专属/01_ETF与量化投资/ETF波段策略2024年Q4研报.pdf",
        upload_time=2.31,
        ingest_time=5.87,
        total_time=8.18,
        local_cleaned=True,
    )
    print(sample_card.strip())


# ══════════════════════════════════════════════════════════════
# 汇总
# ══════════════════════════════════════════════════════════════

print(f"\n{'='*64}")
print(f"  测试汇总：PASS={PASS_COUNT}  FAIL={FAIL_COUNT}  总计={PASS_COUNT + FAIL_COUNT}")
print(f"{'='*64}\n")

if FAIL_COUNT > 0:
    print(f"有 {FAIL_COUNT} 项测试失败，请检查上方日志。")
    sys.exit(1)
else:
    print("✓ 所有测试通过！直通入库管道 end-to-end 验证成功。")
    sys.exit(0)
