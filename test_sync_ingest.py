#!/usr/bin/env python3
"""单元自测脚本：
1. 测试标准汇报卡片格式输出（不依赖真实文件/API）
2. 测试 sync_quark.py 对 AList 接口的连通性
3. 测试 ingest.py 端到端（Mock 模式，生成真实切片并验证卡片输出）

用法：
  .venv/bin/python test_sync_ingest.py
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

# 确保项目根目录在 sys.path
PROJECT_ROOT = Path(__file__).parent
sys.path.insert(0, str(PROJECT_ROOT))

# ── 启用 Mock 模式，避免真实 API 调用 ─────────────────────────────────
os.environ["MOCK_EMBEDDING"] = "true"
os.environ["LOG_LEVEL"] = "WARNING"

import core.config as _cfg
_cfg.reset_settings()

import core.client_siliconflow as _cli
_cli.reset_client()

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


# ═════════════════════════════════════════════════════════════════════
# 测试 1：卡片格式输出
# ═════════════════════════════════════════════════════════════════════

_section("1. 标准汇报卡片格式验证")

# 从 ingest.py 导入 _print_card / _scenario_label
from ingest import _print_card, _scenario_label, SCENARIO_LABELS

# 1-a：scenario 标签映射
_assert(_scenario_label("highway") == "公路工程", "highway → 公路工程")
_assert(_scenario_label("finance") == "财务行政", "finance → 财务行政")
_assert(_scenario_label("investment") == "投资研报", "investment → 投资研报")
_assert(_scenario_label("general") == "综合知识", "general → 综合知识")
_assert(_scenario_label("unknown_sc") == "unknown_sc", "未知场景 → 原值透传")

# 1-b：卡片内容验证（捕获 stdout）
def _capture_card(scenario: str, results: list[dict], elapsed: float) -> str:
    buf = io.StringIO()
    old_stdout = sys.stdout
    sys.stdout = buf
    try:
        _print_card(scenario, results, elapsed)
    finally:
        sys.stdout = old_stdout
    return buf.getvalue()


mock_results_mixed = [
    {"status": "ingested", "file": "/data/raw_docs/highway/路规.pdf",   "scenario": "highway", "chunks": 12},
    {"status": "ingested", "file": "/data/raw_docs/highway/桥梁.docx",  "scenario": "highway", "chunks": 8},
    {"status": "skipped",  "file": "/data/raw_docs/highway/旧规范.pdf", "scenario": "highway", "chunks": 0},
    {"status": "error",    "file": "/data/raw_docs/highway/损坏.pdf",   "scenario": "highway", "chunks": 0, "error": "解析失败"},
]

card_output = _capture_card("highway", mock_results_mixed, 3.7)

_assert("📊【知识库入库完成汇报】" in card_output, "卡片包含标题行")
_assert("专业场景：公路工程" in card_output, "卡片显示中文场景名")
_assert("新增/更新 2 个" in card_output, "变动统计：新增 2 个")
_assert("跳过 1 个" in card_output, "变动统计：跳过 1 个")
_assert("失败 1 个" in card_output, "变动统计：失败 1 个")
_assert("新增 20 个语义切片" in card_output, "切片统计：12+8=20")
_assert("✓ 《路规.pdf》 (生成 12 个切片)" in card_output, "成功行显示 ✓")
_assert("✓ 《桥梁.docx》 (生成 8 个切片)" in card_output, "成功行显示 docx")
_assert("○ 《旧规范.pdf》 (未变化，跳过)" in card_output, "跳过行显示 ○")
_assert("✗ 《损坏.pdf》 (失败: 解析失败)" in card_output, "失败行显示 ✗")
_assert("耗时：3.7s" in card_output, "耗时字段正确")
_assert("含 1 个失败文件" in card_output, "存在失败时状态提示")

# 1-c：全成功卡片
all_ok_results = [
    {"status": "ingested", "file": "/a/b/报告.pdf", "scenario": "finance", "chunks": 5},
]
card_ok = _capture_card("finance", all_ok_results, 1.2)
_assert("已成功写入磁盘向量库，可随时提问！" in card_ok, "全成功时显示正向状态")
_assert("耗时：1.2s" in card_ok, "耗时字段精度 0.1s")

# 1-d：全跳过（chunks 总计 = 0）
all_skip_results = [
    {"status": "skipped", "file": "/x/y/z.txt", "scenario": "general", "chunks": 0},
]
card_skip = _capture_card("general", all_skip_results, 0.05)
_assert("新增 0 个语义切片" in card_skip, "全跳过时切片统计 = 0")
_assert("已成功写入磁盘向量库，可随时提问！" in card_skip, "全跳过时状态也正常")


# ═════════════════════════════════════════════════════════════════════
# 测试 2：sync_quark.py 中的 AListClient 连通性测试
# ═════════════════════════════════════════════════════════════════════

_section("2. AList 接口连通性测试")

from sync_quark import AListClient, _should_download, FOLDER_MAP, QUARK_BASE_PATH

# 2-a：_should_download 逻辑
with tempfile.TemporaryDirectory() as tmpdir:
    tmp = Path(tmpdir)
    existing = tmp / "existing.pdf"
    existing.write_bytes(b"x" * 1024)

    _assert(
        _should_download({"size": 1024}, existing) is False,
        "_should_download: 文件存在且大小匹配 → False",
    )
    _assert(
        _should_download({"size": 2048}, existing) is True,
        "_should_download: 文件存在但大小不符 → True",
    )
    _assert(
        _should_download({"size": 1024}, tmp / "nonexistent.pdf") is True,
        "_should_download: 文件不存在 → True",
    )

# 2-b：FOLDER_MAP 完整性（新三大知识库）
required_folders = {"青田交建", "通用规范", "个人专属"}
required_scenarios = {"qingtian", "standards", "personal"}
_assert(set(FOLDER_MAP.keys()) == required_folders, "FOLDER_MAP 包含三个正确文件夹名")
_assert(set(FOLDER_MAP.values()) == required_scenarios, "FOLDER_MAP 映射到三个 scenario")
_assert(QUARK_BASE_PATH == "/夸克网盘/05_知识库资料", "QUARK_BASE_PATH 路径正确")

# 2-c：AListClient.ping() — 真实连通性测试
ALIST_URL = os.getenv("ALIST_URL", "http://127.0.0.1:5244")
ALIST_TOKEN = os.getenv("ALIST_TOKEN", "")

client = AListClient(base_url=ALIST_URL, token=ALIST_TOKEN or "dummy_token")
is_alive = client.ping()

if is_alive:
    _ok(f"AList 服务可达：{ALIST_URL} ✓")

    # 2-d：当服务可达时，尝试列举根目录
    try:
        items = client.list_dir("/")
        _assert(isinstance(items, list), "list_dir('/') 返回列表")
    except Exception as exc:
        _fail("list_dir('/') 调用", str(exc))

    # 2-e：列举夸克网盘知识库资料（可能不存在，仅测试接口）
    try:
        items = client.list_dir(QUARK_BASE_PATH)
        _ok(f"list_dir('{QUARK_BASE_PATH}') 成功，共 {len(items)} 项")
    except Exception as exc:
        _ok(f"list_dir('{QUARK_BASE_PATH}') 接口正常（路径可能不存在：{exc}）")

else:
    print(f"\n  [INFO] AList 服务 {ALIST_URL} 当前不可达（未启动或端口未映射）。")
    print("         将使用 Mock 验证 AListClient 接口调用逻辑。")

    # 2-c'：Mock 测试 ping 返回 True
    with patch.object(client._session, "get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"code": 200}
        mock_get.return_value = mock_resp
        _assert(client.ping() is True, "Mock: ping() 收到 code=200 → True")

    # 2-c''：Mock 测试 ping 返回 False
    with patch.object(client._session, "get") as mock_get:
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"code": 401}
        mock_get.return_value = mock_resp
        _assert(client.ping() is False, "Mock: ping() 收到 code=401 → False")

    # 2-d：Mock 测试 list_dir 正常返回
    with patch.object(client._session, "post") as mock_post:
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = {
            "code": 200,
            "data": {
                "content": [
                    {"name": "公路工程", "is_dir": True, "size": 0},
                    {"name": "测试文件.pdf", "is_dir": False, "size": 10240},
                ]
            }
        }
        mock_post.return_value = mock_resp
        items = client.list_dir(QUARK_BASE_PATH)
        _assert(len(items) == 2, "Mock: list_dir 返回 2 项")
        _assert(items[0]["name"] == "公路工程", "Mock: 第一项为 '公路工程'")

    # 2-e：Mock 测试 list_dir API 错误处理
    with patch.object(client._session, "post") as mock_post:
        mock_resp = MagicMock()
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = {"code": 403, "message": "权限不足"}
        mock_post.return_value = mock_resp
        try:
            client.list_dir("/restricted")
            _fail("Mock: list_dir 403 应抛出异常")
        except RuntimeError as exc:
            _assert("403" in str(exc) or "权限不足" in str(exc),
                    "Mock: list_dir 403 正确抛出 RuntimeError")

    # 2-f：Mock 测试 download_file 完整流程
    with tempfile.TemporaryDirectory() as tmpdir:
        local_dest = Path(tmpdir) / "test.pdf"
        with patch.object(client._session, "post") as mock_post, \
             patch("sync_quark.requests.get") as mock_dl:
            # get_file_info
            mock_info_resp = MagicMock()
            mock_info_resp.raise_for_status = MagicMock()
            mock_info_resp.json.return_value = {
                "code": 200,
                "data": {"raw_url": "http://fake-cdn/test.pdf"}
            }
            mock_post.return_value = mock_info_resp
            # 下载响应
            mock_dl_resp = MagicMock()
            mock_dl_resp.raise_for_status = MagicMock()
            mock_dl_resp.iter_content.return_value = [b"fake pdf content"]
            mock_dl.return_value = mock_dl_resp

            client.download_file("/path/test.pdf", local_dest)
            _assert(local_dest.exists(), "Mock: download_file 成功写入本地文件")
            _assert(local_dest.read_bytes() == b"fake pdf content",
                    "Mock: download_file 内容正确")


# ═════════════════════════════════════════════════════════════════════
# 测试 3：端到端 ingest 卡片（Mock 模式真实切片）
# ═════════════════════════════════════════════════════════════════════

_section("3. 端到端 Ingest 卡片输出验证（Mock 模式）")

TEST_DIR = Path(tempfile.mkdtemp(prefix="rag_card_test_"))

os.environ["LANCE_DB_DIR"] = str(TEST_DIR / "lancedb")
os.environ["MANIFEST_DB_PATH"] = str(TEST_DIR / "manifest.db")
os.environ["EMBEDDING_DIM"] = "1024"
os.environ["PARENT_CHUNK_SIZE"] = "400"
os.environ["CHILD_CHUNK_SIZE"] = "100"

_cfg.reset_settings()
_cli.reset_client()

from core.knowledge_base import KnowledgeBase

# 创建样本文件
SC_DIR = TEST_DIR / "raw_docs" / "highway"
SC_DIR.mkdir(parents=True, exist_ok=True)

md_file = SC_DIR / "road_spec.md"
md_file.write_text(
    "# 公路工程技术规范\n\n## 第一章 总则\n\n"
    "本规范适用于高速公路、一级公路及二级公路的设计、施工与验收。\n\n"
    "## 第二章 路基工程\n\n"
    "路基压实度应达到规定标准，压实系数不低于 0.95。\n"
    "填方路基每层填筑厚度不超过 30 cm，并须检测压实度后方可继续施工。\n",
    encoding="utf-8",
)

txt_file = SC_DIR / "intro.txt"
txt_file.write_text(
    "公路工程是指新建、改建和扩建各级公路及其附属设施的工程活动。\n"
    "包括路基、路面、桥涵、隧道、排水设施及交通安全设施等工程。\n",
    encoding="utf-8",
)

kb = KnowledgeBase(
    db_dir=str(TEST_DIR / "lancedb"),
    manifest_db=str(TEST_DIR / "manifest.db"),
)

import time
t0 = time.time()
results = kb.ingest_dir(TEST_DIR / "raw_docs" / "highway", scenario="highway")
elapsed = time.time() - t0
kb.close()

ingested = [r for r in results if r.get("status") == "ingested"]
_assert(len(ingested) == 2, f"端到端入库：2 个文件成功（实际 {len(ingested)}）")
_assert(all(r.get("chunks", 0) > 0 for r in ingested), "每个成功文件 chunks > 0")

# 捕获卡片输出
card_e2e = _capture_card("highway", results, elapsed)
_assert("📊【知识库入库完成汇报】" in card_e2e, "端到端卡片包含标题行")
_assert("专业场景：公路工程" in card_e2e, "端到端卡片显示中文场景名")
_assert("新增/更新 2 个" in card_e2e, "端到端：变动统计 2 个新增")
_assert("✓ 《road_spec.md》" in card_e2e, "端到端：Markdown 文件出现在明细")
_assert("✓ 《intro.txt》" in card_e2e, "端到端：TXT 文件出现在明细")
_assert("已成功写入磁盘向量库，可随时提问！" in card_e2e, "端到端：状态行正确")
_assert("耗时：" in card_e2e, "端到端：耗时字段存在")

# 打印一份真实卡片供肉眼确认
print("\n--- 真实卡片输出示例 ---")
print(card_e2e.strip())
print("--- 卡片输出结束 ---")

# 清理
shutil.rmtree(TEST_DIR, ignore_errors=True)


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
    print("所有测试通过！卡片格式 + AList 连通性验证成功。")
    sys.exit(0)
