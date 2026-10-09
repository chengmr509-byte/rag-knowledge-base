#!/usr/bin/env python3
"""RAG 知识中台 - 命令行入库工具。

用法：
  # 扫描默认目录（data/raw_docs/），按子目录名自动识别 scenario
  python ingest.py

  # 指定目录
  python ingest.py --dir data/raw_docs/highway

  # 指定单个文件和 scenario
  python ingest.py --file path/to/doc.pdf --scenario highway

  # 强制重建（忽略增量比对）
  python ingest.py --scenario finance --force
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

# 将项目根目录加入 sys.path
sys.path.insert(0, str(Path(__file__).parent))

from core.config import get_logger, get_settings
from core.knowledge_base import KnowledgeBase

logger = get_logger("ingest")

# 场景 ID → 中文名映射（可按需扩充）
SCENARIO_LABELS: dict[str, str] = {
    "highway":    "公路工程",
    "finance":    "财务行政",
    "investment": "投资研报",
    "general":    "综合知识",
    "default":    "默认场景",
}


def _scenario_label(scenario: str) -> str:
    """将 scenario ID 转换为可读中文标签（找不到则返回原值）。"""
    return SCENARIO_LABELS.get(scenario, scenario)


def _print_card(
    scenario: str,
    results: list[dict],
    elapsed: float,
) -> None:
    """按标准卡片格式打印单一 scenario 的入库汇报。"""
    added   = [r for r in results if r.get("status") == "ingested"]
    skipped = [r for r in results if r.get("status") == "skipped"]
    failed  = [r for r in results if r.get("status") == "error"]
    empty   = [r for r in results if r.get("status") == "empty"]

    added_count   = len(added)
    skipped_count = len(skipped) + len(empty)
    failed_count  = len(failed)
    chunks_count  = sum(r.get("chunks", 0) for r in added)

    label = _scenario_label(scenario)

    print()
    print("📊【知识库入库完成汇报】")
    print(f"- 专业场景：{label}")
    print(
        f"- 变动统计：新增/更新 {added_count} 个"
        f" | 跳过 {skipped_count} 个"
        f" | 失败 {failed_count} 个"
    )
    print(f"- 切片统计：新增 {chunks_count} 个语义切片")
    print("- 明细清单：")
    for r in results:
        status = r.get("status", "")
        file_name = Path(r.get("file", "")).name
        chunks = r.get("chunks", 0)
        if status == "ingested":
            print(f"  ✓ 《{file_name}》 (生成 {chunks} 个切片)")
        elif status == "skipped":
            print(f"  ○ 《{file_name}》 (未变化，跳过)")
        elif status == "empty":
            print(f"  △ 《{file_name}》 (内容为空，跳过)")
        elif status == "error":
            err = r.get("error", "未知错误")
            print(f"  ✗ 《{file_name}》 (失败: {err})")
        else:
            print(f"  ? 《{file_name}》 (状态: {status})")
    print(f"- 耗时：{elapsed:.1f}s")
    if failed_count == 0:
        print("- 状态：已成功写入磁盘向量库，可随时提问！")
    else:
        print(f"- 状态：完成（含 {failed_count} 个失败文件，请检查日志）")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="RAG 知识中台入库工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--file", "-f", help="指定单个文件路径")
    parser.add_argument(
        "--dir", "-d", help="指定扫描目录（默认 data/raw_docs/）"
    )
    parser.add_argument("--scenario", "-s", help="知识库场景 ID（不指定时从子目录名推断）")
    parser.add_argument(
        "--force", action="store_true", help="强制重建，忽略增量比对"
    )
    parser.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="输出格式（默认 text）",
    )
    args = parser.parse_args()

    settings = get_settings()
    kb = KnowledgeBase()

    t_start = time.time()

    if args.file:
        # ── 单文件模式 ────────────────────────────────────────────────
        file_path = Path(args.file)
        scenario = args.scenario or "default"
        try:
            result = kb.ingest(file_path, scenario, force=args.force)
            results = [result]
        except Exception as exc:
            logger.error("入库失败：%s", exc)
            sys.exit(1)
    else:
        # ── 目录扫描模式 ──────────────────────────────────────────────
        scan_dir = Path(args.dir) if args.dir else Path(settings.raw_docs_dir)
        if not scan_dir.exists():
            logger.error("目录不存在：%s", scan_dir)
            sys.exit(1)

        results = kb.ingest_dir(
            scan_dir, scenario=args.scenario, force=args.force
        )

    kb.close()

    elapsed = time.time() - t_start

    # ── 输出 ──────────────────────────────────────────────────────────
    if args.format == "json":
        added   = sum(1 for r in results if r.get("status") == "ingested")
        skipped = sum(1 for r in results if r.get("status") in ("skipped", "empty"))
        errors  = sum(1 for r in results if r.get("status") == "error")
        total_chunks = sum(r.get("chunks", 0) for r in results)
        print(json.dumps({
            "summary": {
                "total":        len(results),
                "ingested":     added,
                "skipped":      skipped,
                "errors":       errors,
                "total_chunks": total_chunks,
                "elapsed":      round(elapsed, 2),
            },
            "results": results,
        }, ensure_ascii=False, indent=2))
    else:
        # 按 scenario 分组，依次打印卡片
        by_scenario: dict[str, list[dict]] = defaultdict(list)
        for r in results:
            by_scenario[r.get("scenario", "default")].append(r)

        # 若只有一个 scenario，elapsed 归它；多个则均摊（简单处理）
        scenario_count = len(by_scenario)
        for sc, sc_results in by_scenario.items():
            sc_elapsed = elapsed if scenario_count == 1 else elapsed * len(sc_results) / max(len(results), 1)
            _print_card(sc, sc_results, sc_elapsed)

    has_error = any(r.get("status") == "error" for r in results)
    if has_error:
        sys.exit(1)


if __name__ == "__main__":
    main()
