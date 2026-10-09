#!/usr/bin/env python3
"""国家法律法规与司法解释本地化入库工具 (8大标准法定分类)。

本地化原子流程：
  1. 下载/获取法规 markdown
  2. 步骤一：存入本地 data/raw_docs/通用规范/02_法律法规与司法解释/ 对应分类目录下（严禁删除本地原文件）
  3. 步骤二：存入后入库到物理表 kb_standards_law.lance，并更新 manifest.db
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

PROJECT_ROOT = Path(__file__).parent
sys.path.insert(0, str(PROJECT_ROOT))

from dotenv import load_dotenv
load_dotenv(PROJECT_ROOT / ".env")

from core.config import get_logger
from core.knowledge_base import KnowledgeBase

logger = get_logger("import_laws")

LOCAL_LAW_BASE_DIR = PROJECT_ROOT / "data" / "raw_docs" / "通用规范" / "02_法律法规与司法解释"
LAW_SCENARIO = "standards_law"
GITHUB_REPO_URL = "https://github.com/LawRefBook/Laws.git"
DEFAULT_PROXY = "http://172.17.0.1:7890"
DEFAULT_STAGING_DIR = PROJECT_ROOT / "staging_cache" / "laws_repo"

# 8 大法定标准分类（严格唯一编号与本地子目录）
CATEGORY_CONFIG: dict[str, dict[str, Any]] = {
    "01_宪法与宪法相关法": {
        "remote_dirs": ["宪法", "宪法相关法"],
        "sub_dir": "01_宪法与宪法相关法",
    },
    "02_民法与民商法典": {
        "remote_dirs": ["民法典", "民法商法"],
        "sub_dir": "02_民法与民商法典",
    },
    "03_行政法与行政法规": {
        "remote_dirs": ["行政法", "行政法规"],
        "sub_dir": "03_行政法与行政法规",
    },
    "04_经济与财税合规法": {
        "remote_dirs": ["经济法"],
        "sub_dir": "04_经济与财税合规法",
    },
    "05_社会与劳动保障法": {
        "remote_dirs": ["社会法"],
        "sub_dir": "05_社会与劳动保障法",
    },
    "06_刑法与刑事修正案": {
        "remote_dirs": ["刑法"],
        "sub_dir": "06_刑法与刑事修正案",
    },
    "07_诉讼与非诉程序法": {
        "remote_dirs": ["诉讼与非诉讼程序法"],
        "sub_dir": "07_诉讼与非诉程序法",
    },
    "08_司法解释与判例要旨": {
        "remote_dirs": ["司法解释"],
        "sub_dir": "08_司法解释与判例要旨",
    },
}

@dataclass
class LawItem:
    category: str
    file_name: str
    target_local_dir: Path
    local_source_path: Path

def prepare_repo(staging_dir: Path, proxy: str = DEFAULT_PROXY) -> bool:
    if staging_dir.exists() and any(staging_dir.iterdir()):
        logger.info("[仓库] 本地已存在 Laws 仓库，直接使用")
        return True
    staging_dir.parent.mkdir(parents=True, exist_ok=True)
    logger.info("[仓库] 正在通过代理浅克隆 Laws 仓库...")
    env = os.environ.copy()
    env["http_proxy"] = proxy
    env["https_proxy"] = proxy
    cmd = ["git", "clone", "--depth", "1", "--branch", "master", GITHUB_REPO_URL, str(staging_dir)]
    res = subprocess.run(cmd, env=env, capture_output=True, text=True)
    if res.returncode != 0:
        logger.error("[仓库] 克隆失败：%s", res.stderr)
        return False
    logger.info("[仓库] 克隆成功！")
    return True

def run_import(
    limit: Optional[int] = None,
    category_filter: str = "all",
    staging_dir: Optional[Path] = None,
    base_dest_dir: Optional[Path] = None,
    db_dir: Optional[str] = None,
    manifest_db: Optional[str] = None,
) -> dict[str, int]:
    kb = KnowledgeBase(db_dir=db_dir, manifest_db=manifest_db)
    stg_dir = staging_dir or DEFAULT_STAGING_DIR
    dest_base = base_dest_dir or LOCAL_LAW_BASE_DIR

    # 收集待导入文件
    categories = [category_filter] if category_filter != "all" else list(CATEGORY_CONFIG.keys())
    total_processed = 0
    total_ingested = 0
    total_skipped = 0
    total_failed = 0

    print("=" * 64)
    print(" 📜 开始执行全量法律法规本地化标准导入 (8大标准分类)")
    print(f" 本地存储根目录: {dest_base}")
    print(f" 目标物理知识库: 通用规范/kb_{LAW_SCENARIO}.lance")
    print("=" * 64)

    # 检查或准备仓库
    if not (stg_dir.exists() and any(stg_dir.iterdir())):
        if not prepare_repo(stg_dir):
            print("克隆仓库失败，请检查网络代理。")
            kb.close()
            return {
                "total": 0, "ingested": 0, "skipped": 0, "failed": 0
            }

    for cat in categories:
        conf = CATEGORY_CONFIG.get(cat)
        if not conf:
            continue
        sub_dir = conf["sub_dir"]
        remote_dirs = conf["remote_dirs"]

        # 本地持久化保存目标子目录
        target_local_dir = dest_base / sub_dir
        target_local_dir.mkdir(parents=True, exist_ok=True)

        # 扫描该分类对应的克隆文件夹
        cat_files: list[Path] = []
        for rd in remote_dirs:
            rd_path = stg_dir / rd
            if rd_path.exists():
                for p in rd_path.rglob("*.md"):
                    if not p.name.startswith("."):
                        cat_files.append(p)

        logger.info("[分类] %s: 扫描到 %d 部法规文件", cat, len(cat_files))
        if limit:
            cat_files = cat_files[:limit]

        for file_path in cat_files:
            total_processed += 1
            final_local_file = target_local_dir / file_path.name
            
            # 1. 保存到本地 raw_docs 对应子目录（严禁删除本地原文件）
            try:
                if not final_local_file.exists() or final_local_file.stat().st_size != file_path.stat().st_size:
                    shutil.copy2(file_path, final_local_file)
                    logger.debug("[本地保存] %s ➔ %s", file_path.name, final_local_file)
            except Exception as e:
                logger.warning("[保存本地失败跳过] %s: %s", file_path.name, e)
                total_failed += 1
                continue

            # 2. 入库物理表 kb_standards_law，manifest 记录本地绝对路径
            try:
                res = kb.ingest(
                    final_local_file,
                    scenario=LAW_SCENARIO,
                    group="通用规范",
                )
                status = res.get("status", "")
                chunks = res.get("chunks", 0)
                if status == "ingested":
                    total_ingested += 1
                    logger.info("  ✓ [%s] 《%s》 成功入库 (%d chunks)", cat, file_path.name, chunks)
                else:
                    total_skipped += 1
                    logger.info("  ○ [%s] 《%s》 已入库无变化，跳过", cat, file_path.name)
            except Exception as e:
                logger.error("  ✗ [%s] 《%s》 入库失败: %s", cat, file_path.name, e)
                total_failed += 1

    # 清理临时克隆仓库（若存在）
    if staging_dir is None and stg_dir.exists():
        shutil.rmtree(stg_dir, ignore_errors=True)
        logger.info("[清理] 已清理临时下载缓存")

    kb.close()

    print("\n" + "─" * 64)
    print(" 📊 导入最终完成汇报")
    print(f" - 处理总数：{total_processed}")
    print(f" - 新增入库：{total_ingested}")
    print(f" - 跳过（已存在）：{total_skipped}")
    print(f" - 失败数：{total_failed}")
    print(f" - 本地持久化目录: {dest_base}")
    print(" - 物理向量库: 通用规范/kb_standards_law.lance (两级物理隔离)")
    print("─" * 64)

    return {
        "total": total_processed,
        "ingested": total_ingested,
        "skipped": total_skipped,
        "failed": total_failed,
    }

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--category", default="all")
    args = parser.parse_args()
    run_import(limit=args.limit, category_filter=args.category)
