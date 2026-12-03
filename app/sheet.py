"""统一表格读取：不管后缀是什么，按真实文件内容选解析器，统一输出二维字符串表。"""
from __future__ import annotations

import csv
import io
import zipfile
from html.parser import HTMLParser
from pathlib import Path

from .money import clean

ZIP_MAGIC = b"PK\x03\x04"
OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


class SheetError(Exception):
    """读取失败，消息直接展示给用户。"""


class _HtmlTableParser(HTMLParser):
    """把 HTML 表格抓成二维表。支付宝/部分银行网页导出的 .xls 其实是 HTML。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None
        self._span = 1

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th"):
            self._cell = []
            span = 1
            for key, value in attrs:
                if key.lower() == "colspan":
                    try:
                        span = max(1, int(value))
                    except (TypeError, ValueError):
                        span = 1
            self._span = span
        elif tag == "br" and self._cell is not None:
            self._cell.append(" ")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ("td", "th") and self._cell is not None:
            if self._row is None:
                self._row = []
            text = clean("".join(self._cell))
            for _ in range(self._span):
                self._row.append(text)
            self._cell = None
            self._span = 1
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def _decode_text(raw: bytes) -> tuple[str, str]:
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig"), "utf-8-sig"
    for enc in ("utf-8", "gbk", "gb18030", "big5"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace"), "utf-8(replace)"


def _read_xlsx(path: Path) -> tuple[list[list[str]], dict]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover
        raise SheetError("缺少 openpyxl，请先运行 start.bat 安装依赖") from exc

    wb = load_workbook(filename=str(path), read_only=True, data_only=True)
    try:
        best: list[list[str]] = []
        sheet_name = ""
        for ws in wb.worksheets:
            rows = [[clean(v) for v in row] for row in ws.iter_rows(values_only=True)]
            rows = [r for r in rows if any(r)]
            if len(rows) > len(best):
                best, sheet_name = rows, ws.title
        return best, {"format": "xlsx", "encoding": "zip", "sheet": sheet_name}
    finally:
        wb.close()


def _read_xls(path: Path) -> tuple[list[list[str]], dict]:
    try:
        import xlrd
    except ImportError as exc:  # pragma: no cover
        raise SheetError("缺少 xlrd，请先运行 start.bat 安装依赖") from exc

    try:
        wb = xlrd.open_workbook(str(path))
    except Exception as exc:
        raise SheetError(
            f"这个 .xls 无法解析（{exc}）。请用 Excel 打开后「另存为 .xlsx」再导入。"
        ) from exc

    best: list[list[str]] = []
    sheet_name = ""
    for sh in wb.sheets():
        rows: list[list[str]] = []
        for r in range(sh.nrows):
            row: list[str] = []
            for c in range(sh.ncols):
                cell = sh.cell(r, c)
                if cell.ctype == xlrd.XL_CELL_DATE:
                    try:
                        value = xlrd.xldate.xldate_as_datetime(cell.value, wb.datemode)
                        row.append(value.strftime("%Y-%m-%d %H:%M:%S"))
                        continue
                    except Exception:
                        pass
                row.append(clean(cell.value))
            rows.append(row)
        rows = [r for r in rows if any(r)]
        if len(rows) > len(best):
            best, sheet_name = rows, sh.name
    return best, {"format": "xls", "encoding": "ole2", "sheet": sheet_name}


def _read_html(raw: bytes) -> tuple[list[list[str]], dict]:
    text, enc = _decode_text(raw)
    parser = _HtmlTableParser()
    parser.feed(text)
    rows = [[clean(c) for c in r] for r in parser.rows]
    rows = [r for r in rows if any(r)]
    if not rows:
        raise SheetError("文件看起来是网页格式，但没找到表格。请在 Excel 里另存为 .xlsx 再试。")
    return rows, {"format": "html", "encoding": enc, "sheet": ""}


def _read_csv(raw: bytes) -> tuple[list[list[str]], dict]:
    text, enc = _decode_text(raw)
    sample = text[:4000]
    delimiter = "\t" if sample.count("\t") > sample.count(",") else ","
    rows = []
    for row in csv.reader(io.StringIO(text), delimiter=delimiter):
        rows.append([clean(c) for c in row])
    rows = [r for r in rows if any(r)]
    return rows, {"format": "csv", "encoding": enc, "sheet": ""}


def read_table(path: str | Path) -> tuple[list[list[str]], dict]:
    """读取任意账单文件，返回 (行列表, 元信息)。"""
    path = Path(path)
    if not path.exists():
        raise SheetError(f"文件不存在：{path}")
    raw = path.read_bytes()
    if not raw:
        raise SheetError("文件是空的")

    head = raw[:512]
    # 必须先判 OLE2：zipfile.is_zipfile 是"全文找 EOCD 签名"，
    # 某些 .xls 里恰好有这段字节会被误判成 zip，从而走错解析器。
    if raw.startswith(OLE2_MAGIC):
        return _read_xls(path)
    if raw.startswith(ZIP_MAGIC):
        return _read_xlsx(path)
    lowered = head.lower()
    if b"<table" in lowered or b"<html" in lowered or b"<tr" in lowered:
        return _read_html(raw)
    return _read_csv(raw)
