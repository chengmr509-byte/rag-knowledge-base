#!/usr/bin/env python3
"""自测脚本：智能自动分类入库功能（AutoClassifier + 待整理工作流）。

测试覆盖：
  1. AutoClassifier 关键词分类（文件名）
  2. AutoClassifier 模糊文件名 + 内容二次分类
  3. AutoClassifier 兜底 general
  4. AListClient.move_file Mock 测试
  5. QuarkSyncResult 自动分类标记
  6. ingest_and_clean 自动分类路径（Mock）
  7. 汇报卡片自动分类标注
  8. 端到端：从"待整理"入库并验证卡片输出（Mock 模式）

用法：
  .venv/bin/python test_auto_classify.py
"""

from __future__ import annotations

import io
import os
import sys
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch, call

# ── 项目根目录 ────────────────────────────────────────────────
PROJECT_ROOT = Path(__file__).parent
sys.path.insert(0, str(PROJECT_ROOT))

# ── Mock 模式（避免真实向量 API 调用）────────────────────────
os.environ["MOCK_EMBEDDING"] = "true"
os.environ["LOG_LEVEL"] = "WARNING"

import core.config as _cfg
_cfg.reset_settings()

import core.client_siliconflow as _cli
_cli.reset_client()

# ── 导入被测模块 ──────────────────────────────────────────────
from sync_quark import (
    AutoClassifier,
    AListClient,
    QuarkSyncResult,
    _print_card,
    _extract_text_preview,
    SCENARIO_LABELS,
    FOLDER_MAP,
    QUARK_BASE_PATH,
    QUARK_PENDING_DIR,
    SCENARIO_FOLDER,
)

# ═════════════════════════════════════════════════════════════════════
# 工具函数
# ═════════════════════════════════════════════════════════════════════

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
        return True
    _fail(name, reason)
    return False


def _section(title: str) -> None:
    print(f"\n{'─'*60}")
    print(f"  {title}")
    print(f"{'─'*60}")


def _capture_print(fn, *args, **kwargs) -> str:
    buf = io.StringIO()
    old = sys.stdout
    sys.stdout = buf
    try:
        fn(*args, **kwargs)
    finally:
        sys.stdout = old
    return buf.getvalue()


# ═════════════════════════════════════════════════════════════════════
# 测试 1：AutoClassifier 文件名关键词分类
# ═════════════════════════════════════════════════════════════════════

_section("1. AutoClassifier 文件名关键词分类")

clf = AutoClassifier()

# 1-a：规范类关键词（JTG/GB → standards）
_assert(clf.classify("JTG路基施工规范.pdf") == "standards",
        "standards: JTG路基施工规范.pdf")
_assert(clf.classify("桥梁挂篮预应力张拉技术规程.docx") == "qingtian",
        "qingtian: 桥梁挂篮预应力张拉.docx")
_assert(clf.classify("沥青路面配合比设计.pdf") == "qingtian",
        "qingtian: 沥青路面配合比设计.pdf（含沥青→qingtian关键词）")
_assert(clf.classify("桩基施工监理评定计量手册.pdf") == "qingtian",
        "qingtian: 桩基施工监理评定计量.pdf")

# 1-b：内部行政类（薪酬/税务等，兜底 standards）
_assert(clf.classify("差旅报销发票管理制度.docx") == "standards",
        "standards: 差旅报销发票管理制度.docx（无qingtian精确词→兜底）")
_assert(clf.classify("2024年薪酬审计预决算报告.xlsx") == "standards",
        "standards: 薪酬审计预决算报告.xlsx（兜底）")
_assert(clf.classify("企业税务扣缴操作指南.pdf") == "standards",
        "standards: 税务扣缴操作指南.pdf（兜底）")

# 1-c：个人专属关键词（ETF/量化 → personal）
_assert(clf.classify("ETF基金波段策略研报2024.pdf") == "personal",
        "personal: ETF基金波段策略研报.pdf")
_assert(clf.classify("A股K线估值指数仓位分析.docx") == "personal",
        "personal: A股K线估值指数仓位.docx")
_assert(clf.classify("可转债量化回测报告.pdf") == "personal",
        "personal: 可转债量化回测.pdf")


# ═════════════════════════════════════════════════════════════════════
# 测试 2：模糊文件名 + 内容二次分类
# ═════════════════════════════════════════════════════════════════════

_section("2. 模糊文件名 + 内容二次分类")

# 2-a：模糊文件名，靠内容判断
highway_content = "本规范适用于公路工程隧道路基沥青路面的施工监理。"
_assert(
    clf.classify("未命名.pdf", content_preview=highway_content) == "qingtian",
    "模糊文件名+公路内容 → qingtian",
)

finance_content = "本制度规定了差旅报销、发票审核、薪酬核算的流程。"
_assert(
    clf.classify("第1章.docx", content_preview=finance_content) == "standards",
    "模糊文件名+财务内容 → standards（无精确qingtian关键词，兜底）",
)

investment_content = "本研报分析ETF基金的K线形态与仓位策略配置。"
_assert(
    clf.classify("document.pdf", content_preview=investment_content) == "personal",
    "模糊文件名+投资内容 → personal",
)

# 2-b：文件名有关键词时，不依赖内容
_assert(
    clf.classify("公路工程标准化手册.pdf", content_preview="无关内容") == "standards",
    "文件名含'公路工程'匹配 standards 关键词",
)

# 2-c：完全无法判断 → standards（兜底）
_assert(
    clf.classify("未命名.txt", content_preview="这是一段普通文字，没有任何领域特征。") == "standards",
    "无关键词 → 兜底 standards",
)
_assert(
    clf.classify("new document.pdf") == "standards",
    "模糊文件名+无内容 → 兜底 standards",
)


# ═════════════════════════════════════════════════════════════════════
# 测试 3：_extract_text_preview
# ═════════════════════════════════════════════════════════════════════

_section("3. _extract_text_preview 文本提取")

with tempfile.TemporaryDirectory() as tmpdir:
    tmp = Path(tmpdir)

    # 3-a：txt 文件直接读取
    txt = tmp / "sample.txt"
    txt.write_text("公路工程施工规范：路基压实度标准。" * 50, encoding="utf-8")
    preview = _extract_text_preview(txt, max_chars=100)
    _assert(len(preview) <= 100, "txt: 预览长度不超过 100 字符")
    _assert("公路工程" in preview, "txt: 预览包含关键文本")

    # 3-b：md 文件直接读取
    md = tmp / "readme.md"
    md.write_text("# 财务报销制度\n\n发票审核流程说明。", encoding="utf-8")
    preview_md = _extract_text_preview(md)
    _assert("财务报销" in preview_md, "md: 预览包含关键文本")

    # 3-c：不存在的文件 → 空字符串
    preview_none = _extract_text_preview(tmp / "nonexistent.pdf")
    _assert(preview_none == "", "不存在的文件 → 空字符串")


# ═════════════════════════════════════════════════════════════════════
# 测试 4：AListClient.move_file Mock 测试
# ═════════════════════════════════════════════════════════════════════

_section("4. AListClient.move_file Mock 测试")

client = AListClient(base_url="http://127.0.0.1:5244", token="test_token")

# 4-a：移动成功（code=200）
with patch.object(client._session, "post") as mock_post:
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = {"code": 200, "message": "success"}
    mock_post.return_value = mock_resp

    ok = client.move_file(
        src_dir="/夸克网盘/05_知识库资料/待整理",
        dst_dir="/夸克网盘/05_知识库资料/公路工程",
        file_names=["桥梁规范.pdf"],
    )
    _assert(ok is True, "move_file: code=200 → True")

    # 验证调用参数
    call_args = mock_post.call_args
    payload = call_args[1]["json"]
    _assert(payload["src_dir"] == "/夸克网盘/05_知识库资料/待整理", "move_file: src_dir 正确")
    _assert(payload["dst_dir"] == "/夸克网盘/05_知识库资料/公路工程", "move_file: dst_dir 正确")
    _assert(payload["names"] == ["桥梁规范.pdf"], "move_file: names 正确")

# 4-b：移动失败（code=403）
with patch.object(client._session, "post") as mock_post:
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = {"code": 403, "message": "权限不足"}
    mock_post.return_value = mock_resp

    ok = client.move_file(
        src_dir="/待整理",
        dst_dir="/公路工程",
        file_names=["test.pdf"],
    )
    _assert(ok is False, "move_file: code=403 → False")

# 4-c：网络异常 → False（不抛异常）
with patch.object(client._session, "post", side_effect=ConnectionError("连接失败")):
    ok = client.move_file("/src", "/dst", ["file.pdf"])
    _assert(ok is False, "move_file: 网络异常 → False（静默处理）")


# ═════════════════════════════════════════════════════════════════════
# 测试 5：QuarkSyncResult 自动分类标记
# ═════════════════════════════════════════════════════════════════════

_section("5. QuarkSyncResult 自动分类标记")

# 5-a：普通文件（非待整理）
r_normal = QuarkSyncResult(
    quark_path="/夸克网盘/05_知识库资料/公路工程/规范.pdf",
    scenario="highway",
    file_name="规范.pdf",
)
_assert(r_normal.auto_classified is False, "普通文件: auto_classified=False")
_assert(r_normal.from_pending is False, "普通文件: from_pending=False")

# 5-b：待整理文件
r_pending = QuarkSyncResult(
    quark_path="/夸克网盘/05_知识库资料/待整理/新文件.pdf",
    scenario="highway",
    file_name="新文件.pdf",
    from_pending=True,
    classified_from="/夸克网盘/05_知识库资料/待整理",
)
_assert(r_pending.auto_classified is True, "待整理文件: auto_classified=True")
_assert(r_pending.from_pending is True, "待整理文件: from_pending=True")
_assert(r_pending.classified_from == "/夸克网盘/05_知识库资料/待整理",
        "待整理文件: classified_from 正确")


# ═════════════════════════════════════════════════════════════════════
# 测试 6：SCENARIO_FOLDER 反向映射
# ═════════════════════════════════════════════════════════════════════

_section("6. 常量完整性验证")

_assert(QUARK_PENDING_DIR == "/夸克网盘/05_知识库资料/待整理", "QUARK_PENDING_DIR 正确")
# 旧 scenario 在 SCENARIO_FOLDER 中兼容映射到新网盘目录名
_assert(SCENARIO_FOLDER.get("highway") == "青田交建", "SCENARIO_FOLDER: highway → 青田交建（兼容）")
_assert(SCENARIO_FOLDER.get("finance") == "青田交建", "SCENARIO_FOLDER: finance → 青田交建（兼容）")
_assert(SCENARIO_FOLDER.get("investment") == "个人专属", "SCENARIO_FOLDER: investment → 个人专属（兼容）")
_assert(SCENARIO_FOLDER.get("general") == "通用规范", "SCENARIO_FOLDER: general → 通用规范（兼容）")
_assert(len(SCENARIO_FOLDER) == 7, "SCENARIO_FOLDER 共 7 项（3新+4旧兼容）")


# ═════════════════════════════════════════════════════════════════════
# 测试 7：汇报卡片自动分类标注
# ═════════════════════════════════════════════════════════════════════

_section("7. 汇报卡片自动分类标注")

# 7-a：包含自动分类项的卡片
mixed_results = [
    {
        "status": "ingested",
        "file": "/夸克网盘/05_知识库资料/待整理/施工规范.pdf",
        "quark_path": "/夸克网盘/05_知识库资料/待整理/施工规范.pdf",
        "scenario": "highway",
        "chunks": 15,
        "auto_classified": True,
        "classified_to": "highway",
        "classified_from_dir": "/夸克网盘/05_知识库资料/待整理",
    },
    {
        "status": "ingested",
        "file": "/夸克网盘/05_知识库资料/公路工程/旧规范.pdf",
        "quark_path": "/夸克网盘/05_知识库资料/公路工程/旧规范.pdf",
        "scenario": "highway",
        "chunks": 8,
        "auto_classified": False,
    },
    {
        "status": "skipped",
        "file": "/夸克网盘/05_知识库资料/公路工程/桥梁.docx",
        "quark_path": "/夸克网盘/05_知识库资料/公路工程/桥梁.docx",
        "scenario": "highway",
        "chunks": 0,
    },
]

card_out = _capture_print(_print_card, "highway", mixed_results, 2.5, cleaned_count=1)

_assert("📊【知识库入库完成汇报】" in card_out, "卡片包含标题行")
_assert("专业场景：公路工程" in card_out, "卡片显示中文场景名")
_assert("新增/更新 2 个" in card_out, "变动统计：2 个新增")
_assert("自动归档" in card_out, "卡片含自动归档统计")
_assert("\u4ece\u201c\u5f85\u6574\u7406\u201d\u667a\u80fd\u5206\u7c7b\u5e76\u5165\u5e93 1 \u4e2a\u6587\u4ef6" in card_out, "自动归档数量正确")
_assert("[待整理 ➔ 自动分类至: 公路工程(highway)]" in card_out,
        "自动分类明细标注正确")
_assert("✓ 《旧规范.pdf》 (生成 8 个切片)" in card_out, "普通入库行不含自动分类标注")
_assert("○ 《桥梁.docx》 (未变化，跳过)" in card_out, "跳过行正确")
_assert("本地清理：已自动删除 1 个暂存原文件" in card_out, "清理统计显示")

# 7-b：无自动分类时，不显示自动归档行
normal_results = [
    {"status": "ingested", "file": "/x/y.pdf", "quark_path": "/x/y.pdf",
     "scenario": "finance", "chunks": 5},
]
card_normal = _capture_print(_print_card, "finance", normal_results, 1.0)
_assert("自动归档" not in card_normal, "无自动分类时不显示自动归档行")


# ═════════════════════════════════════════════════════════════════════
# 测试 8：端到端 - 待整理入库 + 分类 + 移动（Mock 模式）
# ═════════════════════════════════════════════════════════════════════

_section("8. 端到端：待整理入库 + 自动分类 + 移动（Mock 模式）")

from sync_quark import ingest_and_clean, QuarkSyncResult

TEST_DIR = Path(tempfile.mkdtemp(prefix="rag_autoclassify_test_"))

os.environ["LANCE_DB_DIR"] = str(TEST_DIR / "lancedb")
os.environ["MANIFEST_DB_PATH"] = str(TEST_DIR / "manifest.db")
os.environ["EMBEDDING_DIM"] = "1024"
os.environ["PARENT_CHUNK_SIZE"] = "400"
os.environ["CHILD_CHUNK_SIZE"] = "100"

_cfg.reset_settings()
_cli.reset_client()

# 创建待整理暂存文件（公路工程内容）
pending_dir = TEST_DIR / "_pending" / "highway"
pending_dir.mkdir(parents=True, exist_ok=True)

highway_file = pending_dir / "公路施工技术要点.md"
highway_file.write_text(
    "# 公路施工技术要点\n\n"
    "## 路基工程\n\n"
    "路基压实度应符合规范要求，施工前须检测地基承载力。\n"
    "沥青路面铺设须在气温 10°C 以上进行，并控制碾压温度。\n"
    "桩基施工需严格按照 JTG 规范执行，确保计量记录完整。\n",
    encoding="utf-8",
)

# 创建 QuarkSyncResult（待整理类型）
r = QuarkSyncResult(
    quark_path="/夸克网盘/05_知识库资料/待整理/公路施工技术要点.md",
    scenario="highway",
    file_name="公路施工技术要点.md",
    from_pending=True,
    classified_from="/夸克网盘/05_知识库资料/待整理",
)
r.local_staging = highway_file
r.quark_fingerprint = "test_fp_123"

# Mock AListClient.move_file
mock_client = MagicMock(spec=AListClient)
mock_client.move_file.return_value = True

# 执行入库（使用真实 KB，Mock 模式向量）
import time as _time
t0 = _time.time()
results = ingest_and_clean(
    [r],
    client=mock_client,
    clean_after_ingest=True,
    move_after_ingest=True,
)
elapsed = _time.time() - t0

_assert(len(results) == 1, "端到端：返回 1 个结果")
res = results[0]
_assert(res.get("status") == "ingested", f"端到端：状态为 ingested（实际：{res.get('status')}）")
_assert(res.get("chunks", 0) > 0, f"端到端：chunks > 0（实际：{res.get('chunks')}）")
_assert(res.get("auto_classified") is True, "端到端：auto_classified=True")
_assert(res.get("classified_to") == "highway", "端到端：classified_to=highway")

# 验证 move_file 被调用
_assert(mock_client.move_file.called, "端到端：move_file 被调用")
call_args = mock_client.move_file.call_args
_assert(
    call_args[1]["src_dir"] == "/夸克网盘/05_知识库资料/待整理"
    or call_args[0][0] == "/夸克网盘/05_知识库资料/待整理",
    "端到端：move_file src_dir 为待整理目录",
)
_assert(
    call_args[1]["dst_dir"] == "/夸克网盘/05_知识库资料/青田交建"
    or call_args[0][1] == "/夸克网盘/05_知识库资料/青田交建",
    "端到端：move_file dst_dir 为青田交建目录（highway 兼容映射到青田交建）",
)

# 验证本地文件已清理
_assert(not highway_file.exists(), "端到端：本地暂存文件已清理")
_assert(r.cleaned is True, "端到端：r.cleaned=True")

# 打印卡片
card_e2e = _capture_print(_print_card, "highway", results, elapsed, cleaned_count=1)
_assert("待整理 ➔ 自动分类至" in card_e2e, "端到端卡片：包含自动分类标注")
_assert("公路工程(highway)" in card_e2e, "端到端卡片：分类目标显示正确")

print("\n--- 端到端卡片输出示例 ---")
print(card_e2e.strip())
print("--- 卡片输出结束 ---")

# 清理
shutil.rmtree(TEST_DIR, ignore_errors=True)


# ═════════════════════════════════════════════════════════════════════
# 测试 9：move_after_ingest=False 时不调用 move_file
# ═════════════════════════════════════════════════════════════════════

_section("9. move_after_ingest=False 不移动文件")

TEST_DIR2 = Path(tempfile.mkdtemp(prefix="rag_no_move_test_"))
os.environ["LANCE_DB_DIR"] = str(TEST_DIR2 / "lancedb")
os.environ["MANIFEST_DB_PATH"] = str(TEST_DIR2 / "manifest.db")
_cfg.reset_settings()
_cli.reset_client()

pending_dir2 = TEST_DIR2 / "_pending" / "finance"
pending_dir2.mkdir(parents=True, exist_ok=True)
finance_file = pending_dir2 / "差旅报销制度.txt"
finance_file.write_text("差旅报销：发票审核、税务扣缴规定说明。", encoding="utf-8")

r2 = QuarkSyncResult(
    quark_path="/夸克网盘/05_知识库资料/待整理/差旅报销制度.txt",
    scenario="finance",
    file_name="差旅报销制度.txt",
    from_pending=True,
    classified_from="/夸克网盘/05_知识库资料/待整理",
)
r2.local_staging = finance_file
r2.quark_fingerprint = "test_fp_456"

mock_client2 = MagicMock(spec=AListClient)
mock_client2.move_file.return_value = True

results2 = ingest_and_clean(
    [r2],
    client=mock_client2,
    clean_after_ingest=False,  # 不清理
    move_after_ingest=False,   # 不移动
)
_assert(len(results2) == 1, "no_move: 返回 1 个结果")
_assert(results2[0].get("status") == "ingested", "no_move: 入库成功")
_assert(not mock_client2.move_file.called, "no_move: move_file 未被调用")
_assert(finance_file.exists(), "no_move: 本地文件未被清理")

shutil.rmtree(TEST_DIR2, ignore_errors=True)


# ═════════════════════════════════════════════════════════════════════
# 汇总
# ═════════════════════════════════════════════════════════════════════

print(f"\n{'='*60}")
print(f"  测试汇总：PASS={PASS_COUNT}  FAIL={FAIL_COUNT}  总计={PASS_COUNT+FAIL_COUNT}")
print(f"{'='*60}\n")

if FAIL_COUNT > 0:
    print(f"有 {FAIL_COUNT} 项测试失败，请检查上方日志。")
    sys.exit(1)
else:
    print("所有测试通过！AutoClassifier + 待整理工作流验证成功。")
    sys.exit(0)
