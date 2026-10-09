"""RAG 知识中台 - 文档加载器。

支持 PDF (PyMuPDF), Word (python-docx), PPT (python-pptx),
表格 (pandas/openpyxl), 纯文本 / Markdown。

返回统一格式：list[{"page_content": str, "metadata": dict}]
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol

from core.config import get_logger
from core.table_processor import is_table_file, load_table_file

logger = get_logger(__name__)

# --------------------------------------------------------------------------- #
# 协议定义                                                                    #
# --------------------------------------------------------------------------- #

DocDict = dict[str, Any]  # {"page_content": str, "metadata": dict}


class LoaderProtocol(Protocol):
    def load(self) -> list[DocDict]:
        ...


LoaderFactory = Callable[[Path], LoaderProtocol]


# --------------------------------------------------------------------------- #
# 具体 Loader 实现                                                             #
# --------------------------------------------------------------------------- #


class TextLoader:
    """加载纯文本 / Markdown 文件（UTF-8）。"""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> list[DocDict]:
        text = self.path.read_text(encoding="utf-8", errors="replace").strip()
        if not text:
            return []
        return [
            {
                "page_content": text,
                "metadata": {
                    "source": str(self.path),
                    "file_name": self.path.name,
                    "file_type": self.path.suffix.lower(),
                },
            }
        ]


class PyMuPdfLoader:
    """按页提取 PDF 文本层（依赖 PyMuPDF / fitz）。"""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> list[DocDict]:
        try:
            import fitz  # type: ignore
        except ImportError as exc:
            raise ImportError("请安装 pymupdf: pip install pymupdf") from exc

        docs: list[DocDict] = []
        with fitz.open(str(self.path)) as pdf:
            for page_idx, page in enumerate(pdf):
                text = page.get_text("text").strip()
                if text:
                    docs.append(
                        {
                            "page_content": text,
                            "metadata": {
                                "source": str(self.path),
                                "file_name": self.path.name,
                                "file_type": ".pdf",
                                "page": page_idx,
                            },
                        }
                    )
        return docs


class PythonDocxLoader:
    """读取 DOCX 正文段落和内嵌表格文本。"""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> list[DocDict]:
        if self.path.suffix.lower() != ".docx":
            raise RuntimeError(
                f"{self.path.suffix} 需要先转为 .docx 后入库。"
            )
        try:
            from docx import Document as DocxDocument  # type: ignore
        except ImportError as exc:
            raise ImportError("请安装 python-docx: pip install python-docx") from exc

        docx = DocxDocument(str(self.path))
        lines: list[str] = [
            para.text.strip()
            for para in docx.paragraphs
            if para.text.strip()
        ]
        for table in docx.tables:
            for row in table.rows:
                cells = [c.text.strip() for c in row.cells if c.text.strip()]
                if cells:
                    lines.append(" | ".join(cells))

        content = "\n".join(lines).strip()
        if not content:
            return []
        return [
            {
                "page_content": content,
                "metadata": {
                    "source": str(self.path),
                    "file_name": self.path.name,
                    "file_type": ".docx",
                },
            }
        ]


class PythonPptxLoader:
    """按幻灯片提取 PPTX 文本框和表格文本。"""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> list[DocDict]:
        if self.path.suffix.lower() != ".pptx":
            raise RuntimeError(
                f"{self.path.suffix} 需要先转为 .pptx 后入库。"
            )
        try:
            from pptx import Presentation  # type: ignore
        except ImportError as exc:
            raise ImportError("请安装 python-pptx: pip install python-pptx") from exc

        prs = Presentation(str(self.path))
        docs: list[DocDict] = []
        for slide_idx, slide in enumerate(prs.slides):
            lines: list[str] = []
            for shape in slide.shapes:
                if getattr(shape, "has_table", False):
                    for row in shape.table.rows:
                        cells = [
                            c.text.strip() for c in row.cells if c.text.strip()
                        ]
                        if cells:
                            lines.append(" | ".join(cells))
                text = getattr(shape, "text", "").strip()
                if text:
                    lines.append(text)
            # 去重（保序）
            content = "\n".join(dict.fromkeys(lines)).strip()
            if content:
                docs.append(
                    {
                        "page_content": content,
                        "metadata": {
                            "source": str(self.path),
                            "file_name": self.path.name,
                            "file_type": ".pptx",
                            "page": slide_idx,
                        },
                    }
                )
        return docs


class TableLoader:
    """把 CSV/Excel 包装成统一 Loader 协议（委托 table_processor）。"""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> list[DocDict]:
        return load_table_file(self.path)


# --------------------------------------------------------------------------- #
# 注册表                                                                       #
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class LoaderSpec:
    suffixes: tuple[str, ...]
    factory: LoaderFactory
    description: str


LOADER_SPECS: tuple[LoaderSpec, ...] = (
    LoaderSpec(
        suffixes=(".txt", ".md"),
        factory=lambda p: TextLoader(p),
        description="UTF-8 纯文本 / Markdown",
    ),
    LoaderSpec(
        suffixes=(".pdf",),
        factory=lambda p: PyMuPdfLoader(p),
        description="PDF 文本层（PyMuPDF）",
    ),
    LoaderSpec(
        suffixes=(".docx", ".doc"),
        factory=lambda p: PythonDocxLoader(p),
        description="Word 文档（python-docx）",
    ),
    LoaderSpec(
        suffixes=(".ppt", ".pptx"),
        factory=lambda p: PythonPptxLoader(p),
        description="PowerPoint（python-pptx）",
    ),
    LoaderSpec(
        suffixes=(".csv", ".xlsx", ".xls"),
        factory=lambda p: TableLoader(p),
        description="CSV/Excel 表格（行级语义化）",
    ),
)

LOADER_REGISTRY: dict[str, LoaderSpec] = {
    suffix: spec
    for spec in LOADER_SPECS
    for suffix in spec.suffixes
}

SUPPORTED_SUFFIXES = tuple(sorted(LOADER_REGISTRY))


def load_file(path: Path) -> list[DocDict]:
    """将受支持文件加载为 DocDict 列表。不支持的格式抛 ValueError。"""
    spec = LOADER_REGISTRY.get(path.suffix.lower())
    if spec is None:
        raise ValueError(f"不支持的文档类型：{path.suffix}（{path}）")
    logger.debug("加载文件 [%s]: %s", spec.description, path.name)
    loader = spec.factory(path)
    return loader.load()
