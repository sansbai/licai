"""按最新分类规则重跑一遍已有交易，只改 category_id，不动金额、归属和统计标记。

用法：
    .venv\\Scripts\\python.exe recategorize.py          # 干跑，只看会怎么变
    .venv\\Scripts\\python.exe recategorize.py --apply  # 真正写库

支付宝的「交易分类」列没有落在库里，这里从原始 csv 按订单号回捞一份，
保证重算时 evb 的判定条件跟重新导入完全一致。
"""
from __future__ import annotations

import argparse
import csv
import io
from collections import Counter, defaultdict
from pathlib import Path

from app import db, ingest

BASE_DIR = Path(__file__).resolve().parent
ALIPAY_FILE = BASE_DIR / "samples" / "支付宝交易明细(20260901-20261201).csv"


def load_alipay_raw(path: Path) -> dict[str, str]:
    """{交易订单号: 交易分类}，读不出来就返回空表，退化成纯关键词判断。"""
    if not path.exists():
        return {}
    raw = path.read_bytes()
    text = ""
    for enc in ("utf-8-sig", "gbk", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not text:
        return {}

    rows = list(csv.reader(io.StringIO(text)))
    header_idx = next((i for i, r in enumerate(rows) if any("交易时间" in c for c in r)), None)
    if header_idx is None:
        return {}
    head = rows[header_idx]
    try:
        i_cat, i_ord = head.index("交易分类"), head.index("交易订单号")
    except ValueError:
        return {}

    out: dict[str, str] = {}
    for row in rows[header_idx + 1:]:
        if len(row) <= max(i_cat, i_ord):
            continue
        order_id, cat = row[i_ord].strip(), row[i_cat].strip()
        if order_id:
            out[order_id] = cat
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真正写入数据库")
    args = ap.parse_args()

    db.init_db()  # 先把类别体系迁移到位
    raw_map = load_alipay_raw(ALIPAY_FILE)
    print(f"支付宝原始分类回捞：{len(raw_map)} 条")

    with db.get_conn() as conn:
        id_to_name = {int(r["id"]): r["name"] for r in conn.execute("SELECT id, name FROM categories")}
        name_to_id = {v: k for k, v in id_to_name.items()}

        rows = conn.execute(
            """SELECT id, direction, payee, item, source, source_txn_id, is_refund, category_id
               FROM transactions ORDER BY id"""
        ).fetchall()

        moves: Counter[tuple[str, str]] = Counter()
        details: dict[tuple[str, str], list[str]] = defaultdict(list)
        changed = 0

        for r in rows:
            if r["direction"] == "transfer" or r["is_refund"]:
                continue  # 转账和退款行不挂类别，维持原状
            raw = raw_map.get(r["source_txn_id"], "") if r["source"] == "alipay" else ""
            name = ingest._guess_category(r["direction"], r["payee"], r["item"], raw, r["source"])
            new_id = name_to_id.get(name)
            if new_id is None:
                print(f"  ! 类别不存在，跳过：{name}（id={r['id']}）")
                continue
            if new_id == r["category_id"]:
                continue
            old_name = id_to_name.get(int(r["category_id"]), "未分类") if r["category_id"] else "未分类"
            moves[(old_name, name)] += 1
            if len(details[(old_name, name)]) < 3:
                details[(old_name, name)].append(f"{r['payee'][:14]} {r['item'][:18]}".strip())
            changed += 1
            if args.apply:
                conn.execute("UPDATE transactions SET category_id = ? WHERE id = ?", (new_id, r["id"]))

        print(f"\n需要调整：{changed} 笔" + ("" if args.apply else "（干跑，未写库）"))
        for (old, new), n in moves.most_common():
            print(f"  {old:>6} → {new:<8} {n:>3} 笔   例：{' / '.join(details[(old, new)])}")

        if args.apply:
            conn.commit()
            print("\n已写库。")


if __name__ == "__main__":
    main()
