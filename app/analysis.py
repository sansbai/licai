"""案件资金分析：把几十万条流水压成一份能看的线索清单。

三条原则，写死在代码里，因为它们是这套工具能不能被用于办案的前提：

1. **只做统计与图计算，不下定性结论。** 输出「这个账户值得看」和「凭什么」，
   不输出「这个人是同伙」。定性是人的事，工具越界就是错案源头。
2. **每个分数都要能被追问。** 所有分值附带支撑它的笔数和金额，办案时能指着
   某一笔说「因为这条」，而不是「系统说它可疑」。
3. **公共节点必须降权。** 外卖平台、财付通、支付宝这类节点几乎和每个人都交易，
   不降权的话任意两个账户都「高度重合」，输出的线索全是噪音——这一条决定
   共同对手方这个功能到底能不能用。

依赖只有标准库。案件数据不出本机，也就不该引入任何需要联网的东西。
"""
from __future__ import annotations

import datetime
import math

from . import case_db

# 同刻汇入的时间窗（分钟）。真实案件中水房归集通常在几十分钟内完成。
SYNC_WINDOW_MIN = 60
# 快进快出的判定：流入后多久内转出算「过账」
PASS_THROUGH_HOURS = 24
# 即时转出：更严格的窗口，单独作为一个信号
FAST_OUT_MIN = 60
# 对手方关联到多少张卡以上，才可能是公共节点
PUBLIC_MIN_DEGREE = 3
# 平台类对手方：名字命中就算公共节点，不看关联了几张卡。
# 只靠度数判断在小案子里会失灵——3 张卡的案子里，美团只连了 2 张，度数为 2，
# 但它显然不是「两个人之间的私人通道」。这类节点必须无条件降权。
PLATFORM_WORDS = (
    "美团", "饿了么", "大众点评", "财付通", "支付宝", "微信", "京东", "淘宝", "天猫",
    "拼多多", "抖音", "快手", "滴滴", "高德", "携程", "12306", "中国移动", "中国联通",
    "中国电信", "国家电网", "中石化", "中石油", "银联", "网联", "银行", "保险", "证券",
    "医院", "学院", "大学", "学校", "税务", "社保", "公积金", "物业", "电力", "水务",
)
# 公共节点的权重折扣。它们是背景噪音，不该成为「两个人有关系」的证据。
PUBLIC_DISCOUNT = 0.25
# 备注里的敏感词，帮信、跑分案件的高频词
SENSITIVE_WORDS = ("佣金", "好处费", "租金", "刷单", "跑分", "代付", "兼职",
                   "日结", "返利", "提成", "服务费", "手续费", "押金", "保证金")


# --------------------------------------------------------------------------- 读取

def _cp_key(flow: dict) -> tuple[str, str]:
    """对手方身份键与可靠度。和 case_repo.cp_key_sql 必须保持同一口径。"""
    if flow["counterparty_account"]:
        return flow["counterparty_account"], "account"
    if flow["counterparty_masked"]:
        return f"{flow['counterparty_masked']}/{flow['counterparty']}", "masked"
    return flow["counterparty"], "name"


def _parse_time(text: str) -> datetime.datetime | None:
    try:
        return datetime.datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def load_case(case_id: int) -> dict:
    """一次性把案件读进内存。10 万条约 50MB，比逐条查库快两个数量级。"""
    with case_db.get_conn() as conn:
        accounts = conn.execute(
            """SELECT a.id, a.account_no, a.kind, a.bank, a.holder,
                      ca.role, s.name AS subject_name
               FROM case_accounts ca
               JOIN accounts a ON a.id = ca.account_id
               LEFT JOIN subjects s ON s.id = ca.subject_id
               WHERE ca.case_id = ? ORDER BY a.id""",
            (case_id,),
        ).fetchall()
        flows = conn.execute(
            """SELECT id, account_id, occurred_at, direction, amount_cents,
                      counterparty, counterparty_alias, counterparty_account,
                      counterparty_masked, summary, is_refund, status
               FROM flows WHERE case_id = ? ORDER BY occurred_at, id""",
            (case_id,),
        ).fetchall()
    return {"accounts": [dict(a) for a in accounts], "flows": [dict(f) for f in flows]}


def account_label(account: dict) -> str:
    tail = (account.get("account_no") or "")[-4:]
    name = account.get("subject_name") or account.get("holder") or account.get("bank") or "未命名"
    return f"{name}·{tail}" if tail else name


# --------------------------------------------------------------------------- 时间粒度

def _date_only_accounts(flows: list[dict]) -> set[int]:
    """哪些账户的流水只有日期、没有时分秒。

    银行导出的流水经常是这样，微信支付宝有完整时间。混在一个案子里的时候，
    按整案统一口径判断会出错：银行那一侧的「0 点」不是半夜交易，也不该按分钟
    去和微信的流水对齐。所以口径必须按账户区分。
    """
    stats: dict[int, list[int]] = {}
    for f in flows:
        row = stats.setdefault(f["account_id"], [0, 0])
        row[1] += 1
        if len(f["occurred_at"]) >= 19 and f["occurred_at"][11:19] == "00:00:00":
            row[0] += 1
    return {aid for aid, (zero, total) in stats.items() if total and zero > total * 0.5}


# --------------------------------------------------------------------------- 聚合

def _build(accounts: list[dict], flows: list[dict],
           date_only: set[int] | None = None) -> tuple[dict, dict]:
    date_only = date_only or set()
    by_cp: dict[str, dict] = {}
    by_acct: dict[int, dict] = {}

    for a in accounts:
        by_acct[a["id"]] = {
            "id": a["id"], "label": account_label(a), "account_no": a.get("account_no") or "",
            "holder": a.get("holder") or "", "bank": a.get("bank") or "",
            "kind": a.get("kind") or "", "role": a.get("role") or "unknown",
            "in_count": 0, "out_count": 0, "in_cents": 0, "out_cents": 0,
            "cps": set(), "night": 0, "round": 0, "sensitive": 0,
            "small_in": 0, "inflows": [], "outflows": [], "days": set(),
        }

    for f in flows:
        key, level = _cp_key(f)
        if key:
            node = by_cp.get(key)
            if node is None:
                node = by_cp[key] = {
                    "key": key, "level": level,
                    "name": f["counterparty"] or (f["counterparty_masked"] or ""),
                    "alias": f["counterparty_alias"] or "",
                    "accounts": set(), "count": 0, "in_cents": 0, "out_cents": 0,
                    "first": f["occurred_at"], "last": f["occurred_at"],
                }
            node["count"] += 1
            node["accounts"].add(f["account_id"])
            if f["direction"] == "income":
                node["in_cents"] += f["amount_cents"]  # 钱从案件账户流向对手方
            elif f["direction"] == "expense":
                node["out_cents"] += f["amount_cents"]
            if f["occurred_at"] < node["first"]:
                node["first"] = f["occurred_at"]
            if f["occurred_at"] > node["last"]:
                node["last"] = f["occurred_at"]
            stat = by_acct.get(f["account_id"])
            if stat is not None:
                stat["cps"].add(key)

        stat = by_acct.get(f["account_id"])
        if stat is None:
            continue
        amount = f["amount_cents"]
        stat["days"].add(f["occurred_at"][:10])
        ts = _parse_time(f["occurred_at"])
        if f["direction"] == "income" and not f["is_refund"]:
            stat["in_count"] += 1
            stat["in_cents"] += amount
            if ts:
                stat["inflows"].append((ts, amount, f))
            if amount <= 50000:
                stat["small_in"] += 1
        elif f["direction"] == "expense" and not f["is_refund"]:
            stat["out_count"] += 1
            stat["out_cents"] += amount
            if ts:
                stat["outflows"].append((ts, amount, f))
        if (ts and ts.hour < 6 and ts.strftime("%H:%M:%S") != "00:00:00"
                and f["account_id"] not in date_only):
            stat["night"] += 1
        if amount >= 10000 and amount % 10000 == 0:
            stat["round"] += 1
        text = f"{f['summary'] or ''}{f['counterparty'] or ''}"
        if any(word in text for word in SENSITIVE_WORDS):
            stat["sensitive"] += 1

    return by_cp, by_acct


def _is_platform(name: str) -> bool:
    return any(word in (name or "") for word in PLATFORM_WORDS)


def _public_nodes(by_cp: dict, account_count: int) -> dict[str, float]:
    """算对手方的「公共程度」并给出降权系数。

    两条判断并用：
    - 名字命中平台词（美团、银行、中国移动）→ 直接算公共节点。这类节点在
      任何两个人的账单里都会出现，和信息量无关。
    - 关联卡数达到案件账户总数的一半以上且至少 3 张 → 数据驱动地算公共节点。
      有些私人账户被拿来当收款码，实际是半个平台，名字看不出来，只能靠度数发现。

    权重本身用 IDF：连的卡越多，说明「这两个人有关联」的能力越弱。
    """
    weights: dict[str, float] = {}
    total = max(1, account_count)
    for key, node in by_cp.items():
        degree = len(node["accounts"])
        node["degree"] = degree
        platform = _is_platform(node["name"])
        wide = degree >= PUBLIC_MIN_DEGREE and degree >= total * 0.5
        node["is_public"] = bool(platform or wide)
        weight = math.log(1 + total / (1 + degree))
        if node["is_public"]:
            weight *= PUBLIC_DISCOUNT
        weights[key] = weight
    return weights


# --------------------------------------------------------------------------- 线索 1：共同对手方

def _common_counterparties(by_cp: dict, by_acct: dict, accounts: list[dict],
                           weights: dict[str, float], limit: int = 30) -> list[dict]:
    """两个涉案账户共同和谁交易。

    这是「同伙」最直接的资金证据：两个互不相干的人，钱都打给同一个私人账户，
    而且这个账户不是平台，那就值得查这个账户是谁的。

    打分刻意不用相似度。相似度（Jaccard 之类）会被「交易面」稀释——一个跑分卡
    有 40 个上下游客户，和谁的重合度都不超过 5%，但这恰恰是最该看的那种卡。
    所以这里用三个可解释的分量，加总 100：
      共同私人对手方数量（55）+ 共同金额量级（25）+ 重合度（20）
    数量最硬：一个共同的私人账户可能是巧合，三个就不是了。
    """
    pairs: dict[tuple[int, int], list[str]] = {}
    for key, node in by_cp.items():
        linked = sorted(node["accounts"])
        if len(linked) < 2:
            continue
        for i in range(len(linked)):
            for j in range(i + 1, len(linked)):
                pairs.setdefault((linked[i], linked[j]), []).append(key)

    labels = {a["id"]: account_label(a) for a in accounts}
    out = []
    for (a_id, b_id), keys in pairs.items():
        cps_a = by_acct.get(a_id, {}).get("cps", set())
        cps_b = by_acct.get(b_id, {}).get("cps", set())
        union_w = sum(weights.get(k, 0) for k in (cps_a | cps_b)) or 1.0
        inter_w = sum(weights.get(k, 0) for k in keys)
        overlap = inter_w / union_w

        private = [k for k in keys if not by_cp[k].get("is_public")]
        private_amount = sum(by_cp[k]["in_cents"] + by_cp[k]["out_cents"] for k in private)
        n = len(private)
        points_private = min(55.0, 0.0 if n == 0 else 25.0 + 15.0 * (n - 1))
        points_amount = min(25.0, 25.0 * math.log10(1 + private_amount / 10000) / 3)
        points_overlap = min(20.0, overlap * 100)
        score = round(points_private + points_amount + points_overlap, 1)

        detail = sorted(keys, key=lambda k: -(by_cp[k]["in_cents"] + by_cp[k]["out_cents"]))
        out.append({
            "a_id": a_id, "b_id": b_id,
            "a_label": labels.get(a_id, ""), "b_label": labels.get(b_id, ""),
            "score": score,
            "shared_count": len(keys),
            "private_count": n,
            "public_count": len(keys) - n,
            "private_amount": private_amount,
            "shared_amount": sum(by_cp[k]["in_cents"] + by_cp[k]["out_cents"] for k in keys),
            "overlap": round(overlap * 100, 1),
            "components": [
                {"label": "共同私人对手方", "value": n, "unit": "个", "points": round(points_private, 1), "max": 55},
                {"label": "共同金额", "value": private_amount, "unit": "分", "points": round(points_amount, 1), "max": 25},
                {"label": "重合度", "value": round(overlap * 100, 1), "unit": "%", "points": round(points_overlap, 1), "max": 20},
            ],
            "shared": [{
                "key": k, "name": by_cp[k]["name"], "level": by_cp[k]["level"],
                "count": by_cp[k]["count"],
                "amount": by_cp[k]["in_cents"] + by_cp[k]["out_cents"],
                "is_public": by_cp[k].get("is_public", False),
            } for k in detail[:5]],
        })
    out.sort(key=lambda x: (-x["score"], -x["private_amount"]))
    return out[:limit]


# --------------------------------------------------------------------------- 线索 2：时间同步

def _sync_groups(flows: list[dict], by_cp: dict, date_only: set[int],
                 window_min: int = SYNC_WINDOW_MIN, limit: int = 20) -> list[dict]:
    """多张卡在短时间内把钱汇入同一个账户。

    水房、跑分最典型的形态。同一时刻、同一去向、不同来源——这三件事凑齐了，
    比任何金额特征都更能说明「这些卡在被同一只手操作」。

    按对手方归并：同一个账户被撞了 15 次，价值在「一共 15 次、涉及 6 张卡」，
    而不是 15 条彼此独立的记录。所以每个对手方只出一行，窗口放在明细里。
    """
    buckets: dict[str, list[dict]] = {}
    for f in flows:
        if f["direction"] != "expense" or f["is_refund"]:
            continue
        key, _ = _cp_key(f)
        if not key:
            continue
        buckets.setdefault(key, []).append(f)

    groups = []
    for key, items in buckets.items():
        items.sort(key=lambda x: x["occurred_at"])
        # 这一组里只要有账户是「只有日期」的，整组就退到日粒度比对。
        # 拿 00:00:00 去和微信的真实时分秒算分钟差，只会算出假同步。
        daily = any(f["account_id"] in date_only for f in items)
        span = datetime.timedelta(days=1) if daily else datetime.timedelta(minutes=window_min)
        time_of = (lambda s: datetime.datetime.fromisoformat(s[:10])) if daily else _parse_time
        windows = []
        i = 0
        while i < len(items):
            start = time_of(items[i]["occurred_at"])
            if start is None:
                i += 1
                continue
            j = i
            window_items = []
            while j < len(items):
                ts = time_of(items[j]["occurred_at"])
                if ts is None:
                    j += 1
                    continue
                if ts - start > span:
                    break
                window_items.append(items[j])
                j += 1
            accts = {w["account_id"] for w in window_items}
            if len(accts) >= 2 and len(window_items) >= 2:
                windows.append({
                    "start": window_items[0]["occurred_at"],
                    "end": window_items[-1]["occurred_at"],
                    "count": len(window_items),
                    "amount": sum(w["amount_cents"] for w in window_items),
                    "accounts": sorted(accts),
                })
                i = j
            else:
                i += 1
        if windows:
            node = by_cp.get(key, {})
            groups.append({
                "cp": key, "cp_name": node.get("name", ""), "level": node.get("level", "name"),
                "accounts": sorted({a for w in windows for a in w["accounts"]}),
                "count": sum(w["count"] for w in windows),
                "amount": sum(w["amount"] for w in windows),
                "windows": windows[:12],
                "mode": "同日" if daily else f"{window_min} 分钟内",
                "is_public": node.get("is_public", False),
            })

    groups.sort(key=lambda g: (-len(g["accounts"]), -g["count"], -g["amount"]))
    return groups[:limit]


# --------------------------------------------------------------------------- 线索 3：可疑度打分

def _pass_through(stat: dict) -> tuple[int, int, int]:
    """FIFO 配平流入与流出，算「过账金额」和「即时转出笔数」。

    不配对就没法把「过账」和「自己有收入也有支出」区分开——后者是正常生活，
    前者是通道。用先进先出配平是最朴素的近似，但它不怕乱序，也不用假设
    一笔进对应一笔出（真实的资金归集经常是多进一出）。
    """
    if not stat["inflows"] or not stat["outflows"]:
        return 0, 0, len(stat["inflows"])

    queue = list(sorted(stat["inflows"], key=lambda x: x[0]))
    matched = 0
    fast = 0
    head = 0
    window = datetime.timedelta(hours=PASS_THROUGH_HOURS)
    fast_window = datetime.timedelta(minutes=FAST_OUT_MIN)

    for out_ts, out_amount, _ in sorted(stat["outflows"], key=lambda x: x[0]):
        remaining = out_amount
        while head < len(queue) and remaining > 0:
            in_ts, in_amount, _f = queue[head]
            if in_ts > out_ts:
                break
            if out_ts - in_ts > window:
                head += 1
                continue
            take = min(remaining, in_amount)
            matched += take
            remaining -= take
            if out_ts - in_ts <= fast_window:
                fast += 1
            if take >= in_amount:
                head += 1
            else:
                queue[head] = (in_ts, in_amount - take, _f)
                break
    return matched, fast, len(stat["inflows"])


def _score_accounts(by_acct: dict, accounts: list[dict],
                    date_only: set[int] | None = None) -> list[dict]:
    """给每张涉案卡打分。分数是入口，分量才是结论。

    每个分量都乘一个样本量置信度：3 笔流入里有 3 笔快进快出，比例是 100%，
    但这件事本身不足以说明什么。不压住小样本，排名前几永远是最活跃的那几张
    小额卡，办案的人看两次就不信这个分数了。
    """
    max_cp = max((len(s["cps"]) for s in by_acct.values()), default=1) or 1
    rows = []
    for aid, stat in by_acct.items():
        in_cents = stat["in_cents"]
        total_flow = stat["in_count"] + stat["out_count"]
        matched, fast, in_count = _pass_through(stat)
        conf = min(1.0, in_count / 10)  # 流入不足 10 笔时按比例打折

        parts = []
        pass_rate = matched / in_cents if in_cents else 0
        parts.append({
            "key": "pass_through", "label": "过账强度",
            "value": round(pass_rate * 100, 1), "unit": "%",
            "points": round(min(1.0, pass_rate) * conf * 25, 1), "max": 25,
            "note": f"{in_count} 笔流入中，{matched / 100:.0f} 元在 {PASS_THROUGH_HOURS} 小时内被转出",
        })

        fast_rate = fast / in_count if in_count else 0
        parts.append({
            "key": "fast_out", "label": "即时转出",
            "value": fast, "unit": "笔",
            "points": round(min(1.0, fast_rate * 2) * conf * 15, 1), "max": 15,
            "note": f"{in_count} 笔流入里，{fast} 笔在 {FAST_OUT_MIN} 分钟内就被转出",
        })

        cp_ratio = len(stat["cps"]) / max_cp
        parts.append({
            "key": "fan_out", "label": "对手方广度",
            "value": len(stat["cps"]), "unit": "个",
            "points": round(cp_ratio * 15, 1), "max": 15,
            "note": f"与 {len(stat['cps'])} 个不同对手方有往来，本案最多的是 {max_cp} 个",
        })

        if aid in date_only:
            parts.append({
                "key": "night", "label": "夜间交易",
                "value": None, "unit": "", "points": 0.0, "max": 10,
                "note": "这张卡的流水只有日期没有具体时刻，无法判断夜间交易",
            })
        else:
            night_rate = stat["night"] / total_flow if total_flow else 0
            parts.append({
                "key": "night", "label": "夜间交易",
                "value": round(night_rate * 100, 1), "unit": "%",
                "points": round(min(1.0, night_rate * 3) * 10, 1), "max": 10,
                "note": f"{total_flow} 笔交易中 {stat['night']} 笔发生在 0–6 点",
            })

        round_rate = stat["round"] / total_flow if total_flow else 0
        parts.append({
            "key": "round", "label": "整数金额",
            "value": round(round_rate * 100, 1), "unit": "%",
            "points": round(min(1.0, round_rate) * 10, 1), "max": 10,
            "note": f"{stat['round']} 笔是 100 元以上的整数，日常生活里很少这么付",
        })

        days = max(1, len(stat["days"]))
        small_per_day = stat["small_in"] / days
        parts.append({
            "key": "small_in", "label": "小额高频进账",
            "value": round(small_per_day, 1), "unit": "笔/天",
            "points": round(min(1.0, small_per_day / 5) * 10, 1), "max": 10,
            "note": f"{stat['small_in']} 笔不超过 500 元的进账，分布在 {days} 天里",
        })

        sensitive_rate = stat["sensitive"] / total_flow if total_flow else 0
        parts.append({
            "key": "sensitive", "label": "敏感备注",
            "value": stat["sensitive"], "unit": "笔",
            "points": round(min(1.0, sensitive_rate * 4) * 15, 1), "max": 15,
            "note": f"摘要或对方名里命中「佣金/好处费/租金」等词的 {stat['sensitive']} 笔",
        })

        score = round(sum(p["points"] for p in parts), 1)
        grade = "high" if score >= 55 else ("mid" if score >= 30 else "low")
        rows.append({
            "account_id": aid, "label": stat["label"], "holder": stat["holder"],
            "bank": stat["bank"], "role": stat["role"],
            "score": score, "grade": grade,
            "flow_count": total_flow, "in_cents": in_cents, "out_cents": stat["out_cents"],
            "cp_count": len(stat["cps"]), "components": parts,
            "top": [p["label"] for p in sorted(parts, key=lambda x: -x["points"])[:2] if p["points"] > 0],
        })
    rows.sort(key=lambda x: -x["score"])
    return rows


# --------------------------------------------------------------------------- 线索 4：内部资金链

def _internal_edges(flows: list[dict], accounts: list[dict]) -> list[dict]:
    """案件内部的直接转账。这条比任何统计推断都硬——钱确实从这张卡到了那张卡。"""
    by_no = {(a.get("account_no") or ""): a for a in accounts if a.get("account_no")}
    labels = {a["id"]: account_label(a) for a in accounts}
    edges: dict[tuple[int, int], dict] = {}
    for f in flows:
        target = by_no.get(f["counterparty_account"] or "")
        if not target or target["id"] == f["account_id"]:
            continue
        if f["direction"] not in ("expense", "other"):
            continue
        key = (f["account_id"], target["id"])
        edge = edges.setdefault(key, {
            "from_id": key[0], "to_id": key[1],
            "from_label": labels.get(key[0], ""), "to_label": labels.get(key[1], ""),
            "count": 0, "amount": 0, "first": f["occurred_at"], "last": f["occurred_at"],
        })
        edge["count"] += 1
        edge["amount"] += f["amount_cents"]
        edge["last"] = max(edge["last"], f["occurred_at"])
    return sorted(edges.values(), key=lambda e: -e["amount"])


# --------------------------------------------------------------------------- 入口

def analyze(case_id: int, window_min: int = SYNC_WINDOW_MIN, limit: int = 50) -> dict:
    data = load_case(case_id)
    accounts, flows = data["accounts"], data["flows"]
    if not accounts:
        return {"empty": True, "reason": "这个案件还没有账户", "accounts": []}

    date_only = _date_only_accounts(flows)
    granularity = "day" if date_only and len(date_only) >= len(accounts) else "minute"
    by_cp, by_acct = _build(accounts, flows, date_only)
    weights = _public_nodes(by_cp, len(accounts))

    counterparties = sorted(
        by_cp.values(), key=lambda n: -(n["in_cents"] + n["out_cents"])
    )[:limit]
    cp_rows = [{
        "key": n["key"], "name": n["name"], "alias": n["alias"], "level": n["level"],
        "count": n["count"], "amount": n["in_cents"] + n["out_cents"],
        "in_cents": n["in_cents"], "out_cents": n["out_cents"],
        "degree": n["degree"], "is_public": n["is_public"],
        "first": n["first"], "last": n["last"],
        "accounts": [account_label(a) for a in accounts if a["id"] in n["accounts"]],
    } for n in counterparties]

    return {
        "empty": not flows,
        "reason": "" if flows else "还没有导入流水",
        "case_id": case_id,
        "flow_count": len(flows),
        "account_count": len(accounts),
        "counterparty_count": len(by_cp),
        "granularity": granularity,
        "window_min": window_min,
        "public_nodes": [r for r in cp_rows if r["is_public"]][:20],
        "counterparties": cp_rows,
        "pairs": _common_counterparties(by_cp, by_acct, accounts, weights),
        "sync": _sync_groups(flows, by_cp, date_only, window_min),
        "scores": _score_accounts(by_acct, accounts, date_only),
        "internal": _internal_edges(flows, accounts),
        "disclaimer": (
            "以下结果由资金流水统计得出，只表示关联强度与异常程度，不构成对任何人的定性。"
            "公共平台类对手方已按关联广度降权；靠户名匹配出的关系可靠度低于卡号匹配，"
            "判断前请回到原始流水核对具体笔数。"
        ),
    }
