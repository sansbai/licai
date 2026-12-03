"""账户 / 类别 / 流水的数据访问。所有 SQL 集中在这里。"""
from __future__ import annotations

import json
import sqlite3
from typing import Any, Iterable

from . import db


# --------------------------------------------------------------------------- 账户

def list_accounts(include_archived: bool = False) -> list[dict]:
    sql = "SELECT * FROM accounts"
    if not include_archived:
        sql += " WHERE archived = 0"
    sql += " ORDER BY sort_order, id"
    with db.get_conn() as conn:
        return [dict(r) for r in conn.execute(sql)]


def get_account(account_id: int) -> dict | None:
    with db.get_conn() as conn:
        row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
        return dict(row) if row else None


def create_account(name: str, kind: str = "other", aliases: str = "") -> int:
    with db.get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO accounts (name, kind, aliases, sort_order) "
            "VALUES (?,?,?,(SELECT COALESCE(MAX(sort_order),0)+10 FROM accounts))",
            (name.strip(), kind, aliases),
        )
        return int(cur.lastrowid)


def update_account(account_id: int, **fields) -> None:
    allowed = {"name", "kind", "aliases", "sort_order", "archived"}
    data = {k: v for k, v in fields.items() if k in allowed}
    if not data:
        return
    sets = ", ".join(f"{k} = ?" for k in data)
    with db.get_conn() as conn:
        conn.execute(f"UPDATE accounts SET {sets} WHERE id = ?", (*data.values(), account_id))


def delete_account(account_id: int) -> None:
    with db.get_conn() as conn:
        used = conn.execute(
            "SELECT COUNT(*) FROM transactions WHERE account_id = ? OR to_account_id = ?",
            (account_id, account_id),
        ).fetchone()[0]
        if used:
            raise ValueError("这个账户下还有流水，不能删除；可以先停用它。")
        conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,))


def find_account_by_text(text: str) -> dict | None:
    """对话解析用：按名称/别名做包含匹配，长名优先。"""
    if not text:
        return None
    accounts = list_accounts()
    best, best_len = None, 0
    for acc in accounts:
        candidates = [acc["name"]] + [a for a in (acc["aliases"] or "").split(",") if a]
        for cand in candidates:
            cand = cand.strip()
            if cand and cand in text and len(cand) > best_len:
                best, best_len = acc, len(cand)
    return best


# --------------------------------------------------------------------------- 类别

def list_categories() -> list[dict]:
    with db.get_conn() as conn:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM categories WHERE archived = 0 ORDER BY direction_hint DESC, sort_order, id"
            )
        ]


def category_id_by_name(name: str) -> int | None:
    with db.get_conn() as conn:
        row = conn.execute("SELECT id FROM categories WHERE name = ?", (name,)).fetchone()
        return int(row["id"]) if row else None


def create_category(name: str, direction_hint: str = "expense") -> int:
    with db.get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO categories (name, direction_hint, sort_order) "
            "VALUES (?,?,(SELECT COALESCE(MAX(sort_order),0)+10 FROM categories))",
            (name.strip(), direction_hint),
        )
        return int(cur.lastrowid)


def update_category(category_id: int, **fields) -> None:
    allowed = {"name", "direction_hint", "sort_order", "archived"}
    data = {k: v for k, v in fields.items() if k in allowed}
    if not data:
        return
    sets = ", ".join(f"{k} = ?" for k in data)
    with db.get_conn() as conn:
        conn.execute(f"UPDATE categories SET {sets} WHERE id = ?", (*data.values(), category_id))


def delete_category(category_id: int) -> None:
    with db.get_conn() as conn:
        used = conn.execute(
            "SELECT COUNT(*) FROM transactions WHERE category_id = ?", (category_id,)
        ).fetchone()[0]
        if used:
            raise ValueError("这个类别下还有流水，不能删除；可以先停用它。")
        conn.execute("DELETE FROM categories WHERE id = ?", (category_id,))


# --------------------------------------------------------------------------- 流水

def insert_transaction(data: dict) -> tuple[bool, int | None]:
    """写入一条流水。dedup_key 冲突时静默跳过，返回 (是否写入, id)。"""
    cols = (
        "occurred_at", "direction", "amount_cents", "account_id", "to_account_id",
        "category_id", "payee", "item", "note", "source", "source_txn_id",
        "status", "pay_method", "is_refund", "include_in_stats", "dedup_key",
        "merged_into_id", "import_batch_id",
    )
    # 这些列是 NOT NULL，调用方没给值时用空值兜底（手工记账不会带 pay_method）
    defaults = {
        "payee": "", "item": "", "note": "", "source": "manual",
        "source_txn_id": "", "status": "", "pay_method": "", "is_refund": 0,
        "include_in_stats": 1, "dedup_key": None,
    }
    values = []
    for c in cols:
        v = data.get(c)
        if v is None and c in defaults:
            v = defaults[c]
        values.append(v)
    sql = (
        f"INSERT INTO transactions ({', '.join(cols)}) "
        f"VALUES ({', '.join('?' * len(cols))}) "
        "ON CONFLICT(dedup_key) DO NOTHING"
    )
    with db.get_conn() as conn:
        cur = conn.execute(sql, tuple(values))
        if cur.rowcount == 0:
            return False, None
        return True, int(cur.lastrowid)


def update_transaction(tx_id: int, **fields) -> None:
    allowed = {
        "occurred_at", "direction", "amount_cents", "account_id", "to_account_id",
        "category_id", "payee", "item", "note", "include_in_stats", "merged_into_id",
    }
    data = {k: v for k, v in fields.items() if k in allowed}
    if not data:
        return
    if data.get("direction") == "transfer":
        data["category_id"] = None
    sets = ", ".join(f"{k} = ?" for k in data)
    with db.get_conn() as conn:
        conn.execute(f"UPDATE transactions SET {sets} WHERE id = ?", (*data.values(), tx_id))


def delete_transaction(tx_id: int) -> None:
    with db.get_conn() as conn:
        conn.execute("UPDATE transactions SET merged_into_id = NULL WHERE merged_into_id = ?", (tx_id,))
        conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))


def get_transaction(tx_id: int) -> dict | None:
    with db.get_conn() as conn:
        row = conn.execute(
            """SELECT t.*, a.name AS account_name, c.name AS category_name, m.id AS merged_target
               FROM transactions t
               JOIN accounts a ON a.id = t.account_id
               LEFT JOIN categories c ON c.id = t.category_id
               LEFT JOIN transactions m ON m.id = t.merged_into_id
               WHERE t.id = ?""",
            (tx_id,),
        ).fetchone()
        return dict(row) if row else None


def _build_filters(filters: dict) -> tuple[str, list[Any]]:
    where = ["1=1"]
    params: list[Any] = []

    if not filters.get("include_merged"):
        where.append("t.merged_into_id IS NULL")
    if filters.get("date_from"):
        where.append("t.occurred_date >= ?")
        params.append(filters["date_from"])
    if filters.get("date_to"):
        where.append("t.occurred_date <= ?")
        params.append(filters["date_to"])
    if filters.get("account_id"):
        where.append("t.account_id = ?")
        params.append(int(filters["account_id"]))
    if filters.get("category_id"):
        if str(filters["category_id"]) == "uncategorized":
            where.append("t.category_id IS NULL")
        else:
            where.append("t.category_id = ?")
            params.append(int(filters["category_id"]))
    if filters.get("direction"):
        where.append("t.direction = ?")
        params.append(filters["direction"])
    if filters.get("source"):
        where.append("t.source = ?")
        params.append(filters["source"])
    keyword = (filters.get("keyword") or "").strip()
    if keyword:
        where.append("(t.payee LIKE ? OR t.item LIKE ? OR t.note LIKE ?)")
        like = f"%{keyword}%"
        params.extend([like, like, like])
    return " AND ".join(where), params


def latest_month() -> str:
    """库里最新一笔流水所在的月份（YYYY-MM）。没有数据时返回本月。"""
    import datetime as _dt

    with db.get_conn() as conn:
        row = conn.execute("SELECT MAX(occurred_date) AS d FROM transactions").fetchone()
    if row and row["d"]:
        return row["d"][:7]
    today = _dt.date.today()
    return f"{today.year:04d}-{today.month:02d}"


def list_transactions(filters: dict, page: int = 1, page_size: int = 50) -> dict:
    where, params = _build_filters(filters)
    page = max(1, int(page))
    page_size = max(1, min(500, int(page_size)))
    with db.get_conn() as conn:
        sums = conn.execute(
            f"""SELECT
                  COALESCE(SUM(CASE WHEN t.direction='expense' AND t.is_refund=0 AND t.include_in_stats=1 THEN t.amount_cents END),0) AS expense,
                  COALESCE(SUM(CASE WHEN t.direction='income'  AND t.include_in_stats=1 THEN t.amount_cents END),0) AS income,
                  COALESCE(SUM(CASE WHEN t.is_refund=1 AND t.include_in_stats=1 THEN t.amount_cents END),0) AS refund,
                  COUNT(*) AS cnt
                FROM transactions t WHERE {where}""",
            params,
        ).fetchone()
        rows = conn.execute(
            f"""SELECT t.*, a.name AS account_name, c.name AS category_name
                FROM transactions t
                JOIN accounts a ON a.id = t.account_id
                LEFT JOIN categories c ON c.id = t.category_id
                WHERE {where}
                ORDER BY t.occurred_at DESC, t.id DESC
                LIMIT ? OFFSET ?""",
            (*params, page_size, (page - 1) * page_size),
        ).fetchall()
    return {
        "items": [dict(r) for r in rows],
        "total": sums["cnt"],
        "page": page,
        "page_size": page_size,
        "expense_cents": sums["expense"],
        # 退款并入收入，与 stats.overview 保持一致
        "income_cents": sums["income"] + sums["refund"],
        "refund_cents": sums["refund"],
    }


def transactions_for_merge(direction: str, date_from: str, date_to: str,
                           exclude_batch: int, is_refund: int = 0) -> list[dict]:
    """跨源去重候选：同方向、同退款标记的支出/收入，排除本批次与已合并行。"""
    with db.get_conn() as conn:
        rows = conn.execute(
            """SELECT t.id, t.occurred_date, t.amount_cents, t.account_id, t.source,
                      t.payee, t.item, t.merged_into_id, t.is_refund, t.pay_method
               FROM transactions t
               WHERE t.direction = ?
                 AND t.is_refund = ?
                 AND t.occurred_date BETWEEN ? AND ?
                 AND t.merged_into_id IS NULL
                 AND COALESCE(t.import_batch_id, -1) <> ?
               ORDER BY t.occurred_date""",
            (direction, is_refund, date_from, date_to, exclude_batch),
        ).fetchall()
    return [dict(r) for r in rows]


def find_closed_txn(amount_cents: int, center_date: str, days: int,
                    exclude_id: int) -> dict | None:
    """找同额的「交易关闭」记录：说明扣款发生过但订单被取消，退款与它净额为 0。"""
    import datetime as _dt

    center = _dt.date.fromisoformat(center_date)
    lo = (center - _dt.timedelta(days=days)).isoformat()
    hi = (center + _dt.timedelta(days=days)).isoformat()
    with db.get_conn() as conn:
        row = conn.execute(
            """SELECT * FROM transactions
               WHERE amount_cents = ? AND occurred_date BETWEEN ? AND ? AND id <> ?
                 AND status IN ('交易关闭','已撤销','已取消','交易失败','失败','已关闭','支付失败')
               ORDER BY ABS(julianday(occurred_date) - julianday(?)), id
               LIMIT 1""",
            (amount_cents, lo, hi, exclude_id, center_date),
        ).fetchone()
        return dict(row) if row else None


def find_same_refund(amount_cents: int, center_date: str, days: int, exclude_id: int) -> dict | None:
    """同一笔退款可能在支付宝和银行各出现一次，只让其中一条计入。"""
    import datetime as _dt

    center = _dt.date.fromisoformat(center_date)
    lo = (center - _dt.timedelta(days=days)).isoformat()
    hi = (center + _dt.timedelta(days=days)).isoformat()
    with db.get_conn() as conn:
        row = conn.execute(
            """SELECT * FROM transactions
               WHERE is_refund = 1 AND amount_cents = ? AND occurred_date BETWEEN ? AND ?
                 AND id <> ? AND include_in_stats = 1
               LIMIT 1""",
            (amount_cents, lo, hi, exclude_id),
        ).fetchone()
        return dict(row) if row else None


def channel_rows_near(date_from: str, date_to: str) -> list[dict]:
    """合并支付识别用：渠道侧（微信/支付宝）在指定日期区间内、未合并的支出行。

    包含「交易关闭」的行——它们对应真实扣款，是合并支付里的一部分。
    不按批次过滤：配对关系可能跨批次（先导银行、后导支付宝），
    已合并的行本身就有 merged_into_id，不会重复认领。
    """
    with db.get_conn() as conn:
        rows = conn.execute(
            """SELECT t.id, t.occurred_date, t.amount_cents, t.source, t.status,
                      t.payee, t.item, t.merged_into_id, t.include_in_stats
               FROM transactions t
               WHERE t.source IN ('wechat','alipay')
                 AND t.direction = 'expense' AND t.is_refund = 0
                 AND t.occurred_date BETWEEN ? AND ?
                 AND t.merged_into_id IS NULL
               ORDER BY t.occurred_date""",
            (date_from, date_to),
        ).fetchall()
    return [dict(r) for r in rows]


def unmerged_bank_expenses(date_from: str, date_to: str) -> list[dict]:
    """合并支付识别用：区间内尚未合并、仍计入统计的银行支出。

    先导银行、后导支付宝时，银行行已经不是「新」的，但配对关系刚成立，
    需要按日期把它们捞回来重算一次。
    """
    with db.get_conn() as conn:
        rows = conn.execute(
            """SELECT t.id, t.occurred_date, t.amount_cents, t.source, t.status,
                      t.payee, t.item, t.merged_into_id, t.include_in_stats
               FROM transactions t
               WHERE t.source = 'bank' AND t.direction = 'expense' AND t.is_refund = 0
                 AND t.occurred_date BETWEEN ? AND ?
                 AND t.merged_into_id IS NULL
                 AND t.include_in_stats = 1
               ORDER BY t.occurred_date""",
            (date_from, date_to),
        ).fetchall()
    return [dict(r) for r in rows]


def set_include(tx_id: int, include: int) -> None:
    with db.get_conn() as conn:
        conn.execute("UPDATE transactions SET include_in_stats = ? WHERE id = ?", (include, tx_id))


def set_merged(tx_id: int, target_id: int) -> None:
    with db.get_conn() as conn:
        conn.execute(
            "UPDATE transactions SET merged_into_id = ?, include_in_stats = 0 WHERE id = ?",
            (target_id, tx_id),
        )


def unmerge(tx_id: int) -> None:
    with db.get_conn() as conn:
        conn.execute(
            "UPDATE transactions SET merged_into_id = NULL, include_in_stats = 1 WHERE id = ?",
            (tx_id,),
        )


def create_batch(source: str, filename: str, file_hash: str, account_id: int | None,
                 header_row_no: int, mapping: dict, stats: dict) -> int:
    with db.get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO import_batches
               (source, filename, file_hash, account_id, header_row_no, mapping_json,
                total_rows, inserted_rows, duplicate_rows, skipped_rows, error_rows, errors_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                source, filename, file_hash, account_id, header_row_no,
                json.dumps(mapping, ensure_ascii=False),
                stats.get("total_rows", 0), stats.get("inserted_rows", 0),
                stats.get("duplicate_rows", 0), stats.get("skipped_rows", 0),
                stats.get("error_rows", 0),
                json.dumps(stats.get("errors", []), ensure_ascii=False),
            ),
        )
        return int(cur.lastrowid)


def update_batch(batch_id: int, **fields) -> None:
    allowed = {"inserted_rows", "duplicate_rows", "skipped_rows", "error_rows", "errors_json", "account_id"}
    data = {k: v for k, v in fields.items() if k in allowed}
    if not data:
        return
    sets = ", ".join(f"{k} = ?" for k in data)
    with db.get_conn() as conn:
        conn.execute(f"UPDATE import_batches SET {sets} WHERE id = ?", (*data.values(), batch_id))


def list_batches(limit: int = 20) -> list[dict]:
    with db.get_conn() as conn:
        rows = conn.execute(
            """SELECT b.*, a.name AS account_name FROM import_batches b
               LEFT JOIN accounts a ON a.id = b.account_id
               ORDER BY b.id DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def delete_batch(batch_id: int) -> int:
    """撤销整批导入，返回删除条数。"""
    with db.get_conn() as conn:
        ids = [
            r["id"]
            for r in conn.execute(
                "SELECT id FROM transactions WHERE import_batch_id = ?", (batch_id,)
            )
        ]
        if not ids:
            conn.execute("DELETE FROM import_batches WHERE id = ?", (batch_id,))
            return 0
        marks = ",".join("?" * len(ids))
        conn.execute(f"DELETE FROM transactions WHERE id IN ({marks})", ids)
        conn.execute(f"UPDATE transactions SET merged_into_id = NULL WHERE merged_into_id IN ({marks})", ids)
        conn.execute("DELETE FROM import_batches WHERE id = ?", (batch_id,))
        return len(ids)
