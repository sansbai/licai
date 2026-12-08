"""案件资金分析库：独立的 SQLite 文件和表结构，与个人账本 liushui.db 零引用。

三条设计决定，目的是让「串并案」和「证据独立」同时成立：

1. accounts 是全局实体，按账号唯一。同一张卡在两个案子都出现时只存一条，
   串并案靠它自然成立，不用额外维护关系表。
2. flows 带 case_id。同一张卡被 A、B 两案分别调取流水时，各存一份副本。
   删掉 A 案不会带走 B 案还在用的证据。
3. 去重键是 UNIQUE(case_id, dedup_key)，且 dedup_key 前缀带案件账户 id。
   跨案不误撞；同案里不同卡的相同银行流水号（跨行重号很常见）也不误撞。

个人账本那边的 dedup_key 是全局唯一的，同一张卡进两个案子会被静默跳过——
这正是新模块必须独立建库的原因之一。
"""
from __future__ import annotations

import datetime
import sqlite3

from . import paths

DATA_DIR = paths.data_dir()
DB_PATH = DATA_DIR / "cases.db"
BACKUP_DIR = DATA_DIR / "backup"

SCHEMA = """
CREATE TABLE IF NOT EXISTS cases (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  case_no TEXT NOT NULL DEFAULT '',
  agency TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','archived')),
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS subjects (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  id_no TEXT NOT NULL DEFAULT '',
  phones TEXT NOT NULL DEFAULT '',
  role TEXT NOT NULL DEFAULT 'unknown'
    CHECK (role IN ('suspect','associate','victim','witness','unknown')),
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_sub_case ON subjects(case_id);

-- 全局账户实体：一张卡/一个支付账号只存一条，跨案共享。
-- account_no 为空时（手工登记的现金、未提供卡号的对手方）不参与唯一约束。
CREATE TABLE IF NOT EXISTS accounts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  account_no TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT 'bank'
    CHECK (kind IN ('bank','wechat','alipay','other')),
  bank TEXT NOT NULL DEFAULT '',
  holder TEXT NOT NULL DEFAULT '',
  phone TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_acct_no ON accounts(account_no) WHERE account_no <> '';

-- 案件与账户的关联：这张卡在这个案子里是谁的、什么角色。
CREATE TABLE IF NOT EXISTS case_accounts (
  case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  subject_id INTEGER REFERENCES subjects(id) ON DELETE SET NULL,
  role TEXT NOT NULL DEFAULT 'unknown'
    CHECK (role IN ('suspect','associate','victim','unknown')),
  note TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (case_id, account_id)
);

-- 对手方拆成四个字段，因为「同一笔钱打到谁」这件事在原始数据里可靠度差别很大：
--   counterparty          户名（已剥离昵称括号）
--   counterparty_alias    微信昵称/备注，比对时是重要线索，不能丢
--   counterparty_account  强身份键：完整卡号、完整邮箱、支付账号。聚合首选它
--   counterparty_masked   脱敏账号（Z******0010、shh***@163.com）。全库大量重复，
--                         拿它当主键会把不同的人并成一个节点，只做展示和弱匹配
-- 聚合时的键次序是「强账号 → 脱敏账号+户名 → 户名」，级别随行返回，前端要显示可信度。
CREATE TABLE IF NOT EXISTS flows (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  occurred_at TEXT NOT NULL,
  occurred_date TEXT GENERATED ALWAYS AS (substr(occurred_at,1,10)) STORED,
  direction TEXT NOT NULL CHECK (direction IN ('income','expense','other')),
  amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
  balance_cents INTEGER,
  counterparty TEXT NOT NULL DEFAULT '',
  counterparty_alias TEXT NOT NULL DEFAULT '',
  counterparty_account TEXT NOT NULL DEFAULT '',
  counterparty_masked TEXT NOT NULL DEFAULT '',
  summary TEXT NOT NULL DEFAULT '',
  channel TEXT NOT NULL DEFAULT ''
    CHECK (channel IN ('','wechat','alipay','bank','manual')),
  txn_id TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT '',
  is_refund INTEGER NOT NULL DEFAULT 0 CHECK (is_refund IN (0,1)),
  raw_json TEXT NOT NULL DEFAULT '',
  source_file TEXT NOT NULL DEFAULT '',
  source_hash TEXT NOT NULL DEFAULT '',
  dedup_key TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  UNIQUE (case_id, dedup_key)
);
CREATE INDEX IF NOT EXISTS idx_flow_case_date ON flows(case_id, occurred_date);
CREATE INDEX IF NOT EXISTS idx_flow_case_acct ON flows(case_id, account_id, occurred_date);
CREATE INDEX IF NOT EXISTS idx_flow_case_cp   ON flows(case_id, counterparty_account);
CREATE INDEX IF NOT EXISTS idx_flow_case_mask ON flows(case_id, counterparty_masked);
CREATE INDEX IF NOT EXISTS idx_flow_case_name ON flows(case_id, counterparty);

-- 导入批次：留文件名和哈希，重复导入能提示「这份导过」，而不是静默丢弃。
CREATE TABLE IF NOT EXISTS case_imports (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  case_id INTEGER NOT NULL REFERENCES cases(id) ON DELETE CASCADE,
  account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
  filename TEXT NOT NULL DEFAULT '',
  file_hash TEXT NOT NULL DEFAULT '',
  channel TEXT NOT NULL DEFAULT '',
  total_rows INTEGER NOT NULL DEFAULT 0,
  inserted_rows INTEGER NOT NULL DEFAULT 0,
  duplicate_rows INTEGER NOT NULL DEFAULT 0,
  skipped_rows INTEGER NOT NULL DEFAULT 0,
  errors_json TEXT NOT NULL DEFAULT '[]',
  reconcile_json TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS idx_cimp_case ON case_imports(case_id, id);
"""

_ready: set[str] = set()

# 后加的列：(表, 列, 定义)。只做 ADD COLUMN，够覆盖 P1→P2 期间的结构微调。
# 每次启动比对 PRAGMA，缺了就补，避免改结构就得删库重来。
_ADDED_COLUMNS = (
    ("flows", "counterparty_alias", "TEXT NOT NULL DEFAULT ''"),
    ("flows", "counterparty_masked", "TEXT NOT NULL DEFAULT ''"),
)


def _migrate(conn: sqlite3.Connection) -> None:
    for table, column, ddl in _ADDED_COLUMNS:
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def _connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


def init_db() -> None:
    """幂等建表。延迟到第一次访问案件库时执行，只用个人账本的人不会多出一个空文件。"""
    key = str(DB_PATH)
    if key in _ready:
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = _connect()
    try:
        conn.executescript(SCHEMA)
        _migrate(conn)
        conn.commit()
    finally:
        conn.close()
    _ready.add(key)


def get_conn() -> sqlite3.Connection:
    """拿到连接就一定能用：表结构在这里兜底，调用方不必记得先 init。"""
    init_db()
    return _connect()


def backup_db(tag: str = "case", keep: int = 10) -> str:
    """导入前落一份副本。案件数据比个人账本更不可重建，多一层保险。"""
    init_db()
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    if not DB_PATH.exists():
        return ""
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    dst_path = BACKUP_DIR / f"cases-{tag}-{ts}.db"
    src = sqlite3.connect(DB_PATH)
    try:
        dst = sqlite3.connect(dst_path)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    backups = sorted(BACKUP_DIR.glob(f"cases-{tag}-*.db"))
    for old in backups[:-keep]:
        try:
            old.unlink()
        except OSError:
            pass
    return str(dst_path)
