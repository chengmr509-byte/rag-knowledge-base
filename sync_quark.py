#!/usr/bin/env python3
"""夸克网盘 → 本地知识库 单向同步脚本（通过本地 AList API）。

【云端存源件，本地只存轻量索引，零本地源文件死重】

三大核心知识库：
  - qingtian  (青田交建)：内部制度、红头文件、工程标段技术交底、计量台账、合同
  - standards (通用规范)：JTG规范、GB/GBT国标、行业标准、图集、工法、部颁定额
  - personal  (个人专属)：投资研报、ETF波段策略、量化回测、个人笔记、职业技能

工作流程（云端精简模式）：
  1. 读取 ALIST_TOKEN（.env > 环境变量 > --token 参数）
  2. 列举 /夸克网盘/05_知识库资料 下三个子目录 + 待整理目录的文件清单
  3. 对比 manifest.db 中记录的网盘文件指纹（quark_fingerprint），
     若网盘文件未变化则直接跳过，绝不重复下载大文件
  4. 有变化/新增的文件：下载到 data/staging_cache/<scenario>/ 临时暂存目录
  5. 解析文本 → 切片 → 向量化 → 写入 LanceDB 与 manifest.db，
     同时在元数据中记录网盘原始路径（quark_path）
  6. 【关键】入库成功后立即删除 staging_cache 中的大体积原始文件
  7. 待整理目录（双级扫描）：
     * /待整理        → AutoClassifier 全自动分类
     * /待整理/青田交建 → 直接定向 qingtian
     * /待整理/通用规范 → 直接定向 standards
     * /待整理/个人专属 → 直接定向 personal
  8. 入库完成后调用 AList move 自动归类移动至对应正式目录，清理本地暂存
  9. 打印标准汇报卡片

兼容旧目录映射：若云端存在 highway/finance/investment 旧目录，自动映射至新场景。

用法：
  python sync_quark.py
  python sync_quark.py --token <YOUR_TOKEN>
  python sync_quark.py --alist-url http://127.0.0.1:5244 --dry-run
  python sync_quark.py --no-clean-after-ingest   # 保留本地暂存文件（调试用）
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Optional

# 项目根目录加入 sys.path
PROJECT_ROOT = Path(__file__).parent
sys.path.insert(0, str(PROJECT_ROOT))

# 加载 .env（必须在 import config 之前）
from dotenv import load_dotenv
load_dotenv(PROJECT_ROOT / ".env")

import requests

from core.config import get_logger, get_settings
from core.knowledge_base import KnowledgeBase
from core.manifest import Manifest
from core.utils import stable_hash

logger = get_logger("sync_quark")

# ──────────────────────────────────────────────────────────────
# 常量：夸克网盘子目录 → 本地 scenario 映射（三大核心知识库）
# ──────────────────────────────────────────────────────────────
QUARK_BASE_PATH = "/夸克网盘/05_知识库资料"
QUARK_PENDING_DIR = f"{QUARK_BASE_PATH}/待整理"

# 新三大知识库：网盘目录名 → scenario
FOLDER_MAP: dict[str, str] = {
    "青田交建": "qingtian",
    "通用规范": "standards",
    "个人专属": "personal",
}

# 历史旧目录兼容映射（highway/finance/investment → 新 scenario）
LEGACY_FOLDER_MAP: dict[str, str] = {
    "公路工程": "qingtian",   # 旧公路工程 → 青田交建
    "财务行政": "qingtian",   # 旧财务行政 → 青田交建（内部制度）
    "投资研报": "personal",   # 旧投资研报 → 个人专属
    "综合知识": "standards",  # 旧综合知识 → 通用规范
}

# scenario → 中文显示名
SCENARIO_LABELS: dict[str, str] = {
    "qingtian":  "青田交建",
    "standards": "通用规范",
    "personal":  "个人专属",
    # 向后兼容旧标签（用于显示）
    "highway":    "公路工程",
    "finance":    "财务行政",
    "investment": "投资研报",
    "general":    "综合知识",
}

# scenario → 网盘正式目录名（用于移动文件）
SCENARIO_FOLDER: dict[str, str] = {
    "qingtian":  "青田交建",
    "standards": "通用规范",
    "personal":  "个人专属",
    # 兼容旧 scenario 名（旧版代码可能写入的值）
    "highway":    "青田交建",
    "finance":    "青田交建",
    "investment": "个人专属",
    "general":    "通用规范",
}

# 待整理子目录名 → scenario（双级扫描的定向映射）
PENDING_SUBDIR_MAP: dict[str, str] = {
    "青田交建": "qingtian",
    "通用规范": "standards",
    "个人专属": "personal",
}

SUPPORTED_SUFFIXES = {
    ".pdf", ".docx", ".doc", ".pptx", ".ppt",
    ".xlsx", ".xls", ".csv", ".md", ".txt",
}


# ──────────────────────────────────────────────────────────────
# AutoClassifier：三大知识库智能分类器
# ──────────────────────────────────────────────────────────────

class AutoClassifier:
    """三大知识库智能多级文档分类器。

    分类优先级：
      1. 文件名快速关键词匹配（qingtian / standards / personal）
      2. 文件内容前 1000 字符关键词打分
      3. 兜底：standards（通用规范，因为最多散装文件属于规范类）
    """

    # ── qingtian（青田交建）强匹配关键词 ────────────────────────
    _QINGTIAN_KEYWORDS = [
        # 机构名称
        "青田交建", "青田", "交建", "交发",
        # 本地工程项目
        "方山至垟坑", "方山垟坑", "便道工程", "油竹", "温溪", "鹤城", "腊口",
        "垟坑", "方山",
        # 内部文件类型
        "内部制度", "红头文件", "项目部台账", "台账", "交底签字",
        "技术交底", "施工方案", "计量台账", "计量", "标段",
        # 合同相关
        "甲方", "乙方", "分包合同", "劳务合同", "承包合同",
        # 工程施工（青田交建特有的施工作业类文件）
        "挂篮", "预应力", "张拉", "桩基", "箱梁", "承台", "桥墩",
        "路基", "路面", "沥青", "混凝土", "波纹管", "涵洞", "边坡",
        "防护", "排水", "监理", "评定", "现浇", "T梁",
        # 施工管理
        "施工", "安全", "质检", "旁站", "签字表",
    ]

    # ── standards（通用规范）匹配关键词 ──────────────────────────
    _STANDARDS_KEYWORDS = [
        # 规范标准前缀
        "JTG", "GB", "GBT", "GB/T", "CJJ", "JGJ", "DBJ",
        # 类型关键词
        "规范", "规程", "标准", "指南", "评定", "验评",
        "图集", "工法", "定额", "概算定额", "预算定额",
        # 发布单位
        "交通运输部", "住建部", "国家标准", "行业标准", "部颁",
        # 通用施工技术（独立于项目的通用性文件）
        "公路工程技术标准", "施工技术规范", "施工指南",
        "路基施工", "路面施工", "桥梁施工", "隧道施工",
        "配合比", "压实度", "承载力", "验收规范",
    ]

    # ── personal（个人专属）匹配关键词 ───────────────────────────
    _PERSONAL_KEYWORDS = [
        # 投资金融
        "ETF", "股票", "基金", "策略", "波段", "K线", "研报",
        "估值", "标的", "指数", "仓位", "A股", "港股", "美股",
        "沪深", "债券", "可转债", "期货", "期权", "量化", "回测",
        "净值", "收益", "风险", "理财", "分红", "持仓",
        "买入", "卖出", "均线", "MACD", "RSI", "布林",
        "投资", "投研",
        # 个人笔记/职业
        "个人", "笔记", "心得", "总结", "复盘", "日记",
        "职业", "技能", "学习", "读书",
    ]

    # 模糊文件名（内容缺少信息时，直接不做文件名判断）
    _AMBIGUOUS_NAME_RE = re.compile(
        r"^(未命名|第\d+[章节]|document|file|new|新建|副本|copy|temp|tmp|\d+)",
        re.IGNORECASE,
    )

    def __init__(self) -> None:
        pass

    # ── 公开接口 ─────────────────────────────────────────────

    def classify(
        self,
        file_name: str,
        content_preview: Optional[str] = None,
    ) -> str:
        """对文件进行三大知识库多级分类，返回 scenario 字符串。

        优先级：
          1. 文件名不模糊时：文件名关键词匹配
          2. 有内容预览时：文件名 + 内容关键词联合匹配
          3. 文件名模糊但有丰富关键词时：仍对 stem 做关键词打分
          4. 兜底：standards（通用规范）

        Args:
            file_name: 文件名（含扩展名）。
            content_preview: 文件内容前 500~1000 字符（可选）。

        Returns:
            scenario: "qingtian" | "standards" | "personal"
        """
        stem = Path(file_name).stem
        is_ambiguous = self._is_ambiguous_name(stem)

        # ── 第一级：文件名不模糊时先做快速规则匹配 ─────────────
        if not is_ambiguous:
            hit = self._keyword_score(stem)
            if hit:
                logger.debug("[分类] 文件名关键词命中 '%s' → %s", file_name, hit)
                return hit

        # ── 第二级：内容 + 文件名联合打分 ───────────────────────
        if content_preview:
            combined = f"{stem} {content_preview}"
            hit = self._keyword_score(combined)
            if hit:
                logger.debug("[分类] 内容关键词命中 '%s' → %s", file_name, hit)
                return hit

        # ── 第三级：即使文件名"模糊"，仍对完整 stem 打分
        if is_ambiguous:
            hit = self._keyword_score(stem)
            if hit:
                logger.debug("[分类] 模糊文件名完整打分命中 '%s' → %s", file_name, hit)
                return hit

        # ── 第四级：兜底 standards ────────────────────────────
        logger.debug("[分类] 无法确定类型，兜底 → standards（文件：%s）", file_name)
        return "standards"

    # ── 内部方法 ─────────────────────────────────────────────

    def _is_ambiguous_name(self, stem: str) -> bool:
        return bool(self._AMBIGUOUS_NAME_RE.match(stem.strip()))

    def _keyword_score(self, text: str) -> Optional[str]:
        """对文本做三大知识库关键词打分，返回得分最高且超过阈值的 scenario，否则 None。"""
        scores: dict[str, int] = {
            "qingtian": 0,
            "standards": 0,
            "personal": 0,
        }
        for kw in self._QINGTIAN_KEYWORDS:
            if kw in text:
                scores["qingtian"] += 1
        for kw in self._STANDARDS_KEYWORDS:
            if kw in text:
                scores["standards"] += 1
        for kw in self._PERSONAL_KEYWORDS:
            if kw in text:
                scores["personal"] += 1

        best = max(scores, key=lambda k: scores[k])
        if scores[best] >= 1:
            return best
        return None


def _extract_text_preview(file_path: Path, max_chars: int = 1000) -> str:
    """从文件中提取前 max_chars 个字符的纯文本（用于分类）。

    支持 .txt / .md（直接读取），其他格式（pdf/docx 等）尝试使用 loaders。
    任何错误均静默处理，返回空字符串。
    """
    suffix = file_path.suffix.lower()
    try:
        if suffix in (".txt", ".md", ".csv"):
            text = file_path.read_text(encoding="utf-8", errors="replace")
            return text[:max_chars]

        # 使用 knowledge_base loaders 提取文本（已有现成模块）
        from core.loaders import load_file
        docs = load_file(file_path)
        if docs:
            combined = " ".join(d.get("page_content", "") for d in docs)
            return combined[:max_chars]
    except Exception as exc:
        logger.debug("提取文本预览失败：%s - %s", file_path.name, exc)
    return ""


# ──────────────────────────────────────────────────────────────
# AList 客户端
# ──────────────────────────────────────────────────────────────

class AListClient:
    """轻量级 AList HTTP API 客户端（仅使用本地 API，无代理）."""

    def __init__(self, base_url: str, token: str, timeout: int = 30) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self._session = requests.Session()
        self._session.headers.update({
            "Authorization": token,
            "Content-Type": "application/json",
        })
        # 本地 API 不需要代理
        self._session.proxies = {"http": "", "https": ""}

    def list_dir(self, path: str, page: int = 1, per_page: int = 200) -> list[dict]:
        """列举目录内容，返回文件/目录信息列表。"""
        url = f"{self.base_url}/api/fs/list"
        payload = {
            "path": path,
            "password": "",
            "page": page,
            "per_page": per_page,
            "refresh": False,
        }
        resp = self._session.post(url, json=payload, timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()
        if data.get("code") != 200:
            raise RuntimeError(f"AList API 错误 [{data.get('code')}]: {data.get('message')}")
        return data.get("data", {}).get("content") or []

    def get_file_info(self, path: str) -> dict:
        """获取单个文件/目录的详细信息（含下载链接）。"""
        url = f"{self.base_url}/api/fs/get"
        payload = {"path": path, "password": ""}
        resp = self._session.post(url, json=payload, timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()
        if data.get("code") != 200:
            raise RuntimeError(f"AList API 错误 [{data.get('code')}]: {data.get('message')}")
        return data.get("data", {})

    def download_file(self, remote_path: str, local_path: Path) -> None:
        """下载单个文件到本地路径。"""
        info = self.get_file_info(remote_path)
        raw_url = info.get("raw_url") or info.get("sign_url") or ""
        if not raw_url:
            raise RuntimeError(f"无法获取下载链接：{remote_path}")

        local_path.parent.mkdir(parents=True, exist_ok=True)
        # 下载时不带 Authorization（raw_url 已含签名或无需鉴权）
        dl_resp = requests.get(raw_url, stream=True, timeout=120,
                               proxies={"http": "", "https": ""})
        dl_resp.raise_for_status()
        with open(local_path, "wb") as f:
            for chunk in dl_resp.iter_content(chunk_size=65536):
                if chunk:
                    f.write(chunk)

    def move_file(self, src_dir: str, dst_dir: str, file_names: list[str]) -> bool:
        """调用 AList /api/fs/move 将文件从 src_dir 移动到 dst_dir。

        Args:
            src_dir:    源目录路径（如 /夸克网盘/05_知识库资料/待整理）
            dst_dir:    目标目录路径（如 /夸克网盘/05_知识库资料/青田交建）
            file_names: 要移动的文件名列表

        Returns:
            True 表示 API 调用成功（code==200），False 表示失败。
        """
        url = f"{self.base_url}/api/fs/move"
        payload = {
            "src_dir": src_dir,
            "dst_dir": dst_dir,
            "names": file_names,
        }
        try:
            resp = self._session.post(url, json=payload, timeout=self.timeout)
            resp.raise_for_status()
            data = resp.json()
            if data.get("code") == 200:
                return True
            logger.warning(
                "AList move 返回错误 [%s]: %s", data.get("code"), data.get("message")
            )
            return False
        except Exception as exc:
            logger.error("AList move 调用失败：%s", exc)
            return False

    def mkdir(self, path: str) -> bool:
        """在 AList 中创建目录（递归，幂等）。

        Args:
            path: 要创建的目录完整路径，如 /夸克网盘/05_知识库资料/青田交建/01_内部规章与财务

        Returns:
            True 表示成功（或目录已存在），False 表示失败。
        """
        url = f"{self.base_url}/api/fs/mkdir"
        payload = {"path": path}
        try:
            resp = self._session.post(url, json=payload, timeout=self.timeout)
            resp.raise_for_status()
            data = resp.json()
            return data.get("code") == 200
        except Exception as exc:
            logger.warning("AList mkdir 失败 %s: %s", path, exc)
            return False

    def file_exists(self, remote_path: str) -> bool:
        """检查网盘是否已存在该文件。

        Args:
            remote_path: 网盘文件完整路径

        Returns:
            True 表示文件已存在，False 表示不存在或出错。
        """
        try:
            info = self.get_file_info(remote_path)
            return bool(info and not info.get("is_dir", False))
        except Exception:
            return False

    def upload_file(
        self,
        local_path: Path,
        dst_dir: str,
        *,
        overwrite: bool = False,
    ) -> str:
        """通过 AList /api/fs/form 接口将本地文件上传到网盘指定目录。

        Args:
            local_path: 本地文件路径（必须存在）。
            dst_dir: 网盘目标目录路径（如 /夸克网盘/05_知识库资料/青田交建）。
            overwrite: 若目标已存在同名文件，是否覆盖（默认 False，不覆盖直接返回已有路径）。

        Returns:
            文件在网盘的完整路径（dst_dir/filename）。

        Raises:
            FileNotFoundError: 本地文件不存在。
            RuntimeError: AList API 返回非 200 状态。
        """
        if not local_path.exists():
            raise FileNotFoundError(f"本地文件不存在：{local_path}")

        file_name = local_path.name
        remote_full_path = f"{dst_dir.rstrip('/')}/{file_name}"

        # 检查是否已存在（非覆盖模式）
        if not overwrite and self.file_exists(remote_full_path):
            logger.info("[上传] 文件已存在于网盘，跳过上传：%s", remote_full_path)
            return remote_full_path

        # 确保目标目录存在
        self.mkdir(dst_dir)

        # AList 上传接口：优先尝试 /api/fs/put（流式直接 PUT），其次 /api/fs/form
        put_url = f"{self.base_url}/api/fs/put"
        form_url = f"{self.base_url}/api/fs/form"
        file_size = local_path.stat().st_size

        # 构建上传 headers
        upload_headers = {
            "Authorization": self.token,
            "File-Path": remote_full_path.encode("utf-8").decode("latin-1"),  # RFC 编码
            "As-Task": "false",
            "Content-Length": str(file_size),
        }

        logger.info(
            "[上传] %s → %s (%.1f KB)",
            local_path.name, remote_full_path, file_size / 1024,
        )

        success = False
        with open(local_path, "rb") as f:
            resp = self._session.put(
                put_url,
                headers=upload_headers,
                data=f,
                timeout=max(self.timeout, 300),
            )
            if resp.status_code in (200, 201):
                try:
                    data = resp.json()
                    if data.get("code") in (200, 201):
                        success = True
                except Exception:
                    success = True

        # 兼容性重试与兜底检查
        if not success:
            logger.debug("[上传] PUT /api/fs/put 未成功，尝试 /api/fs/form 接口")
            try:
                with open(local_path, "rb") as f:
                    form_resp = self._session.post(
                        form_url,
                        headers={
                            "Authorization": self.token,
                            "File-Path": urllib.parse.quote(remote_full_path),
                            "As-Task": "false",
                        },
                        files={"file": (file_name, f, "application/octet-stream")},
                        timeout=max(self.timeout, 300),
                    )
                if form_resp.status_code in (200, 201):
                    try:
                        data = form_resp.json()
                        if data.get("code") in (200, 201):
                            success = True
                    except Exception:
                        success = True
            except Exception as e:
                logger.debug("[上传] form 尝试异常：%s", e)

        # 最终验证：无论响应是否能解析为 JSON，检查网盘文件是否真实存在
        if not success:
            if self.file_exists(remote_full_path):
                logger.info("[上传] 文件已在网盘存在：%s", remote_full_path)
                success = True

        if not success:
            raise RuntimeError(f"AList 上传失败，网盘未确认文件写入：{remote_full_path}")

        logger.info("[上传] 完成：%s", remote_full_path)
        return remote_full_path

    def ping(self) -> bool:
        """测试 AList 服务是否可达（调用 /api/me 接口）。"""
        try:
            url = f"{self.base_url}/api/me"
            resp = self._session.get(url, timeout=5)
            data = resp.json()
            return data.get("code") == 200
        except Exception:
            return False


# ──────────────────────────────────────────────────────────────
# 网盘文件指纹工具
# ──────────────────────────────────────────────────────────────

def quark_file_fingerprint(item: dict) -> str:
    """根据网盘文件的 size + modified 生成唯一指纹。

    AList 返回的 item 字段：
      - size: 文件大小（bytes）
      - modified: 修改时间（ISO 字符串）

    此指纹用于在 manifest.db 中比对网盘文件是否变化，
    避免下次同步时重复下载未改动的大文件。
    """
    size = item.get("size", 0)
    modified = item.get("modified", "")
    return stable_hash("quark_file", str(size), str(modified))


def _should_download(remote_item: dict, local_path: Path) -> bool:
    """【旧版兼容】判断是否需要（重新）下载：本地不存在或大小不一致。

    云端精简模式下，此函数用于 staging_cache 内的暂存文件检测。
    """
    if not local_path.exists():
        return True
    remote_size: int = remote_item.get("size", -1)
    local_size: int = local_path.stat().st_size
    if remote_size >= 0 and remote_size != local_size:
        return True
    return False


# ──────────────────────────────────────────────────────────────
# 云端精简同步（核心改造）
# ──────────────────────────────────────────────────────────────

class QuarkSyncResult:
    """单个文件的同步结果。"""
    __slots__ = (
        "quark_path", "scenario", "file_name",
        "status",            # "skipped" | "ingested" | "error" | "pending"
        "chunks",
        "local_staging",     # 暂存文件路径（入库后被清理）
        "quark_fingerprint", # 网盘文件指纹（size+modified hash）
        "error",
        "cleaned",           # 本地暂存文件是否已清理
        "from_pending",      # 是否来自"待整理"目录
        "classified_from",   # 原始网盘来源目录（用于移动操作）
        "auto_classified",   # 是否为自动分类（True=来自待整理，需归档移动）
    )

    def __init__(
        self,
        quark_path: str,
        scenario: str,
        file_name: str,
        from_pending: bool = False,
        classified_from: str = "",
    ) -> None:
        self.quark_path = quark_path
        self.scenario = scenario
        self.file_name = file_name
        self.status = "pending"
        self.chunks = 0
        self.local_staging: Path | None = None
        self.quark_fingerprint: str = ""
        self.error = ""
        self.cleaned = False
        self.from_pending = from_pending
        self.classified_from = classified_from  # e.g. /夸克网盘/05_知识库资料/待整理
        self.auto_classified = from_pending


def sync_folder_cloud(
    client: AListClient,
    manifest: Manifest,
    remote_folder: str,
    scenario: str,
    staging_dir: Path,
    dry_run: bool = False,
    from_pending: bool = False,
    classifier: Optional[AutoClassifier] = None,
    force_scenario: Optional[str] = None,
) -> list[QuarkSyncResult]:
    """云端精简模式：扫描网盘目录，仅下载变化文件到暂存目录。

    对于每个文件：
    - 先用 manifest.is_quark_unchanged 比对网盘指纹
    - 未变化 → 直接跳过（不下载）
    - 有变化 → 下载到 staging_dir/
    - from_pending=True 时：
        * 若 force_scenario 非空，直接使用该 scenario（子目录定向）
        * 否则对每个文件用 AutoClassifier 推断 scenario
    - 返回所有文件的扫描结果（含跳过项）
    """
    results: list[QuarkSyncResult] = []

    try:
        items = client.list_dir(remote_folder)
    except Exception as exc:
        logger.error("列举目录失败 %s: %s", remote_folder, exc)
        return results

    for item in items:
        name: str = item.get("name", "")
        is_dir: bool = item.get("is_dir", False)

        if is_dir:
            # ── 双级扫描：待整理子目录优先查找定向映射 ──────────
            sub_remote = f"{remote_folder}/{name}"
            sub_staging = staging_dir / name

            if from_pending:
                # 检查子目录名是否匹配定向 scenario
                directed_scenario = PENDING_SUBDIR_MAP.get(name)
                if directed_scenario:
                    logger.info(
                        "[待整理子目录] %s → 定向入库至 %s", name, directed_scenario
                    )
                    results.extend(
                        sync_folder_cloud(
                            client, manifest, sub_remote, directed_scenario,
                            sub_staging, dry_run=dry_run,
                            from_pending=True,
                            classifier=classifier,
                            force_scenario=directed_scenario,
                        )
                    )
                else:
                    # 未知子目录，仍用 AutoClassifier 分类
                    results.extend(
                        sync_folder_cloud(
                            client, manifest, sub_remote, scenario,
                            sub_staging, dry_run=dry_run,
                            from_pending=True,
                            classifier=classifier,
                        )
                    )
            else:
                # 普通目录递归
                results.extend(
                    sync_folder_cloud(
                        client, manifest, sub_remote, scenario,
                        sub_staging, dry_run=dry_run,
                        from_pending=from_pending,
                        classifier=classifier,
                    )
                )
            continue

        suffix = Path(name).suffix.lower()
        if suffix not in SUPPORTED_SUFFIXES:
            logger.debug("跳过不支持的文件类型：%s", name)
            continue

        quark_path = f"{remote_folder}/{name}"

        # 确定 scenario：
        # 1. force_scenario（子目录定向）优先
        # 2. from_pending + classifier → AutoClassifier 文件名快速判断
        # 3. 普通目录 → 传入的 scenario
        if force_scenario:
            inferred_scenario = force_scenario
        elif from_pending and classifier:
            inferred_scenario = classifier.classify(name)
        else:
            inferred_scenario = scenario

        qfp = quark_file_fingerprint(item)
        r = QuarkSyncResult(
            quark_path=quark_path,
            scenario=inferred_scenario,
            file_name=name,
            from_pending=from_pending,
            classified_from=remote_folder if from_pending else "",
        )

        # 核心比对：网盘指纹未变化 → 跳过
        if manifest.is_quark_unchanged(inferred_scenario, quark_path, qfp):
            logger.debug("[跳过] 网盘文件未变化：%s", quark_path)
            r.status = "skipped"
            results.append(r)
            continue

        if dry_run:
            size = item.get("size", 0)
            pending_label = "[待整理→自动分类]" if from_pending else ""
            if force_scenario:
                pending_label = f"[待整理→定向:{force_scenario}]"
            print(f"  [DRY-RUN] 将下载：{name}  ({size:,} bytes) {pending_label}")
            r.status = "pending"  # dry-run 不实际下载
            results.append(r)
            continue

        # 下载到 staging_cache（scenario 目录，基于初步分类）
        local_staging = staging_dir / inferred_scenario / name
        logger.info("下载：%s → %s", quark_path, local_staging)
        try:
            client.download_file(quark_path, local_staging)
            r.local_staging = local_staging
            r.quark_fingerprint = qfp

            # 待整理模式（非定向子目录）：下载后提取内容做二次分类（更精准）
            if from_pending and classifier and not force_scenario:
                preview = _extract_text_preview(local_staging)
                refined_scenario = classifier.classify(name, content_preview=preview)
                if refined_scenario != inferred_scenario:
                    logger.info(
                        "[分类修正] %s: %s → %s（内容二次判断）",
                        name, inferred_scenario, refined_scenario,
                    )
                    # 移动暂存文件到正确的 scenario 目录
                    correct_staging = staging_dir / refined_scenario / name
                    correct_staging.parent.mkdir(parents=True, exist_ok=True)
                    local_staging.rename(correct_staging)
                    r.local_staging = correct_staging
                    r.scenario = refined_scenario
                    inferred_scenario = refined_scenario

            logger.info("下载完成：%s（%.1f KB）",
                        name, r.local_staging.stat().st_size / 1024)
        except Exception as exc:
            logger.error("下载失败 %s: %s", name, exc)
            r.status = "error"
            r.error = f"下载失败: {exc}"

        results.append(r)

    return results


def ingest_and_clean(
    results: list[QuarkSyncResult],
    *,
    client: Optional[AListClient] = None,
    clean_after_ingest: bool = True,
    move_after_ingest: bool = True,
) -> list[dict]:
    """对已下载文件执行入库，成功后可选清理暂存原文件；
    待整理文件入库后自动移动到正式分类目录。

    Args:
        results: sync_folder_cloud 返回的扫描结果列表。
        client: AListClient 实例（用于移动网盘文件，可为 None）。
        clean_after_ingest: True 表示入库成功后立即删除本地暂存文件。
        move_after_ingest: True 表示待整理文件入库成功后移动到正式目录。

    Returns:
        ingest 结果列表（格式与 KnowledgeBase.ingest 返回值一致）。
    """
    to_ingest = [r for r in results if r.local_staging and r.local_staging.exists()]
    if not to_ingest:
        return []

    kb = KnowledgeBase()
    ingest_results: list[dict] = []

    try:
        for r in to_ingest:
            assert r.local_staging is not None
            qfp = r.quark_fingerprint
            try:
                res = kb.ingest(
                    r.local_staging,
                    r.scenario,
                    quark_path=r.quark_path,
                    quark_fingerprint=qfp,
                )
                r.status = res.get("status", "ingested")
                r.chunks = res.get("chunks", 0)

                # 补充自动分类信息到结果字典
                if r.auto_classified:
                    res["auto_classified"] = True
                    res["classified_to"] = r.scenario
                    res["classified_from_dir"] = r.classified_from

                ingest_results.append(res)

                # ── 关键：入库成功后立即删除本地暂存原文件 ────────────────
                if clean_after_ingest and r.status == "ingested":
                    try:
                        r.local_staging.unlink()
                        r.cleaned = True
                        logger.info(
                            "[清理] 已删除本地暂存文件：%s（%.1f KB 释放）",
                            r.local_staging.name,
                            res.get("chunks", 0),
                        )
                    except Exception as del_exc:
                        logger.warning("清理暂存文件失败：%s - %s",
                                       r.local_staging, del_exc)

                # ── 待整理文件：入库成功后移动到正式目录 ──────────────────
                if (
                    move_after_ingest
                    and r.auto_classified
                    and r.status == "ingested"
                    and client is not None
                    and r.classified_from
                ):
                    target_folder_name = SCENARIO_FOLDER.get(r.scenario, "通用规范")
                    dst_dir = f"{QUARK_BASE_PATH}/{target_folder_name}"
                    logger.info(
                        "[移动] %s: %s → %s",
                        r.file_name, r.classified_from, dst_dir,
                    )
                    move_ok = client.move_file(
                        src_dir=r.classified_from,
                        dst_dir=dst_dir,
                        file_names=[r.file_name],
                    )
                    if move_ok:
                        logger.info("[移动] 完成：%s → %s", r.file_name, dst_dir)
                    else:
                        logger.warning("[移动] 失败：%s（入库已完成，网盘文件未移动）", r.file_name)

            except Exception as exc:
                logger.error("入库失败：%s - %s", r.file_name, exc)
                r.status = "error"
                r.error = str(exc)
                ingest_results.append({
                    "status": "error",
                    "file": r.quark_path,
                    "scenario": r.scenario,
                    "chunks": 0,
                    "error": str(exc),
                    "quark_path": r.quark_path,
                })
    finally:
        kb.close()

    return ingest_results


def _clean_empty_staging_dirs(staging_root: Path) -> None:
    """递归删除 staging_cache 中的空目录（文件已清理后的残留）。"""
    if not staging_root.exists():
        return
    for d in sorted(staging_root.rglob("*"), reverse=True):
        if d.is_dir():
            try:
                d.rmdir()  # 仅在目录为空时成功
            except OSError:
                pass  # 非空，跳过


# ──────────────────────────────────────────────────────────────
# 汇报卡片
# ──────────────────────────────────────────────────────────────

def _print_card(
    scenario: str,
    results: list[dict],
    elapsed: float,
    cleaned_count: int = 0,
) -> None:
    """打印标准入库汇报卡片（含云端清理统计与自动分类标注）。"""
    added   = [r for r in results if r.get("status") == "ingested"]
    skipped = [r for r in results if r.get("status") in ("skipped", "empty")]
    failed  = [r for r in results if r.get("status") == "error"]

    added_count   = len(added)
    skipped_count = len(skipped)
    failed_count  = len(failed)
    chunks_count  = sum(r.get("chunks", 0) for r in added)
    auto_count    = sum(1 for r in added if r.get("auto_classified"))

    label = SCENARIO_LABELS.get(scenario, scenario)

    print()
    print("📊【知识库入库完成汇报】")
    print(f"- 专业场景：{label}")
    print(
        f"- 变动统计：新增/更新 {added_count} 个"
        f" | 跳过 {skipped_count} 个"
        f" | 失败 {failed_count} 个"
    )
    if auto_count > 0:
        print(f"- 自动归档：从\u201c待整理\u201d智能分类并入库 {auto_count} 个文件")
    print(f"- 切片统计：新增 {chunks_count} 个语义切片")
    if cleaned_count > 0:
        print(f"- 本地清理：已自动删除 {cleaned_count} 个暂存原文件（NVMe 零死重）")
    print("- 明细清单：")
    for r in results:
        status = r.get("status", "")
        display = r.get("quark_path") or r.get("file", "")
        file_name = Path(display).name
        chunks = r.get("chunks", 0)
        if status == "ingested":
            if r.get("auto_classified"):
                sc_label = SCENARIO_LABELS.get(r.get("classified_to", ""), r.get("classified_to", ""))
                print(f"  ✓ 《{file_name}》 [待整理 ➔ 自动分类至: {sc_label}({r.get('classified_to', '')})] (生成 {chunks} 个切片)")
            else:
                print(f"  ✓ 《{file_name}》 (生成 {chunks} 个切片)")
        elif status in ("skipped", "empty"):
            print(f"  ○ 《{file_name}》 (未变化，跳过)")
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


def _print_skip_card(scenario: str, skipped_results: list[QuarkSyncResult]) -> None:
    """所有文件均无变化时，打印简洁跳过卡片。"""
    label = SCENARIO_LABELS.get(scenario, scenario)
    print(f"  ○ [{label}] 共 {len(skipped_results)} 个文件无变化，跳过。")


# ──────────────────────────────────────────────────────────────
# CLI 入口
# ──────────────────────────────────────────────────────────────

def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="夸克网盘 → 本地知识库同步工具（三大知识库：青田交建/通用规范/个人专属）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--alist-url",
        default=os.getenv("ALIST_URL", "http://127.0.0.1:5244"),
        help="AList 服务地址（默认 http://127.0.0.1:5244）",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="AList 访问令牌（优先级：--token > ALIST_TOKEN 环境变量 > .env）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="仅列出将要下载的文件，不实际下载也不触发入库",
    )
    parser.add_argument(
        "--no-ingest",
        action="store_true",
        help="下载后不自动触发入库",
    )
    parser.add_argument(
        "--no-clean-after-ingest",
        action="store_true",
        help="入库成功后【不】删除本地暂存文件（调试用，默认会自动清理）",
    )
    parser.add_argument(
        "--no-move-after-ingest",
        action="store_true",
        help="待整理文件入库成功后【不】自动移动到正式目录（调试用）",
    )
    parser.add_argument(
        "--staging-dir",
        default=None,
        help="本地临时暂存目录（默认 data/staging_cache/）",
    )
    args = parser.parse_args(argv)

    clean_after_ingest = not args.no_clean_after_ingest
    move_after_ingest = not args.no_move_after_ingest

    # 解析 Token
    token: str = (
        args.token
        or os.getenv("ALIST_TOKEN", "")
    )
    if not token:
        print(
            "错误：未找到 AList Token。\n"
            "请在 .env 中设置 ALIST_TOKEN=xxx，或通过 --token 参数传入。",
            file=sys.stderr,
        )
        sys.exit(1)

    # staging_cache 目录
    settings = get_settings()
    staging_root = Path(
        args.staging_dir
        or os.getenv("STAGING_CACHE_DIR", str(PROJECT_ROOT / "data" / "staging_cache"))
    )
    staging_root.mkdir(parents=True, exist_ok=True)

    client = AListClient(base_url=args.alist_url, token=token)

    # 检查连通性
    if not client.ping():
        print(
            f"警告：AList 服务 {args.alist_url} 不可达，请确认服务已启动。",
            file=sys.stderr,
        )
        sys.exit(1)

    logger.info("AList 连通性检查通过：%s", args.alist_url)
    logger.info("云端精简模式：入库后%s清理本地暂存",
                "自动" if clean_after_ingest else "【不】")
    logger.info("待整理归档模式：入库后%s移动到正式目录",
                "自动" if move_after_ingest else "【不】")

    # 初始化智能分类器
    classifier = AutoClassifier()

    # 打开 manifest 用于网盘指纹比对（只读扫描阶段）
    manifest = Manifest()

    # 逐文件夹扫描 + 下载
    all_scan_results: list[QuarkSyncResult] = []

    # ── 1. 扫描三大新知识库目录 ─────────────────────────────────────
    print(f"\n扫描三大知识库目录：{QUARK_BASE_PATH}")
    for folder_name, scenario in FOLDER_MAP.items():
        remote_path = f"{QUARK_BASE_PATH}/{folder_name}"
        staging_dir = staging_root / scenario

        logger.info("扫描 [%s] %s", scenario, remote_path)
        try:
            scan_results = sync_folder_cloud(
                client=client,
                manifest=manifest,
                remote_folder=remote_path,
                scenario=scenario,
                staging_dir=staging_dir,
                dry_run=args.dry_run,
            )
            all_scan_results.extend(scan_results)

            skipped = [r for r in scan_results if r.status == "skipped"]
            to_dl = [r for r in scan_results if r.local_staging is not None]
            if skipped:
                logger.info("[%s] %d 个文件无变化，跳过下载", scenario, len(skipped))
            if to_dl:
                logger.info("[%s] %d 个文件已下载到暂存目录", scenario, len(to_dl))
        except Exception as exc:
            logger.warning("[%s] 目录扫描跳过（可能不存在）：%s", scenario, exc)

    # ── 2. 兼容旧目录（若存在则自动映射入库） ───────────────────────
    for folder_name, mapped_scenario in LEGACY_FOLDER_MAP.items():
        remote_path = f"{QUARK_BASE_PATH}/{folder_name}"
        staging_dir = staging_root / mapped_scenario

        logger.info("扫描 [旧目录兼容] %s → %s", folder_name, mapped_scenario)
        try:
            scan_results = sync_folder_cloud(
                client=client,
                manifest=manifest,
                remote_folder=remote_path,
                scenario=mapped_scenario,
                staging_dir=staging_dir,
                dry_run=args.dry_run,
            )
            all_scan_results.extend(scan_results)

            new_items = [r for r in scan_results if r.local_staging is not None]
            if new_items:
                logger.info(
                    "[旧目录兼容] %s：%d 个文件将入库至 %s",
                    folder_name, len(new_items), mapped_scenario,
                )
        except Exception as exc:
            # 旧目录不存在时静默跳过
            logger.debug("[旧目录兼容] 跳过不存在的旧目录 %s：%s", folder_name, exc)

    # ── 3. 扫描"待整理"目录（智能分类 + 双级定向） ───────────────────
    pending_staging_dir = staging_root / "_pending"
    logger.info("扫描 [待整理] %s（支持双级扫描）", QUARK_PENDING_DIR)
    try:
        pending_results = sync_folder_cloud(
            client=client,
            manifest=manifest,
            remote_folder=QUARK_PENDING_DIR,
            scenario="standards",          # 默认值，会被 classifier 覆盖
            staging_dir=pending_staging_dir,
            dry_run=args.dry_run,
            from_pending=True,
            classifier=classifier,
        )
        all_scan_results.extend(pending_results)
        pending_dl = [r for r in pending_results if r.local_staging is not None]
        if pending_dl:
            logger.info("[待整理] %d 个文件已下载，将自动分类入库", len(pending_dl))
    except Exception as exc:
        # 目录不存在时静默忽略（用户可能没有"待整理"目录）
        logger.info("[待整理] 目录扫描跳过（可能不存在）：%s", exc)

    manifest.close()

    # dry-run 退出
    total_pending = [r for r in all_scan_results if r.local_staging is not None]
    if args.dry_run:
        total_would_dl = [r for r in all_scan_results if r.status not in ("skipped", "error")]
        print(f"\n[DRY-RUN] 共 {len(total_would_dl)} 个文件将被下载，退出。")
        return

    if not total_pending:
        total_skip = [r for r in all_scan_results if r.status == "skipped"]
        print(f"\n✓ 所有文件均为最新（共 {len(total_skip)} 个），无需更新。")
        return

    if args.no_ingest:
        print(f"\n✓ 已下载 {len(total_pending)} 个文件到暂存目录，跳过入库（--no-ingest）。")
        return

    # ── 按 scenario 分组入库 ──────────────────────────────────────────
    by_scenario: dict[str, list[QuarkSyncResult]] = defaultdict(list)
    for r in all_scan_results:
        by_scenario[r.scenario].append(r)

    total_cleaned = 0
    t0 = time.time()

    for scenario, s_results in by_scenario.items():
        s_to_ingest = [r for r in s_results if r.local_staging and r.local_staging.exists()]
        if not s_to_ingest:
            continue

        logger.info("入库 [%s]：%d 个文件", scenario, len(s_to_ingest))
        s_t0 = time.time()
        ingest_results = ingest_and_clean(
            s_to_ingest,
            client=client,
            clean_after_ingest=clean_after_ingest,
            move_after_ingest=move_after_ingest,
        )
        s_elapsed = time.time() - s_t0

        # 统计本次清理数
        cleaned = sum(1 for r in s_to_ingest if r.cleaned)
        total_cleaned += cleaned

        # 合并跳过项到汇报（网盘比对已跳过的文件）
        all_results_for_card = [
            {
                "status": "skipped",
                "file": r.quark_path,
                "quark_path": r.quark_path,
                "scenario": scenario,
                "chunks": 0,
            }
            for r in s_results if r.status == "skipped"
        ] + ingest_results

        _print_card(scenario, all_results_for_card, s_elapsed, cleaned_count=cleaned)

    total_elapsed = time.time() - t0
    logger.info("全部同步完成，耗时 %.1fs，清理暂存文件 %d 个", total_elapsed, total_cleaned)

    # 清理空目录
    _clean_empty_staging_dirs(staging_root)


if __name__ == "__main__":
    main()
