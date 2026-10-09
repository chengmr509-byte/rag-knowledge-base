"""RAG 知识中台 - 表格行级语义化处理器。

把 CSV/Excel 表格按行转换为带结构信息的 Document，保留表头、sheet 名、行号和
键值对，防止普通文本切分破坏行列关系。每行是一个独立 Document，禁止二次字符切分。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pandas as pd

TABLE_SUFFIXES = {".csv", ".xlsx", ".xls"}


def is_table_file(path: Path) -> bool:
    """判断文件是否为表格型资料。"""
    return path.suffix.lower() in TABLE_SUFFIXES


def load_table_file(path: Path) -> list[dict[str, Any]]:
    """将 CSV/Excel 表格按行转换为 Document-like 字典列表。

    返回格式：每个元素是 {"page_content": str, "metadata": dict}
    CSV 按整表读取；Excel 逐 sheet 读取。每行生成一个条目，包含：
    - 表格文件名、工作表名、表头列表、行号
    - 单元格键值对（列名: 值）
    """
    suffix = path.suffix.lower()
    if suffix == ".csv":
        frames = [("csv", pd.read_csv(path, encoding="utf-8-sig"))]
    elif suffix == ".xlsx":
        frames = list(
            pd.read_excel(path, sheet_name=None, engine="openpyxl").items()
        )
    elif suffix == ".xls":
        frames = list(pd.read_excel(path, sheet_name=None).items())
    else:
        raise ValueError(f"不支持的表格文件类型：{path}")

    documents: list[dict[str, Any]] = []
    for sheet_name, frame in frames:
        normalized = _normalize_frame(frame)
        headers = [str(col) for col in normalized.columns]
        table_id = f"{path.stem}:{sheet_name}"

        for row_number, row in enumerate(
            normalized.to_dict(orient="records"), start=1
        ):
            cells = {str(k): _cell_text(v) for k, v in row.items()}
            if not any(cells.values()):
                continue  # 空行跳过

            cell_lines = [
                f"- {key}：{value}" for key, value in cells.items() if value
            ]
            content = "\n".join(
                [
                    f"表格文件：{path.name}",
                    f"工作表：{sheet_name}",
                    f"表头：{' / '.join(headers)}",
                    f"行号：{row_number}",
                    "单元格：",
                    *cell_lines,
                ]
            )
            documents.append(
                {
                    "page_content": content,
                    "metadata": {
                        "content_type": "table_row",
                        "table_id": table_id,
                        "sheet_name": str(sheet_name),
                        "row_number": row_number,
                        "row_count": len(normalized),
                        "column_count": len(headers),
                        "table_headers": " | ".join(headers),
                        "source": str(path),
                        "file_name": path.name,
                        "file_type": path.suffix.lower(),
                    },
                }
            )
    return documents


def _normalize_frame(frame: pd.DataFrame) -> pd.DataFrame:
    """清理空行空列，把缺失表头补成稳定列名（列1, 列2, ...）。"""
    data = frame.dropna(how="all").dropna(axis=1, how="all").fillna("")
    columns: list[str] = []
    for idx, col in enumerate(data.columns, start=1):
        name = str(col).strip()
        if not name or name.lower().startswith("unnamed:"):
            name = f"列{idx}"
        columns.append(name)
    data = data.copy()
    data.columns = columns
    return data


def _cell_text(value: object) -> str:
    """单元格值转检索友好短文本。整数浮点数去掉多余 .0。"""
    text = str(value).strip()
    if text.endswith(".0") and text[:-2].isdigit():
        return text[:-2]
    return text
