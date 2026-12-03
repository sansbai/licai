"""对话式记账与查账：纯规则解析，不依赖任何大模型。"""
from __future__ import annotations

import datetime
import re

from . import repo, stats
from .money import fmt_money, parse_datetime, today

# --------------------------------------------------------------------------- 时间词

_CN_NUM = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6,
           "七": 7, "八": 8, "九": 9, "十": 10}


def _num(text: str) -> int | None:
    if text.isdigit():
        return int(text)
    if len(text) == 1:
        return _CN_NUM.get(text)
    if len(text) == 2 and text[0] == "十":
        return 10 + _CN_NUM.get(text[1], 0)
    return None


def _month_range(year: int, mon: int) -> tuple[str, str, str]:
    start = datetime.date(year, mon, 1)
    end = datetime.date(year + (mon == 12), mon % 12 + 1, 1) - datetime.timedelta(days=1)
    return start.isoformat(), end.isoformat(), f"{year}-{mon:02d}"


def resolve_period(text: str) -> tuple[str, str, str, str] | None:
    """返回 (起, 止, 标签, 命中的原文)。按"具体 → 笼统"顺序匹配。"""
    now = datetime.date.today()

    patterns: list[tuple[str, callable]] = [
        (r"(今天|今日)", lambda m: (now.isoformat(), now.isoformat(), now.isoformat())),
        (r"(昨天|昨日)", lambda m: ((now - datetime.timedelta(days=1)).isoformat(),
                                  (now - datetime.timedelta(days=1)).isoformat(),
                                  (now - datetime.timedelta(days=1)).isoformat())),
        (r"前天", lambda m: ((now - datetime.timedelta(days=2)).isoformat(),
                            (now - datetime.timedelta(days=2)).isoformat(),
                            (now - datetime.timedelta(days=2)).isoformat())),
        (r"(本周|这周|本星期)", lambda m: (
            (now - datetime.timedelta(days=now.weekday())).isoformat(), now.isoformat(), "本周")),
        (r"上周", lambda m: (
            (now - datetime.timedelta(days=now.weekday() + 7)).isoformat(),
            (now - datetime.timedelta(days=now.weekday() + 1)).isoformat(), "上周")),
        (r"(本月|这个月|这月|当月)", lambda m: _month_range(now.year, now.month)),
        (r"(上月|上个月)", lambda m: _month_range(*_prev_month(now))),
        (r"(今年|本年)", lambda m: (f"{now.year}-01-01", now.isoformat(), f"{now.year}年")),
        (r"(去年|上年)", lambda m: (f"{now.year - 1}-01-01", f"{now.year - 1}-12-31", f"{now.year - 1}年")),
    ]
    for pattern, resolver in patterns:
        match = re.search(pattern, text)
        if match:
            start, end, label = resolver(match)
            return start, end, label, match.group(0)

    match = re.search(r"(?:近|最近|过去)\s*([0-9一二三四五六七八九十]+)\s*(天|日|个月|月|周)", text)
    if match:
        n = _num(match.group(1)) or 1
        unit = match.group(2)
        days = n * 30 if unit in ("个月", "月") else n * 7 if unit == "周" else n
        start = now - datetime.timedelta(days=max(days - 1, 0))
        return start.isoformat(), now.isoformat(), f"近{days}天", match.group(0)

    match = re.search(r"(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]", text)
    if match:
        mon, day = int(match.group(1)), int(match.group(2))
        try:
            d = datetime.date(now.year, mon, day)
            if d > now:
                d = datetime.date(now.year - 1, mon, day)
            return d.isoformat(), d.isoformat(), d.isoformat(), match.group(0)
        except ValueError:
            return None

    match = re.search(r"(\d{1,2})\s*月(?!\s*\d)", text)
    if match:
        mon = int(match.group(1))
        year = now.year if mon <= now.month else now.year - 1
        start, end, label = _month_range(year, mon)
        return start, end, label, match.group(0)

    return None


def _prev_month(d: datetime.date) -> tuple[int, int]:
    return (d.year - 1, 12) if d.month == 1 else (d.year, d.month - 1)


# --------------------------------------------------------------------------- 词表

INCOME_WORDS = ("收入", "收到", "进账", "入账", "赚了", "发工资", "报销")
EXPENSE_WORDS = ("花了", "支出", "消费", "花费", "付了", "买了")
QUERY_WORDS = ("多少", "几笔", "几单", "占比", "趋势", "统计", "查", "看看", "汇总", "一共", "总共", "吗", "?", "？")
# 这些词出现时一定是问句，即使句子里有数字（年份、日期常被误当金额）
STRONG_QUERY_WORDS = ("多少", "几笔", "几单", "占比", "趋势", "统计", "汇总", "一共", "总共")
GREETING = ("你好", "hi", "hello", "在吗", "帮助", "怎么用", "help", "菜单")
ASSET_WORDS = ("总资产", "资产", "余额")


def _strip_symbols(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


# --------------------------------------------------------------------------- 查询

def _build_query(text: str) -> dict | None:
    period = resolve_period(text)
    account = repo.find_account_by_text(text)
    category = None
    for cat in repo.list_categories():
        if cat["name"] and cat["name"] in text:
            category = cat
            break

    if re.search(r"收入|赚|进账", text):
        direction = "income"
    elif re.search(r"支出|花|消费|用了", text):
        direction = "expense"
    else:
        direction = "expense"

    if not period and not account and not category:
        return None

    date_from, date_to, label, _ = period if period else (None, None, "全部", "")
    if not period:
        label = "全部"

    return {
        "date_from": date_from,
        "date_to": date_to,
        "label": label,
        "account_id": int(account["id"]) if account else None,
        "account_name": account["name"] if account else "",
        "category_id": int(category["id"]) if category else None,
        "category_name": category["name"] if category else "",
        "direction": direction,
    }


def _answer_query(query: dict) -> dict:
    date_from, date_to = query["date_from"], query["date_to"]
    if not date_from:
        first = "0000-01-01"
        last = today()
    else:
        first, last = date_from, date_to

    filters = {
        "date_from": date_from,
        "date_to": date_to,
        "account_id": query["account_id"],
        "category_id": query["category_id"],
        "direction": query["direction"],
    }
    result = repo.list_transactions(filters, page=1, page_size=1)
    cats = stats.by_category(first, last, query["direction"], account_id=query["account_id"])
    if query["account_id"]:
        acc_rows = stats.by_account(first, last, query["direction"])
        acc_name = query["account_name"]
        total = next((r["amount_cents"] for r in acc_rows if r["name"] == acc_name), 0)
        count = next((r["count"] for r in acc_rows if r["name"] == acc_name), 0)
    else:
        total = result["expense_cents"] if query["direction"] == "expense" else result["income_cents"]
        count = result["total"]

    if query["category_id"]:
        total = sum(c["amount_cents"] for c in cats if c["name"] == query["category_name"])
        count = sum(c["count"] for c in cats if c["name"] == query["category_name"])
        top = [c for c in cats if c["name"] == query["category_name"]]
    else:
        top = cats[:5]

    action = "支出" if query["direction"] == "expense" else "收入"
    scope = " ".join(x for x in (query["label"], query["account_name"], query["category_name"]) if x)
    reply = f"{scope or '全部时间'} 的{action}合计 {fmt_money(total)}，共 {count} 笔。"
    if top and not query["category_id"]:
        detail = "、".join(f"{c['name']} {fmt_money(c['amount_cents'])}" for c in top[:3])
        reply += f"\n主要类别：{detail}。"

    return {
        "intent": "query",
        "reply": reply,
        "query": {**query, "filters": filters},
        "total_cents": total,
        "count": count,
        "breakdown": top,
        "jump": {
            "date_from": date_from or "",
            "date_to": date_to or "",
            "account_id": query["account_id"] or "",
            "category_id": query["category_id"] or "",
            "direction": query["direction"],
        },
    }


# --------------------------------------------------------------------------- 资产

def _answer_assets(text: str) -> dict:
    """问资产/余额。提到具体账户就只答那一个，否则给总资产。"""
    from . import balance

    snap = balance.snapshot()
    account = repo.find_account_by_text(text)
    if account:
        row = next((a for a in snap["accounts"] if a["id"] == account["id"]), None)
        if row:
            return {
                "intent": "assets",
                "reply": f"{row['name']} 现在 {fmt_money(row['balance_cents'])}，"
                         f"按流水推算到 {snap['as_of']}。",
                "assets": snap,
            }

    lines = [f"总资产 {fmt_money(snap['total_cents'])}，{len(snap['accounts'])} 个账户："]
    lines += [f"· {a['name']} {fmt_money(a['balance_cents'])}" for a in snap["accounts"]]
    return {"intent": "assets", "reply": "\n".join(lines), "assets": snap}


# --------------------------------------------------------------------------- 记账

_AMOUNT_RE = re.compile(r"(?:[¥￥]\s*)?(\d+(?:,\d{3})*(?:\.\d{1,2})?)\s*(?:元|块|块钱)?")


def _find_amount(text: str):
    for match in _AMOUNT_RE.finditer(text):
        raw = match.group(1).replace(",", "")
        value = float(raw)
        if value <= 0:
            continue
        # 「2026年11月」里的 2026、11 是日期不是金额
        tail = text[match.end():match.end() + 1]
        if tail in ("年", "月", "日", "号"):
            continue
        head = text[max(0, match.start() - 1):match.start()]
        if head in ("第", "周"):
            continue
        return int(round(value * 100)), match.start(), match.end()
    return None, -1, -1


def _build_record(text: str) -> dict | None:
    period = resolve_period(text)
    working = text
    if period:
        working = working.replace(period[3], " ", 1)

    amount_cents, start, end = _find_amount(working)
    if amount_cents is None:
        return None
    before, after = working[:start], working[end:]

    # 转账：A→B
    transfer_target = None
    if re.search(r"→|->|到|转入", text):
        names = re.findall(r"([\u4e00-\u9fa5A-Za-z0-9()（）]{2,12})", after)
        for candidate in names:
            acc = repo.find_account_by_text(candidate)
            if acc:
                transfer_target = acc
                after = after.replace(candidate, " ", 1)
                break

    account = repo.find_account_by_text(before) or repo.find_account_by_text(after)
    if account:
        for token in [account["name"]] + [a for a in (account["aliases"] or "").split(",") if a]:
            if token:
                before = before.replace(token, " ")
                after = after.replace(token, " ")

    direction = "expense"
    if re.search(r"收入|收到|进账|入账|赚|工资|报销|退款", text):
        direction = "income"
    if transfer_target:
        direction = "transfer"

    category = None
    for cat in repo.list_categories():
        if cat["name"] and cat["name"] in text:
            category = cat
            break

    note = _strip_symbols(re.sub(r"[，,。.、]+", " ", f"{before} {after}"))
    note = re.sub(r"^(记|加|帮我|请|记一笔|收入|支出|花了|收到|买了|付了)\s*", "", note).strip()
    note = note or ("转账" if transfer_target else "未命名")

    occurred_at = today() + " 00:00:00"
    if period:
        occurred_at = period[0] + " 00:00:00"

    return {
        "occurred_at": occurred_at,
        "direction": direction,
        "amount_cents": amount_cents,
        "account_id": int(account["id"]) if account else None,
        "account_name": account["name"] if account else "",
        "to_account_id": int(transfer_target["id"]) if transfer_target else None,
        "to_account_name": transfer_target["name"] if transfer_target else "",
        "category_id": int(category["id"]) if category and direction != "transfer" else None,
        "category_name": category["name"] if category and direction != "transfer" else "",
        "note": note,
        "period_label": period[2] if period else today(),
    }


def _save_record(record: dict) -> dict:
    account_id = record["account_id"]
    fallback_account = False
    if not account_id:
        accounts = repo.list_accounts()
        cash = next((a for a in accounts if a["kind"] == "cash"), accounts[0] if accounts else None)
        if not cash:
            return {"intent": "error", "reply": "还没有账户，请先在设置里建一个。"}
        account_id = int(cash["id"])
        fallback_account = True

    category_id = record["category_id"]
    if record["direction"] != "transfer" and not category_id:
        guess = "其他" if record["direction"] == "expense" else "其他收入"
        from .ingest import _guess_category

        name = _guess_category(record["direction"], "", record["note"])
        category_id = repo.category_id_by_name(name) or repo.category_id_by_name(guess)

    inserted, tx_id = repo.insert_transaction({
        "occurred_at": record["occurred_at"],
        "direction": record["direction"],
        "amount_cents": record["amount_cents"],
        "account_id": account_id,
        "to_account_id": record["to_account_id"],
        "category_id": category_id,
        "payee": "",
        "item": "",
        "note": record["note"],
        "source": "manual",
        "source_txn_id": "",
        "status": "",
        "include_in_stats": 1,
        "dedup_key": None,
        "import_batch_id": None,
    })
    if not inserted:
        return {"intent": "error", "reply": "这笔没记上，请再试一次。"}

    tx = repo.get_transaction(tx_id)
    label = {"income": "收入", "expense": "支出", "transfer": "转账"}[tx["direction"]]
    parts = [f"已记一笔{label} {fmt_money(tx['amount_cents'])}"]
    if tx["category_name"]:
        parts.append(tx["category_name"])
    parts.append(f"（{tx['account_name']}）")
    reply = " · ".join(parts)
    if fallback_account:
        reply += "\n没识别出账户，先记到了「现金」，可以在明细里改。"
    return {
        "intent": "record",
        "reply": reply,
        "transaction": tx,
        "fallback_account": fallback_account,
    }


# --------------------------------------------------------------------------- 入口

def handle(text: str) -> dict:
    text = (text or "").strip()
    if not text:
        return {"intent": "help", "reply": _HELP}

    lowered = text.lower()
    if any(word in lowered for word in GREETING) and len(text) <= 12:
        return {"intent": "help", "reply": _HELP}

    if any(word in text for word in ASSET_WORDS) or (
        "多少钱" in text and repo.find_account_by_text(text)
    ):
        return _answer_assets(text)

    wants_query = any(word in text for word in QUERY_WORDS)
    strong_query = any(word in text for word in STRONG_QUERY_WORDS)
    has_amount = _find_amount(text)[0] is not None

    # 「2026年11月微信花了多少」这类带年份的问句，年份会被误当成金额，
    # 所以强查询词优先于记账
    if strong_query or (wants_query and not has_amount):
        query = _build_query(text)
        if query:
            return _answer_query(query)
        if strong_query:
            return {"intent": "help", "reply": "没太理解要查什么。" + _HELP}

    record = _build_record(text)
    if record:
        if record["amount_cents"] >= 10_000_000:
            return {
                "intent": "confirm",
                "reply": f"金额 {fmt_money(record['amount_cents'])} 有点大，确认要记吗？再发一次我就记上。",
                "pending": record,
            }
        return _save_record(record)

    query = _build_query(text)
    if query:
        return _answer_query(query)

    return {"intent": "help", "reply": _HELP}


_HELP = (
    "我能做三件事：\n"
    "· 记一笔：「午饭 35 微信」「收入 工资 8000 建行」「转 500 微信→建行」\n"
    "· 查一查：「上个月支付宝花了多少」「这个月餐饮」「近30天支出」\n"
    "· 看余额：「总资产」「微信余额多少」"
)
