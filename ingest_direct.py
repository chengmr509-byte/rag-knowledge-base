#!/usr/bin/env python3
"""RAG 知识中台 - 本地化直接入库与文件流转管道。

完整端到端链路：
  文件输入 ➔ 智能分类 ➔ 正式复制/存入本地 raw_docs 对应二级目录（严禁删除源文件）
  ➔ 物理隔离入库（独立 LanceDB 表，记录本地绝对路径入 manifest）
  ➔ 输出高品质汇报卡片

支持未分类/暂存流转：
  - 未分类/指定未分类：存入 data/raw_docs/00_待整理/<三大库大类>/
  - 扫描 00_待整理 目录：智能识别后自动移动到正式二级目录并入库

【二级分类目录与物理 scenario 映射】：
  青田交建/01_内部规章与财务    → qingtian_finance
  青田交建/02_工程施工方案      → qingtian_engineering
  青田交建/03_技术交底与安全    → qingtian_safety
  青田交建/04_计量变更与台账    → qingtian_measurement
  通用规范/01_工程技术规范      → standards_engineering
  通用规范/02_法律法规与司法解释  → standards_law
  通用规范/03_财税审计与经济合规  → standards_tax
  个人专属/01_ETF与量化投资     → personal_investment
  个人专属/02_个人笔记研报       → personal_notes

用法：
  # 智能分类（自动归档到对应本地二级目录并入库）
  python ingest_direct.py --file /tmp/某文件.pdf

  # 指定物理 scenario（跳过自动分类）
  python ingest_direct.py --file /tmp/某文件.pdf --scenario qingtian_finance

  # 暂存到 00_待整理 对应大类
  python ingest_direct.py --file /tmp/某文件.pdf --pending --pending-group 青田交建

  # 扫描并归档 00_待整理 目录
  python ingest_direct.py --scan-pending
  python ingest_direct.py --scan-pending --pending-group 青田交建
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Optional

# 项目根目录加入 sys.path
PROJECT_ROOT = Path(__file__).parent
sys.path.insert(0, str(PROJECT_ROOT))

from dotenv import load_dotenv
load_dotenv(PROJECT_ROOT / ".env")

from core.config import get_logger, get_settings
from core.knowledge_base import KnowledgeBase

logger = get_logger("ingest_direct")

# ──────────────────────────────────────────────────────────────
# 常量：本地存储根目录与分类映射
# ──────────────────────────────────────────────────────────────

RAW_DOCS_ROOT = PROJECT_ROOT / "data" / "raw_docs"
PENDING_ROOT = RAW_DOCS_ROOT / "00_待整理"

# 物理 scenario → (归属大类, 二级分类名, 本地相对目录, 展现标签)
SCENARIO_META: dict[str, dict[str, Any]] = {
    "qingtian_finance": {
        "company": "青田交建",
        "category": "01_内部规章与财务",
        "rel_dir": "青田交建/01_内部规章与财务",
        "quark_dir": "/夸克网盘/05_知识库资料/青田交建/01_内部规章与财务",
        "display": "青田交建 · 内部规章与财务",
    },
    "qingtian_engineering": {
        "company": "青田交建",
        "category": "02_工程施工方案",
        "rel_dir": "青田交建/02_工程施工方案",
        "quark_dir": "/夸克网盘/05_知识库资料/青田交建/02_工程施工方案",
        "display": "青田交建 · 工程施工方案",
    },
    "qingtian_safety": {
        "company": "青田交建",
        "category": "03_技术交底与安全",
        "rel_dir": "青田交建/03_技术交底与安全",
        "quark_dir": "/夸克网盘/05_知识库资料/青田交建/03_技术交底与安全",
        "display": "青田交建 · 技术交底与安全",
    },
    "qingtian_measurement": {
        "company": "青田交建",
        "category": "04_计量变更与台账",
        "rel_dir": "青田交建/04_计量变更与台账",
        "quark_dir": "/夸克网盘/05_知识库资料/青田交建/04_计量变更与台账",
        "display": "青田交建 · 计量变更与台账",
    },
    "standards_engineering": {
        "company": "通用规范",
        "category": "01_工程技术规范",
        "rel_dir": "通用规范/01_工程技术规范",
        "quark_dir": "/夸克网盘/05_知识库资料/通用规范/01_工程技术规范",
        "display": "通用规范 · 工程技术规范",
    },
    "standards_law": {
        "company": "通用规范",
        "category": "02_法律法规与司法解释",
        "rel_dir": "通用规范/02_法律法规与司法解释",
        "quark_dir": "/夸克网盘/05_知识库资料/通用规范/02_法律法规与司法解释",
        "display": "通用规范 · 法律法规与司法解释",
    },
    "standards_tax": {
        "company": "通用规范",
        "category": "03_财税审计与经济合规",
        "rel_dir": "通用规范/03_财税审计与经济合规",
        "quark_dir": "/夸克网盘/05_知识库资料/通用规范/03_财税审计与经济合规",
        "display": "通用规范 · 财税审计与经济合规",
    },
    "personal_investment": {
        "company": "个人专属",
        "category": "01_ETF与量化投资",
        "rel_dir": "个人专属/01_ETF与量化投资",
        "quark_dir": "/夸克网盘/05_知识库资料/个人专属/01_ETF与量化投资",
        "display": "个人专属 · ETF与量化投资",
    },
    "personal_notes": {
        "company": "个人专属",
        "category": "02_个人笔记研报",
        "rel_dir": "个人专属/02_个人笔记研报",
        "quark_dir": "/夸克网盘/05_知识库资料/个人专属/02_个人笔记研报",
        "display": "个人专属 · 个人笔记研报",
    },
}

# 常见中文拼音/英文映射，用于生成友好的 scenario_id
_DIR_NAME_PINYIN_MAP = {
    "试验检测与材料": "05_shiyan_jiance",
    "试验检测": "05_shiyan_jiance",
    "材料": "cailiao",
    "安全": "safety",
    "财务": "finance",
    "施工": "engineering",
    "计量": "measurement",
    "法规": "law",
    "规范": "standards",
    "投资": "investment",
    "笔记": "notes",
}

def derive_dynamic_scenario(company: str, subfolder_name: str) -> tuple[str, dict[str, Any]]:
    """根据一级大类和自定义子文件夹名动态推导 scenario_id 和元数据。

    例如：
      company: "青田交建", subfolder_name: "05_试验检测与材料"
      -> scenario_id: "qingtian_05_shiyan_jiance"
      -> meta: {
            "company": "青田交建",
            "category": "05_试验检测与材料",
            "rel_dir": "青田交建/05_试验检测与材料",
            "quark_dir": "/夸克网盘/05_知识库资料/青田交建/05_试验检测与材料",
            "display": "青田交建 · 05_试验检测与材料",
         }
    """
    prefix_map = {
        "青田交建": "qingtian",
        "通用规范": "standards",
        "个人专属": "personal",
    }
    prefix = prefix_map.get(company, "custom")

    # 优先匹配已知映射
    mapped_suffix = None
    for kw, pinyin_val in _DIR_NAME_PINYIN_MAP.items():
        if kw in subfolder_name:
            # 如果以数字开头，保留数字前缀
            m = re.match(r"^(\d+)", subfolder_name)
            if m and not pinyin_val.startswith(m.group(1)):
                mapped_suffix = f"{m.group(1)}_{pinyin_val}"
            else:
                mapped_suffix = pinyin_val
            break

    if not mapped_suffix:
        # 去除非法字符
        clean_sub = re.sub(r"[^\w\s-]", "", subfolder_name).strip()
        clean_sub = re.sub(r"[-\s]+", "_", clean_sub)
        mapped_suffix = clean_sub.lower() or "custom"

    scenario_id = f"{prefix}_{mapped_suffix}"
    meta = {
        "company": company,
        "category": subfolder_name,
        "rel_dir": f"{company}/{subfolder_name}",
        "quark_dir": f"/夸克网盘/05_知识库资料/{company}/{subfolder_name}",
        "display": f"{company} · {subfolder_name}",
    }
    return scenario_id, meta


def get_or_register_scenario(scenario_id: str, company: Optional[str] = None, subfolder_name: Optional[str] = None) -> dict[str, Any]:
    """获取或自适应动态注册 scenario 元数据。"""
    if scenario_id in SCENARIO_META:
        return SCENARIO_META[scenario_id]

    # 根据 scenario_id 推导公司
    if not company:
        if scenario_id.startswith("qingtian"):
            company = "青田交建"
        elif scenario_id.startswith("standards"):
            company = "通用规范"
        elif scenario_id.startswith("personal"):
            company = "个人专属"
        else:
            company = "通用规范"

    sub_name = subfolder_name or scenario_id
    meta = {
        "company": company,
        "category": sub_name,
        "rel_dir": f"{company}/{sub_name}",
        "quark_dir": f"/夸克网盘/05_知识库资料/{company}/{sub_name}",
        "display": f"{company} · {sub_name}",
    }
    SCENARIO_META[scenario_id] = meta
    return meta

# 兼容旧场景名
LEGACY_SCENARIO_MAP: dict[str, str] = {
    "qingtian": "qingtian_engineering",
    "standards": "standards_engineering",
    "personal": "personal_investment",
    "highway": "qingtian_engineering",
    "finance": "qingtian_finance",
    "investment": "personal_investment",
    "general": "standards_engineering",
    "laws": "standards_law",
    "law": "standards_law",
}

# 三大库大类名称集合
VALID_MAIN_GROUPS = {"青田交建", "通用规范", "个人专属"}

SUPPORTED_SUFFIXES = {
    ".pdf", ".docx", ".doc", ".pptx", ".ppt",
    ".xlsx", ".xls", ".csv", ".md", ".txt",
}


# ──────────────────────────────────────────────────────────────
# 增强版 AutoClassifier（细分到 9 个物理 scenario）
# ──────────────────────────────────────────────────────────────

class DirectAutoClassifier:
    """细分场景智能分类器（映射到 9 个物理隔离 scenario）。"""

    _QINGTIAN_FINANCE_KW = [
        "财务", "财税", "报销", "发票", "预算", "决算", "资金", "会计",
        "审计", "账目", "资产", "固定资产", "应付", "应收", "工资",
        "薪酬", "社保", "公积金", "纳税", "税务", "内部规章", "规章制度",
        "红头文件", "请示", "批复", "通知", "决定", "任命",
        "人事", "招聘", "行政", "办公",
    ]

    _QINGTIAN_ENGINEERING_KW = [
        "施工方案", "施工组织", "方案设计", "施工设计", "专项方案",
        "挂篮", "预应力", "张拉", "桩基", "箱梁", "承台", "桥墩",
        "路基", "路面", "沥青", "混凝土", "波纹管", "涵洞", "边坡",
        "防护", "排水", "监理", "现浇", "T梁", "连续梁",
        "方山至垟坑", "方山垟坑", "便道工程", "油竹", "温溪", "鹤城",
        "腊口", "垟坑", "标段",
    ]

    _QINGTIAN_SAFETY_KW = [
        "技术交底", "技术交底", "安全技术交底", "安全技术交底",
        "交底签字", "交底签字",
        "安全交底", "安全生产", "安全检查", "安全评估", "危险源",
        "隐患", "应急预案", "旁站记录", "旁站", "质检",
        "签字表", "三检制", "安全管理", "安全培训", "三违", "防护措施",
    ]

    _QINGTIAN_MEASUREMENT_KW = [
        "计量", "台账", "工程量", "计量台账", "变更", "设计变更",
        "签证", "工程签证", "洽商", "现场洽商", "结算",
        "分部分项", "清单", "工程量清单", "计价", "报量",
        "进度款", "工程款", "付款申请",
    ]

    _STANDARDS_ENGINEERING_KW = [
        "JTG", "GB", "GBT", "GB/T", "CJJ", "JGJ", "DBJ",
        "规范", "规程", "标准", "技术标准", "验评标准",
        "图集", "工法", "定额", "概算定额", "预算定额",
        "交通运输部", "住建部", "国家标准", "行业标准", "部颁",
        "公路工程技术标准", "施工技术规范", "施工指南",
        "路基施工", "路面施工", "桥梁施工", "隧道施工",
        "配合比", "压实度", "承载力", "验收规范",
    ]

    _STANDARDS_LAW_KW = [
        "法律", "法规", "条例", "规定", "办法", "司法解释",
        "最高人民法院", "最高院", "建设工程施工合同", "合同法",
        "民法典", "合同纠纷", "仲裁", "诉讼", "律师", "判决",
        "裁定", "债权", "债务", "工程法规",
        "建设法规", "招标投标", "招投标法", "刑法", "民法",
    ]

    _STANDARDS_TAX_KW = [
        "增值税", "企业所得税", "个人所得税", "税法", "税率",
        "纳税申报", "发票管理", "专用发票", "增值税发票",
        "审计准则", "会计准则", "会计制度", "财务报告",
        "内部控制", "合规", "反腐", "廉洁", "职务犯罪",
        "工程审计", "竣工审计", "造价咨询",
    ]

    _PERSONAL_INVESTMENT_KW = [
        "ETF", "股票", "基金", "策略", "波段", "K线", "研报",
        "估值", "标的", "指数", "仓位", "A股", "港股", "美股",
        "沪深", "债券", "可转债", "期货", "期权", "量化", "回测",
        "净值", "收益", "风险", "理财", "分红", "持仓",
        "买入", "卖出", "均线", "MACD", "RSI", "布林",
        "投资", "投研", "ETF与量化",
    ]

    _PERSONAL_NOTES_KW = [
        "个人笔记", "读书笔记", "随笔", "思考", "复盘", "备忘",
        "学习笔记", "行业研报", "研究报告", "日记", "工作总结",
        "经验总结", "灵感",
    ]

    _AMBIGUOUS_NAME_RE = re.compile(
        r"^(未命名|第\d+[章节]|document|file|new|新建|副本|copy|temp|tmp|\d+)",
        re.IGNORECASE,
    )

    def classify(
        self,
        file_name: str,
        content_preview: Optional[str] = None,
        preferred_group: Optional[str] = None,
    ) -> str:
        """对文件分类到物理 scenario。若 preferred_group 给定，优先在该大类下匹配。"""
        stem = Path(file_name).stem
        is_ambiguous = bool(self._AMBIGUOUS_NAME_RE.match(stem.strip()))

        if not is_ambiguous:
            hit = self._score(stem, preferred_group=preferred_group)
            if hit:
                logger.debug("[细分分类] 文件名命中 '%s' → %s", file_name, hit)
                return hit

        if content_preview:
            combined = f"{stem} {content_preview}"
            hit = self._score(combined, preferred_group=preferred_group)
            if hit:
                logger.debug("[细分分类] 内容命中 '%s' → %s", file_name, hit)
                return hit

        if is_ambiguous:
            hit = self._score(stem, preferred_group=preferred_group)
            if hit:
                return hit

        # 兜底处理
        if preferred_group == "青田交建":
            return "qingtian_engineering"
        elif preferred_group == "个人专属":
            return "personal_investment"
        elif preferred_group == "通用规范":
            return "standards_engineering"

        logger.debug("[细分分类] 全局兜底 standards_engineering：%s", file_name)
        return "standards_engineering"

    def _score(self, text: str, preferred_group: Optional[str] = None) -> Optional[str]:
        scores: dict[str, int] = {
            "qingtian_finance": 0,
            "qingtian_engineering": 0,
            "qingtian_safety": 0,
            "qingtian_measurement": 0,
            "standards_engineering": 0,
            "standards_law": 0,
            "standards_tax": 0,
            "personal_investment": 0,
            "personal_notes": 0,
        }

        for kw in self._QINGTIAN_FINANCE_KW:
            if kw in text: scores["qingtian_finance"] += 1
        for kw in self._QINGTIAN_ENGINEERING_KW:
            if kw in text: scores["qingtian_engineering"] += 1
        for kw in self._QINGTIAN_SAFETY_KW:
            if kw in text: scores["qingtian_safety"] += 1
        for kw in self._QINGTIAN_MEASUREMENT_KW:
            if kw in text: scores["qingtian_measurement"] += 1
        for kw in self._STANDARDS_ENGINEERING_KW:
            if kw in text: scores["standards_engineering"] += 1
        for kw in self._STANDARDS_LAW_KW:
            if kw in text: scores["standards_law"] += 1
        for kw in self._STANDARDS_TAX_KW:
            if kw in text: scores["standards_tax"] += 1
        for kw in self._PERSONAL_INVESTMENT_KW:
            if kw in text: scores["personal_investment"] += 1
        for kw in self._PERSONAL_NOTES_KW:
            if kw in text: scores["personal_notes"] += 1

        # 若限定了大类，仅比较该大类下的 scenario
        if preferred_group:
            filtered_candidates = [
                sc for sc, meta in SCENARIO_META.items()
                if meta["company"] == preferred_group
            ]
            best = max(filtered_candidates, key=lambda k: scores[k])
            return best if scores[best] >= 1 else None

        best = max(scores, key=lambda k: scores[k])
        return best if scores[best] >= 1 else None


def _extract_text_preview(file_path: Path, max_chars: int = 1000) -> str:
    """提取文件前 max_chars 字符的纯文本（用于分类）。"""
    suffix = file_path.suffix.lower()
    try:
        if suffix in (".txt", ".md", ".csv"):
            return file_path.read_text(encoding="utf-8", errors="replace")[:max_chars]
        from core.loaders import load_file
        docs = load_file(file_path)
        if docs:
            combined = " ".join(d.get("page_content", "") for d in docs)
            return combined[:max_chars]
    except Exception as exc:
        logger.debug("提取文本预览失败：%s - %s", file_path.name, exc)
    return ""


# ──────────────────────────────────────────────────────────────
# 汇报卡片
# ──────────────────────────────────────────────────────────────

def print_report_card(
    *,
    file_path: Path,
    scenario: str,
    chunks_count: int,
    stored_path: Path,
    store_time: float,
    ingest_time: float,
    total_time: float,
    status: str = "success",
    error: str = "",
) -> str:
    """输出详细且排版优美的汇报卡片，同时返回卡片文本。"""
    meta = SCENARIO_META.get(scenario, {})
    company = meta.get("company", scenario)
    category = meta.get("category", "未知分类")
    display = meta.get("display", scenario)

    lines = [
        "",
        "📊【知识库本地入库完成汇报】",
        f"- 归属主体：{company}",
        f"- 二级分类：{category}（{display}）",
        f"- 物理向量表：data/lancedb/{company}/kb_{scenario}.lance (两级物理隔离)",
        f"- 本地存储路径：{stored_path}",
        f"- 源文件状态：本地原文件已完整安全保留（严禁删除）",
        f"- 切片统计：共生成 {chunks_count} 个语义切片",
        f"- 耗时统计：本地落盘 {store_time:.2f}s | 切片入库 {ingest_time:.2f}s | 总耗时 {total_time:.2f}s",
        "- 明细清单：",
        f"  ✓ 《{file_path.name}》 (生成 {chunks_count} 个切片)",
    ]

    if status in ("success", "ingested"):
        lines.append("- 状态：已成功写入本地独立 LanceDB 向量表，支持即时语义检索！")
    elif status == "skipped":
        lines.append("- 状态：文件内容未变化，已秒级增量跳过！")
    else:
        lines.append(f"- 状态：失败（{error}）")

    card = "\n".join(lines)
    print(card)
    return card


# ──────────────────────────────────────────────────────────────
# 主流程：本地直接入库管道
# ──────────────────────────────────────────────────────────────

class DirectIngestPipeline:
    """本地知识库直接入库与文件流转管道。

    步骤：
      1. 智能分类（AutoClassifier 映射到 9 个物理 scenario）
      2. 复制/移动文件到本地 data/raw_docs/ 对应的二级分类目录（严禁删除源文件）
      3. 调用 KnowledgeBase 入库（写入 LanceDB，记录本地绝对路径入 manifest）
      4. 输出高品质汇报卡片
    """

    def __init__(
        self,
        raw_docs_root: Optional[Path] = None,
        db_dir: Optional[str] = None,
        manifest_db: Optional[str] = None,
    ) -> None:
        self._raw_docs_root = Path(raw_docs_root or RAW_DOCS_ROOT).resolve()
        self._pending_root = self._raw_docs_root / "00_待整理"
        self._classifier = DirectAutoClassifier()
        self._kb = KnowledgeBase(db_dir=db_dir, manifest_db=manifest_db)

    def run(
        self,
        file_path: Path,
        *,
        scenario: Optional[str] = None,
        target_group: Optional[str] = None,
        force: bool = False,
        is_pending: bool = False,
        pending_group: Optional[str] = None,
        move_file: bool = False,
    ) -> dict[str, Any]:
        """执行单文件本地入库/暂存。

        Args:
            file_path: 输入文件路径。
            scenario: 指定物理 scenario。若指定则跳过分类。
            target_group: 偏好或指定的大类（青田交建/通用规范/个人专属）。
            force: 强制重入库（忽略增量指纹）。
            is_pending: 是否暂存到 00_待整理（不进行向量化入库）。
            pending_group: 暂存时的大类子目录（默认根据分类推测或放入通用规范）。
            move_file: 是否以移动而非复制方式存入（从 00_待整理 扫出时为 True）。
        """
        t_total_start = time.time()
        source_path = Path(file_path).resolve()
        if not source_path.exists():
            raise FileNotFoundError(f"文件不存在：{source_path}")

        suffix = source_path.suffix.lower()
        if suffix not in SUPPORTED_SUFFIXES:
            raise ValueError(f"不支持的文件类型：{suffix}")

        # ── 处理暂存模式（is_pending=True）───────────────────────────
        if is_pending:
            return self._stage_to_pending(source_path, pending_group, move_file=move_file)

        # ── 步骤 1：智能分类与动态目录推导 ───────────────────────────
        meta: Optional[dict[str, Any]] = None

        # 检查源文件是否已经在 raw_docs/<一级大类>/<二级目录>/ 下
        try:
            rel = source_path.relative_to(self._raw_docs_root)
            parts = rel.parts
            if len(parts) >= 2 and parts[0] in VALID_MAIN_GROUPS and parts[0] != "00_待整理":
                comp = parts[0]
                subf = parts[1]
                # 动态推导或获取 scenario
                dyn_sc, dyn_meta = derive_dynamic_scenario(comp, subf)
                if not scenario:
                    scenario = dyn_sc
                meta = dyn_meta
                SCENARIO_META[scenario] = meta
                logger.info("[动态检测] 文件已位于自定义目录结构：%s/%s → scenario=%s", comp, subf, scenario)
        except ValueError:
            pass

        if scenario:
            scenario = LEGACY_SCENARIO_MAP.get(scenario, scenario)
            if not meta:
                meta = get_or_register_scenario(scenario, company=target_group)
            logger.info("[分类] 使用指定/推导 scenario：%s", scenario)
        else:
            logger.info("[分类] 正在自动分类：%s", source_path.name)
            preview = _extract_text_preview(source_path, max_chars=1000)
            scenario = self._classifier.classify(
                source_path.name,
                content_preview=preview,
                preferred_group=target_group,
            )
            meta = get_or_register_scenario(scenario)
            logger.info("[分类] 自动分类结果：%s → %s", source_path.name, scenario)

        target_dir = self._raw_docs_root / meta["rel_dir"]
        target_dir.mkdir(parents=True, exist_ok=True)
        final_doc_path = (target_dir / source_path.name).resolve()

        # ── 步骤 2：持久化保存到本地目标目录（保留源文件，严禁删除）────
        t_store_start = time.time()
        if source_path != final_doc_path:
            if move_file:
                shutil.move(str(source_path), str(final_doc_path))
                logger.info("[移动归档] %s ➔ %s", source_path, final_doc_path)
            else:
                shutil.copy2(str(source_path), str(final_doc_path))
                logger.info("[复制归档] %s ➔ %s", source_path, final_doc_path)
        store_time = time.time() - t_store_start

        # ── 步骤 3：切片、向量化写入物理隔离 LanceDB 表 ──────────────
        t_ingest_start = time.time()
        try:
            result = self._kb.ingest(
                final_doc_path,
                scenario,
                group=meta.get("company"),
                force=force,
            )
        except Exception as exc:
            raise RuntimeError(f"入库失败：{exc}") from exc

        ingest_time = time.time() - t_ingest_start
        chunks_count = result.get("chunks", 0)
        ingest_status = result.get("status", "")
        total_time = time.time() - t_total_start

        # ── 步骤 4：输出汇报卡片 ──────────────────────────────────────
        card = print_report_card(
            file_path=final_doc_path,
            scenario=scenario,
            chunks_count=chunks_count,
            stored_path=final_doc_path,
            store_time=store_time,
            ingest_time=ingest_time,
            total_time=total_time,
            status=ingest_status,
        )

        return {
            "status": ingest_status,
            "scenario": scenario,
            "chunks": chunks_count,
            "stored_path": str(final_doc_path),
            "source_path": str(source_path),
            "store_time": store_time,
            "ingest_time": ingest_time,
            "total_time": total_time,
            "card": card,
        }

    def _stage_to_pending(
        self,
        source_path: Path,
        pending_group: Optional[str] = None,
        move_file: bool = False,
    ) -> dict[str, Any]:
        """将文件暂存到 00_待整理/<对应大类>/。"""
        if not pending_group or pending_group not in VALID_MAIN_GROUPS:
            # 自动推测大类
            preview = _extract_text_preview(source_path, max_chars=1000)
            sc = self._classifier.classify(source_path.name, content_preview=preview)
            pending_group = SCENARIO_META[sc]["company"]

        dest_dir = self._pending_root / pending_group
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest_path = (dest_dir / source_path.name).resolve()

        if source_path != dest_path:
            if move_file:
                shutil.move(str(source_path), str(dest_path))
            else:
                shutil.copy2(str(source_path), str(dest_path))

        print(f"📁 已暂存到待整理目录：{dest_path}")
        return {
            "status": "staged",
            "pending_group": pending_group,
            "stored_path": str(dest_path),
            "chunks": 0,
        }

    def scan_pending(
        self,
        group_filter: Optional[str] = None,
        force: bool = False,
    ) -> list[dict[str, Any]]:
        """扫描 00_待整理 目录，识别并自动归档移动到正式目录并入库。

        Args:
            group_filter: 可选，限定青田交建/通用规范/个人专属之一。
            force: 强制重入库。

        Returns:
            处理结果列表。
        """
        results: list[dict[str, Any]] = []
        groups = [group_filter] if group_filter else list(VALID_MAIN_GROUPS)

        print("=" * 64)
        print(" 🔍 开始扫描 00_待整理 目录并自动流转入库")
        print("=" * 64)

        for group in groups:
            group_dir = self._pending_root / group
            if not group_dir.exists():
                continue

            files = [
                p for p in group_dir.iterdir()
                if p.is_file() and p.suffix.lower() in SUPPORTED_SUFFIXES and not p.name.startswith(".")
            ]
            logger.info("[待整理扫描] 分类 %s 下发现 %d 个文件", group, len(files))

            for f in files:
                try:
                    # 移动到正式目录并入库
                    res = self.run(
                        f,
                        target_group=group,
                        force=force,
                        move_file=True,
                    )
                    results.append(res)
                except Exception as exc:
                    logger.error("[待整理处理失败] %s: %s", f.name, exc)
                    results.append({"status": "failed", "file": str(f), "error": str(exc)})

        return results

    def close(self) -> None:
        self._kb.close()


# ──────────────────────────────────────────────────────────────
# CLI 入口
# ──────────────────────────────────────────────────────────────

def main(argv: Optional[list[str]] = None) -> None:
    parser = argparse.ArgumentParser(
        description="本地化直接入库与流转工具：文件 ➔ 本地raw_docs ➔ LanceDB",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--file", "-f",
        default=None,
        help="待入库的本地文件路径",
    )
    parser.add_argument(
        "--scenario", "-s",
        default=None,
        help=(
            "物理 scenario（不指定则自动分类）。\n"
            "支持预置 scenario（如 qingtian_finance）或任意自定义二级标识。"
        ),
    )
    parser.add_argument(
        "--pending",
        action="store_true",
        help="仅暂存到 00_待整理 目录，不立即入库",
    )
    parser.add_argument(
        "--pending-group",
        default=None,
        choices=["青田交建", "通用规范", "个人专属"],
        help="指定待整理大类（青田交建/通用规范/个人专属）",
    )
    parser.add_argument(
        "--scan-pending",
        action="store_true",
        help="扫描 00_待整理 目录并自动分类移动入库",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="强制重入库（忽略增量比对）",
    )

    args = parser.parse_args(argv)
    pipeline = DirectIngestPipeline()

    try:
        if args.scan_pending:
            results = pipeline.scan_pending(
                group_filter=args.pending_group,
                force=args.force,
            )
            print(f"\n[完成] 待整理扫描处理完成，共处理 {len(results)} 个文件。")
            return

        if not args.file:
            parser.error("必须提供 --file 参数，或指定 --scan-pending")

        file_path = Path(args.file).resolve()
        result = pipeline.run(
            file_path,
            scenario=args.scenario,
            force=args.force,
            is_pending=args.pending,
            pending_group=args.pending_group,
            move_file=False,  # 直接入库默认复制，严格保留源文件
        )

        if result.get("status") not in ("ingested", "skipped", "staged"):
            sys.exit(1)
    except Exception as exc:
        logger.error("管道异常：%s", exc)
        print(f"\n[ERROR] {exc}", file=sys.stderr)
        sys.exit(1)
    finally:
        pipeline.close()


if __name__ == "__main__":
    main()
