"""案件流水解析。复用账本的表格读取与列识别，但落库口径按案件重写。

为什么不直接调 ingest.parse_file + ingest.commit：

- commit 里有跨源合并、合并支付子集匹配、退款抵扣，它会把两条记录合成一条
  （写 merged_into_id）。个人对账这样是对的，案件取证这样会毁掉原始记录。
- parse_file 的默认账户会去读个人账本的 accounts 表，这里不能碰。
- 账本把「交易关闭」「退款」排除在统计外，案件需要保留并单独看。

所以这里只用它的三件无状态工具：locate_header / detect_source / normalize。
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from . import ingest, sheet
from .money import clean, to_cents

# 账号列各家写法不一，单独认，不塞进 ingest 的别名表（避免影响个人账本）
CP_ACCOUNT_WORDS = ("对方账号", "对方账户", "对方帐号", "对手账号", "对方卡号",
                    "收/付款方账号", "付款方账号", "收款方账号")

_SPLIT_RE = re.compile(r"[/／|]")


def _norm(text: str) -> str:
    return clean(text).replace(" ", "").replace("\u3000", "")


def _find_cp_account(headers: list[str]) -> int | None:
    for idx, head in enumerate(headers):
        name = _norm(head)
        if any(word in name for word in CP_ACCOUNT_WORDS):
            return idx
    return None


def _account_strength(text: str) -> str:
    """账号能不能当身份键用。

    区分强弱是这套分析的地基。真实数据里 bank 导出的「对方账号」很多是
    Z******0010 这种脱敏值，全库到处重复；拿它当主键，不同的人会被并成一个
    节点，共同对手方算出来全是假的。所以：
      strong —— 无星号且 >=8 位数字，或完整邮箱/支付账号
      masked —— 带星号的脱敏值，只做展示和「脱敏账号+户名」组合匹配
    """
    text = clean(text)
    if not text or text in ("/", "-", "—"):
        return ""
    if "*" in text or "＊" in text:
        return "masked"
    if len(re.sub(r"\D", "", text)) >= 8:
        return "strong"
    if "@" in text and len(text) >= 6:
        return "strong"
    return ""


# 微信「转账」记录的对方写成「发给汪宇涵 (cry)」，同一个人还有「汪宇涵 (cry)」这种写法。
# 不摘掉前缀，同一个人就被算成两个节点，共同对手方直接错。
_PREFIX_RE = re.compile(r"^(?:发给|转账给|转账自|收到来自|来自)\s*")
_ALIAS_RE = re.compile(r"[（(]\s*([^）)]*?)\s*[）)]\s*$")


def _split_name(text: str) -> tuple[str, str]:
    """拆出 (户名, 昵称/备注)。微信昵称是重要线索，不能当垃圾丢掉。"""
    text = _PREFIX_RE.sub("", clean(text))
    match = _ALIAS_RE.search(text)
    if not match:
        return text, ""
    alias = match.group(1).strip()
    name = text[: match.start()].strip()
    return (name, alias) if name else (text, "")


def _parse_counterparty(text: str) -> tuple[str, str, str, str]:
    """把一行对手方信息拆成 (户名, 昵称, 强账号, 脱敏账号)。"""
    text = clean(text)
    name, alias, strong, masked = text, "", "", ""

    if _SPLIT_RE.search(text):
        parts = [p.strip() for p in _SPLIT_RE.split(text) if p.strip()]
        if len(parts) >= 2:
            head = next((p for p in parts if _account_strength(p)), None)
            if head is not None:
                strength = _account_strength(head)
                if strength == "strong":
                    strong = head
                else:
                    masked = head
                name = "".join(p for p in parts if p is not head) or text

    clean_name, clean_alias = _split_name(name)
    return clean_name, clean_alias or alias, strong, masked


def _case_direction(item: dict) -> str:
    """账本口径的 transfer 在案件里要还原成收支方向。

    支付宝的「不计收支」多半是余额宝申赎、账户内部划转，钱确实动了；
    银行摘要里的「转账」如果没有正负号，才归 other（方向不明的中性交易）。
    """
    direction = item["direction"]
    if direction != "transfer":
        return direction
    signed = int(item.get("signed_cents") or 0)
    if signed > 0:
        return "income"
    if signed < 0:
        return "expense"
    return "other"


def parse_case_file(path: str | Path, *, account_id: int = 0,
                    filename: str = "") -> dict:
    """解析一份账单，产出可直接落库的流水。account_id 只用来拼去重键，不查个人库。"""
    path = Path(path)
    rows, meta = sheet.read_table(path)
    header_idx, headers, mapping = ingest.locate_header(rows)
    source = ingest.detect_source(headers, mapping)

    items, errors, skipped = ingest.normalize(
        rows, header_idx, mapping, source=source, account_id=account_id or 0, mode="auto"
    )

    cp_idx = _find_cp_account(headers)
    bal_idx = mapping.get("balance")

    for item in items:
        raw = rows[item["line"] - 1] if 0 < item["line"] <= len(rows) else []
        name, alias, account, masked = _parse_counterparty(item["payee"])
        # 合一列里没拆出账号时，再看独立的「对方账号」列。
        # 列里是脱敏值就只记 masked——它不能当身份键，但同一批人的值稳定，做弱匹配有用。
        if cp_idx is not None and cp_idx < len(raw) and not account:
            candidate = clean(raw[cp_idx])
            strength = _account_strength(candidate)
            if strength == "strong":
                account = candidate
            elif strength == "masked" and not masked:
                masked = candidate
        item["counterparty"] = name
        item["counterparty_alias"] = alias
        item["counterparty_account"] = account
        item["counterparty_masked"] = masked
        item["summary"] = " ".join(x for x in (item["item"], item["note"]) if x)
        item["txn_id"] = item["source_txn_id"]
        item["direction"] = _case_direction(item)
        item["balance_cents"] = None
        if bal_idx is not None and bal_idx < len(raw) and clean(raw[bal_idx]):
            try:
                item["balance_cents"] = to_cents(raw[bal_idx])
            except (ValueError, ArithmeticError):
                item["balance_cents"] = None

    income = sum(i["amount_cents"] for i in items if i["direction"] == "income" and not i["is_refund"])
    expense = sum(i["amount_cents"] for i in items if i["direction"] == "expense" and not i["is_refund"])
    refund = sum(i["amount_cents"] for i in items if i["is_refund"])
    closed = sum(1 for i in items if i["status"] in ingest.CLOSED_STATUS)

    raw_bytes = path.read_bytes()
    return {
        "filename": filename or path.name,
        "file_hash": hashlib.sha1(raw_bytes).hexdigest(),
        "channel": source,
        "format": meta,
        "header_row_no": header_idx,
        "headers": headers,
        "mapping": mapping,
        "items": items,
        "rows": rows,
        "errors": errors[:50],
        "reconcile": {
            "file_rows": len(rows),
            "parsed_rows": len(items),
            "income_cents": income,
            "expense_cents": expense,
            "refund_cents": refund,
            "refund_count": sum(1 for i in items if i["is_refund"]),
            "closed_count": closed,
            "skipped_zero": skipped.get("zero", 0),
            "skipped_dup": skipped.get("dup", 0),
            "unparsed_rows": len(errors),
        },
    }


def preview_items(parsed: dict, limit: int = 100) -> list[dict]:
    """预览行，字段名对齐前端，不下发整行原始数据。"""
    out = []
    for item in parsed["items"][:limit]:
        out.append({
            "occurred_at": item["occurred_at"],
            "direction": item["direction"],
            "amount_cents": item["amount_cents"],
            "counterparty": item["counterparty"],
            "counterparty_alias": item["counterparty_alias"],
            "counterparty_account": item["counterparty_account"],
            "counterparty_masked": item["counterparty_masked"],
            "summary": item["summary"],
            "is_refund": item["is_refund"],
            "status": item["status"],
        })
    return out
