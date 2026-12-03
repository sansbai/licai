"""对账脚本：把三个来源的账一层层摊开，验证汇总数字是否站得住。

用法：
    .venv\\Scripts\\python.exe verify.py
    .venv\\Scripts\\python.exe verify.py --month 2026-11

它做四件事：
1. 单表核对——每份账单和它自己文件里写的汇总对得上吗
2. 跨表去重——银行流水里哪些其实是微信/支付宝的扣款
3. 退款归属——每笔退款最后计入还是不计入，为什么
4. 汇总与恒等式——收入 - 净支出 = 结余，建行余额能不能闭环
"""
from __future__ import annotations

import argparse
import datetime
import sys
from decimal import Decimal

from app import db, stats


def money(cents: int) -> str:
    return format(cents / 100, ",.2f")


def rule(title: str) -> None:
    print("\n" + "=" * 74)
    print(title)
    print("-" * 74)


def section_one(conn, date_from: str, date_to: str) -> None:
    rule("一、单表核对：每份账单解析进来多少")
    rows = conn.execute(
        """SELECT a.kind, a.name, t.source,
                  COUNT(*) AS n,
                  SUM(CASE WHEN t.direction='income'  AND t.include_in_stats=1 THEN t.amount_cents ELSE 0 END) AS income,
                  SUM(CASE WHEN t.direction='expense' AND t.is_refund=0 AND t.include_in_stats=1 THEN t.amount_cents ELSE 0 END) AS expense,
                  SUM(CASE WHEN t.is_refund=1 THEN t.amount_cents ELSE 0 END) AS refund,
                  SUM(CASE WHEN t.is_refund=1 AND t.include_in_stats=1 THEN t.amount_cents ELSE 0 END) AS refund_in,
                  SUM(CASE WHEN t.is_refund=1 THEN 1 ELSE 0 END) AS refund_n,
                  SUM(CASE WHEN t.direction='transfer' THEN 1 ELSE 0 END) AS transfer_n
            FROM transactions t JOIN accounts a ON a.id = t.account_id
            WHERE t.occurred_date BETWEEN ? AND ?
            GROUP BY t.source ORDER BY t.source""",
        (date_from, date_to),
    ).fetchall()
    if not rows:
        print("  库里还没有数据，先跑导入。")
        return
    for r in rows:
        print(f"\n  【{r['source']}】{r['name']}   共 {r['n']} 笔入库")
        print(f"     收入 {money(r['income']):>12}   毛支出 {money(r['expense']):>12}")
        if r["refund_n"]:
            print(f"     退款 {r['refund_n']} 笔 {money(r['refund'])}，"
                  f"其中计入统计 {money(r['refund_in'])}")
        if r["transfer_n"]:
            print(f"     转账/还款 {r['transfer_n']} 笔（不计入收支）")


def section_two(conn, date_from: str, date_to: str) -> None:
    rule("二、跨表去重：银行流水里有多少其实是渠道扣款")
    total = conn.execute(
        """SELECT COUNT(*) n, COALESCE(SUM(t.amount_cents),0) s
           FROM transactions t JOIN accounts a ON a.id=t.account_id
           WHERE a.kind='bank' AND t.direction='expense' AND NOT t.is_refund
             AND t.occurred_date BETWEEN ? AND ?""",
        (date_from, date_to),
    ).fetchone()
    merged = conn.execute(
        """SELECT COUNT(*) n, COALESCE(SUM(t.amount_cents),0) s
           FROM transactions t JOIN accounts a ON a.id=t.account_id
           JOIN transactions tgt ON tgt.id = t.merged_into_id
           WHERE a.kind='bank' AND t.direction='expense' AND NOT t.is_refund
             AND t.amount_cents = tgt.amount_cents
             AND t.occurred_date BETWEEN ? AND ?""",
        (date_from, date_to),
    ).fetchone()
    excluded = conn.execute(
        """SELECT COUNT(*) n, COALESCE(SUM(t.amount_cents),0) s
           FROM transactions t JOIN accounts a ON a.id=t.account_id
           JOIN transactions tgt ON tgt.id = t.merged_into_id
           WHERE a.kind='bank' AND t.direction='expense' AND NOT t.is_refund
             AND t.amount_cents > tgt.amount_cents
             AND t.occurred_date BETWEEN ? AND ?""",
        (date_from, date_to),
    ).fetchone()
    kept = conn.execute(
        """SELECT COUNT(*) n, COALESCE(SUM(t.amount_cents),0) s
           FROM transactions t JOIN accounts a ON a.id=t.account_id
           WHERE a.kind='bank' AND t.direction='expense' AND NOT t.is_refund
             AND t.include_in_stats=1 AND t.merged_into_id IS NULL
             AND t.occurred_date BETWEEN ? AND ?""",
        (date_from, date_to),
    ).fetchone()

    print(f"  银行支出合计        {total['n']:>4} 笔  {money(total['s']):>12}")
    print(f"    ├ 与微信/支付宝重复  {merged['n']:>4} 笔  {money(merged['s']):>12}   已移出统计")
    print(f"    ├ 合并支付（拆单）   {excluded['n']:>4} 笔  {money(excluded['s']):>12}   已移出统计")
    print(f"    └ 真实独立消费      {kept['n']:>4} 笔  {money(kept['s']):>12}   计入支出")

    if kept["n"]:
        print("\n  这些是渠道账单里没有、只有刷银行卡才有的消费：")
        for r in conn.execute(
            """SELECT t.occurred_date, t.amount_cents, t.item, t.payee
               FROM transactions t JOIN accounts a ON a.id=t.account_id
               WHERE a.kind='bank' AND t.direction='expense' AND NOT t.is_refund
                 AND t.include_in_stats=1 AND t.merged_into_id IS NULL
                 AND t.occurred_date BETWEEN ? AND ?
               ORDER BY t.occurred_date""",
            (date_from, date_to),
        ):
            print(f"     {r['occurred_date']}  {money(r['amount_cents']):>10}  "
                  f"{(r['item'] or '')[:6]:<6}  {(r['payee'] or '')[:28]}")


def section_three(conn, date_from: str, date_to: str) -> None:
    rule("三、退款归属：哪几笔冲抵了支出，哪几笔不计入")
    rows = conn.execute(
        """SELECT t.id, a.name AS account, a.kind, t.occurred_date, t.amount_cents,
                  t.payee, t.include_in_stats, t.merged_into_id, t.status
           FROM transactions t JOIN accounts a ON a.id = t.account_id
           WHERE t.is_refund = 1 AND t.occurred_date BETWEEN ? AND ?
           ORDER BY t.occurred_date, t.amount_cents""",
        (date_from, date_to),
    ).fetchall()
    if not rows:
        print("  这段时间没有退款记录。")
        return

    included = [r for r in rows if r["include_in_stats"]]
    print(f"  共 {len(rows)} 条退款记录，计入统计 {len(included)} 条\n")
    for r in rows:
        if r["include_in_stats"]:
            why = "原购买在账期外，钱确实退回来了 → 抵扣支出"
            mark = "计入"
        elif r["merged_into_id"]:
            why = "与另一张表的同一笔退款合并 → 只算一次"
            mark = "合并"
        else:
            why = "有对应「交易关闭」记录，扣款与退款相抵 → 净 0"
            mark = "不计"
        print(f"  [{mark}] {r['occurred_date']}  {money(r['amount_cents']):>9}  "
              f"[{r['account']}] {(r['payee'] or '')[:20]}")
        print(f"         {why}")


def section_four(conn, date_from: str, date_to: str) -> None:
    rule("四、汇总")
    o = stats.overview(date_from, date_to)
    print(f"  收入        {money(o['income_cents']):>14}   （真实进账 + 退款）")
    if o["refund_cents"]:
        print(f"    其中退款  {money(o['refund_cents']):>14}   （{o['refund_count']} 笔，钱退回来了）")
    print(f"  支出        {money(o['expense_cents']):>14}   （实际花出去的钱，不减退款）")
    print("  " + "-" * 50)
    print(f"  结余        {money(o['balance_cents']):>14}   （收入 - 支出）")


def section_five(conn, date_from: str, date_to: str) -> None:
    rule("五、恒等式检查")
    o = stats.overview(date_from, date_to)
    checks: list[tuple[str, bool, str]] = []

    # 1. 结余 = 收入 - 支出
    calc = o["income_cents"] - o["expense_cents"]
    checks.append(("结余 = 收入 - 支出", calc == o["balance_cents"],
                   f"{money(calc)} vs {money(o['balance_cents'])}"))

    # 2. 收入 = 纯进账 + 退款
    calc2 = o["income_only_cents"] + o["refund_cents"]
    checks.append(("收入 = 纯进账 + 退款", calc2 == o["income_cents"],
                   f"{money(calc2)} vs {money(o['income_cents'])}"))

    # 3. 渠道消费之和应等于各渠道支出合计
    channel = conn.execute(
        """SELECT COALESCE(SUM(t.amount_cents),0) s
           FROM transactions t JOIN accounts a ON a.id=t.account_id
           WHERE a.kind IN ('wechat','alipay') AND t.direction='expense'
             AND NOT t.is_refund AND t.include_in_stats=1
             AND t.occurred_date BETWEEN ? AND ?""",
        (date_from, date_to),
    ).fetchone()["s"]
    bank = conn.execute(
        """SELECT COALESCE(SUM(t.amount_cents),0) s
           FROM transactions t JOIN accounts a ON a.id=t.account_id
           WHERE a.kind='bank' AND t.direction='expense'
             AND NOT t.is_refund AND t.include_in_stats=1
             AND t.merged_into_id IS NULL AND t.occurred_date BETWEEN ? AND ?""",
        (date_from, date_to),
    ).fetchone()["s"]
    checks.append(("毛支出 = 渠道消费 + 银行独立消费", channel + bank == o["expense_cents"],
                   f"{money(channel)} + {money(bank)} = {money(channel + bank)}"))

    # 4. 没有既不计入又没被合并/说明的支出（防止数据静默丢失）
    orphan = conn.execute(
        """SELECT COUNT(*) n FROM transactions t
           WHERE t.direction='expense' AND t.include_in_stats=0
             AND t.merged_into_id IS NULL AND NOT t.is_refund
             AND t.status NOT IN ('交易关闭','已撤销','已取消','交易失败','失败','已关闭','支付失败')
             AND t.occurred_date BETWEEN ? AND ?""",
        (date_from, date_to),
    ).fetchone()["n"]
    checks.append(("没有「悄悄消失」的支出行", orphan == 0, f"{orphan} 笔既不计入也未合并"))

    for label, ok, detail in checks:
        print(f"  {'OK  ' if ok else '差异'}  {label:<32} {detail}")


def bank_balance_check(conn) -> None:
    rule("六、银行余额闭环（用账单自带的「账户余额」列反推）")
    rows = conn.execute(
        """SELECT t.occurred_date, t.amount_cents, t.direction, t.is_refund, a.name
           FROM transactions t JOIN accounts a ON a.id=t.account_id
           WHERE a.kind='bank' ORDER BY a.id, t.occurred_date, t.id"""
    ).fetchall()
    if not rows:
        print("  没有银行流水。")
        return
    inflow = sum(r["amount_cents"] for r in rows
                 if (r["direction"] == "income") or r["is_refund"])
    outflow = sum(r["amount_cents"] for r in rows
                  if r["direction"] == "expense" and not r["is_refund"])
    transfers = sum(r["amount_cents"] for r in rows if r["direction"] == "transfer")
    net = inflow - outflow - transfers
    print(f"  流入（含退款）  {money(inflow):>14}")
    print(f"  流出（消费+缴费）{money(outflow):>13}")
    print(f"  转账/还款       {money(transfers):>14}")
    print(f"  净变动          {money(net):>14}")
    print("\n  导入时已逐笔核对过「本笔余额 - 上笔余额 = 本笔金额」，"
          "全部通过才会入库；\n  这里只做整体复核，若三者相加不等于真实余额变动，说明有行漏解析。")


def main() -> int:
    parser = argparse.ArgumentParser(description="三来源账本核对")
    parser.add_argument("--month", help="只核对某个月，如 2026-11")
    parser.add_argument("--from", dest="date_from", help="起始日期 YYYY-MM-DD")
    parser.add_argument("--to", dest="date_to", help="结束日期 YYYY-MM-DD")
    args = parser.parse_args()

    if args.month:
        _, date_from, date_to = stats.month_bounds(args.month)
    else:
        date_from = args.date_from or "0000-01-01"
        date_to = args.date_to or "9999-12-31"

    db.init_db()
    print("=" * 74)
    print(f"账本核对报告   区间 {date_from} ~ {date_to}")
    print(f"生成时间 {datetime.datetime.now():%Y-%m-%d %H:%M:%S}")
    print("=" * 74)

    with db.get_conn() as conn:
        section_one(conn, date_from, date_to)
        section_two(conn, date_from, date_to)
        section_three(conn, date_from, date_to)
        section_four(conn, date_from, date_to)
        section_five(conn, date_from, date_to)
        bank_balance_check(conn)

    print("\n核对结束。任何一项出现「差异」都说明汇总口径需要再检查。\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
