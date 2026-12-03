"""金额与日期的解析/格式化。金额统一用整数「分」，全程不出现 float 参与计算。"""
from __future__ import annotations

import datetime
import re
import unicodedata
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

# 账单里表示"空"的占位符
BLANKS = {"", "/", "\\", "-", "—", "－", "无", "N/A", "nan", "None"}

EXCEL_EPOCH = datetime.datetime(1899, 12, 30)

_DT_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y/%m/%d %H:%M:%S",
    "%Y/%m/%d %H:%M",
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%Y.%m.%d",
    "%Y年%m月%d日 %H:%M:%S",
    "%Y年%m月%d日 %H:%M",
    "%Y年%m月%d日",
    "%Y%m%d",
)


def clean(value) -> str:
    """统一清洗：转字符串、全半角归一化、去制表符与首尾空白。"""
    if value is None:
        return ""
    if isinstance(value, datetime.datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, datetime.date):
        return value.strftime("%Y-%m-%d 00:00:00")
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value)
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\t", "").replace("\u00a0", " ").strip()
    return text


def is_blank(value) -> bool:
    return clean(value) in BLANKS


def to_cents(value) -> int:
    """把金额转成整数分（可为负）。无法解析时抛 ValueError。

    必须用 Decimal：float 走 int(x*100) 在 19.01 上会得到 1900 而不是 1901。
    """
    text = clean(value)
    if text in BLANKS:
        raise ValueError("空金额")
    text = text.replace(",", "").replace("，", "").replace("¥", "").replace("￥", "")
    text = text.replace("元", "").replace(" ", "")
    # 括号表示负数：(19.01)
    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative, text = True, text[1:-1]
    text = text.replace("+", "")
    if text in ("", "-", "--"):
        raise ValueError("空金额")
    try:
        amount = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"无法解析金额: {value!r}") from exc
    if negative:
        amount = -amount
    return int((amount * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def to_cents_abs(value) -> int:
    return abs(to_cents(value))


def fmt_number(cents: int) -> str:
    """分 → '1,234.56'（不带符号）。"""
    cents = int(cents or 0)
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100:,}.{cents % 100:02d}"


def fmt_money(cents: int) -> str:
    """分 → '¥1,234.56'。"""
    cents = int(cents or 0)
    return ("-" if cents < 0 else "") + "¥" + fmt_number(abs(cents))


def parse_datetime(value) -> str | None:
    """把各种形态的日期统一成 'YYYY-MM-DD HH:MM:SS'。

    支持：datetime/date 对象、Excel 序列号（数字或数字字符串）、常见中文/斜杠/横杠格式。
    """
    if value is None or value == "":
        return None
    if isinstance(value, datetime.datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(value, datetime.date):
        return value.strftime("%Y-%m-%d 00:00:00")

    if isinstance(value, (int, float)) or (
        isinstance(value, str) and re.fullmatch(r"\d+(\.\d+)?", value.strip())
    ):
        try:
            serial = float(value)
        except (TypeError, ValueError):
            serial = 0.0
        # Excel 序列号落在 1900-01-01 ~ 2173 之间；账单不会出现 1970 年之前
        if 1 <= serial <= 100000:
            try:
                return (EXCEL_EPOCH + datetime.timedelta(days=serial)).strftime("%Y-%m-%d %H:%M:%S")
            except OverflowError:
                return None

    text = clean(value)
    if not text:
        return None
    if re.fullmatch(r"\d{8}", text):
        try:
            return datetime.datetime.strptime(text, "%Y%m%d").strftime("%Y-%m-%d 00:00:00")
        except ValueError:
            pass
    for fmt in _DT_FORMATS:
        try:
            return datetime.datetime.strptime(text, fmt).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
    return None


def today() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d")


def now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
