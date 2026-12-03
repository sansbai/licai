"""账户余额推算：锚点 + 流水。

余额(as_of) = 最近一个不晚于 as_of 的锚点余额 + 锚点之后到 as_of 的流水净额。
锚点是「某天结束时的真实余额」，一个账户可以有好几个（每次对账补一个），
所以导入新账单后余额会自动跟着变，不需要再手工改数字。

一条流水算不算某个账户的钱：
- 银行 / 现金：只看挂在它名下的流水，银行账单本身就是资金流水；
- 微信 / 支付宝：只是支付通道，账单里标着「建设银行储蓄卡」的消费其实是银行出的钱，
  这类行必须跳过，否则会和银行流水重复扣一次。
"""
from __future__ import annotations

import bisect
import datetime
import re

from . import db

CHANNEL_KINDS = ("wechat", "alipay")
_BLANK_PAY = ("", "/", "-", "—")


def _pay_owner(accounts: list[dict], pay_method: str) -> int | None:
    """这笔钱实际从哪个账户出。None = 没写支付方式（算记录账户），-1 = 认不出（花呗等）。"""
    pm = (pay_method or "").strip()
    if pm in _BLANK_PAY:
        return None
    for a in accounts:
        kw = (a.get("fund_keywords") or "").strip()
        if kw and re.search(kw, pm, re.I):
            return int(a["id"])
    return -1


def _flow(tx: dict, account: dict, owner: int | None) -> int:
    """这条流水对 account 余额的影响（分）。0 表示与它无关。"""
    if tx["direction"] == "transfer" and tx["to_account_id"] == account["id"]:
        return int(tx["amount_cents"])
    if tx["account_id"] != account["id"]:
        return 0
    if account["kind"] in CHANNEL_KINDS and owner not in (None, account["id"]):
        return 0
    if tx["direction"] == "income":
        return int(tx["amount_cents"])
    if tx["direction"] == "expense":
        return int(tx["amount_cents"]) if tx["is_refund"] else -int(tx["amount_cents"])
    return -int(tx["amount_cents"])


class _Series:
    """按日累加的前缀和，O(log n) 查任意区间合计。"""

    __slots__ = ("dates", "prefix")

    def __init__(self, daily: dict[str, int]):
        self.dates = sorted(daily)
        self.prefix = [0]
        for d in self.dates:
            self.prefix.append(self.prefix[-1] + daily[d])

    def between(self, after: str, upto: str) -> int:
        """左开右闭区间 (after, upto] 的合计。"""
        i = bisect.bisect_right(self.dates, after)
        j = bisect.bisect_right(self.dates, upto)
        return self.prefix[j] - self.prefix[i]


def _norm_at(value: str) -> str:
    """锚点存到秒。只给了日期就当成那天结束，免得和带时刻的流水比较时差一整天。"""
    v = (value or "").strip()
    return v + " 23:59:59" if len(v) == 10 else v


def _balance(anchors: list[tuple[str, int]], series: _Series, as_of: str) -> int:
    """锚点外的区间靠流水推：往后加、往前减。"""
    if not anchors:
        return 0
    i = bisect.bisect_right([a[0] for a in anchors], as_of) - 1
    if i < 0:
        at, cents = anchors[0]
        return cents - series.between(as_of, at)
    at, cents = anchors[i]
    return cents + series.between(at, as_of)


def _load():
    """一次性取出账户、锚点、流水，供本轮计算复用。"""
    with db.get_conn() as conn:
        accounts = [
            dict(r)
            for r in conn.execute(
                "SELECT id, name, kind, fund_keywords FROM accounts "
                "WHERE archived = 0 ORDER BY sort_order, id"
            )
        ]
        anchors: dict[int, list[tuple[str, int]]] = {}
        for r in conn.execute(
            "SELECT account_id, date, balance_cents FROM balance_anchors ORDER BY account_id, date"
        ):
            anchors.setdefault(int(r["account_id"]), []).append(
                (_norm_at(r["date"]), int(r["balance_cents"]))
            )
        txns = [
            dict(r)
            for r in conn.execute(
                "SELECT id, account_id, to_account_id, occurred_at, occurred_date, direction, "
                "amount_cents, is_refund, pay_method FROM transactions"
            )
        ]
    owner = {int(t["id"]): _pay_owner(accounts, t["pay_method"]) for t in txns}
    return accounts, anchors, txns, owner


def _daily_flows(accounts, txns, owner) -> dict[int, dict[str, int]]:
    """按「时刻」累加。同日多笔各占一个 key，前缀和照样能查。"""
    daily: dict[int, dict[str, int]] = {a["id"]: {} for a in accounts}
    for tx in txns:
        for a in accounts:
            v = _flow(tx, a, owner[tx["id"]])
            if v:
                bucket = daily[a["id"]]
                bucket[tx["occurred_at"]] = bucket.get(tx["occurred_at"], 0) + v
    return daily


def snapshot(as_of: str | None = None) -> dict:
    """as_of 当天收盘时各账户的余额（含明细，供前端展开）。"""
    day = as_of or datetime.date.today().isoformat()
    cutoff = _norm_at(day)
    accounts, anchors, txns, owner = _load()
    daily = _daily_flows(accounts, txns, owner)

    rows, total = [], 0
    for a in accounts:
        series = _Series(daily[a["id"]])
        bal = _balance(anchors.get(a["id"], []), series, cutoff)
        if a["kind"] == "cash" and bal == 0:
            continue                      # 没填过余额的现金账户不占位
        acc_anchors = anchors.get(a["id"], [])
        total += bal
        rows.append({
            "id": a["id"],
            "name": a["name"],
            "kind": a["kind"],
            "balance_cents": bal,
            "anchor_date": acc_anchors[-1][0] if acc_anchors else "",
            "anchor_cents": acc_anchors[-1][1] if acc_anchors else None,
            "anchor_count": len(acc_anchors),
            "last_flow_date": series.dates[-1][:10] if series.dates else "",
        })
    return {"as_of": day, "total_cents": total, "accounts": rows}


def history(date_from: str | None = None, date_to: str | None = None) -> dict:
    """按日的总资产曲线。缺数据的日子用前一天的余额平推。"""
    accounts, anchors, txns, owner = _load()
    daily = _daily_flows(accounts, txns, owner)
    series = {a["id"]: _Series(daily[a["id"]]) for a in accounts}

    all_dates = sorted({t["occurred_date"] for t in txns})
    today = datetime.date.today()
    start = date_from or (all_dates[0] if all_dates else today.isoformat())
    end = date_to or today.isoformat()
    d0 = datetime.date.fromisoformat(start)
    d1 = datetime.date.fromisoformat(end)
    if d1 < d0:
        d0, d1 = d1, d0

    points = []
    cursor = d0
    while cursor <= d1:
        label = cursor.isoformat()
        total = sum(
            _balance(anchors.get(a["id"], []), series[a["id"]], label + " 23:59:59")
            for a in accounts
        )
        points.append({"date": label, "total_cents": total})
        cursor += datetime.timedelta(days=1)

    # 标出锚点位置，前端据此在图上画竖线说明「从哪天起是真实余额」
    marks = [
        {"account": a["name"], "date": at[:10], "balance_cents": c}
        for a in accounts
        for at, c in anchors.get(a["id"], [])
        if start <= at[:10] <= end
    ]
    return {"start": start, "end": end, "points": points, "anchors": marks}


def set_anchor(account_id: int, date: str, balance_cents: int, note: str = "") -> None:
    """记一个锚点。同一天只留一个，再校准就覆盖——否则两个锚点会互相打架。"""
    at = _norm_at(date)
    with db.get_conn() as conn:
        row = conn.execute(
            "SELECT date FROM balance_anchors WHERE account_id = ? AND substr(date,1,10) = ?",
            (account_id, at[:10]),
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE balance_anchors SET date = ?, balance_cents = ?, note = ? "
                "WHERE account_id = ? AND date = ?",
                (at, int(balance_cents), note, account_id, row["date"]),
            )
        else:
            conn.execute(
                "INSERT INTO balance_anchors (account_id, date, balance_cents, note) VALUES (?,?,?,?)",
                (account_id, at, int(balance_cents), note),
            )


def list_anchors(account_id: int) -> list[dict]:
    with db.get_conn() as conn:
        return [
            dict(r)
            for r in conn.execute(
                "SELECT date, balance_cents, note FROM balance_anchors "
                "WHERE account_id = ? ORDER BY date DESC",
                (account_id,),
            )
        ]


def delete_anchor(account_id: int, date: str) -> None:
    with db.get_conn() as conn:
        conn.execute(
            "DELETE FROM balance_anchors WHERE account_id = ? AND date = ?", (account_id, date)
        )
