#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""IBM AML HI-Small 离线评估管道。

量化 `app/analysis.py` 的 11 条形态检测规则在公开基准上的**告警量**，
并对照「洗钱尝试组」与「度数匹配的对照组」。

三条硬边界，写结论时必须一起带上：

1. **召回是半循环的。** 真值模式由 AMLSim 按同样的拓扑定义注入（FAN-OUT /
   GATHER-SCATTER / CYCLE ...），规则能召回它们只说明我们复现了生成器的定义，
   不能说明对真实案件有效。
2. **不循环的是误报量。** 合法流量（工资、消费、还款）由另一套模型生成，
   对照组上的告警量是真实可测的——这也是实务里决定「能不能用」的东西。
3. **R12 在本基准上无意义。** HI-Small 是多币种且没有汇率，而 50 万元是人民币口径。
   只报告，不解读。

不写 cases.db、不联网、不调用大模型。所有交易图都在内存里建。

用法：
    python eval_ibm.py --split tune --max-cases 20        # 冒烟
    python eval_ibm.py --split both --out data/bench/results/baseline.json
    python eval_ibm.py --split tune --set window_hours=72 # 只允许在调参集上调参
"""

from __future__ import annotations

import argparse
import bisect
import json
import os
import random
import statistics
import sys
import time
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app import analysis as A  # noqa: E402

# --------------------------------------------------------------------------- 口径

BASE = "data/bench/ibm-hi-small"
# 交易表用你放在 samples/ 下的那份；真值分组清单 Kaggle 上是单独一个文件，
# 镜像里一并下的，放在 data/bench/（samples/ 不入库，脚本跑的时候两边都能读到）。
CSV = "samples/HI-Small_Trans.csv"
PATTERNS = f"{BASE}/HI-Small_Patterns.txt"

# 主期 10 天。规范第 5.2 节：前 7 天调参，后 3 天只验证。
TUNE = ("2022/09/01", "2022/09/07")
VALIDATE = ("2022/09/08", "2022/09/10")
# 09/11–09/18 是数据集说明里提到的「主期之后」的交易：1108 行里 655 笔是洗钱（59.1%）。
# 这个洗钱率不对应任何真实场景，**必须排除**，既不能当调参集也不能当验证集。
TAIL_FROM = "2022/09/11"

# HI-Small_Trans.csv 列位置（表头里 Account 出现两次，只能按位置取）
C_TS, C_FBANK, C_FACC, C_TBANK, C_TACC = 0, 1, 2, 3, 4
C_AMT_RECV, C_CUR_RECV, C_AMT_PAID, C_CUR_PAID = 5, 6, 7, 8
C_FORMAT, C_LABEL = 9, 10


def akey(bank: str, acct: str) -> str:
    """账户全局键。HI-Small 的账号在不同银行间会重号，必须带银行前缀。

    注意：正式库的 accounts 表只按 account_no 唯一，跨行重号会撞车——那是产品侧
    的已知局限，这里不复现它。
    """
    return f"{bank}:{acct}"


def to_iso(ts: str) -> str:
    """'2022/09/01 00:20' -> '2022-09-01 00:20:00'（analysis._parse_time 吃 ISO）"""
    return ts.replace("/", "-") + ":00"


def cents(text: str) -> int:
    return int(round(float(text) * 100))


def split_of(day: str) -> str | None:
    if day < TUNE[0] or day > VALIDATE[1]:
        return None
    return "tune" if day <= TUNE[1] else "validate"


# --------------------------------------------------------------------------- 真值

def load_attempts(path: str) -> list[dict]:
    """解析 HI-Small_Patterns.txt：BEGIN / 11 字段行 / END。"""
    out: list[dict] = []
    cur = None
    for line in open(path, encoding="utf-8"):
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
        a["accounts"] = sorted({akey(r[C_FBANK], r[C_FACC]) for r in a["rows"]} |
                               {akey(r[C_TBANK], r[C_TACC]) for r in a["rows"]})
        a["first_day"] = min(r[C_TS][:10] for r in a["rows"])
        a["last_day"] = max(r[C_TS][:10] for r in a["rows"])
        a["split"] = split_of(a["first_day"])
    return out


# --------------------------------------------------------------------------- 扫描

def scan_stats(path: str) -> tuple[dict, dict]:
    """第一遍：每个账户在各切分内的流水笔数、是否碰过洗钱。"""
    stats: dict[str, list[int]] = {}
    meta = {"rows": 0, "bad_fields": 0, "laundering": 0, "tail_rows": 0,
            "tail_laundering": 0, "self_rows": 0}
    with open(path, encoding="utf-8", newline="") as fh:
        fh.readline()
        for line in fh:
            p = line.rstrip("\n").split(",")
            if len(p) != 11:
                meta["bad_fields"] += 1
                continue
            meta["rows"] += 1
            day = p[C_TS][:10]
            launder = p[C_LABEL] == "1"
            if launder:
                meta["laundering"] += 1
            if day >= TAIL_FROM:
                meta["tail_rows"] += 1
                if launder:
                    meta["tail_laundering"] += 1
                continue
            which = 0 if day <= TUNE[1] else 1
            sender = akey(p[C_FBANK], p[C_FACC])
            receiver = akey(p[C_TBANK], p[C_TACC])
            if sender == receiver:
                meta["self_rows"] += 1
                row = stats.get(sender)
                if row is None:
                    row = stats[sender] = [0, 0, 0]
                row[which] += 1
                if launder:
                    row[2] += 1
                continue
            for k in (sender, receiver):
                row = stats.get(k)
                if row is None:
                    row = stats[k] = [0, 0, 0]
                row[which] += 1
                if launder:
                    row[2] += 1
    return stats, meta


def match_controls(positive: list[dict], stats: dict, rng: random.Random) -> list[dict]:
    """给每个正例案件配一个度数匹配的对照案件。

    匹配用**同一时间窗内**的流水笔数（案件流水本来就只取窗口内的），
    否则对照组会系统性更密或更疏，告警量差异就分不清是规则还是度数造成的。
    对照账户必须全程没碰过任何洗钱交易。
    """
    pool = sorted(k for k, v in stats.items() if v[2] == 0)
    by_split = {}
    for name, idx in (("tune", 0), ("validate", 1)):
        ordered = sorted(pool, key=lambda k: stats[k][idx])
        by_split[name] = (ordered, [stats[k][idx] for k in ordered])

    controls = []
    for case in positive:
        name = case["split"]
        ordered, degrees = by_split[name]
        used: set[str] = set()
        picked, deltas = [], []
        for acc in case["accounts"]:
            want = stats.get(acc, [0, 0, 0])[0 if name == "tune" else 1]
            pos = bisect.bisect_left(degrees, want)
            cand = []
            for off in range(0, 50):
                for j in (pos + off, pos - off - 1):
                    if 0 <= j < len(ordered) and ordered[j] not in used:
                        cand.append(ordered[j])
                if cand:
                    break
            if not cand:
                cand = [ordered[rng.randrange(len(ordered))]]
            pick = cand[0]
            used.add(pick)
            picked.append(pick)
            got = stats[pick][0 if name == "tune" else 1]
            deltas.append(got - want)
        controls.append({
            "idx": f"ctrl-{case['idx']}", "type": "CONTROL", "param": "",
            "accounts": sorted(picked), "split": name, "paired": case["idx"],
            "degree_delta": statistics.median(deltas) if deltas else 0,
        })
    return controls


def collect_flows(path: str, cases: list[dict], sel: dict[str, list[int]],
                  self_rows: str, internal_rows: str) -> tuple[dict[int, list[dict]], dict, dict]:
    """第二遍：把选中账户在各自时间窗内的流水取出来。

    每条流水按**真实导入**的方式落成行：账户在自己那份流水里是一条，
    方向按自己是付款方还是收款方定，金额取自己这一侧的币种金额。

    `drop_labeled` 的案件（去洗钱对照组）丢掉所有 Is Laundering=1 的行，
    账户集合不变——这样案件内部剩下的合法交易还在，测的才是
    「这批账户只做合法交易时，规则报多少」。
    """
    flows: dict[int, list[dict]] = defaultdict(list)
    labeled_ids: dict[int, set[int]] = defaultdict(set)
    fid = 0
    meta = {"rows": 0, "emitted": 0, "internal_pairs": 0, "self_emitted": 0,
            "self_skipped": 0, "fx_rows": 0, "labeled_emitted": 0}
    with open(path, encoding="utf-8", newline="") as fh:
        fh.readline()
        for line in fh:
            p = line.rstrip("\n").split(",")
            if len(p) != 11:
                continue
            day = p[C_TS][:10]
            if day >= TAIL_FROM:
                continue
            sender = akey(p[C_FBANK], p[C_FACC])
            receiver = akey(p[C_TBANK], p[C_TACC])
            hit_s = sel.get(sender)
            hit_r = sel.get(receiver)
            if not hit_s and not hit_r:
                continue
            meta["rows"] += 1
            if p[C_CUR_RECV] != p[C_CUR_PAID]:
                meta["fx_rows"] += 1
            labeled = p[C_LABEL] == "1"
            ts = to_iso(p[C_TS])
            self_row = sender == receiver
            if self_row and self_rows == "drop":
                meta["self_skipped"] += 1
                continue
            for side, me, other, hit in (("out", sender, receiver, hit_s),
                                         ("in", receiver, sender, hit_r)):
                if not hit:
                    continue
                if self_row and side == "in":
                    continue  # 自转账只落一条，方向记为转出
                amount = cents(p[C_AMT_PAID] if side == "out" else p[C_AMT_RECV])
                for ci in hit:
                    case = cases[ci]
                    if split_of(day) != case["split"]:
                        continue
                    if labeled and case.get("drop_labeled"):
                        continue
                    if internal_rows == "single" and not self_row:
                        other_hit = sel.get(other) or []
                        if ci in other_hit and side == "in":
                            continue  # 同一笔内部转账只留付款方那一条
                    fid += 1
                    flows[ci].append({
                        "id": fid, "account_id": case["ids"][me],
                        "occurred_at": ts,
                        "direction": "expense" if side == "out" else "income",
                        "amount_cents": amount,
                        "counterparty": "", "counterparty_alias": "",
                        "counterparty_account": other, "counterparty_masked": "",
                        "is_refund": 0,
                    })
                    meta["emitted"] += 1
                    if labeled:
                        meta["labeled_emitted"] += 1
                        labeled_ids[ci].add(fid)
                    if self_row:
                        meta["self_emitted"] += 1
            if not self_row and hit_s and hit_r:
                shared = set(hit_s) & set(hit_r)
                meta["internal_pairs"] += len(shared)
    return flows, meta, labeled_ids


# --------------------------------------------------------------------------- 跑规则

def run_case(case: dict, rows: list[dict], values: dict, limit: int,
             labeled_ids: set[int] | None = None) -> dict:
    accounts = [{"id": i, "account_no": k, "kind": "bank", "bank": k.split(":")[0],
                 "holder": "", "subject_name": k, "role": "suspect"}
                for k, i in case["ids"].items()]
    graph = A.Graph(accounts, rows)
    findings = {
        "R1": A._detect_fan_out(graph, values, limit),
        "R2": A._detect_fan_in(graph, values, limit),
        "R3": A._detect_gather_scatter(graph, values, limit),
        "R4": A._detect_scatter_gather(graph, values, limit),
        "R5": A._detect_cycles(graph, values, limit),
        "R6": A._detect_bipartite(graph, values, limit),
        "R7": A._detect_stack(graph, values, limit) if values.get("r7_enabled") else [],
        "R8": A._detect_zero_out(graph, values, limit),
        "R9": A._detect_pass_through(graph, values, limit),
    }
    pairs, hubs = A._detect_common_counterparties(graph, values, limit)
    # 跟着 analyze() 的开关走，否则评估反映的就不是默认行为
    findings["R11"] = pairs if values.get("r11_enabled") else []
    findings["R12"] = (A._detect_large_amount(graph, values, limit)
                       if values.get("r12_enabled") else [])

    labeled = labeled_ids or set()
    # 分母只算真正进了图的洗钱流水：合并掉的重复内部转账和自转账不算，
    # 否则两份流水各存一条会把分母虚高一倍，覆盖率被低估。
    labeled = {i for i in labeled if i not in graph.skipped_flow_ids}
    per_rule = {}
    flagged: set[str] = set()
    for rule, items in findings.items():
        amount = sum(f["amount"] for f in items)
        count = sum(f["count"] for f in items)
        truncated = any(f.get("flags", {}).get("truncated") for f in items)
        touching = 0
        covered: set[int] = set()
        capped = False
        for f in items:
            ids = f["flow_ids"]
            if f.get("flow_id_total", len(ids)) > len(ids):
                capped = True  # 实例明细只留前 200 条，覆盖率会被低估
            hit = labeled.intersection(ids)
            if hit:
                touching += 1
                covered |= hit
            for a in f["accounts"]:
                flagged.add(case["ids_rev"][a["id"]])
        per_rule[rule] = {"instances": len(items), "amount": amount, "tx": count,
                          "truncated": truncated, "capped": capped,
                          "instances_touching_labeled": touching,
                          "labeled_covered": len(covered)}
    return {
        "flow_count": graph.flow_count, "account_count": len(accounts),
        "internal_edge_count": graph.internal_edge_count,
        "skipped_time": graph.skipped_time,
        "hub_nodes": len(hubs), "flagged_accounts": sorted(flagged),
        "labeled_flows": len(labeled),
        "per_rule": per_rule,
    }


# --------------------------------------------------------------------------- 汇总

GROUPS = ("positive", "control", "control_delabeled")
GROUP_NAME = {
    "positive": "正例（洗钱尝试）",
    "control": "对照A（度数匹配合法账户）",
    "control_delabeled": "对照B（同账户、去洗钱流水）",
}
GROUP_SHORT = {"positive": "正例", "control": "对照A", "control_delabeled": "对照B"}


def summarize(pairs: list[tuple[dict, dict]]) -> dict:
    """pairs: [(案件, 该案件的规则结果)]。"""
    out: dict[str, dict] = {}
    rules = [r["id"] for r in A.RULES]
    for group in GROUPS:
        sel = [(c, r) for c, r in pairs if c["group"] == group]
        if not sel:
            continue
        block = {"cases": len(sel),
                 "flows_median": statistics.median(r["flow_count"] for _, r in sel),
                 "flows_total": sum(r["flow_count"] for _, r in sel),
                 "accounts_median": statistics.median(r["account_count"] for _, r in sel),
                 "internal_edges_median": statistics.median(
                     r["internal_edge_count"] for _, r in sel),
                 "labeled_flows_total": sum(r["labeled_flows"] for _, r in sel),
                 "rules": {}}
        for rule in rules:
            per = [r["per_rule"][rule]["instances"] for _, r in sel]
            amt = [r["per_rule"][rule]["amount"] for _, r in sel]
            hits = [r["per_rule"][rule]["tx"] for _, r in sel]
            touch = sum(r["per_rule"][rule]["instances_touching_labeled"] for _, r in sel)
            cover = sum(r["per_rule"][rule]["labeled_covered"] for _, r in sel)
            block["rules"][rule] = {
                "instances_total": sum(per),
                "instances_mean": round(statistics.mean(per), 2),
                "instances_median": statistics.median(per),
                "cases_with_any": sum(1 for x in per if x),
                "share_cases_with_any": round(sum(1 for x in per if x) / len(per), 3),
                "amount_total": sum(amt),
                "tx_total": sum(hits),
                "truncated_cases": sum(1 for _, r in sel if r["per_rule"][rule]["truncated"]),
                "capped_cases": sum(1 for _, r in sel if r["per_rule"][rule]["capped"]),
                "instances_touching_labeled": touch,
                "labeled_flows_covered": cover,
            }
        if group == "positive":
            rec = []
            for c, r in sel:
                want = set(c["accounts"])
                got = set(r["flagged_accounts"])
                rec.append(len(got & want) / len(want) if want else 0.0)
            block["attempt_account_recall_mean"] = round(statistics.mean(rec), 3)
        else:
            fp = []
            for c, r in sel:
                total = r["account_count"]
                fp.append(len(r["flagged_accounts"]) / total if total else 0.0)
            block["account_flag_rate_mean"] = round(statistics.mean(fp), 3)
        out[group] = block
    return out


def print_table(split: str, summary: dict, params: dict) -> None:
    print(f"\n=== {split} ===")
    present = [g for g in GROUPS if g in summary]
    for g in present:
        b = summary[g]
        print(f"  {GROUP_NAME[g]}：{b['cases']} 个案件，流水中位数 {b['flows_median']:.0f}，"
              f"内部边中位数 {b['internal_edges_median']:.0f}，洗钱流水 {b['labeled_flows_total']} 笔")
    head = f"  {'规则':4s}"
    for g in present:
        head += f" {GROUP_SHORT[g] + '实例':>10s}"
    head += f" {'A/正例':>7s} {'B/正例':>7s} {'触及洗钱':>8s} {'实例精确':>8s} {'洗钱覆盖':>8s}"
    print(head)
    pos = summary.get("positive", {}).get("rules", {})
    for rule in pos:
        line = f"  {rule:4s}"
        for g in present:
            line += f" {summary[g]['rules'][rule]['instances_total']:10d}"
        p = summary["positive"]["rules"][rule]
        a = summary.get("control", {}).get("rules", {}).get(rule)
        b = summary.get("control_delabeled", {}).get("rules", {}).get(rule)
        ra = (a["instances_mean"] / p["instances_mean"]) if a and p["instances_mean"] else 0.0
        rb = (b["instances_mean"] / p["instances_mean"]) if b and p["instances_mean"] else 0.0
        # 实例精确率：正例案件里，实例的流水中至少有一笔是洗钱交易的比例。
        # 对 R4-R7 无意义（它们的内部边在 HI-Small 里全是洗钱交易），只看 R1/R2/R3/R8/R9/R11/R12。
        prec = (p["instances_touching_labeled"] / p["instances_total"]) if p["instances_total"] else 0.0
        line += f" {ra:7.2f} {rb:7.2f} {p['instances_touching_labeled']:8d} {prec:8.2f} {p['labeled_flows_covered']:8d}"
        print(line)
    if "positive" in summary:
        tot = summary["positive"]["labeled_flows_total"]
        print(f"  正例案件里参与检测的洗钱流水共 {tot} 笔（各规则「洗钱覆盖」之和会重复计）")
        print(f"  尝试账户被点名比例（半循环，仅供参考）：{summary['positive'].get('attempt_account_recall_mean')}")
    for g in ("control", "control_delabeled"):
        if g in summary:
            print(f"  {GROUP_NAME[g]} 账户被点名比例（真实误报信号）："
                  f"{summary[g].get('account_flag_rate_mean')}")
    print(f"  参数：{params}")


# --------------------------------------------------------------------------- 入口

def run_all(cases: list[dict], flows: dict, labeled_ids: dict,
            values: dict, limit: int) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for i, case in enumerate(cases):
        rows = flows.get(i, [])
        if not rows:
            out[i] = {"flow_count": 0, "account_count": len(case["accounts"]),
                      "internal_edge_count": 0, "skipped_time": 0, "hub_nodes": 0,
                      "flagged_accounts": [], "labeled_flows": 0,
                      "per_rule": {r["id"]: {"instances": 0, "amount": 0, "tx": 0,
                                             "truncated": False, "capped": False,
                                             "instances_touching_labeled": 0,
                                             "labeled_covered": 0} for r in A.RULES}}
            continue
        out[i] = run_case(case, rows, values, limit, labeled_ids.get(i))
    return out


def build_grid(specs: list[str]) -> list[dict]:
    """`--grid window_hours=24,48 --grid fan_k=2,3` -> 笛卡尔积。"""
    import itertools
    keys, values = [], []
    for spec in specs:
        k, _, vs = spec.partition("=")
        keys.append(k)
        values.append(vs.split(","))
    return [dict(zip(keys, combo)) for combo in itertools.product(*values)]


SWEEP_RULES = ("R1", "R2", "R3")


def print_sweep_row(params: dict, split: str, summary: dict) -> None:
    if "positive" not in summary or "control" not in summary:
        return
    pos, ctl = summary["positive"], summary["control"]
    parts = [f"{split:8s}", " ".join(f"{k}={v}" for k, v in params.items())]
    for rule in SWEEP_RULES:
        p = pos["rules"][rule]
        a = ctl["rules"][rule]
        b = summary.get("control_delabeled", {}).get("rules", {}).get(rule)
        prec = p["instances_touching_labeled"] / p["instances_total"] if p["instances_total"] else 0
        parts.append(f"{rule}: 正{p['instances_total']:5d}/A{a['instances_total']:5d}"
                     f"/B{(b['instances_total'] if b else 0):5d} 精确{prec:.2f}")
    parts.append(f"A点名率={ctl.get('account_flag_rate_mean')}")
    print("  " + " | ".join(parts), flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default=CSV)
    ap.add_argument("--patterns", default=PATTERNS)
    ap.add_argument("--split", choices=["tune", "validate", "both"], default="both")
    ap.add_argument("--self-rows", choices=["keep", "drop"], default="keep",
                    help="HI-Small 有 11.6%% 的自转账（from==to，多为 Reinvestment），"
                         "在本系统里会伪装成对手方。keep 复现现状，drop 看影响。")
    ap.add_argument("--internal-rows", choices=["both", "single"], default="both",
                    help="同一案件内两个账户间的转账，两份流水都导入时会落成两条，"
                         "建图时内部边被数两次。both 复现现状，single 看影响。")
    ap.add_argument("--max-cases", type=int, default=0, help="每组最多取多少案件，0=全部")
    ap.add_argument("--limit", type=int, default=100_000, help="每条规则的实例上限")
    ap.add_argument("--set", action="append", default=[], metavar="KEY=VALUE")
    ap.add_argument("--grid", action="append", default=[], metavar="KEY=V1,V2",
                    help="参数网格（笛卡尔积）。规范第 5.2 节：只许在调参集上扫")
    ap.add_argument("--seed", type=int, default=20261216)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    overrides = {}
    for item in args.set:
        k, _, v = item.partition("=")
        overrides[k] = v
    values, _ = A.resolve_params(overrides)

    t0 = time.time()
    attempts = load_attempts(args.patterns)
    stats, scan_meta = scan_stats(args.csv)
    print(f"[扫描] {scan_meta['rows']} 行，账户 {len(stats)} 个，"
          f"洗钱 {scan_meta['laundering']} 笔，"
          f"尾部排除 {scan_meta['tail_rows']} 行（其中洗钱 {scan_meta['tail_laundering']} 笔），"
          f"自转账 {scan_meta['self_rows']} 笔，字段异常 {scan_meta['bad_fields']} 行，"
          f"{time.time() - t0:.0f}s")

    wanted = ["tune", "validate"] if args.split == "both" else [args.split]
    positive = [a for a in attempts if a["split"] in wanted]
    rng = random.Random(args.seed)
    if args.max_cases:
        positive = positive[:args.max_cases]
    controls = match_controls(positive, stats, rng)

    cases: list[dict] = []
    for a in positive:
        cases.append({**a, "group": "positive", "drop_labeled": False})
    for c in controls:
        cases.append({**c, "group": "control", "drop_labeled": False})
    # 对照 B：同一批账户，抽掉所有洗钱流水。案件内部的合法交易还在，
    # 内部结构型规则（R4/R5/R6/R7）才有可能被公平地测量误报。
    for a in positive:
        cases.append({**a, "idx": f"delabel-{a['idx']}", "group": "control_delabeled",
                      "drop_labeled": True})
    for i, case in enumerate(cases):
        case["ids"] = {k: j + 1 for j, k in enumerate(case["accounts"])}
        case["ids_rev"] = {v: k for k, v in case["ids"].items()}

    sel: dict[str, list[int]] = defaultdict(list)
    for i, case in enumerate(cases):
        for k in case["accounts"]:
            sel[k].append(i)

    t1 = time.time()
    flows, flow_meta, labeled_ids = collect_flows(
        args.csv, cases, sel, args.self_rows, args.internal_rows)
    print(f"[取流水] 命中 {flow_meta['rows']} 行 -> 落 {flow_meta['emitted']} 条"
          f"（其中洗钱 {flow_meta['labeled_emitted']} 条），"
          f"内部转账对 {flow_meta['internal_pairs']}，跨币种 {flow_meta['fx_rows']}，"
          f"自转账落 {flow_meta['self_emitted']} 条 / 跳过 {flow_meta['self_skipped']} 条，"
          f"{time.time() - t1:.0f}s")

    results: dict[int, dict] = {}
    t2 = time.time()
    results = run_all(cases, flows, labeled_ids, values, args.limit)
    print(f"[跑规则] {len(cases)} 个案件，{time.time() - t2:.0f}s")

    if args.grid:
        # 参数网格扫描。案件和流水与参数无关，只扫一遍文件，规则重复跑。
        # 规范第 5.2 节：调参只许在调参集上做，扫完只验证一次。
        combos = build_grid(args.grid)
        print(f"\n[扫描网格] {len(combos)} 组参数 × {len(cases)} 个案件")
        sweep = []
        for n, combo in enumerate(combos, 1):
            vals, _ = A.resolve_params({**overrides, **combo})
            res = run_all(cases, flows, labeled_ids, vals, args.limit)
            for name in wanted:
                sub = [i for i, c in enumerate(cases) if c["split"] == name]
                if not sub:
                    continue
                s = summarize([(cases[i], res[i]) for i in sub])
                sweep.append({"params": combo, "split": name, "summary": s})
                print_sweep_row(combo, name, s)
            print(f"  ({n}/{len(combos)}) {combo}", flush=True)
        if args.out:
            os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
            with open(args.out, "w", encoding="utf-8") as fh:
                json.dump({"args": vars(args), "sweep": sweep}, fh,
                          ensure_ascii=False, indent=1, default=str)
            print(f"\n[写出] {args.out}")
        return

    report = {
        "args": vars(args), "params": values, "scan": scan_meta, "flows": flow_meta,
        "splits": {}, "elapsed": round(time.time() - t0, 1),
        "cases": [{k: v for k, v in c.items() if k != "rows"} for c in cases],
        "results": {str(i): r for i, r in results.items()},
    }
    for name in wanted:
        sub = [i for i, c in enumerate(cases) if c["split"] == name]
        if not sub:
            continue
        subset = [(cases[i], results[i]) for i in sub]
        summary = summarize(subset)
        report["splits"][name] = summary
        print_table(name, summary, {k: values[k] for k in ("window_hours", "fan_k",
                                                           "hub_min_degree", "cycle_max_len")})

    if args.out:
        os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=1, default=str)
        print(f"\n[写出] {args.out}")


if __name__ == "__main__":
    main()
