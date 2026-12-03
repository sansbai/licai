"""统计聚合。

口径：
- 只算 include_in_stats=1、未被跨源合并的行；
- 收入 = 真实进账 + 退款（钱退回来就是一笔收入，不再单列抵扣）；
- 支出 = 毛支出，不减退款；
- 结余 = 收入 - 支出。
"""
from __future__ import annotations

import datetime

from . import db

BASE_COND = "t.include_in_stats = 1 AND t.merged_into_id IS NULL AND t.direction IN ('income','expense')"
# 退款行本身是「支出方向」，做分类/账户聚合时要排掉，否则会混进消费里
NOT_REFUND = " AND t.is_refund = 0"

# 三个口径只在这里写一次，下面所有聚合都拼这几段，避免同一串 CASE WHEN 抄五遍
SUM_INCOME = "COALESCE(SUM(CASE WHEN t.direction='income' THEN t.amount_cents END),0)"
SUM_EXPENSE = "COALESCE(SUM(CASE WHEN t.direction='expense' AND t.is_refund=0 THEN t.amount_cents END),0)"
SUM_REFUND = "COALESCE(SUM(CASE WHEN t.is_refund=1 THEN t.amount_cents END),0)"
CNT_REFUND = "COALESCE(SUM(CASE WHEN t.is_refund=1 THEN 1 ELSE 0 END),0)"


def _range_params(date_from: str | None, date_to: str | None) -> tuple[str, list]:
    extra, params = "", []
    if date_from:
        extra += " AND t.occurred_date >= ?"
        params.append(date_from)
    if date_to:
        extra += " AND t.occurred_date <= ?"
        params.append(date_to)
    return extra, params


def overview(date_from: str | None = None, date_to: str | None = None) -> dict:
    extra, params = _range_params(date_from, date_to)
    with db.get_conn() as conn:
        row = conn.execute(
            f"""SELECT {SUM_INCOME} AS income, {SUM_EXPENSE} AS expense,
                       {SUM_REFUND} AS refund, {CNT_REFUND} AS refund_cnt, COUNT(*) AS cnt
                FROM transactions t WHERE {BASE_COND}{extra}""",
            params,
        ).fetchone()
    income, expense, refund = int(row["income"]), int(row["expense"]), int(row["refund"])
    income_total = income + refund
    return {
        "income_cents": income_total,      # 含退款
        "income_only_cents": income,       # 纯进账，核对脚本要拆开看
        "expense_cents": expense,          # 毛支出
        "refund_cents": refund,
        "refund_count": int(row["refund_cnt"]),
        "balance_cents": income_total - expense,
        "count": int(row["cnt"]),
    }


def monthly(months: int = 12, end_month: str | None = None) -> list[dict]:
    """最近 N 个月，缺月补 0。"""
    today = datetime.date.today()
    if end_month:
        year, mon = int(end_month[:4]), int(end_month[5:7])
        cursor = datetime.date(year, mon, 1)
    else:
        cursor = datetime.date(today.year, today.month, 1)

    labels: list[str] = []
    for _ in range(months):
        labels.append(cursor.strftime("%Y-%m"))
        cursor = datetime.date(cursor.year - (cursor.month == 1), (cursor.month - 2) % 12 + 1, 1)
    labels.reverse()

    with db.get_conn() as conn:
        rows = conn.execute(
            f"""SELECT substr(t.occurred_date,1,7) AS m,
                       {SUM_INCOME} AS income, {SUM_EXPENSE} AS expense, {SUM_REFUND} AS refund
                FROM transactions t
                WHERE {BASE_COND} AND t.occurred_date >= ?
                GROUP BY m ORDER BY m""",
            (labels[0] + "-01",),
        ).fetchall()
    found = {r["m"]: r for r in rows}
    out = []
    for label in labels:
        r = found.get(label)
        income = int(r["income"]) if r else 0
        expense = int(r["expense"]) if r else 0
        refund = int(r["refund"]) if r else 0
        out.append({"month": label, "income_cents": income + refund,
                    "expense_cents": expense, "refund_cents": refund,
                    "balance_cents": income + refund - expense})
    return out


def daily(date_from: str, date_to: str) -> list[dict]:
    with db.get_conn() as conn:
        rows = conn.execute(
            f"""SELECT t.occurred_date AS d,
                       {SUM_EXPENSE} AS expense, {SUM_INCOME} AS income, {SUM_REFUND} AS refund
                FROM transactions t
                WHERE {BASE_COND} AND t.occurred_date BETWEEN ? AND ?
                GROUP BY d ORDER BY d""",
            (date_from, date_to),
        ).fetchall()
    return [
        {"date": r["d"], "expense_cents": int(r["expense"]), "income_cents": int(r["income"]),
         "refund_cents": int(r["refund"])}
        for r in rows
    ]


def by_category(date_from: str, date_to: str, direction: str = "expense",
                account_id: int | None = None) -> list[dict]:
    extra, params = "", [direction, date_from, date_to]
    if account_id:
        extra = " AND t.account_id = ?"
        params.append(int(account_id))
    with db.get_conn() as conn:
        rows = conn.execute(
            f"""SELECT COALESCE(c.name, '未分类') AS name, SUM(t.amount_cents) AS amount, COUNT(*) AS cnt
                FROM transactions t
                LEFT JOIN categories c ON c.id = t.category_id
                WHERE {BASE_COND}{NOT_REFUND} AND t.direction = ? AND t.occurred_date BETWEEN ? AND ?{extra}
                GROUP BY c.name ORDER BY amount DESC""",
            params,
        ).fetchall()
        out = [{"name": r["name"], "amount_cents": int(r["amount"]), "count": int(r["cnt"])} for r in rows]

        # 退款并进收入口径后，它在饼图里要单独占一块，否则收入合计对不上
        if direction == "income":
            refund_params = [date_from, date_to] + ([int(account_id)] if account_id else [])
            r = conn.execute(
                f"""SELECT COALESCE(SUM(t.amount_cents),0) AS amount, COUNT(*) AS cnt
                    FROM transactions t
                    WHERE {BASE_COND} AND t.is_refund = 1
                      AND t.occurred_date BETWEEN ? AND ?{extra}""",
                refund_params,
            ).fetchone()
            if r["cnt"]:
                out.append({"name": "退款", "amount_cents": int(r["amount"]), "count": int(r["cnt"])})
                out.sort(key=lambda x: -x["amount_cents"])
    return out


def by_account(date_from: str, date_to: str, direction: str = "expense") -> list[dict]:
    with db.get_conn() as conn:
        rows = conn.execute(
            f"""SELECT a.name AS name, SUM(t.amount_cents) AS amount, COUNT(*) AS cnt
                FROM transactions t
                JOIN accounts a ON a.id = t.account_id
                WHERE {BASE_COND}{NOT_REFUND} AND t.direction = ? AND t.occurred_date BETWEEN ? AND ?
                GROUP BY a.name ORDER BY amount DESC""",
            (direction, date_from, date_to),
        ).fetchall()
    return [{"name": r["name"], "amount_cents": int(r["amount"]), "count": int(r["cnt"])} for r in rows]


def top_payees(date_from: str, date_to: str, direction: str = "expense", limit: int = 10) -> list[dict]:
    with db.get_conn() as conn:
        rows = conn.execute(
            f"""SELECT t.payee AS name, SUM(t.amount_cents) AS amount, COUNT(*) AS cnt
                FROM transactions t
                WHERE {BASE_COND}{NOT_REFUND} AND t.direction = ? AND t.occurred_date BETWEEN ? AND ?
                  AND t.payee <> ''
                GROUP BY t.payee ORDER BY amount DESC LIMIT ?""",
            (direction, date_from, date_to, limit),
        ).fetchall()
    return [{"name": r["name"], "amount_cents": int(r["amount"]), "count": int(r["cnt"])} for r in rows]


def month_bounds(month: str | None = None) -> tuple[str, str, str]:
    """返回 (月份标签, 起, 止)。month 形如 '2026-09'；None 表示本月。"""
    if month and len(month) >= 7:
        year, mon = int(month[:4]), int(month[5:7])
    else:
        today = datetime.date.today()
        year, mon = today.year, today.month
    start = datetime.date(year, mon, 1)
    end = datetime.date(year + (mon == 12), mon % 12 + 1, 1) - datetime.timedelta(days=1)
    return f"{year:04d}-{mon:02d}", start.isoformat(), end.isoformat()


def dashboard(month: str | None = None) -> dict:
    label, start, end = month_bounds(month)
    prev_cursor = datetime.date(int(label[:4]), int(label[5:7]), 1) - datetime.timedelta(days=1)
    prev_label = prev_cursor.strftime("%Y-%m")
    return {
        "month": label,
        "start": start,
        "end": end,
        "current": overview(start, end),
        "prev_label": prev_label,
        "prev": overview(*month_bounds(prev_label)[1:]),
        "monthly": monthly(12, label),
        "daily": daily(start, end),
        "by_category": by_category(start, end, "expense"),
        "by_category_income": by_category(start, end, "income"),
        "by_account": by_account(start, end, "expense"),
        "top_payees": top_payees(start, end, "expense"),
    }
