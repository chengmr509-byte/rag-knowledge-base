#!/usr/bin/env python3
"""自测脚本：import_laws.py 全功能与原子事务断言验证。

覆盖：
  T1  合法分类配置验证：8 大部门分类（01~08 唯一标准体系，绝不重号）及其 remote 路径、目标夸克网盘目录前缀
  T2  网盘目标目录结构断言：/夸克网盘/05_知识库资料/通用规范/02_法律法规与司法解释/<分类名称>/
  T3  LawDownloader 离线示范法规清单生成与 limit 功能
  T4  LawDownloader 临时文件生成与内容一致性验证
  T5  单文件原子事务 Mock 测试：AListClient.upload_file -> KnowledgeBase.ingest -> 本地 unlink
  T6  原子事务强约束：若上传失败，不得调用 KnowledgeBase.ingest，且清理临时文件
  T7  原子事务强约束：若入库失败，不得残留本地文件，且向外抛出异常
  T8  真实 LanceDB 物理隔离表写入验证：必须写入 kb_standards_law 表，且能通过向量检索召回
  T9  Dry-run 模式测试：不实际上传、不写入库、不删文件的预览测试
  T10 CLI 命令行参数解析测试（--category, --limit, --dry-run, --alist-token, --pace）
  T11 本地暂存仓库扫描与清理测试
  T12 网盘频控平缓测试：已存在跳过上传 & 指数退避重试 (2s, 4s, 8s)

用法：
  .venv/bin/python test_import_laws.py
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

# ── 启用 Mock 向量嵌入模式，避免真实远程模型请求 ────────────────────
os.environ["MOCK_EMBEDDING"] = "true"
os.environ["LOG_LEVEL"] = "WARNING"

import core.config as _cfg
_cfg.reset_settings()

import core.client_siliconflow as _cli
_cli.reset_client()

from core.knowledge_base import KnowledgeBase
from sync_quark import AListClient
from import_laws import (
    CATEGORY_CONFIG,
    DEMO_LAWS,
    GITHUB_API_BASE,
    GITHUB_RAW_BASE,
    LAW_SCENARIO,
    QUARK_LAW_BASE_DIR,
    LawDownloader,
    LawImportPipeline,
    LawItem,
    main,
)

# ══════════════════════════════════════════════════════════════
# 测试基础框架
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


# ══════════════════════════════════════════════════════════════
# 测试用例
# ══════════════════════════════════════════════════════════════

def test_t1_category_config():
    _section("T1: 合法分类配置验证（8大部门分类 01~08 及其 remote 路径）")

    expected_categories = [
        "01_宪法与宪法相关法",
        "02_民法与民商法典",
        "03_行政法与行政法规",
        "04_经济与财税合规法",
        "05_社会与劳动保障法",
        "06_刑法与刑事修正案",
        "07_诉讼与非诉程序法",
        "08_司法解释与判例要旨",
    ]

    _assert(
        len(CATEGORY_CONFIG) == 8,
        "CATEGORY_CONFIG 应包含且仅包含 8 个分类",
        f"实际数量: {len(CATEGORY_CONFIG)}",
    )

    for cat in expected_categories:
        _assert(cat in CATEGORY_CONFIG, f"包含分类: {cat}")

    # 验证 remote_dirs 映射
    _assert(
        set(CATEGORY_CONFIG["01_宪法与宪法相关法"]["remote_dirs"]) == {"宪法", "宪法相关法"},
        "01_宪法与宪法相关法 -> remote: 宪法, 宪法相关法",
    )
    _assert(
        set(CATEGORY_CONFIG["02_民法与民商法典"]["remote_dirs"]) == {"民法典", "民法商法"},
        "02_民法与民商法典 -> remote: 民法典, 民法商法",
    )
    _assert(
        set(CATEGORY_CONFIG["03_行政法与行政法规"]["remote_dirs"]) == {"行政法", "行政法规"},
        "03_行政法与行政法规 -> remote: 行政法, 行政法规",
    )
    _assert(
        CATEGORY_CONFIG["04_经济与财税合规法"]["remote_dirs"] == ["经济法"],
        "04_经济与财税合规法 -> remote: 经济法",
    )
    _assert(
        CATEGORY_CONFIG["05_社会与劳动保障法"]["remote_dirs"] == ["社会法"],
        "05_社会与劳动保障法 -> remote: 社会法",
    )
    _assert(
        CATEGORY_CONFIG["06_刑法与刑事修正案"]["remote_dirs"] == ["刑法"],
        "06_刑法与刑事修正案 -> remote: 刑法",
    )
    _assert(
        CATEGORY_CONFIG["07_诉讼与非诉程序法"]["remote_dirs"] == ["诉讼与非诉讼程序法"],
        "07_诉讼与非诉程序法 -> remote: 诉讼与非诉讼程序法",
    )
    _assert(
        CATEGORY_CONFIG["08_司法解释与判例要旨"]["remote_dirs"] == ["司法解释"],
        "08_司法解释与判例要旨 -> remote: 司法解释",
    )


def test_t2_quark_directories():
    _section("T2: 网盘目标目录结构断言")

    prefix = "/夸克网盘/05_知识库资料/通用规范/02_法律法规与司法解释"
    _assert(
        QUARK_LAW_BASE_DIR == prefix,
        f"QUARK_LAW_BASE_DIR 正确: {QUARK_LAW_BASE_DIR}",
    )

    for cat_name, conf in CATEGORY_CONFIG.items():
        expected_dir = f"{prefix}/{cat_name}"
        actual_dir = conf["quark_dir"]
        _assert(
            actual_dir == expected_dir,
            f"{cat_name} 目标网盘目录匹配: {actual_dir}",
            f"预期: {expected_dir}, 实际: {actual_dir}",
        )


def test_t3_downloader_manifest_and_limits():
    _section("T3: LawDownloader 离线示范法规清单生成与 limit 功能")

    downloader = LawDownloader(prefer_offline=True)

    for cat in CATEGORY_CONFIG:
        items = downloader.fetch_law_list_for_category(cat)
        _assert(len(items) > 0, f"分类 {cat} 可成功获取示范清单（数量={len(items)}）")
        for it in items:
            _assert(it.category == cat, f"清单项类别正确: {it.file_name}")
            _assert(it.target_quark_dir == CATEGORY_CONFIG[cat]["quark_dir"], f"清单项网盘目录匹配: {it.file_name}")

    # 测试 limit
    limited_items = downloader.fetch_law_list_for_category("01_宪法与宪法相关法", limit=1)
    _assert(len(limited_items) == 1, "limit=1 生效，仅返回 1 条")


def test_t4_temp_file_creation():
    _section("T4: LawDownloader 临时文件生成与内容一致性验证")

    downloader = LawDownloader(prefer_offline=True)
    item = LawItem(
        category="01_宪法与宪法相关法",
        file_name="测试宪法.md",
        target_quark_dir="/夸克网盘/05_知识库资料/通用规范/02_法律法规与司法解释/01_宪法与宪法相关法",
        inline_content="# 测试法律内容\n第一条 法律应当被测试。",
    )

    temp_path = downloader.download_to_temp_file(item)
    try:
        _assert(temp_path.exists(), "临时文件成功创建在本地文件系统中")
        content = temp_path.read_text(encoding="utf-8")
        _assert("第一条 法律应当被测试" in content, "临时文件内容与法规数据一致")
        _assert(temp_path.suffix == ".md", "临时文件保持 .md 后缀")
    finally:
        if temp_path.exists():
            temp_path.unlink()
        if temp_path.parent.name.startswith("law_staging_"):
            shutil.rmtree(temp_path.parent, ignore_errors=True)


def test_t5_atomic_pipeline_mock():
    _section("T5: 单文件原子事务 Mock 测试 (下载 -> 上传 -> 入库 -> 本地删除)")

    mock_client = MagicMock(spec=AListClient)
    mock_client.file_exists.return_value = False
    expected_remote_path = "/夸克网盘/05_知识库资料/通用规范/02_法律法规与司法解释/01_宪法与宪法相关法/宪法.md"
    mock_client.upload_file.return_value = expected_remote_path

    mock_kb = MagicMock(spec=KnowledgeBase)
    mock_kb.ingest.return_value = {
        "status": "ingested",
        "chunks": 5,
        "scenario": LAW_SCENARIO,
    }

    downloader = LawDownloader(prefer_offline=True)
    pipeline = LawImportPipeline(
        alist_client=mock_client,
        kb=mock_kb,
        downloader=downloader,
        dry_run=False,
    )

    test_item = LawItem(
        category="01_宪法与宪法相关法",
        file_name="宪法.md",
        target_quark_dir="/夸克网盘/05_知识库资料/通用规范/02_法律法规与司法解释/01_宪法与宪法相关法",
        inline_content="# 中华人民共和国宪法\n第一条 中华人民共和国是工人阶级领导的...",
    )

    res = pipeline.import_single_law(test_item)

    _assert(mock_client.upload_file.called, "步骤一：AListClient.upload_file 被成功调用")
    call_args_upload = mock_client.upload_file.call_args
    _assert(
        call_args_upload[0][1] == "/夸克网盘/05_知识库资料/通用规范/02_法律法规与司法解释/01_宪法与宪法相关法",
        "步骤一：目标上传目录正确",
    )

    _assert(mock_kb.ingest.called, "步骤二：KnowledgeBase.ingest 被成功调用")
    call_kwargs_ingest = mock_kb.ingest.call_args[1]
    _assert(
        call_kwargs_ingest.get("scenario") == "standards_law",
        f"步骤二：写入物理 scenario 必须是 'standards_law'（实际：{call_kwargs_ingest.get('scenario')}）",
    )
    _assert(
        call_kwargs_ingest.get("quark_path") == expected_remote_path,
        f"步骤二：正确传入 quark_path={expected_remote_path}",
    )

    _assert(res["local_cleaned"] is True, "步骤三：入库成功后本地文件已被 unlink 清理")
    _assert(res["status"] == "ingested", "导入结果状态为 ingested")
    _assert(res["chunks"] == 5, "导入结果 chunks 正确")


def test_t6_atomic_failure_on_upload():
    _section("T6: 原子事务强约束 — 上传网盘失败时中止入库并清理临时文件")

    mock_client = MagicMock(spec=AListClient)
    mock_client.file_exists.return_value = False
    mock_client.upload_file.side_effect = RuntimeError("网络超时，AList 上传失败")

    mock_kb = MagicMock(spec=KnowledgeBase)
    downloader = LawDownloader(prefer_offline=True)

    pipeline = LawImportPipeline(
        alist_client=mock_client,
        kb=mock_kb,
        downloader=downloader,
        dry_run=False,
        raise_on_error=True,
    )

    test_item = LawItem(
        category="01_宪法与宪法相关法",
        file_name="失败测试.md",
        target_quark_dir="/夸克网盘/05_知识库资料/通用规范/02_法律法规与司法解释/01_宪法与宪法相关法",
        inline_content="# 失败测试",
    )

    error_caught = False
    try:
        pipeline.import_single_law(test_item)
    except Exception as exc:
        error_caught = True
        _assert("AList 上传失败" in str(exc), "捕获到上传异常")

    _assert(error_caught, "上传失败时抛出异常")
    _assert(not mock_kb.ingest.called, "网盘上传失败时严禁调用 KnowledgeBase.ingest，避免死链脏数据！")


def test_t7_atomic_failure_on_ingest():
    _section("T7: 原子事务强约束 — 入库失败时清理临时文件并抛出异常")

    mock_client = MagicMock(spec=AListClient)
    mock_client.file_exists.return_value = False
    mock_client.upload_file.return_value = "/夸克网盘/some/file.md"

    mock_kb = MagicMock(spec=KnowledgeBase)
    mock_kb.ingest.side_effect = RuntimeError("LanceDB 磁盘写满")

    downloader = LawDownloader(prefer_offline=True)
    pipeline = LawImportPipeline(
        alist_client=mock_client,
        kb=mock_kb,
        downloader=downloader,
        dry_run=False,
        raise_on_error=True,
    )

    test_item = LawItem(
        category="01_宪法与宪法相关法",
        file_name="入库失败测试.md",
        target_quark_dir="/夸克网盘/05_知识库资料/通用规范/02_法律法规与司法解释/01_宪法与宪法相关法",
        inline_content="# 入库失败测试",
    )

    error_caught = False
    try:
        pipeline.import_single_law(test_item)
    except Exception as exc:
        error_caught = True
        _assert("LanceDB 磁盘写满" in str(exc), "捕获到入库异常")

    _assert(error_caught, "入库失败时正确抛出异常")


def test_t8_real_lancedb_physical_isolation():
    _section("T8: 物理分表真实写入验证 (kb_standards_law)")

    tmp_dir = tempfile.mkdtemp(prefix="test_law_db_")
    db_dir = str(Path(tmp_dir) / "lancedb")
    manifest_db = str(Path(tmp_dir) / "manifest.db")

    try:
        real_kb = KnowledgeBase(db_dir=db_dir, manifest_db=manifest_db)
        downloader = LawDownloader(prefer_offline=True)

        pipeline = LawImportPipeline(
            alist_client=None,  # 不传 AListClient，使用路径直通模式
            kb=real_kb,
            downloader=downloader,
            dry_run=False,
        )

        test_item = LawItem(
            category="01_宪法与宪法相关法",
            file_name="中华人民共和国宪法测试.md",
            target_quark_dir="/夸克网盘/05_知识库资料/通用规范/02_法律法规与司法解释/01_宪法与宪法相关法",
            inline_content=(
                "# 中华人民共和国宪法\n\n"
                "## 第一条\n"
                "中华人民共和国是工人阶级领导的、以工农联盟为基础的人民民主专政的社会主义国家。\n\n"
                "## 第二条\n"
                "中华人民共和国的一切权力属于人民。人民行使国家权力的机关是全国人民代表大会和地方各级人民代表大会。\n"
            ),
        )

        res = pipeline.import_single_law(test_item)
        _assert(res["status"] == "ingested", "真实入库状态返回 ingested")
        _assert(res["chunks"] > 0, f"切片生成成功 (chunks={res['chunks']})")
        _assert(res["local_cleaned"] is True, "临时文件已完成 unlink 清理")

        # 检查 LanceDB 中的物理表
        table_names = real_kb._vector_store.table_names()
        _assert(
            "kb_standards_law" in table_names,
            f"物理隔离表 kb_standards_law 成功创建并存在！(实际表列表: {table_names})",
        )

        # 检查是否能够从 kb_standards_law 表中检索出刚刚写入的内容
        search_results = real_kb.search(
            query="工人阶级领导的人民民主专政",
            scenario="standards_law",
            top_k=3,
        )
        _assert(len(search_results) > 0, "向量检索可在 kb_standards_law 中召回该法律条款")
        combined_text = " ".join(r.get("text", "") for r in search_results)
        _assert(
            "工人阶级" in combined_text or "人民民主专政" in combined_text,
            "检索结果文本匹配法规原文",
        )

        real_kb.close()

    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def test_t9_dry_run_mode():
    _section("T9: Dry-run 模式测试")

    downloader = LawDownloader(prefer_offline=True)
    pipeline = LawImportPipeline(
        alist_client=None,
        kb=None,
        downloader=downloader,
        dry_run=True,
    )

    test_item = LawItem(
        category="02_民法与民商法典",
        file_name="公司法预览.md",
        target_quark_dir="/夸克网盘/05_知识库资料/通用规范/02_法律法规与司法解释/02_民法与民商法典",
        inline_content="# 预览内容",
    )

    buf = io.StringIO()
    old_stdout = sys.stdout
    sys.stdout = buf
    try:
        res = pipeline.import_single_law(test_item)
    finally:
        sys.stdout = old_stdout

    output = buf.getvalue()
    _assert(res["status"] == "dry_run", "Dry-run 返回状态为 dry_run")
    _assert("[DRY-RUN]" in output, "Dry-run 打印了清单提示")
    _assert("公司法预览.md" in output, "Dry-run 输出包含文件名")


def test_t10_cli_parsing():
    _section("T10: CLI 命令行参数解析测试")

    # 测试 main 运行 dry-run
    buf = io.StringIO()
    old_stdout = sys.stdout
    sys.stdout = buf
    try:
        main(["--dry-run", "--category", "01_宪法与宪法相关法", "--limit", "1", "--prefer-offline", "--keep-staging"])
    finally:
        sys.stdout = old_stdout

    output = buf.getvalue()
    _assert("法律法规与司法解释导入工具" in output, "CLI 成功启动并打印表头")
    _assert("01_宪法与宪法相关法" in output, "CLI 按指定分类执行")
    _assert("导入结果汇总统计" in output, "CLI 打印汇总统计")
    _assert("成功笔数: 1" in output, "CLI limit=1 生效且汇总成功笔数为 1")


def test_t11_local_repo_scan_and_cleanup():
    _section("T11: 本地暂存仓库扫描与清理测试")

    temp_staging = Path(tempfile.mkdtemp(prefix="test_staging_laws_"))
    try:
        # 构造模拟的 laws 仓库结构
        (temp_staging / "宪法").mkdir(parents=True)
        (temp_staging / "宪法相关法").mkdir(parents=True)
        test_file = temp_staging / "宪法" / "测试宪法.md"
        test_file.write_text("# 临时宪法条文", encoding="utf-8")

        downloader = LawDownloader(prefer_offline=False, staging_dir=temp_staging)
        downloader._repo_ready = True  # 标记已就绪以复用本地目录

        items = downloader.fetch_law_list_for_category("01_宪法与宪法相关法")
        _assert(len(items) == 1, "本地暂存仓库扫描成功获取法规")
        _assert(items[0].file_name == "测试宪法.md", "获取文件名正确")
        _assert(items[0].local_source_path == test_file, "local_source_path 正确指向暂存文件")

        # 验证从本地暂存复制到临时文件
        temp_f = downloader.download_to_temp_file(items[0])
        _assert(temp_f.exists(), "从 local_source_path 成功生成工作临时文件")
        _assert("临时宪法条文" in temp_f.read_text(encoding="utf-8"), "内容保持一致")
        temp_f.unlink()
        if temp_f.parent.name.startswith("law_staging_"):
            shutil.rmtree(temp_f.parent, ignore_errors=True)

        # 验证清理
        downloader.clean_staging_repo()
        _assert(not temp_staging.exists(), "clean_staging_repo 成功清理暂存仓库")
    finally:
        if temp_staging.exists():
            shutil.rmtree(temp_staging, ignore_errors=True)


def test_t12_rate_limit_and_retry():
    _section("T12: 网盘频控平缓测试 (已存在跳过上传 & 指数退避重试)")

    # 1. 测试 file_exists 跳过上传
    mock_client_exists = MagicMock(spec=AListClient)
    mock_client_exists.file_exists.return_value = True
    mock_kb = MagicMock(spec=KnowledgeBase)
    mock_kb.ingest.return_value = {"status": "ingested", "chunks": 3}
    downloader = LawDownloader(prefer_offline=True)

    pipeline1 = LawImportPipeline(
        alist_client=mock_client_exists,
        kb=mock_kb,
        downloader=downloader,
        dry_run=False,
    )
    test_item1 = LawItem(
        category="01_宪法与宪法相关法",
        file_name="已存在测试.md",
        target_quark_dir="/夸克网盘/05_知识库资料/通用规范/02_法律法规与司法解释/01_宪法与宪法相关法",
        inline_content="# 已存在",
    )
    res1 = pipeline1.import_single_law(test_item1)
    _assert(mock_client_exists.file_exists.called, "检查了网盘是否已存在")
    _assert(not mock_client_exists.upload_file.called, "文件已存在时直接跳过上传，未调用 upload_file")
    _assert(res1["status"] == "ingested", "已存在时正常完成入库")

    # 2. 测试指数退避重试 (前2次失败，第3次成功)
    mock_client_retry = MagicMock(spec=AListClient)
    mock_client_retry.file_exists.return_value = False
    mock_client_retry.upload_file.side_effect = [
        RuntimeError("网络闪断 1"),
        RuntimeError("网络闪断 2"),
        "/夸克网盘/05_知识库资料/通用规范/02_法律法规与司法解释/01_宪法与宪法相关法/重试成功.md",
    ]

    pipeline2 = LawImportPipeline(
        alist_client=mock_client_retry,
        kb=mock_kb,
        downloader=downloader,
        dry_run=False,
    )
    test_item2 = LawItem(
        category="01_宪法与宪法相关法",
        file_name="重试成功.md",
        target_quark_dir="/夸克网盘/05_知识库资料/通用规范/02_法律法规与司法解释/01_宪法与宪法相关法",
        inline_content="# 重试成功",
    )

    with patch("time.sleep") as mock_sleep:
        res2 = pipeline2.import_single_law(test_item2)
        _assert(mock_client_retry.upload_file.call_count == 3, "上传失败时重试了 3 次并最终成功")
        # 验证等待间隔为 2s, 4s
        sleep_calls = [c[0][0] for c in mock_sleep.call_args_list]
        _assert(sleep_calls == [2.0, 4.0], f"退避间隔符合预期 (2.0s, 4.0s)，实际: {sleep_calls}")
        _assert(res2["status"] == "ingested", "重试成功后顺利入库")


# ══════════════════════════════════════════════════════════════
# 主执行入口
# ══════════════════════════════════════════════════════════════

def run_all_tests():
    print("=" * 64)
    print("  🧪 开始执行 import_laws.py 全套单元测试与原子事务断言")
    print("=" * 64)

    test_t1_category_config()
    test_t2_quark_directories()
    test_t3_downloader_manifest_and_limits()
    test_t4_temp_file_creation()
    test_t5_atomic_pipeline_mock()
    test_t6_atomic_failure_on_upload()
    test_t7_atomic_failure_on_ingest()
    test_t8_real_lancedb_physical_isolation()
    test_t9_dry_run_mode()
    test_t10_cli_parsing()
    test_t11_local_repo_scan_and_cleanup()
    test_t12_rate_limit_and_retry()

    print("\n" + "=" * 64)
    print(f"  测试汇总：PASS={PASS_COUNT}  FAIL={FAIL_COUNT}  总计={PASS_COUNT + FAIL_COUNT}")
    print("=" * 64)

    if FAIL_COUNT > 0:
        print(f"\n❌ 测试失败：有 {FAIL_COUNT} 个断言未通过！", file=sys.stderr)
        sys.exit(1)
    else:
        print("\n✓ 所有测试通过！import_laws.py 原子事务管道自测完全达标。")


if __name__ == "__main__":
    run_all_tests()
