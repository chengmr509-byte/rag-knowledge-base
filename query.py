#!/usr/bin/env python3
"""RAG 知识中台 - 命令行检索工具。

三大核心知识库：
  - qingtian  (青田交建)：内部制度、红头文件、工程技术交底、计量台账、合同
  - standards (通用规范)：JTG规范、GB/GBT国标、图集、工法、部颁定额
  - personal  (个人专属)：投资研报、ETF波段策略、量化回测、个人笔记

用法：
  python query.py '什么是高速公路服务区管理规范？' --scenario standards
  python query.py '青田油竹标段技术交底' --scenario qingtian --top-k 3 --rerank
  python query.py '预算定额' --scenario standards,qingtian  # 联合检索
  python query.py 'ETF波段策略' --scenario personal --format json
  python query.py '施工规范' --scenario all  # 跨全库检索
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from core.config import get_logger
from core.knowledge_base import KnowledgeBase

logger = get_logger("query")

# 三大核心知识库 scenario 列表
VALID_SCENARIOS = {
    "qingtian",
    "standards",
    "personal",
    "standards_law",
    "standards_engineering",
    "standards_tax",
    "qingtian_finance",
    "qingtian_engineering",
    "qingtian_safety",
    "qingtian_measurement",
    "personal_investment",
}

# 历史旧场景兼容（映射到新场景）与细分场景别名
LEGACY_SCENARIO_MAP = {
    "highway":    "qingtian_engineering",
    "finance":    "qingtian_finance",
    "investment": "personal_investment",
    "general":    "standards_engineering",
    "laws":       "standards_law",
    "law":        "standards_law",
}

# 场景显示标签
SCENARIO_LABELS = {
    "qingtian":              "青田交建",
    "standards":             "通用规范",
    "personal":              "个人专属",
    "standards_law":         "通用规范 · 法律法规",
    "standards_engineering": "通用规范 · 工程技术",
    "standards_tax":         "通用规范 · 财税审计",
    "qingtian_finance":      "青田交建 · 内部财务",
    "qingtian_engineering":  "青田交建 · 施工方案",
    "qingtian_safety":       "青田交建 · 技术交底与安全",
    "qingtian_measurement":  "青田交建 · 计量与台账",
    "personal_investment":   "个人专属 · 投资研报",
}


def _resolve_scenarios(scenario_arg: str) -> list[str]:
    """解析 --scenario 参数，支持逗号分隔的联合检索和 'all' 关键字。

    Examples:
        "qingtian"           → ["qingtian"]
        "qingtian,standards" → ["qingtian", "standards"]
        "all"                → ["qingtian", "standards", "personal"]
        "highway"            → ["qingtian"]  (旧场景自动映射)

    Returns:
        去重后的 scenario 列表。
    """
    if scenario_arg.strip().lower() == "all":
        return sorted(VALID_SCENARIOS)

    parts = [s.strip() for s in scenario_arg.split(",") if s.strip()]
    resolved: list[str] = []
    for part in parts:
        if part in VALID_SCENARIOS:
            resolved.append(part)
        elif part in LEGACY_SCENARIO_MAP:
            mapped = LEGACY_SCENARIO_MAP[part]
            logger.info("旧场景 '%s' 自动映射至 '%s'", part, mapped)
            resolved.append(mapped)
        else:
            logger.warning("未知场景 '%s'，已跳过（有效场景：%s）",
                           part, ", ".join(sorted(VALID_SCENARIOS)))
    # 去重，保持顺序
    seen: set[str] = set()
    unique: list[str] = []
    for s in resolved:
        if s not in seen:
            seen.add(s)
            unique.append(s)
    return unique


def main() -> None:
    parser = argparse.ArgumentParser(
        description="RAG 知识中台检索工具（支持三大知识库单库/联合检索）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("query", help="检索查询文本")
    parser.add_argument(
        "--scenario", "-s",
        required=True,
        help=(
            "知识库场景 ID，支持：\n"
            "  单库：qingtian / standards / personal\n"
            "  联合：qingtian,standards（逗号分隔）\n"
            "  全库：all\n"
            "  旧场景兼容：highway → qingtian, finance → qingtian, "
            "investment → personal, general → standards"
        ),
    )
    parser.add_argument(
        "--top-k", "-k", type=int, default=5, help="返回结果数（默认 5）"
    )
    parser.add_argument(
        "--rerank", action="store_true", default=True, help="启用重排（默认启用）"
    )
    parser.add_argument(
        "--no-rerank", dest="rerank", action="store_false", help="禁用重排"
    )
    parser.add_argument(
        "--format",
        choices=["text", "json"],
        default="text",
        help="输出格式（默认 text）",
    )
    parser.add_argument(
        "--no-parent", dest="return_parent", action="store_false", default=True,
        help="不在输出中包含父块上下文"
    )
    args = parser.parse_args()

    # 解析 scenario（支持联合检索）
    scenarios = _resolve_scenarios(args.scenario)
    if not scenarios:
        print(
            f"错误：未能解析有效场景，请使用 qingtian/standards/personal/all 或逗号组合。",
            file=sys.stderr,
        )
        sys.exit(1)

    kb = KnowledgeBase()

    if len(scenarios) == 1:
        # 单库检索
        results = kb.search(
            args.query,
            scenarios[0],
            top_k=args.top_k,
            rerank=args.rerank,
            return_parent=args.return_parent,
        )
        search_scenario_label = SCENARIO_LABELS.get(scenarios[0], scenarios[0])
    else:
        # 联合检索：每个库各取 top_k，合并后重排取最终 top_k
        results = kb.search_multi(
            args.query,
            scenarios,
            top_k=args.top_k,
            rerank=args.rerank,
            return_parent=args.return_parent,
        )
        search_scenario_label = " + ".join(
            SCENARIO_LABELS.get(s, s) for s in scenarios
        )

    kb.close()

    scenario_display = args.scenario  # 原始输入用于输出

    if not results:
        logger.warning("未找到相关结果")
        if args.format == "json":
            print(json.dumps({
                "query": args.query,
                "scenario": scenario_display,
                "scenarios": scenarios,
                "results": [],
            }, ensure_ascii=False))
        else:
            print("未找到相关结果。")
        return

    if args.format == "json":
        print(json.dumps(
            {
                "query": args.query,
                "scenario": scenario_display,
                "scenarios": scenarios,
                "top_k": args.top_k,
                "rerank": args.rerank,
                "results": results,
            },
            ensure_ascii=False,
            indent=2,
        ))
    else:
        print(f"\n查询：{args.query}  场景：{search_scenario_label}\n{'='*60}")
        for item in results:
            rank = item.get("rank", "?")
            score = item.get("score", 0.0)
            fname = item.get("file_name", "")
            ctype = item.get("content_type", "text")
            text = item.get("text", "")
            parent = item.get("parent_content", "")
            item_scenario = item.get("scenario", "")
            sc_label = SCENARIO_LABELS.get(item_scenario, item_scenario)

            print(f"\n[#{rank}] 来源：{fname}  库：{sc_label}  类型：{ctype}  得分：{score:.4f}")
            print(f"--- 子块文本 ---")
            print(text[:300] + ("..." if len(text) > 300 else ""))
            if args.return_parent and parent and parent != text:
                print(f"--- 父块上下文（前 400 字）---")
                print(parent[:400] + ("..." if len(parent) > 400 else ""))
        print(f"\n{'='*60}")


if __name__ == "__main__":
    main()
