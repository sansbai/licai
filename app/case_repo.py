"""案件库的读写。只做 SQL 与数据形状，不掺分析逻辑（分析在 analysis.py）。"""
from __future__ import annotations

import datetime
import json
import sqlite3

from . import case_db

ROLES = ("suspect", "associate", "victim", "witness", "unknown")
CASE_ROLES = ("suspect", "associate", "victim", "unknown")
ACCOUNT_KINDS = ("bank", "wechat", "alipay", "other")


def _now() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def cp_key_sql(prefix: str = "") -> str:
    """对手方身份键，全库统一口径。

    优先强账号；只有脱敏账号时必须拼上户名，否则全库几十个
    Z******0010 会并成一个节点，共同对手方算出来全是假的；
    两样都没有才退到户名（微信账单基本走这条）。
    """
    p = f"{prefix}." if prefix else ""
    return (
        f"CASE WHEN {p}counterparty_account <> '' THEN {p}counterparty_account "
        f"WHEN {p}counterparty_masked <> '' THEN {p}counterparty_masked || '/' || {p}counterparty "
        f"ELSE {p}counterparty END"
    )


def cp_level_sql(prefix: str = "") -> str:
    """身份键的可靠度，前端要显示——靠户名匹配出来的关系，不能和卡号对上的同等对待。"""
    p = f"{prefix}." if prefix else ""
    return (
        f"CASE WHEN {p}counterparty_account <> '' THEN 'account' "
        f"WHEN {p}counterparty_masked <> '' THEN 'masked' "
        f"ELSE 'name' END"
    )


def _touch(conn: sqlite3.Connection, case_id: int) -> None:
    conn.execute("UPDATE cases SET updated_at = ? WHERE id = ?", (_now(), case_id))


# --------------------------------------------------------------------------- 案件

_LIST_CASE_SQL = f"""
SELECT c.*,
  (SELECT COUNT(*) FROM subjects s WHERE s.case_id = c.id)                     AS subject_count,
  (SELECT COUNT(*) FROM case_accounts ca WHERE ca.case_id = c.id)              AS account_count,
  (SELECT COUNT(*) FROM flows f WHERE f.case_id = c.id)                        AS flow_count,
  (SELECT COUNT(DISTINCT {cp_key_sql('f')}) FROM flows f
     WHERE f.case_id = c.id
       AND (f.counterparty <> '' OR f.counterparty_account <> ''
            OR f.counterparty_masked <> ''))                                   AS counterparty_count,
  (SELECT COALESCE(SUM(f.amount_cents),0) FROM flows f
     WHERE f.case_id = c.id AND f.direction = 'income' AND f.is_refund = 0)    AS income_cents,
  (SELECT COALESCE(SUM(f.amount_cents),0) FROM flows f
     WHERE f.case_id = c.id AND f.direction = 'expense' AND f.is_refund = 0)   AS expense_cents,
  (SELECT MIN(f.occurred_date) FROM flows f WHERE f.case_id = c.id)            AS date_from,
  (SELECT MAX(f.occurred_date) FROM flows f WHERE f.case_id = c.id)            AS date_to
FROM cases c
"""


def list_cases() -> list[dict]:
    case_db.init_db()
    with case_db.get_conn() as conn:
        rows = conn.execute(_LIST_CASE_SQL + " ORDER BY c.updated_at DESC, c.id DESC").fetchall()
    return [dict(r) for r in rows]


def get_case(case_id: int) -> dict | None:
    case_db.init_db()
    with case_db.get_conn() as conn:
        row = conn.execute(_LIST_CASE_SQL + " WHERE c.id = ?", (case_id,)).fetchone()
    return dict(row) if row else None


def create_case(name: str, case_no: str = "", agency: str = "", note: str = "") -> int:
    case_db.init_db()
    with case_db.get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO cases (name, case_no, agency, note) VALUES (?,?,?,?)",
            (name.strip(), case_no.strip(), agency.strip(), note.strip()),
        )
        return int(cur.lastrowid)


def update_case(case_id: int, **fields) -> bool:
    allowed = {"name", "case_no", "agency", "note", "status"}
    sets, params = [], []
    for key, value in fields.items():
        if key in allowed and value is not None:
            sets.append(f"{key} = ?")
            params.append(value)
    if not sets:
        return False
    sets.append("updated_at = ?")
    params.append(_now())
    params.append(case_id)
    with case_db.get_conn() as conn:
        conn.execute(f"UPDATE cases SET {', '.join(sets)} WHERE id = ?", params)
    return True


def delete_case(case_id: int) -> bool:
    """删案：级联清掉主体、关联、流水、导入记录。账户实体保留，别的案子可能还在用。"""
    with case_db.get_conn() as conn:
        cur = conn.execute("DELETE FROM cases WHERE id = ?", (case_id,))
        return cur.rowcount > 0


# --------------------------------------------------------------------------- 主体

def list_subjects(case_id: int) -> list[dict]:
    with case_db.get_conn() as conn:
        rows = conn.execute(
            """SELECT s.*,
                 (SELECT COUNT(*) FROM case_accounts ca WHERE ca.case_id = s.case_id AND ca.subject_id = s.id)
                   AS account_count
               FROM subjects s WHERE s.case_id = ? ORDER BY s.id""",
            (case_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def create_subject(case_id: int, name: str, role: str = "unknown",
                   id_no: str = "", phones: str = "", note: str = "") -> int:
    if role not in ROLES:
        role = "unknown"
    with case_db.get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO subjects (case_id, name, id_no, phones, role, note) VALUES (?,?,?,?,?,?)",
            (case_id, name.strip(), id_no.strip(), phones.strip(), role, note.strip()),
        )
        _touch(conn, case_id)
        return int(cur.lastrowid)


def update_subject(case_id: int, subject_id: int, **fields) -> bool:
    allowed = {"name", "id_no", "phones", "role", "note"}
    sets, params = [], []
    for key, value in fields.items():
        if key in allowed and value is not None:
            if key == "role" and value not in ROLES:
                continue
            sets.append(f"{key} = ?")
            params.append(value)
    if not sets:
        return False
    params.extend([subject_id, case_id])
    with case_db.get_conn() as conn:
        conn.execute(
            f"UPDATE subjects SET {', '.join(sets)} WHERE id = ? AND case_id = ?", params
        )
    return True


def delete_subject(case_id: int, subject_id: int) -> bool:
    with case_db.get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM subjects WHERE id = ? AND case_id = ?", (subject_id, case_id)
        )
        return cur.rowcount > 0


# --------------------------------------------------------------------------- 账户

_ACCOUNT_SQL = """
SELECT a.*, ca.subject_id, ca.role AS case_role, ca.note AS case_note,
       s.name AS subject_name,
       (SELECT COUNT(*) FROM flows f WHERE f.case_id = ca.case_id AND f.account_id = a.id) AS flow_count,
       (SELECT MIN(f.occurred_date) FROM flows f WHERE f.case_id = ca.case_id AND f.account_id = a.id) AS date_from,
       (SELECT MAX(f.occurred_date) FROM flows f WHERE f.case_id = ca.case_id AND f.account_id = a.id) AS date_to
FROM case_accounts ca
JOIN accounts a ON a.id = ca.account_id
LEFT JOIN subjects s ON s.id = ca.subject_id
WHERE ca.case_id = ?
"""


def list_accounts(case_id: int) -> list[dict]:
    with case_db.get_conn() as conn:
        rows = conn.execute(_ACCOUNT_SQL + " ORDER BY a.id", (case_id,)).fetchall()
    return [dict(r) for r in rows]


def get_account(case_id: int, account_id: int) -> dict | None:
    with case_db.get_conn() as conn:
        row = conn.execute(_ACCOUNT_SQL + " AND a.id = ?", (case_id, account_id)).fetchone()
    return dict(row) if row else None


def add_account(case_id: int, account_no: str = "", kind: str = "bank", bank: str = "",
                holder: str = "", phone: str = "", note: str = "",
                subject_id: int | None = None, role: str = "unknown") -> dict:
    """加一张涉案卡。账号已存在就复用实体，只补案件关联——串并案就是靠这一步成立的。"""
    account_no = (account_no or "").strip().replace(" ", "")
    kind = kind if kind in ACCOUNT_KINDS else "other"
    role = role if role in CASE_ROLES else "unknown"
    with case_db.get_conn() as conn:
        account_id = None
        if account_no:
            row = conn.execute("SELECT id FROM accounts WHERE account_no = ?", (account_no,)).fetchone()
            if row:
                account_id = int(row["id"])
                # 已有实体只补空字段，不覆盖人工填过的信息
                conn.execute(
                    """UPDATE accounts SET bank = CASE WHEN bank = '' THEN ? ELSE bank END,
                                            holder = CASE WHEN holder = '' THEN ? ELSE holder END,
                                            phone = CASE WHEN phone = '' THEN ? ELSE phone END
                       WHERE id = ?""",
                    (bank.strip(), holder.strip(), phone.strip(), account_id),
                )
        if account_id is None:
            cur = conn.execute(
                "INSERT INTO accounts (account_no, kind, bank, holder, phone, note) VALUES (?,?,?,?,?,?)",
                (account_no, kind, bank.strip(), holder.strip(), phone.strip(), note.strip()),
            )
            account_id = int(cur.lastrowid)
        conn.execute(
            """INSERT INTO case_accounts (case_id, account_id, subject_id, role, note)
               VALUES (?,?,?,?,?)
               ON CONFLICT(case_id, account_id) DO UPDATE SET
                 subject_id = excluded.subject_id,
                 role = excluded.role""",
            (case_id, account_id, subject_id, role, note.strip()),
        )
        _touch(conn, case_id)
    return get_account(case_id, account_id) or {}


def update_case_account(case_id: int, account_id: int, **fields) -> bool:
    allowed = {"subject_id", "role", "note"}
    sets, params = [], []
    for key, value in fields.items():
        if key in allowed:
            if key == "role" and value not in CASE_ROLES:
                continue
            sets.append(f"{key} = ?")
            params.append(value)
    if not sets:
        return False
    params.extend([case_id, account_id])
    with case_db.get_conn() as conn:
        conn.execute(
            f"UPDATE case_accounts SET {', '.join(sets)} WHERE case_id = ? AND account_id = ?",
            params,
        )
    return True


def update_account_entity(account_id: int, **fields) -> bool:
    allowed = {"bank", "holder", "phone", "note", "kind"}
    sets, params = [], []
    for key, value in fields.items():
        if key in allowed and value is not None:
            if key == "kind" and value not in ACCOUNT_KINDS:
                continue
            sets.append(f"{key} = ?")
            params.append(value)
    if not sets:
        return False
    params.append(account_id)
    with case_db.get_conn() as conn:
        conn.execute(f"UPDATE accounts SET {', '.join(sets)} WHERE id = ?", params)
    return True


def remove_account_from_case(case_id: int, account_id: int) -> tuple[bool, str]:
    """只解除案件关联。卡上还有流水时拒绝，避免证据凭空消失。"""
    with case_db.get_conn() as conn:
        cnt = conn.execute(
            "SELECT COUNT(*) FROM flows WHERE case_id = ? AND account_id = ?",
            (case_id, account_id),
        ).fetchone()[0]
        if cnt:
            return False, f"这张卡还有 {cnt} 条流水，先删流水再移除"
        conn.execute(
            "DELETE FROM case_accounts WHERE case_id = ? AND account_id = ?", (case_id, account_id)
        )
    return True, ""


# --------------------------------------------------------------------------- 流水

def insert_flows(case_id: int, account_id: int, items: list[dict], *,
                 filename: str = "", file_hash: str = "", channel: str = "",
                 raw_rows: list[list[str]] | None = None) -> tuple[int, int]:
    """写入一批流水，返回 (新增, 重复)。重复不报错，也不覆盖。"""
    if not items:
        return 0, 0
    rows = []
    for it in items:
        raw = ""
        if raw_rows is not None:
            line = int(it.get("line") or 0)
            if 0 < line <= len(raw_rows):
                raw = json.dumps(raw_rows[line - 1], ensure_ascii=False)
        rows.append((
            case_id, account_id, it["occurred_at"], it["direction"], int(it["amount_cents"]),
            it.get("balance_cents"), it.get("counterparty", ""),
            it.get("counterparty_alias", ""), it.get("counterparty_account", ""),
            it.get("counterparty_masked", ""), it.get("summary", ""), channel,
            it.get("txn_id", ""), it.get("status", ""),
            int(it.get("is_refund") or 0), raw, filename, file_hash,
            f"{account_id}|{it['dedup_key']}",
        ))
    with case_db.get_conn() as conn:
        before = conn.total_changes
        conn.executemany(
            """INSERT OR IGNORE INTO flows
               (case_id, account_id, occurred_at, direction, amount_cents, balance_cents,
                counterparty, counterparty_alias, counterparty_account, counterparty_masked,
                summary, channel, txn_id, status,
                is_refund, raw_json, source_file, source_hash, dedup_key)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            rows,
        )
        inserted = conn.total_changes - before
        _touch(conn, case_id)
    return inserted, len(rows) - inserted


def log_import(case_id: int, account_id: int, **fields) -> int:
    with case_db.get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO case_imports
               (case_id, account_id, filename, file_hash, channel, total_rows,
                inserted_rows, duplicate_rows, skipped_rows, errors_json, reconcile_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (
                case_id, account_id, fields.get("filename", ""), fields.get("file_hash", ""),
                fields.get("channel", ""), fields.get("total_rows", 0),
                fields.get("inserted_rows", 0), fields.get("duplicate_rows", 0),
                fields.get("skipped_rows", 0),
                json.dumps(fields.get("errors", []), ensure_ascii=False),
                json.dumps(fields.get("reconcile", {}), ensure_ascii=False),
            ),
        )
        return int(cur.lastrowid)


def list_imports(case_id: int) -> list[dict]:
    with case_db.get_conn() as conn:
        rows = conn.execute(
            """SELECT i.*, a.account_no, a.bank
               FROM case_imports i LEFT JOIN accounts a ON a.id = i.account_id
               WHERE i.case_id = ? ORDER BY i.id DESC""",
            (case_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def find_import_by_hash(case_id: int, file_hash: str) -> dict | None:
    with case_db.get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM case_imports WHERE case_id = ? AND file_hash = ? ORDER BY id DESC LIMIT 1",
            (case_id, file_hash),
        ).fetchone()
    return dict(row) if row else None


def _flow_where(case_id: int, filters: dict | None) -> tuple[str, list]:
    filters = filters or {}
    where = ["f.case_id = ?"]
    params: list = [case_id]
    if filters.get("account_id"):
        where.append("f.account_id = ?")
        params.append(int(filters["account_id"]))
    if filters.get("direction"):
        where.append("f.direction = ?")
        params.append(filters["direction"])
    if filters.get("date_from"):
        where.append("f.occurred_date >= ?")
        params.append(filters["date_from"])
    if filters.get("date_to"):
        where.append("f.occurred_date <= ?")
        params.append(filters["date_to"])
    if filters.get("min_amount"):
        where.append("f.amount_cents >= ?")
        params.append(int(float(filters["min_amount"]) * 100))
    if filters.get("keyword"):
        kw = f"%{filters['keyword'].strip()}%"
        where.append("(f.counterparty LIKE ? OR f.counterparty_alias LIKE ? OR f.summary LIKE ?"
                     " OR f.counterparty_account LIKE ? OR f.counterparty_masked LIKE ? OR f.txn_id LIKE ?)")
        params.extend([kw, kw, kw, kw, kw, kw])
    if filters.get("only_refund"):
        where.append("f.is_refund = 1")
    return " AND ".join(where), params


def list_flows(case_id: int, filters: dict | None = None,
               page: int = 1, page_size: int = 50) -> dict:
    where, params = _flow_where(case_id, filters)
    page = max(1, int(page))
    page_size = min(500, max(1, int(page_size)))
    with case_db.get_conn() as conn:
        agg = conn.execute(
            f"""SELECT COUNT(*) AS cnt,
                   COALESCE(SUM(CASE WHEN f.direction='income'  AND f.is_refund=0 THEN f.amount_cents END),0) AS income,
                   COALESCE(SUM(CASE WHEN f.direction='expense' AND f.is_refund=0 THEN f.amount_cents END),0) AS expense,
                   COALESCE(SUM(f.amount_cents),0) AS total
                FROM flows f WHERE {where}""",
            params,
        ).fetchone()
        rows = conn.execute(
            f"""SELECT f.*, a.account_no, a.bank, a.holder, s.name AS subject_name
                FROM flows f
                JOIN accounts a ON a.id = f.account_id
                LEFT JOIN case_accounts ca ON ca.case_id = f.case_id AND ca.account_id = f.account_id
                LEFT JOIN subjects s ON s.id = ca.subject_id
                WHERE {where}
                ORDER BY f.occurred_at DESC, f.id DESC
                LIMIT ? OFFSET ?""",
            params + [page_size, (page - 1) * page_size],
        ).fetchall()
    return {
        "items": [dict(r) for r in rows],
        "total": int(agg["cnt"]),
        "sum": {"income": int(agg["income"]), "expense": int(agg["expense"]), "total": int(agg["total"])},
        "page": page,
        "page_size": page_size,
    }


def delete_flows_of_account(case_id: int, account_id: int) -> int:
    with case_db.get_conn() as conn:
        cur = conn.execute(
            "DELETE FROM flows WHERE case_id = ? AND account_id = ?", (case_id, account_id)
        )
        _touch(conn, case_id)
        return cur.rowcount


def case_summary(case_id: int) -> dict:
    """案件总览：规模、时间跨度、方向分布、账户数。对手方与评分在 analysis.py。"""
    with case_db.get_conn() as conn:
        row = conn.execute(
            """SELECT COUNT(*) AS flow_count,
                 COALESCE(SUM(CASE WHEN direction='income'  AND is_refund=0 THEN amount_cents END),0) AS income,
                 COALESCE(SUM(CASE WHEN direction='expense' AND is_refund=0 THEN amount_cents END),0) AS expense,
                 COALESCE(SUM(CASE WHEN direction='other' THEN amount_cents END),0) AS other,
                 COALESCE(SUM(CASE WHEN is_refund=1 THEN amount_cents END),0) AS refund,
                 COUNT(DISTINCT CASE WHEN direction='expense' THEN account_id END) AS out_accounts,
                 COUNT(DISTINCT CASE WHEN direction='income' THEN account_id END) AS in_accounts,
                 MIN(occurred_date) AS date_from, MAX(occurred_date) AS date_to
               FROM flows WHERE case_id = ?""",
            (case_id,),
        ).fetchone()
        acct = conn.execute(
            "SELECT COUNT(*) FROM case_accounts WHERE case_id = ?", (case_id,)
        ).fetchone()[0]
        sub = conn.execute(
            "SELECT COUNT(*) FROM subjects WHERE case_id = ?", (case_id,)
        ).fetchone()[0]
        cp = conn.execute(
            f"""SELECT COUNT(DISTINCT {cp_key_sql()}) FROM flows
                WHERE case_id = ?
                  AND (counterparty <> '' OR counterparty_account <> '' OR counterparty_masked <> '')""",
            (case_id,),
        ).fetchone()[0]
    return {
        "flow_count": int(row["flow_count"]),
        "income_cents": int(row["income"]),
        "expense_cents": int(row["expense"]),
        "other_cents": int(row["other"]),
        "refund_cents": int(row["refund"]),
        "account_count": int(acct),
        "subject_count": int(sub),
        "counterparty_count": int(cp),
        "date_from": row["date_from"] or "",
        "date_to": row["date_to"] or "",
    }
