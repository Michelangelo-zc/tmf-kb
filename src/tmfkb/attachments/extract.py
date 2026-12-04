"""附件正文提取：把 PDF / Word / Excel 变成可检索的文本与表格。

**按文件头判断类型，不信扩展名。** 政府站点上挂着 `.docx` 其实是 Word 97
二进制、`.doc` 其实是 HTML 的情况都实测见过；按扩展名分派会在这种地方
静默给出空文本。所以先看前 8 个字节：

    %PDF        → PDF
    PK\\x03\\x04  → zip 容器，里面可能是 docx 或 xlsx
    \\xd0\\xcf...  → OLE 复合文档，可能是 doc / xls / wps

老式 .doc 没有纯 Python 的可靠解析器，交给外部转换器：
LibreOffice（跨平台）或 macOS 自带的 textutil。两者都不可用时明确标成
「未提取」，绝不用乱码文本冒充正文。

产出的 `Extracted` 同时保留三样东西：
  · tables  结构化表格（Excel、Word 表格、PDF 表格），供废止清单等规则使用
  · text    纯文本兜底（PDF 列表、HTML 正文）
  · warnings 提取过程中的不确定项，会一路带到 Markdown 的「抽取说明」
"""

from __future__ import annotations

import io
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from ..errors import TmfkbError

#: 文件头
MAGIC_PDF = b"%PDF"
MAGIC_ZIP = b"PK\x03\x04"
MAGIC_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
MAGIC_RTF = b"{\\rtf"

#: 提取方式。写进 Markdown，回答「这段字是怎么来的」。
METHOD_PDF = "pdf"
METHOD_PDF_TEXT = "pdf-text"
METHOD_DOCX = "docx"
METHOD_XLSX = "xlsx"
METHOD_XLS = "xls"
METHOD_DOC = "doc"
METHOD_RTF = "rtf"
METHOD_HTML = "html"
METHOD_TEXT = "text"
METHOD_NONE = "none"

#: 少于这么多字，判定「没提到文字」，最常见的原因是扫描件
MIN_TEXT_CHARS = 20

#: PDF 只对前这么多页做表格还原。车型参数目录动辄上百页、几百张表，
#: 全量还原会把一次抓取拖成几十分钟；后面的页仍提取纯文本，内容不丢。
PDF_TABLE_PAGE_LIMIT = 30

#: 超过这么多页的 PDF 直接走 pypdf 文本提取，不碰 pdfplumber。
#: pdfplumber 在几百页的统计制度/指引上会卡住几十分钟，文本照样要得到。
PDF_PLUMBER_PAGE_LIMIT = 40

_WHITESPACE = re.compile(r"\s+")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_HYPERLINK = re.compile(r'HYPERLINK\s+"[^"]*"(?:\s*\\?[a-zA-Z]\s*"[^"]*")*')


@dataclass(frozen=True)
class Table:
    """一张表。cells 已去换行、去首尾空白；整行空白的行已删掉。"""

    rows: tuple[tuple[str, ...], ...]
    name: str = ""

    @property
    def height(self) -> int:
        return len(self.rows)

    @property
    def width(self) -> int:
        return max((len(row) for row in self.rows), default=0)


@dataclass(frozen=True)
class Extracted:
    """一份附件提取出来的全部内容。"""

    kind: str  # table / text / empty
    method: str
    text: str = ""
    tables: tuple[Table, ...] = ()
    pages: int = 0
    warnings: tuple[str, ...] = ()

    @property
    def extracted(self) -> bool:
        return bool(self.text.strip() or self.tables)

    @property
    def chars(self) -> int:
        return len(self.text)

    @property
    def rows(self) -> int:
        return sum(table.height for table in self.tables)

    def summary(self) -> str:
        parts = [self.method]
        if self.pages:
            parts.append(f"{self.pages} 页")
        if self.tables:
            parts.append(f"{len(self.tables)} 表 / {self.rows} 行")
        if self.text:
            parts.append(f"{len(self.text)} 字")
        return " · ".join(parts)


# ── 入口 ─────────────────────────────────────────────────────


def sniff(data: bytes, *, filename: str = "") -> str:
    """看文件头判断真实类型。认不出时退回扩展名。"""
    if data.startswith(MAGIC_PDF):
        return "pdf"
    if data.startswith(MAGIC_ZIP):
        # 只有 zip 容器需要再细分：word/ 是 docx，xl/ 是 xlsx。
        # 目录名不一定在前 4 KB（首个条目可能先放压缩数据），放宽到 64 KB。
        head = data[:65536]
        if b"word/" in head:
            return "docx"
        if b"xl/" in head:
            return "xlsx"
        return "zip"
    if data.startswith(MAGIC_OLE):
        return "ole"
    if data.startswith(MAGIC_RTF):
        return "rtf"
    head = data[:512].lstrip().lower()
    if head.startswith(b"<!doctype html") or head.startswith(b"<html"):
        return "html"
    suffix = Path(filename).suffix.lower().lstrip(".")
    return suffix or "unknown"


def extract_bytes(
    data: bytes,
    *,
    filename: str = "",
    max_rows: int = 5000,
    doc_converter: str = "auto",
) -> Extracted:
    """按真实类型分派到具体解析器。永不抛异常——失败也返回带 warning 的结果。"""
    if not data:
        return Extracted(kind="empty", method=METHOD_NONE, warnings=("附件是空文件",))

    kind = sniff(data, filename=filename)
    try:
        if kind == "pdf":
            return _extract_pdf(data, max_rows=max_rows)
        if kind == "docx":
            return _extract_docx(data, max_rows=max_rows)
        if kind == "xlsx":
            return _extract_xlsx(data, max_rows=max_rows)
        if kind == "ole":
            return _extract_ole(
                data, filename=filename, max_rows=max_rows, converter=doc_converter
            )
        if kind == "rtf":
            return _extract_via_converter(
                data, suffix=".rtf", max_rows=max_rows, converter=doc_converter
            )
        if kind == "html":
            return _extract_html(data.decode("utf-8", errors="replace"), max_rows=max_rows)
        if kind == "zip":
            return Extracted(
                kind="empty",
                method=METHOD_NONE,
                warnings=("压缩包未展开（rar/zip 暂不支持自动解析）",),
            )
        return _extract_plain(data)
    except Exception as exc:  # noqa: BLE001 —— 单个附件解析失败不该中断整批
        return Extracted(
            kind="empty",
            method=METHOD_NONE,
            warnings=(f"解析失败：{type(exc).__name__}: {exc}",),
        )


# ── PDF ──────────────────────────────────────────────────────


def _extract_pdf(data: bytes, *, max_rows: int) -> Extracted:
    """小文档用 pdfplumber（能还原表格）；大文档用 pypdf 只提文本。

    实测几百页的 PDF 交给 pdfplumber 会卡住几十分钟，而这类「制度/指引」
    的核心是文字。宁可没有表格，也不能让一次抓取停在一份文件上。
    """
    warnings: list[str] = []
    pages = 0
    reader = None

    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(io.BytesIO(data))
        pages = len(reader.pages)
    except Exception as exc:  # noqa: BLE001 —— 坏 PDF 交给下面的 warning
        warnings.append(f"PDF 打不开：{type(exc).__name__}")

    if reader is not None and pages > PDF_PLUMBER_PAGE_LIMIT:
        text_parts = [page.extract_text() or "" for page in reader.pages]
        text = _join_text(text_parts)
        warnings.append(
            f"PDF 共 {pages} 页，页数较多：只提取文本，未还原表格"
        )
        if len(text.strip()) < MIN_TEXT_CHARS:
            warnings.append("PDF 没提取到文字，可能是扫描件；需 OCR 才能读")
            return Extracted(
                kind="empty", method=METHOD_PDF, pages=pages, warnings=tuple(warnings)
            )
        return Extracted(
            kind="text", method=METHOD_PDF_TEXT, text=text, pages=pages,
            warnings=tuple(warnings),
        )

    tables: list[Table] = []
    text_parts: list[str] = []

    try:
        import pdfplumber  # type: ignore
    except ImportError:  # pragma: no cover - 依赖缺失时才走到
        pdfplumber = None

    if pdfplumber is not None:
        with pdfplumber.open(io.BytesIO(data)) as pdf:
            pages = len(pdf.pages)
            for page_index, page in enumerate(pdf.pages):
                if page_index < PDF_TABLE_PAGE_LIMIT:
                    for raw in page.extract_tables() or []:
                        table = _table_from_rows(raw, max_rows=max_rows, warnings=warnings)
                        if table is not None:
                            tables.append(table)
                text_parts.append(page.extract_text() or "")
            if pages > PDF_TABLE_PAGE_LIMIT and tables:
                warnings.append(
                    f"PDF 共 {pages} 页，只对前 {PDF_TABLE_PAGE_LIMIT} 页做了表格还原"
                )
    elif reader is not None:
        text_parts = [page.extract_text() or "" for page in reader.pages]
        warnings.append("未安装 pdfplumber，PDF 只提取了文本，没有表格")
    else:
        return Extracted(
            kind="empty", method=METHOD_PDF, pages=pages, warnings=tuple(warnings)
        )

    text = _join_text(text_parts)
    if len(text.strip()) < MIN_TEXT_CHARS and not tables:
        warnings.append("PDF 没提取到文字，可能是扫描件；需 OCR 才能读")
        return Extracted(
            kind="empty", method=METHOD_PDF, pages=pages, warnings=tuple(warnings)
        )

    kind = "table" if tables else "text"
    return Extracted(
        kind=kind,
        method=METHOD_PDF,
        text=text,
        tables=tuple(tables),
        pages=pages,
        warnings=tuple(warnings),
    )


# ── Word / Excel ─────────────────────────────────────────────


def _extract_docx(data: bytes, *, max_rows: int) -> Extracted:
    import docx  # type: ignore

    try:
        document = docx.Document(io.BytesIO(data))
    except Exception:  # noqa: BLE001 —— 部分政府 docx 缺 customUI 等部件，python-docx 会拒绝
        return _extract_docx_xml(data, max_rows=max_rows)

    tables: list[Table] = []
    warnings: list[str] = []
    for index, raw in enumerate(document.tables, start=1):
        rows = [[_cell(cell.text) for cell in row.cells] for row in raw.rows]
        table = _table_from_rows(rows, max_rows=max_rows, warnings=warnings)
        if table is not None:
            tables.append(Table(rows=table.rows, name=f"表 {index}"))

    paragraphs = [_clean(par.text) for par in document.paragraphs]
    text = "\n".join(p for p in paragraphs if p)
    if not text.strip() and tables:
        # Word 里正文全在表格中：把表格拍平，保证 text 兜底不为空
        text = "\n".join("\t".join(row) for table in tables for row in table.rows)

    kind = "table" if tables else ("text" if text.strip() else "empty")
    return Extracted(
        kind=kind,
        method=METHOD_DOCX,
        text=text,
        tables=tuple(tables),
        warnings=tuple(warnings),
    )


def _extract_docx_xml(data: bytes, *, max_rows: int) -> Extracted:
    """不依赖 python-docx 的兜底：直接读 word/document.xml。

    有些 docx 的关系表指向缺失的部件（如 userCustomization/customUI.xml），
    python-docx 打开就报 KeyError。正文 XML 其实完好，按 w:p / w:tbl 抽即可。
    """
    import zipfile

    from bs4 import BeautifulSoup

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        xml = archive.read("word/document.xml")

    soup = BeautifulSoup(xml, "xml")
    tables: list[Table] = []
    warnings: list[str] = ["python-docx 打不开，已改用 XML 直接提取"]
    for index, tbl in enumerate(soup.find_all("w:tbl"), start=1):
        rows: list[list[str]] = []
        for tr in tbl.find_all("w:tr"):
            cells = [
                _cell("".join(node.get_text() for node in tc.find_all("w:t")))
                for tc in tr.find_all("w:tc")
            ]
            rows.append(cells)
        table = _table_from_rows(rows, max_rows=max_rows, warnings=warnings)
        if table is not None:
            tables.append(Table(rows=table.rows, name=f"表 {index}"))

    paragraphs = [
        _cell("".join(node.get_text() for node in p.find_all("w:t")))
        for p in soup.find_all("w:p")
    ]
    text = "\n".join(item for item in paragraphs if item)
    kind = "table" if tables else ("text" if text.strip() else "empty")
    return Extracted(
        kind=kind,
        method=METHOD_DOCX,
        text=text,
        tables=tuple(tables),
        warnings=tuple(warnings),
    )


def _extract_xlsx(data: bytes, *, max_rows: int) -> Extracted:
    import openpyxl  # type: ignore

    workbook = openpyxl.load_workbook(io.BytesIO(data), data_only=True, read_only=True)
    tables: list[Table] = []
    warnings: list[str] = []
    text_parts: list[str] = []
    try:
        for sheet in workbook.worksheets:
            rows = [[_cell(value) for value in row] for row in sheet.iter_rows(values_only=True)]
            table = _table_from_rows(rows, max_rows=max_rows, warnings=warnings)
            if table is None:
                continue
            tables.append(Table(rows=table.rows, name=sheet.title))
            text_parts.append(f"[{sheet.title}]\n" + "\n".join("\t".join(r) for r in table.rows))
    finally:
        workbook.close()

    text = "\n\n".join(text_parts)
    kind = "table" if tables else ("text" if text.strip() else "empty")
    return Extracted(
        kind=kind,
        method=METHOD_XLSX,
        text=text,
        tables=tuple(tables),
        warnings=tuple(warnings),
    )


def _extract_xls(data: bytes, *, max_rows: int) -> Extracted:
    import xlrd  # type: ignore

    # logfile 指到空缓冲：.doc 也会走到这里试一次，xlrd 的告警不必污染日志
    book = xlrd.open_workbook(file_contents=data, logfile=io.StringIO())
    tables: list[Table] = []
    warnings: list[str] = []
    text_parts: list[str] = []
    for sheet in book.sheets():
        rows: list[list[str]] = []
        for row_index in range(sheet.nrows):
            values = [
                _xlrd_cell(book, sheet, row_index, col_index)
                for col_index in range(sheet.ncols)
            ]
            rows.append(values)
        table = _table_from_rows(rows, max_rows=max_rows, warnings=warnings)
        if table is None:
            continue
        tables.append(Table(rows=table.rows, name=sheet.name))
        text_parts.append(f"[{sheet.name}]\n" + "\n".join("\t".join(r) for r in table.rows))

    text = "\n\n".join(text_parts)
    kind = "table" if tables else ("text" if text.strip() else "empty")
    return Extracted(
        kind=kind,
        method=METHOD_XLS,
        text=text,
        tables=tuple(tables),
        warnings=tuple(warnings),
    )


def _xlrd_cell(book: Any, sheet: Any, row: int, col: int) -> str:
    """xlrd 的日期是浮点序号，必须显式转，否则会渲染成 34473。"""
    import xlrd  # type: ignore

    cell = sheet.cell(row, col)
    if cell.ctype == xlrd.XL_CELL_DATE:
        try:
            return xlrd.xldate_as_datetime(cell.value, book.datemode).strftime("%Y-%m-%d")
        except (ValueError, OverflowError):
            return _cell(cell.value)
    return _cell(cell.value)


# ── 老式 .doc / .wps / .rtf / html ──────────────────────────


def _extract_ole(
    data: bytes, *, filename: str, max_rows: int, converter: str
) -> Extracted:
    """OLE 既可能是 xls 也可能是 doc / wps，只能试。

    先试 xlrd（快、纯 Python）；不是 Excel 就走文档转换器。
    """
    try:
        return _extract_xls(data, max_rows=max_rows)
    except Exception:  # noqa: BLE001 —— 不是 xls，继续当 doc 处理
        pass
    return _extract_via_converter(
        data, suffix=Path(filename).suffix or ".doc", max_rows=max_rows, converter=converter
    )


def _extract_via_converter(
    data: bytes, *, suffix: str, max_rows: int, converter: str
) -> Extracted:
    """老式 Office 文档：写临时文件，交给 LibreOffice / textutil 转 HTML。"""
    html, method, warning = _convert_to_html(data, suffix=suffix, converter=converter)
    if html is None:
        return Extracted(
            kind="empty",
            method=METHOD_NONE,
            warnings=(warning or "找不到可用的转换器，未提取正文",),
        )

    result = _extract_html(html, max_rows=max_rows)
    warnings = list(result.warnings)
    if warning:
        warnings.append(warning)
    return Extracted(
        kind=result.kind,
        method=method,
        text=result.text,
        tables=result.tables,
        pages=result.pages,
        warnings=tuple(warnings),
    )


def _convert_to_html(
    data: bytes, *, suffix: str, converter: str
) -> tuple[str | None, str, str]:
    """返回 (HTML, 方法名, 警告)。转换失败时 HTML 为 None。"""
    if converter == "none":
        return None, METHOD_NONE, ".doc 转换已禁用（attachments.doc_converter: none）"

    with tempfile.TemporaryDirectory(prefix="tmfkb-att-") as tmp:
        source = Path(tmp) / f"input{suffix or '.bin'}"
        source.write_bytes(data)

        soffice = _find_soffice()
        if converter in ("auto", "soffice") and soffice:
            out_dir = Path(tmp) / "out"
            out_dir.mkdir()
            try:
                subprocess.run(
                    [
                        soffice,
                        "--headless",
                        "--convert-to",
                        "html",
                        "--outdir",
                        str(out_dir),
                        str(source),
                    ],
                    check=True,
                    capture_output=True,
                    timeout=180,
                )
            except (subprocess.SubprocessError, OSError) as exc:
                if converter == "soffice":
                    return None, METHOD_NONE, f"LibreOffice 转换失败：{exc}"
            else:
                produced = list(out_dir.glob("*.html"))
                if produced:
                    return (
                        produced[0].read_text(encoding="utf-8", errors="replace"),
                        METHOD_DOC,
                        "",
                    )

        if converter in ("auto", "textutil") and shutil.which("textutil"):
            try:
                completed = subprocess.run(
                    ["textutil", "-convert", "html", "-stdout", str(source)],
                    check=True,
                    capture_output=True,
                    timeout=180,
                )
            except (subprocess.SubprocessError, OSError) as exc:
                return None, METHOD_NONE, f"textutil 转换失败：{exc}"
            return (
                completed.stdout.decode("utf-8", errors="replace"),
                METHOD_DOC,
                "",
            )

    return (
        None,
        METHOD_NONE,
        "没有可用的 .doc 转换器：装 LibreOffice（Windows/Linux）或使用 macOS 自带的 textutil",
    )


def _find_soffice() -> str | None:
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            return found
    # macOS 常见安装位置不在 PATH 里
    for candidate in (
        "/Applications/LibreOffice.app/Contents/MacOS/soffice",
        "/usr/lib/libreoffice/program/soffice",
        r"C:\Program Files\LibreOffice\program\soffice.exe",
    ):
        if Path(candidate).is_file():
            return candidate
    return None


def _extract_html(html: str, *, max_rows: int) -> Extracted:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "lxml")
    warnings: list[str] = []
    tables: list[Table] = []
    for index, raw in enumerate(soup.find_all("table"), start=1):
        rows = [
            [_cell(cell.get_text(" ", strip=True)) for cell in tr.find_all(["td", "th"])]
            for tr in raw.find_all("tr")
        ]
        table = _table_from_rows(rows, max_rows=max_rows, warnings=warnings)
        if table is not None:
            tables.append(Table(rows=table.rows, name=f"表 {index}"))

    for tag in soup(["script", "style"]):
        tag.decompose()
    text = _clean(soup.get_text("\n"))
    if not text.strip() and tables:
        text = "\n".join("\t".join(row) for table in tables for row in table.rows)

    kind = "table" if tables else ("text" if text.strip() else "empty")
    return Extracted(
        kind=kind,
        method=METHOD_HTML,
        text=text,
        tables=tuple(tables),
        warnings=tuple(warnings),
    )


def _extract_plain(data: bytes) -> Extracted:
    """最后一条路：当纯文本读。中文站点 gb18030 居多。"""
    for encoding in ("utf-8", "gb18030"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        return Extracted(
            kind="empty", method=METHOD_NONE, warnings=("无法识别的二进制附件",)
        )
    text = _clean(text)
    if len(text.strip()) < MIN_TEXT_CHARS:
        return Extracted(
            kind="empty", method=METHOD_NONE, warnings=("附件内容过短或为空",)
        )
    return Extracted(kind="text", method=METHOD_TEXT, text=text)


# ── 清理 ─────────────────────────────────────────────────────


def _table_from_rows(
    rows: Any, *, max_rows: int, warnings: list[str]
) -> Table | None:
    cleaned: list[tuple[str, ...]] = []
    truncated = False
    for raw in rows or []:
        cells = tuple(_cell(value) for value in (raw or []))
        if not any(cells):
            continue
        if len(cleaned) >= max_rows:
            truncated = True
            break
        cleaned.append(cells)
    if not cleaned:
        return None
    if truncated:
        warnings.append(f"表格超过 {max_rows} 行，已截断")
    width = max(len(row) for row in cleaned)
    normalized = tuple(row + ("",) * (width - len(row)) for row in cleaned)
    return Table(rows=normalized)


def _join_text(parts: list[str]) -> str:
    """按页拼文本。去掉页眉页脚常见的单独页码行，免得混进正文。"""
    cleaned: list[str] = []
    for part in parts:
        lines = [
            line
            for line in (part or "").splitlines()
            if line.strip() and not re.fullmatch(r"\s*[-—－]?\s*\d{1,3}\s*[-—－]?\s*", line)
        ]
        if lines:
            cleaned.append("\n".join(lines))
    return "\n\n".join(cleaned)


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, date):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value)
    text = str(value)
    text = _CONTROL.sub("", text)
    text = text.replace("\u00a0", " ").replace("\u3000", " ")
    # Word 的域代码（HYPERLINK "..." \l "m_font_0"）会被 textutil 原样带出来，
    # 留在标题里既难看也没法匹配
    text = _HYPERLINK.sub("", text)
    return _WHITESPACE.sub(" ", text).strip()


def _clean(text: str) -> str:
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\u00a0", " ").replace("\u3000", " ")
    lines = [_WHITESPACE.sub(" ", line).strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


def read_attachment(path: Path, *, max_rows: int, doc_converter: str = "auto") -> Extracted:
    """读一个已经下载到本地的附件。"""
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise TmfkbError(f"读不了附件 {path}：{exc}") from exc
    return extract_bytes(
        data,
        filename=str(path),
        max_rows=max_rows,
        doc_converter=doc_converter,
    )
