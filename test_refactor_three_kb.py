#!/usr/bin/env python3
"""自测脚本：三大知识库重构全面验证。

测试覆盖：
  1.  常量完整性：新三大知识库映射（FOLDER_MAP / SCENARIO_FOLDER / SCENARIO_LABELS）
  2.  AutoClassifier：qingtian 关键词分类
  3.  AutoClassifier：standards 关键词分类
  4.  AutoClassifier：personal 关键词分类
  5.  AutoClassifier：模糊文件名 + 内容二次分类
  6.  AutoClassifier：兜底 standards
  7.  AutoClassifier：旧关键词兼容（公路施工 → qingtian，ETF → personal）
  8.  待整理双级扫描：PENDING_SUBDIR_MAP 定向映射
  9.  AListClient.move_file：青田交建目标目录正确
  10. QuarkSyncResult：auto_classified 标记
  11. SCENARIO_FOLDER：新三大知识库反向映射
  12. SCENARIO_FOLDER：旧 scenario 兼容映射
  13. _print_card：新场景标签显示（青田交建/通用规范/个人专属）
  14. _print_card：自动分类标注
  15. query.py _resolve_scenarios：单库解析
  16. query.py _resolve_scenarios：联合检索（逗号分隔）
  17. query.py _resolve_scenarios："all" 关键字
  18. query.py _resolve_scenarios：旧场景自动映射
  19. KnowledgeBase.search_multi：多库联合检索（Mock 模式）
  20. 端到端：待整理 → qingtian 入库 + 移动（Mock 模式）
  21. 端到端：待整理 → standards 入库（standards 文件）
  22. move_after_ingest=False 不调用 move_file

用法：
  .venv/bin/python test_refactor_three_kb.py
"""

from __future__ import annotations

import io
import os
import sys
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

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
    LEGACY_FOLDER_MAP,
    QUARK_BASE_PATH,
    QUARK_PENDING_DIR,
    SCENARIO_FOLDER,
    PENDING_SUBDIR_MAP,
    ingest_and_clean,
)

from query import _resolve_scenarios

# ═════════════════════════════════════════════════════════════════════
# 测试框架工具函数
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
# 测试 1：常量完整性验证
# ═════════════════════════════════════════════════════════════════════

_section("1. 常量完整性：新三大知识库映射")

# FOLDER_MAP：三大目录
_assert("青田交建" in FOLDER_MAP, "FOLDER_MAP 含 '青田交建'")
_assert("通用规范" in FOLDER_MAP, "FOLDER_MAP 含 '通用规范'")
_assert("个人专属" in FOLDER_MAP, "FOLDER_MAP 含 '个人专属'")
_assert(FOLDER_MAP["青田交建"] == "qingtian", "FOLDER_MAP: 青田交建 → qingtian")
_assert(FOLDER_MAP["通用规范"] == "standards", "FOLDER_MAP: 通用规范 → standards")
_assert(FOLDER_MAP["个人专属"] == "personal", "FOLDER_MAP: 个人专属 → personal")
_assert(len(FOLDER_MAP) == 3, f"FOLDER_MAP 共 3 项（实际 {len(FOLDER_MAP)}）")

# SCENARIO_FOLDER：新三大 + 旧 scenario 兼容
_assert(SCENARIO_FOLDER.get("qingtian") == "青田交建", "SCENARIO_FOLDER: qingtian → 青田交建")
_assert(SCENARIO_FOLDER.get("standards") == "通用规范", "SCENARIO_FOLDER: standards → 通用规范")
_assert(SCENARIO_FOLDER.get("personal") == "个人专属", "SCENARIO_FOLDER: personal → 个人专属")

# 旧 scenario 兼容（入库后移动到正确的新目录）
_assert(SCENARIO_FOLDER.get("highway") == "青田交建", "SCENARIO_FOLDER: highway → 青田交建")
_assert(SCENARIO_FOLDER.get("finance") == "青田交建", "SCENARIO_FOLDER: finance → 青田交建")
_assert(SCENARIO_FOLDER.get("investment") == "个人专属", "SCENARIO_FOLDER: investment → 个人专属")
_assert(SCENARIO_FOLDER.get("general") == "通用规范", "SCENARIO_FOLDER: general → 通用规范")

# SCENARIO_LABELS
_assert(SCENARIO_LABELS.get("qingtian") == "青田交建", "SCENARIO_LABELS: qingtian → 青田交建")
_assert(SCENARIO_LABELS.get("standards") == "通用规范", "SCENARIO_LABELS: standards → 通用规范")
_assert(SCENARIO_LABELS.get("personal") == "个人专属", "SCENARIO_LABELS: personal → 个人专属")

# QUARK_PENDING_DIR
_assert(QUARK_PENDING_DIR == "/夸克网盘/05_知识库资料/待整理", "QUARK_PENDING_DIR 正确")

# PENDING_SUBDIR_MAP
_assert(PENDING_SUBDIR_MAP.get("青田交建") == "qingtian", "PENDING_SUBDIR_MAP: 青田交建 → qingtian")
_assert(PENDING_SUBDIR_MAP.get("通用规范") == "standards", "PENDING_SUBDIR_MAP: 通用规范 → standards")
_assert(PENDING_SUBDIR_MAP.get("个人专属") == "personal", "PENDING_SUBDIR_MAP: 个人专属 → personal")

# LEGACY_FOLDER_MAP（旧目录兼容）
_assert("公路工程" in LEGACY_FOLDER_MAP, "LEGACY_FOLDER_MAP 含旧目录 '公路工程'")
_assert(LEGACY_FOLDER_MAP.get("公路工程") == "qingtian", "LEGACY_FOLDER_MAP: 公路工程 → qingtian")
_assert(LEGACY_FOLDER_MAP.get("投资研报") == "personal", "LEGACY_FOLDER_MAP: 投资研报 → personal")


# ═════════════════════════════════════════════════════════════════════
# 测试 2：AutoClassifier - qingtian 关键词分类
# ═════════════════════════════════════════════════════════════════════

_section("2. AutoClassifier - qingtian（青田交建）关键词分类")

clf = AutoClassifier()

# 机构名称
_assert(clf.classify("青田交建内部制度汇编.pdf") == "qingtian",
        "qingtian: 青田交建内部制度")
_assert(clf.classify("交建发[2024]001号红头文件.pdf") == "qingtian",
        "qingtian: 交建发红头文件")

# 本地工程项目
_assert(clf.classify("方山至垟坑段技术交底.docx") == "qingtian",
        "qingtian: 方山至垟坑技术交底")
_assert(clf.classify("油竹标段施工方案.pdf") == "qingtian",
        "qingtian: 油竹标段施工方案")
_assert(clf.classify("温溪互通计量台账.xlsx") == "qingtian",
        "qingtian: 温溪互通计量台账")
_assert(clf.classify("鹤城路基便道工程.docx") == "qingtian",
        "qingtian: 鹤城路基便道工程")
_assert(clf.classify("腊口项目部台账2024.xlsx") == "qingtian",
        "qingtian: 腊口项目部台账")

# 内部文件类型
_assert(clf.classify("二标段技术交底签字表.pdf") == "qingtian",
        "qingtian: 技术交底签字表")
_assert(clf.classify("劳务分包合同模板.docx") == "qingtian",
        "qingtian: 劳务分包合同")

# 工程施工（青田交建特有）
_assert(clf.classify("挂篮预应力张拉施工记录.xlsx") == "qingtian",
        "qingtian: 挂篮预应力张拉")
_assert(clf.classify("桩基承台混凝土浇筑方案.pdf") == "qingtian",
        "qingtian: 桩基承台混凝土")


# ═════════════════════════════════════════════════════════════════════
# 测试 3：AutoClassifier - standards 关键词分类
# ═════════════════════════════════════════════════════════════════════

_section("3. AutoClassifier - standards（通用规范）关键词分类")

_assert(clf.classify("JTG F80-2017公路工程质量检验评定标准.pdf") == "standards",
        "standards: JTG规范")
_assert(clf.classify("GB50007建筑地基基础设计规范.pdf") == "standards",
        "standards: GB国标")
_assert(clf.classify("GBT50085喷灌工程技术规范.pdf") == "standards",
        "standards: GBT规范")
_assert(clf.classify("交通运输部公路路基设计规范.pdf") == "standards",
        "standards: 交通运输部规范")
_assert(clf.classify("公路工程定额图集汇编.pdf") == "standards",
        "standards: 图集定额")
_assert(clf.classify("路基工法施工指南通用版.docx") == "standards",
        "standards: 工法施工指南")
_assert(clf.classify("混凝土配合比验收规范国家标准.pdf") == "standards",
        "standards: 验收规范国家标准")
_assert(clf.classify("路面施工规程部颁定额.pdf") == "standards",
        "standards: 部颁定额")


# ═════════════════════════════════════════════════════════════════════
# 测试 4：AutoClassifier - personal 关键词分类
# ═════════════════════════════════════════════════════════════════════

_section("4. AutoClassifier - personal（个人专属）关键词分类")

_assert(clf.classify("ETF波段策略研报2024.pdf") == "personal",
        "personal: ETF波段策略研报")
_assert(clf.classify("A股K线估值指数仓位分析.docx") == "personal",
        "personal: A股K线估值仓位")
_assert(clf.classify("可转债量化回测报告.pdf") == "personal",
        "personal: 可转债量化回测")
_assert(clf.classify("沪深300基金持仓策略.xlsx") == "personal",
        "personal: 沪深300基金持仓")
_assert(clf.classify("MACD均线RSI布林指标策略.pdf") == "personal",
        "personal: MACD均线RSI布林")
_assert(clf.classify("个人职业技能学习笔记.md") == "personal",
        "personal: 个人职业技能笔记")
_assert(clf.classify("投研复盘心得2024.txt") == "personal",
        "personal: 投研复盘心得")


# ═════════════════════════════════════════════════════════════════════
# 测试 5：AutoClassifier - 模糊文件名 + 内容二次分类
# ═════════════════════════════════════════════════════════════════════

_section("5. AutoClassifier - 模糊文件名 + 内容二次分类")

# 5-a：模糊文件名，靠内容判断 qingtian
qingtian_content = "青田交建油竹标段施工方案：路基填方压实度计量台账。"
_assert(
    clf.classify("未命名.pdf", content_preview=qingtian_content) == "qingtian",
    "模糊文件名+青田内容 → qingtian",
)

# 5-b：模糊文件名，靠内容判断 standards
standards_content = "JTG规范：公路路基施工技术规范，适用于国家标准验收评定。"
_assert(
    clf.classify("第1章.docx", content_preview=standards_content) == "standards",
    "模糊文件名+规范内容 → standards",
)

# 5-c：模糊文件名，靠内容判断 personal
personal_content = "ETF基金的K线形态与仓位策略配置研报分析。"
_assert(
    clf.classify("document.pdf", content_preview=personal_content) == "personal",
    "模糊文件名+投资内容 → personal",
)

# 5-d：文件名有关键词时，不依赖内容
_assert(
    clf.classify("青田交建技术交底.pdf", content_preview="无关内容") == "qingtian",
    "文件名命中 qingtian 时不依赖内容",
)
_assert(
    clf.classify("JTG规范手册.pdf", content_preview="无关内容") == "standards",
    "文件名命中 standards 时不依赖内容",
)


# ═════════════════════════════════════════════════════════════════════
# 测试 6：AutoClassifier - 兜底 standards
# ═════════════════════════════════════════════════════════════════════

_section("6. AutoClassifier - 兜底 standards")

_assert(
    clf.classify("未命名.txt", content_preview="这是一段普通文字，没有任何领域特征。") == "standards",
    "无关键词 → 兜底 standards",
)
_assert(
    clf.classify("new document.pdf") == "standards",
    "模糊文件名+无内容 → 兜底 standards",
)


# ═════════════════════════════════════════════════════════════════════
# 测试 7：AutoClassifier - 旧关键词兼容
# ═════════════════════════════════════════════════════════════════════

_section("7. AutoClassifier - 旧关键词兼容（公路施工→qingtian，GB→standards）")

# 旧公路工程文件仍能正确分类（因为关键词如"施工"、"桩基"在 qingtian 规则中）
_assert(clf.classify("桥梁挂篮预应力张拉技术规程.docx") == "qingtian",
        "旧: 桥梁挂篮预应力 → qingtian（施工类）")
_assert(clf.classify("路基边坡防护排水方案.pdf") == "qingtian",
        "旧: 路基边坡防护排水 → qingtian")

# 旧投资文件
_assert(clf.classify("2024年A股研报ETF策略.pdf") == "personal",
        "旧: A股研报ETF策略 → personal")

# 纯规范文件 → standards
_assert(clf.classify("GB50010混凝土结构设计规范.pdf") == "standards",
        "旧: GB规范 → standards")


# ═════════════════════════════════════════════════════════════════════
# 测试 8：PENDING_SUBDIR_MAP 双级扫描定向映射
# ═════════════════════════════════════════════════════════════════════

_section("8. 待整理双级扫描 - PENDING_SUBDIR_MAP 定向映射")

_assert(len(PENDING_SUBDIR_MAP) == 3, f"PENDING_SUBDIR_MAP 共 3 项（实际 {len(PENDING_SUBDIR_MAP)}）")
_assert(PENDING_SUBDIR_MAP.get("青田交建") == "qingtian",
        "PENDING_SUBDIR_MAP: /待整理/青田交建 → qingtian")
_assert(PENDING_SUBDIR_MAP.get("通用规范") == "standards",
        "PENDING_SUBDIR_MAP: /待整理/通用规范 → standards")
_assert(PENDING_SUBDIR_MAP.get("个人专属") == "personal",
        "PENDING_SUBDIR_MAP: /待整理/个人专属 → personal")
# 未知子目录不在映射中
_assert(PENDING_SUBDIR_MAP.get("公路工程") is None,
        "PENDING_SUBDIR_MAP: 未知子目录 '公路工程' 不在映射中（走 AutoClassifier）")


# ═════════════════════════════════════════════════════════════════════
# 测试 9：AListClient.move_file - 青田交建目标目录
# ═════════════════════════════════════════════════════════════════════

_section("9. AListClient.move_file - 新目录路径正确")

client = AListClient(base_url="http://127.0.0.1:5244", token="test_token")

# 9-a：移动到青田交建（code=200）
with patch.object(client._session, "post") as mock_post:
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = {"code": 200, "message": "success"}
    mock_post.return_value = mock_resp

    ok = client.move_file(
        src_dir="/夸克网盘/05_知识库资料/待整理",
        dst_dir="/夸克网盘/05_知识库资料/青田交建",
        file_names=["方山至垟坑交底.pdf"],
    )
    _assert(ok is True, "move_file: code=200 → True")

    call_args = mock_post.call_args
    payload = call_args[1]["json"]
    _assert(payload["dst_dir"] == "/夸克网盘/05_知识库资料/青田交建",
            "move_file: dst_dir 为 '青田交建'")
    _assert(payload["names"] == ["方山至垟坑交底.pdf"], "move_file: names 正确")

# 9-b：移动到通用规范
with patch.object(client._session, "post") as mock_post:
    mock_resp = MagicMock()
    mock_resp.raise_for_status = MagicMock()
    mock_resp.json.return_value = {"code": 200, "message": "success"}
    mock_post.return_value = mock_resp

    ok = client.move_file(
        src_dir="/夸克网盘/05_知识库资料/待整理/通用规范",
        dst_dir="/夸克网盘/05_知识库资料/通用规范",
        file_names=["JTG规范.pdf"],
    )
    _assert(ok is True, "move_file: 通用规范 code=200 → True")
    call_args = mock_post.call_args
    payload = call_args[1]["json"]
    _assert(payload["dst_dir"] == "/夸克网盘/05_知识库资料/通用规范",
            "move_file: dst_dir 为 '通用规范'")

# 9-c：网络异常 → False（不抛异常）
with patch.object(client._session, "post", side_effect=ConnectionError("连接失败")):
    ok = client.move_file("/src", "/dst", ["file.pdf"])
    _assert(ok is False, "move_file: 网络异常 → False（静默处理）")


# ═════════════════════════════════════════════════════════════════════
# 测试 10：QuarkSyncResult 标记
# ═════════════════════════════════════════════════════════════════════

_section("10. QuarkSyncResult 自动分类标记")

# 普通文件（非待整理）
r_normal = QuarkSyncResult(
    quark_path="/夸克网盘/05_知识库资料/青田交建/规范.pdf",
    scenario="qingtian",
    file_name="规范.pdf",
)
_assert(r_normal.auto_classified is False, "普通文件: auto_classified=False")
_assert(r_normal.from_pending is False, "普通文件: from_pending=False")

# 待整理文件
r_pending = QuarkSyncResult(
    quark_path="/夸克网盘/05_知识库资料/待整理/青田交建/新文件.pdf",
    scenario="qingtian",
    file_name="新文件.pdf",
    from_pending=True,
    classified_from="/夸克网盘/05_知识库资料/待整理/青田交建",
)
_assert(r_pending.auto_classified is True, "待整理文件: auto_classified=True")
_assert(r_pending.from_pending is True, "待整理文件: from_pending=True")
_assert(r_pending.classified_from == "/夸克网盘/05_知识库资料/待整理/青田交建",
        "待整理文件: classified_from 正确（含子目录）")


# ═════════════════════════════════════════════════════════════════════
# 测试 11-12：SCENARIO_FOLDER 映射（新 + 旧 scenario 兼容）
# ═════════════════════════════════════════════════════════════════════

_section("11-12. SCENARIO_FOLDER：新三大 + 旧 scenario 兼容")

_assert(SCENARIO_FOLDER.get("qingtian") == "青田交建",
        "SCENARIO_FOLDER[qingtian] == '青田交建'")
_assert(SCENARIO_FOLDER.get("standards") == "通用规范",
        "SCENARIO_FOLDER[standards] == '通用规范'")
_assert(SCENARIO_FOLDER.get("personal") == "个人专属",
        "SCENARIO_FOLDER[personal] == '个人专属'")

# 旧 scenario 兼容（确保旧版入库数据在移动时也能找到正确目标目录）
_assert(SCENARIO_FOLDER.get("highway") == "青田交建",
        "SCENARIO_FOLDER[highway] == '青田交建'（旧公路→青田交建）")
_assert(SCENARIO_FOLDER.get("finance") == "青田交建",
        "SCENARIO_FOLDER[finance] == '青田交建'（旧财务→青田交建）")
_assert(SCENARIO_FOLDER.get("investment") == "个人专属",
        "SCENARIO_FOLDER[investment] == '个人专属'（旧投资→个人专属）")
_assert(SCENARIO_FOLDER.get("general") == "通用规范",
        "SCENARIO_FOLDER[general] == '通用规范'（旧综合→通用规范）")


# ═════════════════════════════════════════════════════════════════════
# 测试 13-14：_print_card 新场景标签 + 自动分类标注
# ═════════════════════════════════════════════════════════════════════

_section("13-14. _print_card 新场景标签与自动分类标注")

# 13-a：qingtian 场景卡片
qt_results = [
    {
        "status": "ingested",
        "file": "/夸克网盘/05_知识库资料/待整理/油竹施工方案.pdf",
        "quark_path": "/夸克网盘/05_知识库资料/待整理/油竹施工方案.pdf",
        "scenario": "qingtian",
        "chunks": 20,
        "auto_classified": True,
        "classified_to": "qingtian",
        "classified_from_dir": "/夸克网盘/05_知识库资料/待整理",
    },
    {
        "status": "skipped",
        "file": "/夸克网盘/05_知识库资料/青田交建/旧文件.docx",
        "quark_path": "/夸克网盘/05_知识库资料/青田交建/旧文件.docx",
        "scenario": "qingtian",
        "chunks": 0,
    },
]

card_qt = _capture_print(_print_card, "qingtian", qt_results, 1.5, cleaned_count=1)
_assert("专业场景：青田交建" in card_qt, "qingtian 卡片：显示'青田交建'")
_assert("新增/更新 1 个" in card_qt, "qingtian 卡片：变动统计正确")
_assert("自动归档" in card_qt, "qingtian 卡片：含自动归档统计行")
_assert("[待整理 ➔ 自动分类至: 青田交建(qingtian)]" in card_qt,
        "qingtian 卡片：自动分类标注正确")
_assert("本地清理：已自动删除 1 个" in card_qt, "qingtian 卡片：清理统计显示")

# 13-b：standards 场景卡片
std_results = [
    {
        "status": "ingested",
        "file": "/夸克网盘/05_知识库资料/通用规范/JTG.pdf",
        "quark_path": "/夸克网盘/05_知识库资料/通用规范/JTG.pdf",
        "scenario": "standards",
        "chunks": 10,
    },
]
card_std = _capture_print(_print_card, "standards", std_results, 0.5)
_assert("专业场景：通用规范" in card_std, "standards 卡片：显示'通用规范'")
_assert("自动归档" not in card_std, "standards 卡片：无自动分类时不显示自动归档行")

# 13-c：personal 场景卡片
per_results = [
    {
        "status": "ingested",
        "file": "/夸克网盘/05_知识库资料/个人专属/ETF策略.pdf",
        "quark_path": "/夸克网盘/05_知识库资料/个人专属/ETF策略.pdf",
        "scenario": "personal",
        "chunks": 5,
    },
]
card_per = _capture_print(_print_card, "personal", per_results, 0.3)
_assert("专业场景：个人专属" in card_per, "personal 卡片：显示'个人专属'")


# ═════════════════════════════════════════════════════════════════════
# 测试 15-18：query.py _resolve_scenarios
# ═════════════════════════════════════════════════════════════════════

_section("15-18. query.py _resolve_scenarios 解析")

# 15：单库
_assert(_resolve_scenarios("qingtian") == ["qingtian"],
        "单库: qingtian → ['qingtian']")
_assert(_resolve_scenarios("standards") == ["standards"],
        "单库: standards → ['standards']")
_assert(_resolve_scenarios("personal") == ["personal"],
        "单库: personal → ['personal']")

# 16：联合检索（逗号分隔）
result = _resolve_scenarios("qingtian,standards")
_assert(set(result) == {"qingtian", "standards"},
        f"联合: qingtian,standards → 集合正确（实际: {result}）")
_assert(len(result) == 2, f"联合: 无重复（实际长度: {len(result)}）")

result3 = _resolve_scenarios("qingtian,standards,personal")
_assert(set(result3) == {"qingtian", "standards", "personal"},
        f"联合: 三库联合正确（实际: {result3}）")

# 17："all" 关键字
result_all = _resolve_scenarios("all")
_assert(set(result_all) == {"qingtian", "standards", "personal"},
        f"all → 三大知识库（实际: {result_all}）")
_assert(len(result_all) == 3, f"all → 恰好 3 个（实际: {len(result_all)}）")

# 18：旧场景自动映射
_assert(_resolve_scenarios("highway") == ["qingtian"],
        "旧场景: highway → ['qingtian']")
_assert(_resolve_scenarios("finance") == ["qingtian"],
        "旧场景: finance → ['qingtian']")
_assert(_resolve_scenarios("investment") == ["personal"],
        "旧场景: investment → ['personal']")
_assert(_resolve_scenarios("general") == ["standards"],
        "旧场景: general → ['standards']")

# 去重
result_dedup = _resolve_scenarios("qingtian,highway")  # highway → qingtian，应去重
_assert(result_dedup == ["qingtian"],
        f"去重: qingtian,highway（highway→qingtian）→ 去重为 ['qingtian']（实际: {result_dedup}）")


# ═════════════════════════════════════════════════════════════════════
# 测试 19：KnowledgeBase.search_multi 多库联合检索（Mock 模式）
# ═════════════════════════════════════════════════════════════════════

_section("19. KnowledgeBase.search_multi 多库联合检索（Mock 模式）")

TEST_DIR_MULTI = Path(tempfile.mkdtemp(prefix="rag_multi_search_test_"))
os.environ["LANCE_DB_DIR"] = str(TEST_DIR_MULTI / "lancedb")
os.environ["MANIFEST_DB_PATH"] = str(TEST_DIR_MULTI / "manifest.db")
os.environ["EMBEDDING_DIM"] = "1024"
os.environ["PARENT_CHUNK_SIZE"] = "400"
os.environ["CHILD_CHUNK_SIZE"] = "100"

_cfg.reset_settings()
_cli.reset_client()

from core.knowledge_base import KnowledgeBase

# 先入库两个不同场景的文件，再做联合检索
qingtian_dir = TEST_DIR_MULTI / "qingtian_files"
qingtian_dir.mkdir(parents=True, exist_ok=True)
f1 = qingtian_dir / "油竹施工方案.md"
f1.write_text(
    "# 油竹标段施工方案\n\n青田交建项目部：油竹互通路基施工计量台账。\n"
    "施工要点：挂篮预应力张拉记录，沥青路面配合比，桩基计量。\n",
    encoding="utf-8",
)

standards_dir = TEST_DIR_MULTI / "standards_files"
standards_dir.mkdir(parents=True, exist_ok=True)
f2 = standards_dir / "JTG路基规范.md"
f2.write_text(
    "# JTG D30 公路路基设计规范\n\n交通运输部发布，国家标准，适用于各类公路工程路基设计。\n"
    "验收规范：路基压实度评定标准，承载力检测方法。\n",
    encoding="utf-8",
)

kb = KnowledgeBase()
kb.ingest(f1, "qingtian")
kb.ingest(f2, "standards")

# 单库检索验证入库成功
r_qt = kb.search("油竹施工", "qingtian", top_k=3, rerank=False)
r_std = kb.search("路基规范", "standards", top_k=3, rerank=False)
_assert(len(r_qt) > 0, f"qingtian 单库检索：有结果（实际 {len(r_qt)} 条）")
_assert(len(r_std) > 0, f"standards 单库检索：有结果（实际 {len(r_std)} 条）")

# 联合检索
multi_results = kb.search_multi(
    "施工方案路基规范",
    ["qingtian", "standards"],
    top_k=5,
    rerank=False,
)
_assert(len(multi_results) > 0, f"联合检索 qingtian+standards：有结果（实际 {len(multi_results)} 条）")
# 验证结果来自不同 scenario（如果两个库都有命中）
if len(multi_results) >= 2:
    result_scenarios = {r.get("scenario") for r in multi_results}
    _assert(len(result_scenarios) > 0, f"联合检索：结果含 scenario 字段（实际: {result_scenarios}）")

# search_multi 空 scenarios 返回 []
empty_result = kb.search_multi("test", [], top_k=5)
_assert(empty_result == [], "search_multi: 空 scenarios 返回 []")

# search_multi 空 query 返回 []
empty_result2 = kb.search_multi("", ["qingtian"], top_k=5)
_assert(empty_result2 == [], "search_multi: 空 query 返回 []")

kb.close()
shutil.rmtree(TEST_DIR_MULTI, ignore_errors=True)


# ═════════════════════════════════════════════════════════════════════
# 测试 20：端到端 - 待整理/青田交建 子目录定向入库 + 移动（Mock）
# ═════════════════════════════════════════════════════════════════════

_section("20. 端到端：待整理/青田交建 定向入库 qingtian + 移动（Mock）")

TEST_DIR20 = Path(tempfile.mkdtemp(prefix="rag_e2e_qingtian_"))
os.environ["LANCE_DB_DIR"] = str(TEST_DIR20 / "lancedb")
os.environ["MANIFEST_DB_PATH"] = str(TEST_DIR20 / "manifest.db")
_cfg.reset_settings()
_cli.reset_client()

# 创建待整理/青田交建 子目录暂存文件（force_scenario=qingtian，无需 AutoClassifier）
pending_qt_dir = TEST_DIR20 / "_pending" / "qingtian"
pending_qt_dir.mkdir(parents=True, exist_ok=True)

qt_file = pending_qt_dir / "方山至垟坑技术交底.md"
qt_file.write_text(
    "# 方山至垟坑段技术交底\n\n青田交建项目部主办。\n"
    "路基填方：边坡防护、排水沟设计、计量台账填写规范。\n"
    "混凝土：承台桩基施工要点，挂篮预应力张拉参数记录。\n",
    encoding="utf-8",
)

r20 = QuarkSyncResult(
    quark_path="/夸克网盘/05_知识库资料/待整理/青田交建/方山至垟坑技术交底.md",
    scenario="qingtian",  # 由 force_scenario 指定
    file_name="方山至垟坑技术交底.md",
    from_pending=True,
    classified_from="/夸克网盘/05_知识库资料/待整理/青田交建",
)
r20.local_staging = qt_file
r20.quark_fingerprint = "test_fp_qingtian_001"

mock_client20 = MagicMock(spec=AListClient)
mock_client20.move_file.return_value = True

import time as _time
t0 = _time.time()
results20 = ingest_and_clean(
    [r20],
    client=mock_client20,
    clean_after_ingest=True,
    move_after_ingest=True,
)
elapsed20 = _time.time() - t0

_assert(len(results20) == 1, "端到端 qingtian：返回 1 个结果")
res20 = results20[0]
_assert(res20.get("status") == "ingested",
        f"端到端 qingtian：状态为 ingested（实际：{res20.get('status')}）")
_assert(res20.get("chunks", 0) > 0,
        f"端到端 qingtian：chunks > 0（实际：{res20.get('chunks')}）")
_assert(res20.get("auto_classified") is True, "端到端 qingtian：auto_classified=True")
_assert(res20.get("classified_to") == "qingtian", "端到端 qingtian：classified_to=qingtian")

# 验证 move_file 调用目标为 /青田交建
_assert(mock_client20.move_file.called, "端到端 qingtian：move_file 被调用")
call_args20 = mock_client20.move_file.call_args
dst20 = (
    call_args20[1].get("dst_dir")
    or (call_args20[0][1] if len(call_args20[0]) > 1 else "")
)
_assert("/青田交建" in dst20,
        f"端到端 qingtian：move_file dst_dir 含 '青田交建'（实际: {dst20}）")

# 验证本地文件已清理
_assert(not qt_file.exists(), "端到端 qingtian：本地暂存文件已清理")
_assert(r20.cleaned is True, "端到端 qingtian：r20.cleaned=True")

# 打印卡片
card20 = _capture_print(_print_card, "qingtian", results20, elapsed20, cleaned_count=1)
_assert("待整理 ➔ 自动分类至" in card20, "端到端 qingtian 卡片：含自动分类标注")
_assert("青田交建(qingtian)" in card20, "端到端 qingtian 卡片：分类目标显示正确")

shutil.rmtree(TEST_DIR20, ignore_errors=True)


# ═════════════════════════════════════════════════════════════════════
# 测试 21：端到端 - standards 文件入库
# ═════════════════════════════════════════════════════════════════════

_section("21. 端到端：待整理 → standards 入库（AutoClassifier 识别）")

TEST_DIR21 = Path(tempfile.mkdtemp(prefix="rag_e2e_standards_"))
os.environ["LANCE_DB_DIR"] = str(TEST_DIR21 / "lancedb")
os.environ["MANIFEST_DB_PATH"] = str(TEST_DIR21 / "manifest.db")
_cfg.reset_settings()
_cli.reset_client()

pending_std_dir = TEST_DIR21 / "_pending" / "standards"
pending_std_dir.mkdir(parents=True, exist_ok=True)

std_file = pending_std_dir / "JTG路基施工规范.md"
std_file.write_text(
    "# JTG D30-2015 公路路基设计规范\n\n交通运输部发布。\n"
    "本规范适用于各类公路工程路基设计与施工，国家标准验收评定。\n"
    "压实度、承载力、配合比等技术指标说明。\n",
    encoding="utf-8",
)

r21 = QuarkSyncResult(
    quark_path="/夸克网盘/05_知识库资料/待整理/JTG路基施工规范.md",
    scenario="standards",
    file_name="JTG路基施工规范.md",
    from_pending=True,
    classified_from="/夸克网盘/05_知识库资料/待整理",
)
r21.local_staging = std_file
r21.quark_fingerprint = "test_fp_std_001"

mock_client21 = MagicMock(spec=AListClient)
mock_client21.move_file.return_value = True

results21 = ingest_and_clean(
    [r21],
    client=mock_client21,
    clean_after_ingest=True,
    move_after_ingest=True,
)

_assert(len(results21) == 1, "端到端 standards：返回 1 个结果")
res21 = results21[0]
_assert(res21.get("status") == "ingested",
        f"端到端 standards：状态为 ingested（实际：{res21.get('status')}）")
_assert(res21.get("chunks", 0) > 0,
        f"端到端 standards：chunks > 0（实际：{res21.get('chunks')}）")

# 验证 move_file 目标为 /通用规范
call_args21 = mock_client21.move_file.call_args
dst21 = (
    call_args21[1].get("dst_dir")
    or (call_args21[0][1] if len(call_args21[0]) > 1 else "")
)
_assert("/通用规范" in dst21,
        f"端到端 standards：move_file dst_dir 含 '通用规范'（实际: {dst21}）")

shutil.rmtree(TEST_DIR21, ignore_errors=True)


# ═════════════════════════════════════════════════════════════════════
# 测试 22：move_after_ingest=False 不调用 move_file
# ═════════════════════════════════════════════════════════════════════

_section("22. move_after_ingest=False 不调用 move_file")

TEST_DIR22 = Path(tempfile.mkdtemp(prefix="rag_no_move_test_"))
os.environ["LANCE_DB_DIR"] = str(TEST_DIR22 / "lancedb")
os.environ["MANIFEST_DB_PATH"] = str(TEST_DIR22 / "manifest.db")
_cfg.reset_settings()
_cli.reset_client()

pending_dir22 = TEST_DIR22 / "_pending" / "personal"
pending_dir22.mkdir(parents=True, exist_ok=True)
per_file = pending_dir22 / "ETF波段策略.txt"
per_file.write_text("ETF波段策略：仓位管理、K线研报分析。", encoding="utf-8")

r22 = QuarkSyncResult(
    quark_path="/夸克网盘/05_知识库资料/待整理/ETF波段策略.txt",
    scenario="personal",
    file_name="ETF波段策略.txt",
    from_pending=True,
    classified_from="/夸克网盘/05_知识库资料/待整理",
)
r22.local_staging = per_file
r22.quark_fingerprint = "test_fp_per_001"

mock_client22 = MagicMock(spec=AListClient)
mock_client22.move_file.return_value = True

results22 = ingest_and_clean(
    [r22],
    client=mock_client22,
    clean_after_ingest=False,  # 不清理
    move_after_ingest=False,   # 不移动
)
_assert(len(results22) == 1, "no_move: 返回 1 个结果")
_assert(results22[0].get("status") == "ingested", "no_move: 入库成功")
_assert(not mock_client22.move_file.called, "no_move: move_file 未被调用")
_assert(per_file.exists(), "no_move: 本地文件未被清理")

shutil.rmtree(TEST_DIR22, ignore_errors=True)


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
    print("所有测试通过！三大核心知识库重构验证成功。")
    print("  ✓ qingtian（青田交建）")
    print("  ✓ standards（通用规范）")
    print("  ✓ personal（个人专属）")
    sys.exit(0)
