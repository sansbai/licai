"""数据库连接、建表、种子数据、备份。"""
from __future__ import annotations

import datetime
import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "liushui.db"
BACKUP_DIR = DATA_DIR / "backup"

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  kind TEXT NOT NULL DEFAULT 'other' CHECK (kind IN ('wechat','alipay','bank','cash','other')),
  aliases TEXT NOT NULL DEFAULT '',
  sort_order INTEGER NOT NULL DEFAULT 100,
  archived INTEGER NOT NULL DEFAULT 0,
  fund_keywords TEXT NOT NULL DEFAULT '',
  -- 下面两列已废弃：余额现在由 balance_anchors + 流水推算，
  -- 保留只为把老库里手工填过的数迁成锚点（见 _migrate_anchors）
  balance_cents INTEGER NOT NULL DEFAULT 0,
  balance_at TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

-- 余额锚点：某一天结束时的真实余额。余额 = 最近锚点 + 锚点之后的流水净额，
-- 一个账户可以有多个锚点，每次对账补一个，推算区间就更短更准。
CREATE TABLE IF NOT EXISTS balance_anchors (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  date TEXT NOT NULL,
  balance_cents INTEGER NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  UNIQUE (account_id, date)
);

CREATE TABLE IF NOT EXISTS categories (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE,
  direction_hint TEXT NOT NULL DEFAULT 'expense' CHECK (direction_hint IN ('income','expense','any')),
  sort_order INTEGER NOT NULL DEFAULT 100,
  archived INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS import_batches (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,
  filename TEXT NOT NULL,
  file_hash TEXT NOT NULL,
  account_id INTEGER REFERENCES accounts(id),
  header_row_no INTEGER NOT NULL DEFAULT 0,
  mapping_json TEXT NOT NULL DEFAULT '{}',
  total_rows INTEGER DEFAULT 0,
  inserted_rows INTEGER DEFAULT 0,
  duplicate_rows INTEGER DEFAULT 0,
  skipped_rows INTEGER DEFAULT 0,
  error_rows INTEGER DEFAULT 0,
  errors_json TEXT DEFAULT '[]',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS transactions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  occurred_at TEXT NOT NULL,
  occurred_date TEXT GENERATED ALWAYS AS (substr(occurred_at,1,10)) STORED,
  direction TEXT NOT NULL CHECK (direction IN ('income','expense','transfer')),
  amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
  account_id INTEGER NOT NULL REFERENCES accounts(id),
  to_account_id INTEGER REFERENCES accounts(id),
  category_id INTEGER REFERENCES categories(id),
  payee TEXT NOT NULL DEFAULT '',
  item TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('manual','wechat','alipay','bank')),
  source_txn_id TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT '',
  pay_method TEXT NOT NULL DEFAULT '',
  is_refund INTEGER NOT NULL DEFAULT 0 CHECK (is_refund IN (0,1)),
  include_in_stats INTEGER NOT NULL DEFAULT 1 CHECK (include_in_stats IN (0,1)),
  dedup_key TEXT UNIQUE,
  merged_into_id INTEGER REFERENCES transactions(id),
  import_batch_id INTEGER REFERENCES import_batches(id),
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  CHECK (direction <> 'transfer' OR category_id IS NULL)
);

CREATE INDEX IF NOT EXISTS idx_tx_date      ON transactions(occurred_date);
CREATE INDEX IF NOT EXISTS idx_tx_acct_date ON transactions(account_id, occurred_date);
CREATE INDEX IF NOT EXISTS idx_tx_cat_date  ON transactions(category_id, occurred_date);
CREATE INDEX IF NOT EXISTS idx_tx_dir_date  ON transactions(direction, occurred_date);
CREATE INDEX IF NOT EXISTS idx_tx_batch     ON transactions(import_batch_id);
CREATE INDEX IF NOT EXISTS idx_tx_merged    ON transactions(merged_into_id);
CREATE INDEX IF NOT EXISTS idx_anchor_acct  ON balance_anchors(account_id, date);
"""

SEED_ACCOUNTS = [
    # name, kind, aliases, sort
    ("微信零钱", "wechat", "微信,wx,wechat,零钱", 10),
    ("支付宝", "alipay", "支付宝,zfb,alipay", 20),
    ("建设银行储蓄卡(9696)", "bank", "建行,建设银行,9696,储蓄卡", 30),
    ("工商银行", "bank", "工行,工商,icbc", 35),
    ("现金", "cash", "现金,cash,纸币", 40),
]

# 支付方式里出现这些词，说明钱是从该账户出的。用于把「支付宝账单里记的建行卡消费」
# 归到建行名下，避免和银行流水重复扣一次。
FUND_KEYWORDS = {
    "微信零钱": r"零钱",
    "支付宝": r"余额",
    "建设银行储蓄卡(9696)": r"建设银行|建行|9696",
    "工商银行": r"工商银行|工行|icbc|1264",
    "现金": r"现金",
}

# 首次建库（或账户还没有任何锚点）时写入的基准余额，单位分。
# 建行多一个「账单期初」锚点：账单自带账户余额列，9-1 日末就是 12,754.52，
# 有它才能把 9 月起的历史曲线画准。
SEED_ANCHORS = {
    "微信零钱": [("2026-12-02", 86568, "当前余额")],
    "支付宝": [("2026-12-02", 0, "当前余额")],
    "建设银行储蓄卡(9696)": [
        ("2026-09-01", 1275452, "账单期初余额"),
        ("2026-12-02", 460951, "当前余额"),
    ],
    "工商银行": [("2026-12-02", 33693, "当前余额")],
}

SEED_CATEGORIES = [
    ("餐饮娱乐", "expense"), ("购物", "expense"), ("校园卡", "expense"),
    ("交通", "expense"), ("缴费", "expense"), ("旅行", "expense"),
    ("医疗", "expense"), ("教育", "expense"), ("人情往来", "expense"),
    ("其他", "expense"),
    ("工资", "income"), ("奖金", "income"), ("报销", "income"),
    ("理财收益", "income"), ("家人转入", "income"), ("红包收入", "income"),
    ("其他收入", "income"),
]

# 要淘汰的类目：没有交易引用才会真删，避免外键悬空
RETIRED_CATEGORIES = ["宠物"]

# 类别体系调整：旧名直接改名 / 旧类目并入新类目（在写种子之前跑，保证幂等）
CATEGORY_RENAMES = [("餐饮", "餐饮娱乐")]
CATEGORY_MERGES = [("娱乐", "餐饮娱乐"), ("生活服务", "购物"), ("居家", "购物")]


def get_conn() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """给旧库补新列。CREATE TABLE IF NOT EXISTS 不会改动已有表结构。"""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(transactions)")}
    for name, ddl in (
        ("pay_method", "ALTER TABLE transactions ADD COLUMN pay_method TEXT NOT NULL DEFAULT ''"),
        ("is_refund", "ALTER TABLE transactions ADD COLUMN is_refund INTEGER NOT NULL DEFAULT 0"),
    ):
        if name not in cols:
            conn.execute(ddl)

    acct_cols = {r["name"] for r in conn.execute("PRAGMA table_info(accounts)")}
    for name, ddl in (
        ("balance_cents", "ALTER TABLE accounts ADD COLUMN balance_cents INTEGER NOT NULL DEFAULT 0"),
        ("balance_at", "ALTER TABLE accounts ADD COLUMN balance_at TEXT NOT NULL DEFAULT ''"),
        ("fund_keywords", "ALTER TABLE accounts ADD COLUMN fund_keywords TEXT NOT NULL DEFAULT ''"),
    ):
        if name not in acct_cols:
            conn.execute(ddl)


def _migrate_anchors(conn: sqlite3.Connection) -> None:
    """首次升级时把手工余额转成锚点并补上基准。只跑一次，之后用户改过的锚点说了算。"""
    # 锚点只存了日期时：今天的代表「此刻」（用户刚看着 App 填的），
    # 过去的代表「那天结束」（账单里的期末余额），补准了才能和带时刻的流水比较
    now = datetime.datetime.now()
    conn.execute(
        "UPDATE balance_anchors SET date = ? WHERE date = ?",
        (now.strftime("%Y-%m-%d %H:%M:%S"), now.date().isoformat()),
    )
    conn.execute("UPDATE balance_anchors SET date = date || ' 23:59:59' WHERE length(date) = 10")
    if conn.execute("SELECT COUNT(*) FROM balance_anchors").fetchone()[0]:
        return

    # 老库里 balance_cents 是「用户上次填的余额」，连同填写时间一起搬成锚点
    for r in conn.execute("SELECT id, balance_cents, balance_at FROM accounts"):
        if not (r["balance_at"] or "").strip():
            continue
        conn.execute(
            "INSERT OR IGNORE INTO balance_anchors (account_id, date, balance_cents, note) "
            "VALUES (?,?,?,?)",
            (r["id"], r["balance_at"][:10], int(r["balance_cents"]), "迁移自手工余额"),
        )

    for name, items in SEED_ANCHORS.items():
        row = conn.execute("SELECT id FROM accounts WHERE name = ?", (name,)).fetchone()
        if not row:
            continue
        for date, cents, note in items:
            conn.execute(
                "INSERT OR IGNORE INTO balance_anchors (account_id, date, balance_cents, note) "
                "VALUES (?,?,?,?)",
                (row["id"], date, cents, note),
            )


def _category_id(conn: sqlite3.Connection, name: str) -> int | None:
    row = conn.execute("SELECT id FROM categories WHERE name = ?", (name,)).fetchone()
    return int(row["id"]) if row else None


def _migrate_categories(conn: sqlite3.Connection) -> None:
    """把旧类别体系收敛到新体系，可重复执行。

    餐饮→餐饮娱乐；娱乐→餐饮娱乐；生活服务、居家→购物。
    交易先改 category_id 再删旧类目，避免外键指向空。
    """
    for old, new in CATEGORY_RENAMES:
        old_id, new_id = _category_id(conn, old), _category_id(conn, new)
        if old_id is None:
            continue
        if new_id is None:
            conn.execute("UPDATE categories SET name = ? WHERE id = ?", (new, old_id))
        else:
            conn.execute("UPDATE transactions SET category_id = ? WHERE category_id = ?", (new_id, old_id))
            conn.execute("DELETE FROM categories WHERE id = ?", (old_id,))

    for old, new in CATEGORY_MERGES:
        old_id, new_id = _category_id(conn, old), _category_id(conn, new)
        if old_id is None or new_id is None or old_id == new_id:
            continue
        conn.execute("UPDATE transactions SET category_id = ? WHERE category_id = ?", (new_id, old_id))
        conn.execute("DELETE FROM categories WHERE id = ?", (old_id,))


def init_db() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with get_conn() as conn:
        conn.executescript(SCHEMA)
        _migrate(conn)
        # 必须早于种子写入：否则新旧类目会同时存在
        _migrate_categories(conn)
        for i, (name, kind, aliases, sort) in enumerate(SEED_ACCOUNTS):
            conn.execute(
                "INSERT OR IGNORE INTO accounts (name, kind, aliases, sort_order) VALUES (?,?,?,?)",
                (name, kind, aliases, sort),
            )
        for i, (name, hint) in enumerate(SEED_CATEGORIES):
            conn.execute(
                "INSERT OR IGNORE INTO categories (name, direction_hint, sort_order) VALUES (?,?,?)",
                (name, hint, (i + 1) * 10),
            )
            # 已有类目也校正一次顺序，避免老库的 sort_order 停留在旧值
            conn.execute(
                "UPDATE categories SET sort_order = ?, direction_hint = ? WHERE name = ?",
                ((i + 1) * 10, hint, name),
            )

        for name in RETIRED_CATEGORIES:
            conn.execute(
                """DELETE FROM categories
                   WHERE name = ?
                     AND NOT EXISTS (SELECT 1 FROM transactions t WHERE t.category_id = categories.id)""",
                (name,),
            )

        # 余额只在「该账户还没有锚点」时填初值，之后一律由流水推算
        for name, kw in FUND_KEYWORDS.items():
            conn.execute(
                "UPDATE accounts SET fund_keywords = ? WHERE name = ? AND fund_keywords = ''",
                (kw, name),
            )
        _migrate_anchors(conn)


def backup_db(tag: str = "auto") -> str:
    """用 SQLite 在线备份 API 落一份副本，保留最近 20 份。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    if not DB_PATH.exists():
        return ""
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    dst_path = BACKUP_DIR / f"liushui-{tag}-{ts}.db"
    src = sqlite3.connect(DB_PATH)
    try:
        dst = sqlite3.connect(dst_path)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    backups = sorted(BACKUP_DIR.glob("liushui-*.db"))
    for old in backups[:-20]:
        try:
            old.unlink()
        except OSError:
            pass
    return str(dst_path)
