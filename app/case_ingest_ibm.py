"""IBM AML 基准数据导入（HI-Small）。

和 `case_ingest.parse_case_file` 的模型不一样：那边是「一份文件 = 一个账户的账单」，
这边一份文件是「所有账户之间的转账」，每行同时有付款方和收款方。所以不能走
`locate_header` / `normalize`，得单独写一条路。

导入按「一次洗钱尝试涉及的账户」拆案件。HI-Small 有 51.5 万账户、507 万行，整份
塞进一个案件既装不下也没法看；一次尝试只有几个到几十个账户，正好是一个可读的
小案件，口径也和 `eval_ibm.py` 一致。

三条口径是有意定的：

1. **账户键带银行前缀**（`bank:acct`）。HI-Small 的账号在不同银行间会重号，而
   `case_repo.add_account` 按 `account_no` 逻辑唯一，不带前缀会撞车。
2. **双边都落流水。** 付款方一条 expense、收款方一条 income，内部转账在两份流水
   里各一条——这正是真实案件的样子（每张卡一份完整流水），重复计数由
   `analysis.Graph._dedup_internal()` 合并。
3. **内部转账两侧金额统一用付款方金额。** 跨币种时 Amount Paid 和 Amount Received
   不同，而 `_dedup_internal()` 按（付款方, 收款方, 时间, 金额）合并，金额不同就
   合不上、会重复计数。原始两侧金额和币种留在 raw_json 里。

**不导入 `Is Laundering` 标签。** 产品的输入是真实流水，没有标签；界面上显示标签
会让人误以为系统能标出洗钱。标签只在 `eval_ibm.py` 里用。原始行含标签，留在
raw_json 里可追溯。

用法：
    python -m app.case_ingest_ibm --list
    python -m app.case_ingest_ibm --attempt 12
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path

from . import case_repo

# HI-Small_Trans.csv 的列。注意表头里两个 Account 同名，只能按下标取。
C_TS, C_FBANK, C_FACC, C_TBANK, C_TACC = 0, 1, 2, 3, 4
C_AMT_RECV, C_CUR_RECV, C_AMT_PAID, C_CUR_PAID = 5, 6, 7, 8
C_FORMAT, C_LABEL = 9, 10

DEFAULT_TRANS = "samples/HI-Small_Trans.csv"
DEFAULT_PATTERNS = "data/bench/ibm-hi-small/HI-Small_Patterns.txt"


def akey(bank: str, acct: str) -> str:
    """账户全局键。HI-Small 的账号在不同银行间会重号，必须带银行前缀。"""
    return f"{bank.strip()}:{acct.strip()}"


def to_iso(ts: str) -> str:
    """'2022/09/01 00:20' -> '2022-09-01 00:20:00'（analysis._parse_time 吃 ISO）。"""
    return ts.strip().replace("/", "-") + ":00"


def cents(text: str) -> int:
    return int(round(float(text) * 100))


def _file_hash(path: str | Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        while chunk := fh.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


# --------------------------------------------------------------------------- 真值

def load_attempts(path: str | Path) -> list[dict]:
    """解析 HI-Small_Patterns.txt：BEGIN / 11 字段行 / END。"""
    out: list[dict] = []
    cur = None
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if not s or s.startswith("END"):
                continue
            if s.startswith("BEGIN LAUNDERING ATTEMPT"):
                head = s[len("BEGIN LAUNDERING ATTEMPT - "):]
                kind, _, param = head.partition(":")
                cur = {"type": kind.strip(), "param": param.strip(), "rows": []}
                out.append(cur)
            elif cur is not None:
                cur["rows"].append(s.split(","))
    for i, a in enumerate(out):
        a["idx"] = i
        a["accounts"] = sorted(
            {akey(r[C_FBANK], r[C_FACC]) for r in a["rows"]}
            | {akey(r[C_TBANK], r[C_TACC]) for r in a["rows"]}
        )
        a["first_day"] = min(r[C_TS][:10] for r in a["rows"])
        a["last_day"] = max(r[C_TS][:10] for r in a["rows"])
    return out


# --------------------------------------------------------------------------- 扫描

def scan_accounts(trans_path: str | Path, accounts: set[str], *,
                  date_from: str = "", date_to: str = "") -> dict:
    """扫 Trans.csv，只取和给定账户集合相关的行，产出按账户分组的流水。

    账户集合之外的对手方只作为 counterparty 出现，不建账户实体——这和真实案件
    一样：涉案卡的流水是全的，对手方只有名字和账号。
    """
    by_account: dict[str, list[dict]] = {k: [] for k in accounts}
    raw_rows: list[list[str]] = []
    meta = {"scanned": 0, "bad_fields": 0, "matched": 0, "emitted": 0,
            "internal": 0, "self_rows": 0, "fx_rows": 0, "labeled_matched": 0}

    with open(trans_path, encoding="utf-8", newline="") as fh:
        fh.readline()  # 表头
        for line_no, line in enumerate(fh, start=2):
            p = line.rstrip("\n").split(",")
            if len(p) != 11:
                meta["bad_fields"] += 1
                continue
            meta["scanned"] += 1

            sender = akey(p[C_FBANK], p[C_FACC])
            receiver = akey(p[C_TBANK], p[C_TACC])
            hit_s = sender in accounts
            hit_r = receiver in accounts
            if not hit_s and not hit_r:
                continue

            day = p[C_TS][:10]
            if date_from and day < date_from:
                continue
            if date_to and day > date_to:
                continue
            meta["matched"] += 1
            if p[C_LABEL] == "1":
                meta["labeled_matched"] += 1

            self_row = sender == receiver
            internal = hit_s and hit_r and not self_row
            if self_row:
                meta["self_rows"] += 1
            if internal:
                meta["internal"] += 1
            if p[C_CUR_RECV] != p[C_CUR_PAID]:
                meta["fx_rows"] += 1

            ts = to_iso(p[C_TS])
            paid = cents(p[C_AMT_PAID])
            recv = cents(p[C_AMT_RECV])
            fmt = p[C_FORMAT].strip()

            raw_rows.append(p)
            line_idx = len(raw_rows)

            for side, me, other, hit in (("out", sender, receiver, hit_s),
                                         ("in", receiver, sender, hit_r)):
                if not hit:
                    continue
                if self_row and side == "in":
                    continue  # 自转账只落一条，方向记为转出
                if internal:
                    amount = paid  # 两侧统一，否则 _dedup_internal 合不上
                else:
                    amount = paid if side == "out" else recv
                cur = p[C_CUR_PAID] if side == "out" else p[C_CUR_RECV]
                by_account[me].append({
                    "occurred_at": ts,
                    "direction": "expense" if side == "out" else "income",
                    "amount_cents": amount,
                    "balance_cents": None,
                    "counterparty": "",
                    "counterparty_alias": "",
                    "counterparty_account": other,
                    "counterparty_masked": "",
                    "summary": f"{fmt} / {cur.strip()}",
                    "txn_id": "",
                    "status": "",
                    "is_refund": 0,
                    "dedup_key": f"ibm:{line_no}:{side}",
                    "line": line_idx,
                })
                meta["emitted"] += 1

    return {"by_account": by_account, "raw_rows": raw_rows, "meta": meta}


# --------------------------------------------------------------------------- 建案

def build_case(trans_path: str | Path, patterns_path: str | Path, attempt_idx: int, *,
               name: str = "", note: str = "") -> dict:
    """按一次洗钱尝试建一个案件，把涉及账户的全部流水导进去。"""
    attempts = load_attempts(patterns_path)
    if not 0 <= attempt_idx < len(attempts):
        raise IndexError(f"尝试序号 {attempt_idx} 超出范围（共 {len(attempts)} 次）")
    att = attempts[attempt_idx]
    accounts = set(att["accounts"])

    parsed = scan_accounts(trans_path, accounts)
    file_hash = _file_hash(trans_path)
    filename = Path(trans_path).name

    case_name = name or f"HI-Small 尝试 #{attempt_idx}（{att['type']}）"
    case_note = note or (
        f"IBM AML HI-Small 基准，尝试 #{attempt_idx}，类型 {att['type']}，"
        f"{att['first_day']} 至 {att['last_day']}，{len(accounts)} 个账户。"
        f"标签未导入，仅用于 eval_ibm.py 评估。"
    )
    case_id = case_repo.create_case(case_name, note=case_note)

    per_account = []
    for key in sorted(accounts):
        acc = case_repo.add_account(case_id, account_no=key, kind="bank",
                                    bank=key.split(":")[0], role="suspect")
        items = parsed["by_account"].get(key, [])
        inserted, dup = case_repo.insert_flows(
            case_id, acc["id"], items,
            filename=filename, file_hash=file_hash, channel="bank",
            raw_rows=parsed["raw_rows"],
        )
        case_repo.log_import(
            case_id, acc["id"], filename=filename, file_hash=file_hash,
            channel="bank", total_rows=len(items), inserted_rows=inserted,
            duplicate_rows=dup, reconcile=parsed["meta"],
        )
        per_account.append({"account_no": key, "account_id": acc["id"],
                            "rows": len(items), "inserted": inserted, "dup": dup})

    return {"case_id": case_id, "name": case_name, "attempt": att["idx"],
            "type": att["type"], "first_day": att["first_day"],
            "last_day": att["last_day"], "accounts": per_account,
            "meta": parsed["meta"]}


# --------------------------------------------------------------------------- 命令行

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="把 IBM AML HI-Small 的一次洗钱尝试导入成案件")
    ap.add_argument("--trans", default=DEFAULT_TRANS, help="HI-Small_Trans.csv 路径")
    ap.add_argument("--patterns", default=DEFAULT_PATTERNS, help="HI-Small_Patterns.txt 路径")
    ap.add_argument("--attempt", type=int, help="尝试序号，从 0 开始")
    ap.add_argument("--list", action="store_true", help="只列出尝试，不导入")
    ap.add_argument("--name", default="", help="案件名，默认按尝试序号生成")
    args = ap.parse_args(argv)

    attempts = load_attempts(args.patterns)
    if args.list or args.attempt is None:
        print(f"共 {len(attempts)} 次洗钱尝试")
        for a in attempts[:20]:
            print(f"  #{a['idx']:3d}  {a['type']:16s} {a['first_day']}  "
                  f"{len(a['accounts']):3d} 个账户  {len(a['rows']):4d} 笔")
        if len(attempts) > 20:
            print(f"  …… 还有 {len(attempts) - 20} 次")
        return 0

    r = build_case(args.trans, args.patterns, args.attempt, name=args.name)
    m = r["meta"]
    print(f"案件 #{r['case_id']}：{r['name']}")
    print(f"  尝试类型 {r['type']}，{r['first_day']} 至 {r['last_day']}")
    print(f"  扫描 {m['scanned']:,} 行，命中 {m['matched']:,} 行，产出 {m['emitted']:,} 条流水")
    print(f"  内部转账 {m['internal']:,} 笔，自转账 {m['self_rows']:,} 笔，"
          f"跨币种 {m['fx_rows']:,} 笔")
    print(f"  账户 {len(r['accounts'])} 个：")
    for a in r["accounts"]:
        print(f"    {a['account_no']:24s} {a['inserted']:6,d} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
