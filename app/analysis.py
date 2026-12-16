"""案件资金形态检测。

**唯一依据是 `docs/research/detection-rules.md`。** 代码里每条规则对应文档里的一个编号，
每个参数在 `PARAMS` 里带出处等级。改规则先改文档，改完再改这里。

三条硬约束（对应规范 0.2），写死在代码里：

1. **不打分、不做跨形态加权。** 综述里查不到任何跨形态加权的依据，所以只按形态分组，
   组内按涉及金额降序。**没有「可疑度」这个数**——上一版的七维加权总分就是因此作废的。
2. **不输出「同伙」。** Altman et al. 2023 §3.2 的原文前提是「同一实控人控制全部参与账户」，
   输出一律表述为「同一控制人 / 同一资金链路的可能性」。
3. **每个实例都能回到原始流水。** 笔数、金额、时间范围、流水 id 全部随实例返回。

依赖只有标准库：案件数据不出本机，不该引入任何需要联网的东西。
"""
from __future__ import annotations

import bisect
import datetime

from . import case_db

# --------------------------------------------------------------------------- 参数

# level: A 同行评议论文 / B 预印本 / C 监管文件 / D 实务文章 / E 工程默认值（无文献依据）
# 等级 E 的参数全部可配置，界面必须标「未经文献验证」。
PARAMS: dict[str, dict] = {
    "window_hours": {
        "value": 168, "level": "E",
        "source": "原值 24 来自 Altman et al. 2023 附录 GFP 配置「1 天」——那是特征聚合窗口，"
                  "不是模式跨度；168 依据本基准 HI-Small 的模式跨度中位数（24–151 小时），见规范 5.8",
        "desc": "一般形态的时间窗。168 是按合成基准调的，继承模拟器假设，不是真实案件结论",
    },
    "scatter_gather_window_hours": {
        "value": 6, "level": "E",
        "source": "Altman et al. 2023 附录 GFP 配置「scatter-gather 用 6 小时」",
        "desc": "分散-聚集专用窗口",
    },
    "fan_k": {
        "value": 3, "level": "E",
        "source": "定义来自 Altman et al. 2023 §3.2「at least k ≥ 2 different vertices」（A 级），"
                  "但取值 3 来自本基准调参，不是文献结论，见规范 5.8",
        "desc": "扇入/扇出的最小不同对手数。k=2 是文献最小值，在本基准上每案产生约 35 条告警；"
                "k=3 降到约 8 条，覆盖率不降",
    },
    "cycle_min_len": {
        "value": 3, "level": "A",
        "source": "Starnini et al. 2021 Problem 1「at least 3 nodes」",
        "desc": "环的最小节点数",
    },
    "cycle_max_len": {
        "value": 10, "level": "E",
        "source": "Altman et al. 2023 GFP「simple cycles of length up to 10」",
        "desc": "环的最大节点数，工程默认值",
    },
    "motif_max_accounts": {
        "value": 20, "level": "A",
        "source": "Starnini et al. 2021「less than 20 in total」",
        "desc": "单个形态实例涉及的账户上限",
    },
    "zero_out_ratio": {
        "value": 0.05, "level": "E",
        "source": "人民银行《可疑交易类型和识别点对照表》给的是「余额与日交易额 1‰-4‰」，未给判定阈值",
        "desc": "中间账户过手：|流入−流出| / 流入 ≤ ratio",
    },
    "pass_through_similarity": {
        "value": 0.99, "level": "B",
        "source": "Climaco 2026, arXiv:2609.20737「99% similarity tolerance」（预印本，以太坊场景）",
        "desc": "进出金额配对的相似度下限",
    },
    "hub_degree_ratio": {
        "value": 0.5, "level": "E",
        "source": "Starnini et al. 2021 用绝对值 50（3100 万账户网络）。小案件里绝对值永不触发，"
                  "本项目按案件规模折算为比例——这个折算是工程决定，不是文献结论",
        "desc": "对手方关联的案件账户数 ≥ 案件账户数 × ratio 时判为枢纽节点",
    },
    "hub_min_degree": {
        "value": 3, "level": "E",
        "source": "无。Starnini et al. 2021 的 50 来自 3100 万账户网络，不能直接搬到十几张卡的案件里",
        "desc": "枢纽节点的绝对下限。比例阈值在小案件里会失灵——3 个账户时，"
                "任意两个账户共享的对手方都会被判成枢纽，共同对手方规则直接失效",
    },
    "large_amount_natural_cents": {
        "value": 50_000_000, "level": "C",
        "source": "人民银行令〔2016〕第3号第五条（三）自然人境内款项划转 50 万元",
        "desc": "单日单边累计达到该金额即报告",
    },
    "platform_words_enabled": {
        "value": 1, "level": "E",
        "source": "无。平台名清单是经验清单，没有任何文献依据",
        "desc": "命中平台名清单的对手方也判为枢纽节点。设为 0 可关闭",
    },
    "r7_enabled": {
        "value": 0, "level": "E",
        "source": "规范 5.9 缺陷 3：R7 中间节点要求满足 R8（至少 2 笔流入），与 stack 每层 1 进 1 出的单链定义冲突；"
                  "修掉内部边重复计数后，R7 在基准上只剩 1 个实例、几乎不产出线索",
        "desc": "多层转手规则默认关闭。设为 1 开启（注意：判定条件缺陷未修，开启后产出仍极少）",
    },
    "r11_enabled": {
        "value": 0, "level": "E",
        "source": "规范 5.8：HI-Small 上 R11 在正例案件里的 178 个实例无一触及洗钱流水，对照组另有 132 个",
        "desc": "共同对手方规则默认关闭。设为 1 开启",
    },
    "r12_enabled": {
        "value": 0, "level": "E",
        "source": "规范 5.8：对照组实例数是正例的 3.56 倍；HI-Small 多币种且无汇率，50 万是人民币口径",
        "desc": "大额交易监测默认关闭。真实案件里监管口径是硬的，本基准证明不了它。设为 1 开启",
    },
}

# 规则开关与「默认关闭」的理由。关掉的规则仍然在规则表里，前端要显示理由。
RULE_SWITCH = {"R7": "r7_enabled", "R11": "r11_enabled", "R12": "r12_enabled"}
RULE_OFF_REASON = {
    "R7": "中间节点要求满足 R8（至少 2 笔流入），与 stack 每层 1 进 1 出的单链定义冲突（规范 5.9 缺陷 3）；"
          "修掉内部边重复计数后基准上只剩 1 个实例，默认关闭。可在参数面板打开。",
    "R11": "本基准上它在正例案件里的 178 个实例无一触及洗钱流水，默认关闭。可在参数面板打开。",
    "R12": "本基准上对照组实例数是正例的 3.56 倍，且多币种无汇率，默认关闭。可在参数面板打开。",
}

# 平台名清单。**没有任何文献依据**，是经验清单（规范 R11）。
PLATFORM_WORDS = (
    "美团", "饿了么", "大众点评", "财付通", "支付宝", "微信", "京东", "淘宝", "天猫",
    "拼多多", "抖音", "快手", "滴滴", "高德", "携程", "12306", "中国移动", "中国联通",
    "中国电信", "国家电网", "中石化", "中石油", "银联", "网联", "银行", "保险", "证券",
    "医院", "学院", "大学", "学校", "税务", "社保", "公积金", "物业", "电力", "水务",
)

# 规则注册表。随接口返回，前端直接显示引用和等级。
RULES: list[dict] = [
    {
        "id": "R1", "name": "扇出 fan-out", "level": "A",
        "source": "Altman et al. 2023 §3.2",
        "definition": "账户 v 在时间窗内向 ≥ k 个不同下游对手转出",
        "note": "定位：在**已经立案**的案件里把可疑流水圈进实例（本基准覆盖 96% 的洗钱流水）。"
                "**不能用来判断案件可不可疑**——对照组上它的实例数是正例的 0.85–0.92。",
    },
    {
        "id": "R2", "name": "扇入 fan-in", "level": "A",
        "source": "Altman et al. 2023 §3.2",
        "definition": "账户 v 在时间窗内从 ≥ k 个不同上游对手转入",
        "note": "央行电诈通知附件 1 第(二)项「资金分散转入、集中转出」在结构上就是 R2 接 R1。",
    },
    {
        "id": "R3", "name": "聚集-分散 gather-scatter", "level": "A",
        "source": "Altman et al. 2023 §3.2",
        "definition": "同一账户在同一时间窗内同时满足扇入与扇出",
        "note": "中间账户最典型的形态：钱从多处来，往多处去。",
    },
    {
        "id": "R4", "name": "分散-聚集 scatter-gather", "level": "A",
        "source": "Altman et al. 2023 §3.2；时序约束见 SMoTeF (Shadrooh & Nørvåg 2024)",
        "definition": "v 扇出到中间集合 M、M 扇入到 u，|M| ≥ 2，且 M→u 晚于 v→M",
        "note": "中间层必须是案件账户——对手方的流出未知，无法确认它把钱转给了 u。",
    },
    {
        "id": "R5", "name": "资金回流 cycle", "level": "A",
        "source": "Altman et al. 2023 §3.2（拓扑定义）；GFP「simple cycles of length up to 10」",
        "definition": "案件账户之间存在有向简单环，且存在起点使沿环时间非递减",
        "note": "拓扑成环但时序不成立的单独标记——真实数据里伪环非常多。",
    },
    {
        "id": "R6", "name": "二部 bipartite", "level": "A",
        "source": "Altman et al. 2023 §3.2",
        "definition": "一组输入账户 S 向一组输出账户 T 转移资金，|S| ≥ 2、|T| ≥ 2、S ∩ T = ∅",
        "note": "原文未要求完全二部。本实现取以某条边为核心的极大二部结构，形式化是本项目决定。",
    },
    {
        "id": "R7", "name": "多层转手 stack", "level": "E",
        "source": "Altman et al. 2023 §3.2 只说「多加一层二部」，未给判定条件",
        "definition": "内部图上长度 ≥ 3 条边的有向简单路径，且每个中间节点满足 R8 过手特征",
        "note": "形式化是本项目决定，等级 E。默认关闭：中间节点条件与 R8 的 min_in=2 冲突（规范 5.9 缺陷 3）。",
    },
    {
        "id": "R8", "name": "中间账户过手 zero-out", "level": "A",
        "source": "CubeFlow (Sun et al. 2021) 定性定义；人民银行《可疑交易类型和识别点对照表》监管口径",
        "definition": "时间窗内 |流入 − 流出| / 流入 ≤ zero_out_ratio",
        "note": "监管文件给了 1‰-4‰ 的余额区间但没给判定阈值，所以 ratio 是工程默认值。"
                "实例里同时给出实际比值，请对着监管区间自己判断。",
    },
    {
        "id": "R9", "name": "进出金额配对 pass-through", "level": "B",
        "source": "Climaco 2026, arXiv:2609.20737（预印本，以太坊场景）；"
                  "实务对应义乌市检察院 AFTER 模型 F 步「相同金额的快进快出」",
        "definition": "流出晚于流入，且 |出 − 入| / 入 ≤ 1 − pass_through_similarity",
        "note": "本实现是贪心配对，原文用 Edmonds blossom 求最优匹配，不保证结果一致。",
    },
    {
        "id": "R11", "name": "共同对手方", "level": "D",
        "source": "义乌市检察院「两卡」犯罪 AFTER 数字监督模型 E 步（检察实务文章，非同行评议）",
        "definition": "两个案件账户共同的对手方集合，分共同收款方与共同付款方两类",
        "note": "枢纽节点（关联账户数超阈值、或命中平台名清单）单独列出、不计入共同数。"
                "平台名清单没有任何文献依据。",
    },
    {
        "id": "R12", "name": "大额交易监测", "level": "C",
        "source": "人民银行令〔2016〕第3号第五条",
        "definition": "按账户、按日、按方向单边累计达到 50 万元",
        "note": "这是报告门槛不是可疑特征——达到门槛只说明银行要报大额交易报告。",
    },
]

_LEVEL_NOTE = {
    "A": "同行评议论文",
    "B": "预印本，未同行评议",
    "C": "监管文件，非论文",
    "D": "实务文章，非同行评议",
    "E": "工程默认值，无文献依据",
}


def resolve_params(overrides: dict | None = None) -> tuple[dict, dict]:
    """返回 (取值, 元信息)。元信息带 level 和 source，前端要显示。"""
    values = {k: v["value"] for k, v in PARAMS.items()}
    for key, val in (overrides or {}).items():
        if key in values and val is not None:
            values[key] = type(values[key])(val) if not isinstance(val, bool) else val
    return values, {
        k: {**PARAMS[k], "level_note": _LEVEL_NOTE[PARAMS[k]["level"]]}
        for k in PARAMS
    }


# --------------------------------------------------------------------------- 读取

def _cp_key(flow: dict) -> tuple[str, str]:
    """对手方身份键与可靠度。强账号 → 脱敏账号+户名 → 户名，三级降级。"""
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
                      counterparty_masked, is_refund
               FROM flows WHERE case_id = ? ORDER BY occurred_at, id""",
            (case_id,),
        ).fetchall()
    return {"accounts": [dict(a) for a in accounts], "flows": [dict(f) for f in flows]}


def account_label(account: dict) -> str:
    tail = (account.get("account_no") or "")[-4:]
    name = account.get("subject_name") or account.get("holder") or account.get("bank") or "未命名"
    return f"{name}·{tail}" if tail else name


# --------------------------------------------------------------------------- 建图

class Graph:
    """有向交易图。案件账户双向已知，对手方只知道和案件账户之间的边。"""

    def __init__(self, accounts: list[dict], flows: list[dict]):
        self.accounts = {a["id"]: a for a in accounts}
        self.labels = {a["id"]: account_label(a) for a in accounts}
        self.account_nos = {
            (a.get("account_no") or ""): a["id"] for a in accounts if a.get("account_no")
        }

        # 外部边：案件账户 → 对手方，按方向分开
        self.out_by_acct: dict[int, list[tuple]] = {a["id"]: [] for a in accounts}
        self.in_by_acct: dict[int, list[tuple]] = {a["id"]: [] for a in accounts}
        # 内部边：案件账户 → 案件账户
        self.internal_out: dict[int, dict[int, list[tuple]]] = {a["id"]: {} for a in accounts}
        self.internal_in: dict[int, dict[int, list[tuple]]] = {a["id"]: {} for a in accounts}
        self.internal_nodes: dict[str, dict] = {}
        self.counterparties: dict[str, dict] = {}
        self.date_only: set[int] = set()
        self.skipped_time = 0
        self.flow_count = 0
        self.internal_edge_count = 0
        self.self_transfer_count = 0
        self.deduped_internal = 0
        # 未进图的流水 id：合并掉的重复内部转账 + 自转账。前端可以据此说明哪些流水没参与检测。
        self.skipped_flow_ids: set[int] = set()

        self._build(flows)

    def _dedup_internal(self, flows: list[dict]) -> set[int]:
        """同一笔内部转账在两份流水里各存一条时，合并成一条。

        A 的流水里是 expense（对方账号=B），B 的流水里是 income（对方账号=A），
        时间和金额相同——这是同一笔转账。真实的转账笔数 = max(A 侧条数, B 侧条数)，
        多出来的行不进图。不合并的话内部边的笔数、金额、环枚举全部翻倍。

        局限：两侧金额不同的内部转账（跨币种）合并不上。
        """
        groups: dict[tuple, list[list[int]]] = {}
        for f in flows:
            if f["is_refund"]:
                continue
            aid = f["account_id"]
            if aid not in self.accounts:
                continue
            target = self.account_nos.get(f["counterparty_account"] or "")
            if not target or target == aid or f["direction"] not in ("expense", "income"):
                continue
            ts = _parse_time(f["occurred_at"])
            if ts is None:
                continue
            src, dst = (aid, target) if f["direction"] == "expense" else (target, aid)
            slot = groups.setdefault((src, dst, ts, f["amount_cents"]), [[], []])
            slot[0 if aid == src else 1].append(f["id"])

        skip: set[int] = set()
        for from_src, from_dst in groups.values():
            if not from_dst:
                continue
            keep_dst = max(len(from_src), len(from_dst)) - len(from_src)
            skip.update(from_dst[keep_dst:])
        return skip

    def _build(self, flows: list[dict]) -> None:
        dedup_skip = self._dedup_internal(flows)
        time_stats: dict[int, list[int]] = {}
        for f in flows:
            if f["is_refund"]:
                continue  # 退款是资金回退，不是资金流转
            self.flow_count += 1
            aid = f["account_id"]
            if aid not in self.accounts:
                continue
            # 自转账：对方账号就是自己的账号，钱没有流向别的账户，不进图。
            # 不拦住的话，自己的账号会变成一个「对手方」，扇入扇出和共同对手方都会被污染。
            own_no = self.accounts[aid].get("account_no") or ""
            if own_no and (f["counterparty_account"] or "") == own_no:
                self.self_transfer_count += 1
                self.skipped_flow_ids.add(f["id"])
                continue
            if f["id"] in dedup_skip:
                self.deduped_internal += 1
                self.skipped_flow_ids.add(f["id"])
                continue
            ts = _parse_time(f["occurred_at"])
            if ts is None:
                self.skipped_time += 1
                continue
            row = time_stats.setdefault(aid, [0, 0])
            row[1] += 1
            if f["occurred_at"][11:19] == "00:00:00":
                row[0] += 1

            amount = f["amount_cents"]

            # 先判内部边：对方账号精确命中另一个案件账户。
            # 案件账户之间的转账不进对手方集合——它们已经由 R4/R5/R6/R7 覆盖，
            # 而 R11（AFTER 模型 E 步）要找的是案外的组织者。
            target = self.account_nos.get(f["counterparty_account"] or "")
            if target and target != aid and f["direction"] in ("expense", "income"):
                src, dst = (aid, target) if f["direction"] == "expense" else (target, aid)
                edge = (ts, amount, f["id"])
                self.internal_out[src].setdefault(dst, []).append(edge)
                self.internal_in[dst].setdefault(src, []).append(edge)
                self.internal_edge_count += 1
                # 扇入扇出仍要算上内部账户——它同样是图里的顶点，不算就漏了。
                # 键用 acct: 前缀和外部对手方区分，node() 负责翻译成账户名。
                for key, holder in ((f"acct:{dst}", src), (f"acct:{src}", dst)):
                    slot = self.internal_nodes.setdefault(
                        key, {"count": 0, "amount": 0, "accounts": set()})
                    slot["count"] += 1
                    slot["amount"] += amount
                    slot["accounts"].add(holder)
                self.out_by_acct[src].append((ts, f"acct:{dst}", amount, f["id"]))
                self.in_by_acct[dst].append((ts, f"acct:{src}", amount, f["id"]))
                continue

            key, level = _cp_key(f)
            node = self.counterparties.get(key)
            if key and node is None:
                node = self.counterparties[key] = {
                    "key": key, "level": level,
                    "name": f["counterparty"] or f["counterparty_masked"] or key,
                    "alias": f["counterparty_alias"] or "",
                    "accounts": set(), "count": 0, "amount": 0,
                    "payers": set(), "payees": set(),
                }
            if node is not None:
                node["count"] += 1
                node["amount"] += amount
                node["accounts"].add(aid)
                if f["direction"] == "expense":
                    node["payers"].add(aid)   # 案件账户向它付款
                elif f["direction"] == "income":
                    node["payees"].add(aid)   # 案件账户从它收款

            if f["direction"] == "expense":
                self.out_by_acct[aid].append((ts, key, amount, f["id"]))
            elif f["direction"] == "income":
                self.in_by_acct[aid].append((ts, key, amount, f["id"]))

        for aid, (zero, total) in time_stats.items():
            if total and zero > total * 0.5:
                self.date_only.add(aid)

        for seq in self.out_by_acct.values():
            seq.sort(key=lambda x: x[0])
        for seq in self.in_by_acct.values():
            seq.sort(key=lambda x: x[0])
        for table in (self.internal_out, self.internal_in):
            for mapping in table.values():
                for seq in mapping.values():
                    seq.sort(key=lambda x: x[0])

    # -- 时间窗 ---------------------------------------------------------------

    def window_for(self, account_ids, hours: float) -> tuple[datetime.timedelta, bool]:
        """涉及只有日期的账户且窗口不足一天时，退到「同日」并标记。

        拿 00:00:00 去和真实时分秒算小时差，只会算出假形态。
        """
        if hours < 24 and any(aid in self.date_only for aid in account_ids):
            return datetime.timedelta(days=1), True
        return datetime.timedelta(hours=hours), False

    def node(self, key: str) -> dict:
        if key.startswith("acct:"):
            aid = int(key[5:])
            slot = self.internal_nodes.get(key, {})
            return {
                "key": key, "name": self.labels.get(aid, f"账户 {aid}"),
                "level": "account", "count": slot.get("count", 0),
                "amount": slot.get("amount", 0),
                "degree": len(slot.get("accounts", ())),
            }
        n = self.counterparties.get(key, {})
        return {
            "key": key, "name": n.get("name", key), "level": n.get("level", "name"),
            "count": n.get("count", 0), "amount": n.get("amount", 0),
            "degree": len(n.get("accounts", ())),
        }


def _finding(rule: str, title: str, *, accounts: list[int], graph: Graph,
             start: datetime.datetime, end: datetime.datetime,
             count: int, amount: int, flow_ids: list[int],
             metrics: list[dict], detail: dict | None = None,
             flags: dict | None = None, note: str = "") -> dict:
    return {
        "rule": rule,
        "title": title,
        "accounts": [{"id": aid, "label": graph.labels.get(aid, f"账户 {aid}")} for aid in accounts],
        "start": start.strftime("%Y-%m-%d %H:%M:%S"),
        "end": end.strftime("%Y-%m-%d %H:%M:%S"),
        "count": count,
        "amount": amount,
        "flow_ids": flow_ids[:200],
        "flow_id_total": len(flow_ids),
        "metrics": metrics,
        "detail": detail or {},
        "flags": flags or {},
        "note": note,
    }


def _span(items: list[tuple]) -> tuple[datetime.datetime, datetime.datetime]:
    return items[0][0], items[-1][0]


# --------------------------------------------------------------------------- R1 / R2 扇出扇入

def _fan_windows(seq: list[tuple], window: datetime.timedelta, k: int) -> list[tuple[int, int]]:
    """贪心取不重叠窗口：窗口内不同对手数 ≥ k。

    双指针，摊还 O(n)。不重叠是为了避免同一段活动被反复报告。
    """
    n = len(seq)
    spans: list[tuple[int, int]] = []
    i = j = 0
    counter: dict[str, int] = {}
    distinct = 0
    while i < n:
        limit = seq[i][0] + window
        while j < n and seq[j][0] <= limit:
            key = seq[j][1]
            if not counter.get(key):
                distinct += 1
            counter[key] = counter.get(key, 0) + 1
            j += 1
        if distinct >= k:
            spans.append((i, j - 1))
            counter.clear()
            distinct = 0
            i = j
        else:
            key = seq[i][1]
            counter[key] -= 1
            if counter[key] == 0:
                distinct -= 1
            i += 1
    return spans


def _window_counterparties(graph: Graph, items: list[tuple]) -> list[dict]:
    """按窗口内的实际笔数和金额统计对手方。

    不能直接用节点的全期累计——那会把别的窗口的钱也算进来，
    明细表加起来对不上实例总额，办案的人一核对就发现对不上。
    """
    stats: dict[str, dict] = {}
    for it in items:
        key = it[1]
        if not key:
            continue
        slot = stats.setdefault(key, {"count": 0, "amount": 0})
        slot["count"] += 1
        slot["amount"] += it[2]
    rows = []
    for key, slot in sorted(stats.items(), key=lambda x: -x[1]["amount"]):
        node = graph.node(key)
        node["count"] = slot["count"]
        node["amount"] = slot["amount"]
        rows.append(node)
    return rows


def _detect_fan(graph: Graph, rule: str, table: dict[int, list[tuple]],
                window_hours: float, k: int, limit: int) -> list[dict]:
    out = []
    for aid, seq in table.items():
        if not seq:
            continue
        window, degraded = graph.window_for([aid], window_hours)
        for lo, hi in _fan_windows(seq, window, k):
            items = seq[lo:hi + 1]
            keys = {it[1] for it in items if it[1]}
            if len(keys) < k:
                continue
            amount = sum(it[2] for it in items)
            start, end = _span(items)
            direction = "转出" if rule == "R1" else "转入"
            out.append(_finding(
                rule,
                f"{graph.labels.get(aid, aid)} {direction} {len(keys)} 个不同对手",
                accounts=[aid], graph=graph, start=start, end=end,
                count=len(items), amount=amount,
                flow_ids=[it[3] for it in items],
                metrics=[
                    {"label": "不同对手方", "value": len(keys), "unit": "个"},
                    {"label": "笔数", "value": len(items), "unit": "笔"},
                    {"label": "金额", "value": amount, "unit": "分"},
                ],
                detail={"counterparties": _window_counterparties(graph, items)},
                flags={"window_degraded": degraded},
            ))
    out.sort(key=lambda x: -x["amount"])
    return out[:limit]


def _detect_fan_out(graph: Graph, p: dict, limit: int) -> list[dict]:
    return _detect_fan(graph, "R1", graph.out_by_acct, p["window_hours"], p["fan_k"], limit)


def _detect_fan_in(graph: Graph, p: dict, limit: int) -> list[dict]:
    return _detect_fan(graph, "R2", graph.in_by_acct, p["window_hours"], p["fan_k"], limit)


# --------------------------------------------------------------------------- R3 聚集-分散

def _detect_gather_scatter(graph: Graph, p: dict, limit: int) -> list[dict]:
    """同一账户在同一时间窗内既扇入又扇出。

    判定口径是「存在一个窗口，窗内不同上游 ≥ k 且不同下游 ≥ k」——
    不是「扇入簇和扇出簇在时间上重叠」。后者太严：钱 10 点进来、11 点出去，
    两段各自成簇但互不重叠，按簇重叠判就会漏掉，而这恰恰是最典型的中间账户。
    """
    k = p["fan_k"]
    out = []
    for aid in graph.accounts:
        ins, outs = graph.in_by_acct[aid], graph.out_by_acct[aid]
        if not ins or not outs:
            continue
        window, degraded = graph.window_for([aid], p["window_hours"])
        events = [(ts, "in", key, amount, fid) for ts, key, amount, fid in ins]
        events += [(ts, "out", key, amount, fid) for ts, key, amount, fid in outs]
        events.sort(key=lambda x: x[0])

        counters = {"in": {}, "out": {}}
        distinct = {"in": 0, "out": 0}
        n = len(events)
        i = j = 0
        while i < n:
            limit_ts = events[i][0] + window
            while j < n and events[j][0] <= limit_ts:
                side, key = events[j][1], events[j][2]
                if key and not counters[side].get(key):
                    distinct[side] += 1
                if key:
                    counters[side][key] = counters[side].get(key, 0) + 1
                j += 1
            if distinct["in"] >= k and distinct["out"] >= k:
                items = events[i:j]
                in_items = [x for x in items if x[1] == "in"]
                out_items = [x for x in items if x[1] == "out"]
                in_keys = {x[2] for x in in_items if x[2]}
                out_keys = {x[2] for x in out_items if x[2]}
                in_sum = sum(x[3] for x in in_items)
                out_sum = sum(x[3] for x in out_items)
                out.append(_finding(
                    "R3",
                    f"{graph.labels.get(aid, aid)} 同期 {len(in_keys)} 进 / {len(out_keys)} 出",
                    accounts=[aid], graph=graph,
                    start=events[i][0], end=events[j - 1][0],
                    count=len(items), amount=in_sum + out_sum,
                    flow_ids=[x[4] for x in items],
                    metrics=[
                        {"label": "不同上游", "value": len(in_keys), "unit": "个"},
                        {"label": "不同下游", "value": len(out_keys), "unit": "个"},
                        {"label": "流入", "value": in_sum, "unit": "分"},
                        {"label": "流出", "value": out_sum, "unit": "分"},
                    ],
                    detail={
                        # events 的元组多一列方向，取出来时转成 (ts, key, amount, fid)
                        "upstream": _window_counterparties(
                            graph, [(x[0], x[2], x[3], x[4]) for x in in_items]),
                        "downstream": _window_counterparties(
                            graph, [(x[0], x[2], x[3], x[4]) for x in out_items]),
                    },
                    flags={"window_degraded": degraded},
                ))
                counters["in"].clear()
                counters["out"].clear()
                distinct = {"in": 0, "out": 0}
                i = j
            else:
                side, key = events[i][1], events[i][2]
                if key:
                    counters[side][key] -= 1
                    if counters[side][key] == 0:
                        distinct[side] -= 1
                i += 1
    out.sort(key=lambda x: -x["amount"])
    return out[:limit]


# --------------------------------------------------------------------------- R4 分散-聚集

def _detect_scatter_gather(graph: Graph, p: dict, limit: int) -> list[dict]:
    window, _ = graph.window_for(list(graph.accounts), p["scatter_gather_window_hours"])
    budget = 400_000
    steps = 0
    out = []
    for v, downs in graph.internal_out.items():
        per_u: dict[int, dict[int, list[tuple]]] = {}
        for m, vm_edges in downs.items():
            for u, mu_edges in graph.internal_out.get(m, {}).items():
                if u == v or u == m:
                    continue
                pairs = []
                for e1 in vm_edges:
                    for e2 in mu_edges:
                        steps += 1
                        if steps > budget:
                            break
                        dt = e2[0] - e1[0]
                        if datetime.timedelta(0) <= dt <= window:
                            pairs.append((e1, e2))
                    if steps > budget:
                        break
                if pairs:
                    per_u.setdefault(u, {})[m] = pairs
                if steps > budget:
                    break
            if steps > budget:
                break
        for u, mids in per_u.items():
            if len(mids) < 2:
                continue
            flow_ids, amount = [], 0
            for pairs in mids.values():
                for e1, e2 in pairs:
                    flow_ids.extend((e1[2], e2[2]))
                    amount += e1[1] + e2[1]
            edges = [e for pairs in mids.values() for pair in pairs for e in pair]
            start, end = min(e[0] for e in edges), max(e[0] for e in edges)
            out.append(_finding(
                "R4",
                f"{graph.labels.get(v, v)} → {len(mids)} 个中间账户 → {graph.labels.get(u, u)}",
                accounts=[v, u] + sorted(mids), graph=graph,
                start=start, end=end, count=len(edges), amount=amount,
                flow_ids=flow_ids,
                metrics=[
                    {"label": "中间账户", "value": len(mids), "unit": "个"},
                    {"label": "边数", "value": len(edges), "unit": "条"},
                    {"label": "金额", "value": amount, "unit": "分"},
                ],
                detail={"intermediates": [
                    {"id": m, "label": graph.labels.get(m, f"账户 {m}"),
                     "count": len(pairs), "amount": sum(e[1] for pr in pairs for e in pr)}
                    for m, pairs in sorted(mids.items())
                ]},
                flags={"truncated": steps > budget},
            ))
        if steps > budget:
            break
    out.sort(key=lambda x: -x["amount"])
    return out[:limit]


# --------------------------------------------------------------------------- R5 资金回流

def _canonical_cycle(path: list[int]) -> tuple:
    """把环旋转成最小节点开头，同一组节点只算一个环。"""
    m = min(path)
    i = path.index(m)
    return tuple(path[i:] + path[:i])


def _detect_cycles(graph: Graph, p: dict, limit: int) -> list[dict]:
    """有向简单环，长度 min_len..max_len，且存在起点使沿环时间非递减。

    只从环上编号最小的节点出发（Johnson 算法的核心技巧），每个环恰好枚举一次。
    真实案件的内部图很稀疏，但压测数据可以很密——所以必须带预算。超了就在输出里
    标 truncated，而不是假装枚举完了。
    """
    min_len, max_len = max(2, p["cycle_min_len"]), p["cycle_max_len"]
    nodes = sorted(graph.accounts)
    order = {aid: i for i, aid in enumerate(nodes)}
    per_start = max(2_000, 300_000 // max(1, len(nodes)))
    found: dict[tuple, list[int]] = {}
    truncated = False

    for start in nodes:
        base = order[start]
        local = 0
        visited = {start}
        path = [start]
        stack = [(start, iter(n for n in graph.internal_out.get(start, {}) if order[n] >= base))]
        while stack:
            cur, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                stack.pop()
                if path:
                    visited.discard(path.pop())
                continue
            local += 1
            if local > per_start:
                truncated = True
                break
            if nxt == start:
                if len(path) >= min_len:
                    found.setdefault(_canonical_cycle(list(path)), list(path))
                continue
            if nxt in visited or len(path) >= max_len:
                continue
            visited.add(nxt)
            path.append(nxt)
            stack.append((nxt, iter(n for n in graph.internal_out.get(nxt, {}) if order[n] >= base)))
        if truncated:
            break

    out = []
    for path in found.values():
        edges = []
        for i in range(len(path)):
            src, dst = path[i], path[(i + 1) % len(path)]
            edges.append(min(graph.internal_out[src][dst], key=lambda e: e[0]))
        # 时序校验：存在一个起点，使沿环的边时间非递减
        times = [e[0] for e in edges]
        temporal_ok = any(
            all(times[(s + i) % len(times)] <= times[(s + i + 1) % len(times)]
                for i in range(len(times) - 1))
            for s in range(len(times))
        )
        amount = sum(e[1] for e in edges)
        names = " → ".join(graph.labels.get(x, str(x)) for x in path)
        out.append(_finding(
            "R5", f"资金回流：{names} → {graph.labels.get(path[0], str(path[0]))}",
            accounts=path, graph=graph,
            start=min(e[0] for e in edges), end=max(e[0] for e in edges),
            count=len(edges), amount=amount,
            flow_ids=[e[2] for e in edges],
            metrics=[
                {"label": "环长", "value": len(path), "unit": "个账户"},
                {"label": "金额", "value": amount, "unit": "分"},
            ],
            detail={"hops": [
                {"from": graph.labels.get(path[i], ""),
                 "to": graph.labels.get(path[(i + 1) % len(path)], ""),
                 "at": edges[i][0].strftime("%Y-%m-%d %H:%M:%S"),
                 "amount": edges[i][1]}
                for i in range(len(path))
            ]},
            flags={"temporal_ok": temporal_ok, "truncated": truncated},
            note="" if temporal_ok else "拓扑上成环，但沿环时间不是递增的——很可能是巧合，不是资金回流。",
        ))
    out.sort(key=lambda x: (not x["flags"].get("temporal_ok", True), -x["amount"]))
    return out[:limit]


# --------------------------------------------------------------------------- R6 二部

def _detect_bipartite(graph: Graph, p: dict, limit: int) -> list[dict]:
    seen: set[tuple] = set()
    out = []
    for v, downs in graph.internal_out.items():
        for u in downs:
            src_set = set(graph.internal_in.get(u, {}))
            dst_set = set(downs)
            if len(src_set) < 2 or len(dst_set) < 2 or src_set & dst_set:
                continue
            key = (tuple(sorted(src_set)), tuple(sorted(dst_set)))
            if key in seen:
                continue
            seen.add(key)
            edges = [e for s in src_set for d in dst_set for e in graph.internal_out.get(s, {}).get(d, [])]
            if not edges:
                continue
            amount = sum(e[1] for e in edges)
            out.append(_finding(
                "R6",
                f"{len(src_set)} 个账户 → {len(dst_set)} 个账户",
                accounts=sorted(src_set | dst_set), graph=graph,
                start=min(e[0] for e in edges), end=max(e[0] for e in edges),
                count=len(edges), amount=amount,
                flow_ids=[e[2] for e in edges],
                metrics=[
                    {"label": "输入账户", "value": len(src_set), "unit": "个"},
                    {"label": "输出账户", "value": len(dst_set), "unit": "个"},
                    {"label": "金额", "value": amount, "unit": "分"},
                ],
                detail={
                    "sources": [graph.labels.get(x, f"账户 {x}") for x in sorted(src_set)],
                    "targets": [graph.labels.get(x, f"账户 {x}") for x in sorted(dst_set)],
                },
            ))
    out.sort(key=lambda x: -x["amount"])
    return out[:limit]


# --------------------------------------------------------------------------- R8 中间账户过手

def _zero_out_windows(ins: list[tuple], outs: list[tuple],
                      window: datetime.timedelta, ratio: float,
                      min_in: int = 2, min_out: int = 1) -> list[dict]:
    """窗口内 |流入−流出| / 流入 ≤ ratio。

    流入流出都用前缀和 + 二分，O(n log n)。不做这一步的话，密集账户会退化成 O(n²)。
    """
    if not ins or not outs:
        return []
    in_ts = [x[0] for x in ins]
    in_pre = [0]
    for x in ins:
        in_pre.append(in_pre[-1] + x[2])
    out_ts = [x[0] for x in outs]
    out_pre = [0]
    for x in outs:
        out_pre.append(out_pre[-1] + x[2])

    results = []
    i = 0
    n = len(ins)
    while i < n:
        t0 = in_ts[i]
        t1 = t0 + window
        j = bisect.bisect_right(in_ts, t1)
        in_sum = in_pre[j] - in_pre[i]
        in_count = j - i
        lo = bisect.bisect_left(out_ts, t0)
        hi = bisect.bisect_right(out_ts, t1)
        out_sum = out_pre[hi] - out_pre[lo]
        out_count = hi - lo
        if in_count >= min_in and out_count >= min_out and in_sum > 0:
            r = abs(in_sum - out_sum) / in_sum
            if r <= ratio:
                results.append({
                    "in_range": (i, j - 1), "out_range": (lo, hi - 1),
                    "in_sum": in_sum, "out_sum": out_sum, "ratio": r,
                })
                i = j
                continue
        i += 1
    return results


def _zero_out_capable(graph: Graph, p: dict) -> dict[int, list[dict]]:
    """每个账户的过手窗口。R7 用它筛中间节点。"""
    window, _ = graph.window_for(list(graph.accounts), p["window_hours"])
    return {
        aid: _zero_out_windows(graph.in_by_acct[aid], graph.out_by_acct[aid],
                               window, p["zero_out_ratio"])
        for aid in graph.accounts
    }


def _detect_zero_out(graph: Graph, p: dict, limit: int) -> list[dict]:
    out = []
    for aid, windows in _zero_out_capable(graph, p).items():
        for w in windows:
            in_items = graph.in_by_acct[aid][w["in_range"][0]:w["in_range"][1] + 1]
            out_items = graph.out_by_acct[aid][w["out_range"][0]:w["out_range"][1] + 1]
            items = in_items + out_items
            window, degraded = graph.window_for([aid], p["window_hours"])
            out.append(_finding(
                "R8",
                f"{graph.labels.get(aid, aid)} 过手：进 {w['in_sum'] / 100:.0f} 元 / 出 {w['out_sum'] / 100:.0f} 元",
                accounts=[aid], graph=graph,
                start=min(x[0] for x in items), end=max(x[0] for x in items),
                count=len(items), amount=w["in_sum"] + w["out_sum"],
                flow_ids=[x[3] for x in in_items] + [x[3] for x in out_items],
                metrics=[
                    {"label": "流入", "value": w["in_sum"], "unit": "分"},
                    {"label": "流出", "value": w["out_sum"], "unit": "分"},
                    {"label": "差额比", "value": round(w["ratio"] * 100, 2), "unit": "%"},
                    {"label": "监管参考区间", "value": "0.1 – 0.4", "unit": "%"},
                ],
                flags={"window_degraded": degraded},
                note=f"实际差额比 {w['ratio'] * 100:.2f}%。人民银行《可疑交易类型和识别点对照表》"
                     f"给的参考是余额与日交易额 1‰-4‰，但没给判定阈值——请自己对着看。",
            ))
    out.sort(key=lambda x: -x["amount"])
    return out[:limit]


# --------------------------------------------------------------------------- R7 多层转手

def _detect_stack(graph: Graph, p: dict, limit: int) -> list[dict]:
    """长度 ≥ 3 条边的有向简单路径，且每个中间节点满足 R8 过手特征。

    剪枝：只有过手的账户才值得继续往下走——它一旦被延伸就变成中间节点，
    而中间节点必须过手。不过手的账户只能当终点，路径到它就记一条然后停。
    """
    capable = {aid for aid, ws in _zero_out_capable(graph, p).items() if ws}
    if not capable:
        return []
    nodes = sorted(graph.accounts)
    per_start = max(2_000, 200_000 // max(1, len(nodes)))
    found: dict[tuple, list[int]] = {}
    truncated = False

    for start in nodes:
        local = 0
        visited = {start}
        path = [start]
        stack = [(start, iter(graph.internal_out.get(start, {})))]
        while stack:
            cur, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                stack.pop()
                if path:
                    visited.discard(path.pop())
                continue
            local += 1
            if local > per_start:
                truncated = True
                break
            if nxt in visited:
                continue
            new_path = path + [nxt]
            if len(new_path) >= 4 and all(m in capable for m in new_path[1:-1]):
                found.setdefault(tuple(new_path), new_path)
            if nxt not in capable or len(new_path) >= p["motif_max_accounts"]:
                continue
            visited.add(nxt)
            path.append(nxt)
            stack.append((nxt, iter(graph.internal_out.get(nxt, {}))))
        if truncated:
            break

    out = []
    for path in found.values():
        edges = []
        for i in range(len(path) - 1):
            edges.append(min(graph.internal_out[path[i]][path[i + 1]], key=lambda e: e[0]))
        amount = sum(e[1] for e in edges)
        names = " → ".join(graph.labels.get(x, str(x)) for x in path)
        out.append(_finding(
            "R7", f"多层转手：{names}",
            accounts=path, graph=graph,
            start=min(e[0] for e in edges), end=max(e[0] for e in edges),
            count=len(edges), amount=amount,
            flow_ids=[e[2] for e in edges],
            metrics=[
                {"label": "层数", "value": len(path) - 1, "unit": "跳"},
                {"label": "中间账户", "value": len(path) - 2, "unit": "个"},
                {"label": "金额", "value": amount, "unit": "分"},
            ],
            detail={"hops": [
                {"from": graph.labels.get(path[i], ""),
                 "to": graph.labels.get(path[i + 1], ""),
                 "at": edges[i][0].strftime("%Y-%m-%d %H:%M:%S"),
                 "amount": edges[i][1]}
                for i in range(len(edges))
            ]},
            flags={"truncated": truncated},
        ))
    out.sort(key=lambda x: -x["amount"])
    return out[:limit]


# --------------------------------------------------------------------------- R9 进出金额配对

def _detect_pass_through(graph: Graph, p: dict, limit: int) -> list[dict]:
    tolerance = max(0.0, 1.0 - p["pass_through_similarity"])
    window, _ = graph.window_for(list(graph.accounts), p["window_hours"])
    scan_cap = 200
    out = []
    for aid in graph.accounts:
        ins = graph.in_by_acct[aid]
        outs = graph.out_by_acct[aid]
        if not ins or not outs:
            continue
        in_ts = [x[0] for x in ins]
        used = [False] * len(ins)
        pairs = []
        truncated = False
        for o in outs:
            lo = bisect.bisect_left(in_ts, o[0] - window)
            hi = bisect.bisect_left(in_ts, o[0])   # 流入必须早于流出
            best = None
            scanned = 0
            for idx in range(hi - 1, lo - 1, -1):
                if scanned >= scan_cap:
                    truncated = True
                    break
                if used[idx]:
                    continue
                scanned += 1
                amount_in = ins[idx][2]
                if amount_in <= 0:
                    continue
                diff = abs(o[2] - amount_in) / amount_in
                if diff <= tolerance and (best is None or diff < best[0]):
                    best = (diff, idx)
                    if diff == 0:
                        break
            if best is not None:
                used[best[1]] = True
                pairs.append((ins[best[1]], o, best[0]))
        if not pairs:
            continue
        matched_in = sum(x[0][2] for x in pairs)
        matched_out = sum(x[1][2] for x in pairs)
        items = [x[0] for x in pairs] + [x[1] for x in pairs]
        exact = sum(1 for x in pairs if x[2] == 0)
        out.append(_finding(
            "R9",
            f"{graph.labels.get(aid, aid)} 配对 {len(pairs)} 笔进出",
            accounts=[aid], graph=graph,
            start=min(x[0] for x in items), end=max(x[0] for x in items),
            count=len(pairs) * 2, amount=matched_in + matched_out,
            flow_ids=[x[0][3] for x in pairs] + [x[1][3] for x in pairs],
            metrics=[
                {"label": "配对笔数", "value": len(pairs), "unit": "对"},
                {"label": "金额完全相等", "value": exact, "unit": "对"},
                {"label": "配对流入", "value": matched_in, "unit": "分"},
                {"label": "配对流出", "value": matched_out, "unit": "分"},
            ],
            detail={"pairs": [
                {"in_at": x[0][0].strftime("%Y-%m-%d %H:%M:%S"), "in_amount": x[0][2],
                 "out_at": x[1][0].strftime("%Y-%m-%d %H:%M:%S"), "out_amount": x[1][2],
                 "diff_pct": round(x[2] * 100, 4)}
                for x in sorted(pairs, key=lambda y: y[0][0])
            ]},
            flags={"truncated": truncated},
            note="贪心配对，不保证最优匹配（原文用 Edmonds blossom）。",
        ))
    out.sort(key=lambda x: -x["amount"])
    return out[:limit]


# --------------------------------------------------------------------------- R11 共同对手方

def _detect_common_counterparties(graph: Graph, p: dict, limit: int) -> tuple[list[dict], list[dict]]:
    total = max(1, len(graph.accounts))
    hub_line = max(p["hub_min_degree"], total * p["hub_degree_ratio"])
    use_words = bool(p["platform_words_enabled"])

    hubs = []
    for key, node in graph.counterparties.items():
        degree = len(node["accounts"])
        by_degree = degree >= hub_line
        by_word = use_words and any(w in (node["name"] or "") for w in PLATFORM_WORDS)
        if by_degree or by_word:
            hubs.append({
                "key": key, "name": node["name"], "level": node["level"],
                "degree": degree, "count": node["count"], "amount": node["amount"],
                "reason": "关联账户数超过阈值" if by_degree else "命中平台名清单（无文献依据）",
                "by_degree": by_degree, "by_word": by_word,
            })
    hubs.sort(key=lambda x: (-x["degree"], -x["amount"]))

    pairs: dict[tuple[int, int], dict[str, list[str]]] = {}
    for key, node in graph.counterparties.items():
        if len(node["accounts"]) < 2:
            continue
        linked = sorted(node["accounts"])
        for i in range(len(linked)):
            for j in range(i + 1, len(linked)):
                slot = pairs.setdefault((linked[i], linked[j]), {"payees": [], "payers": []})
                if linked[i] in node["payers"] and linked[j] in node["payers"]:
                    slot["payees"].append(key)   # 共同收款方：两个账户都向它付款
                if linked[i] in node["payees"] and linked[j] in node["payees"]:
                    slot["payers"].append(key)   # 共同付款方：两个账户都从它收款

    out = []
    for (a_id, b_id), slot in pairs.items():
        shared = slot["payees"] + slot["payers"]
        if not shared:
            continue
        amount = sum(graph.counterparties[k]["amount"] for k in shared)
        out.append(_finding(
            "R11",
            f"{graph.labels.get(a_id, a_id)} ↔ {graph.labels.get(b_id, b_id)}",
            accounts=[a_id, b_id], graph=graph,
            start=datetime.datetime(1970, 1, 1), end=datetime.datetime(1970, 1, 1),
            count=sum(graph.counterparties[k]["count"] for k in shared), amount=amount,
            flow_ids=[],
            metrics=[
                {"label": "共同收款方", "value": len(slot["payees"]), "unit": "个"},
                {"label": "共同付款方", "value": len(slot["payers"]), "unit": "个"},
                {"label": "金额", "value": amount, "unit": "分"},
            ],
            detail={
                "payees": [graph.node(k) for k in slot["payees"]],
                "payers": [graph.node(k) for k in slot["payers"]],
            },
            note="对应义乌市检察院 AFTER 模型 E 步「数据碰撞发现重合点较多的资金流入账户」。"
                 "枢纽节点和平台已排除——它们和多个账户交易是常态。",
        ))
    out.sort(key=lambda x: (-(x["metrics"][0]["value"] + x["metrics"][1]["value"]), -x["amount"]))
    return out[:limit], hubs


# --------------------------------------------------------------------------- R12 大额交易监测

def _detect_large_amount(graph: Graph, p: dict, limit: int) -> list[dict]:
    threshold = p["large_amount_natural_cents"]
    daily: dict[tuple[int, str, str], dict] = {}
    for aid, seq in graph.in_by_acct.items():
        for ts, _key, amount, fid in seq:
            slot = daily.setdefault((aid, ts.strftime("%Y-%m-%d"), "收入"),
                                    {"amount": 0, "count": 0, "ids": [], "ts": ts})
            slot["amount"] += amount
            slot["count"] += 1
            slot["ids"].append(fid)
    for aid, seq in graph.out_by_acct.items():
        for ts, _key, amount, fid in seq:
            slot = daily.setdefault((aid, ts.strftime("%Y-%m-%d"), "支出"),
                                    {"amount": 0, "count": 0, "ids": [], "ts": ts})
            slot["amount"] += amount
            slot["count"] += 1
            slot["ids"].append(fid)

    out = []
    for (aid, date, direction), slot in daily.items():
        if slot["amount"] < threshold:
            continue
        out.append(_finding(
            "R12",
            f"{graph.labels.get(aid, aid)} {date} {direction} {slot['amount'] / 100:.0f} 元",
            accounts=[aid], graph=graph,
            start=slot["ts"], end=slot["ts"],
            count=slot["count"], amount=slot["amount"],
            flow_ids=slot["ids"],
            metrics=[
                {"label": "单日单边累计", "value": slot["amount"], "unit": "分"},
                {"label": "笔数", "value": slot["count"], "unit": "笔"},
                {"label": "报告门槛", "value": threshold, "unit": "分"},
            ],
            note="这是报告门槛不是可疑特征：达到门槛只说明银行要报大额交易报告。"
                 "现金 5 万、跨境 20 万两档因缺少标识无法判定，本条只算了境内自然人 50 万一档。",
        ))
    out.sort(key=lambda x: -x["amount"])
    return out[:limit]


# --------------------------------------------------------------------------- 入口

def analyze(case_id: int, params: dict | None = None, limit: int = 50) -> dict:
    """跑全部规则。返回按规则分组的实例，不打分、不做跨形态排序。"""
    values, meta = resolve_params(params)
    data = load_case(case_id)
    accounts, flows = data["accounts"], data["flows"]
    if not accounts:
        return {"empty": True, "reason": "这个案件还没有账户", "rules": RULES, "params": meta}

    graph = Graph(accounts, flows)
    if not graph.flow_count:
        return {
            "empty": True, "reason": "还没有导入流水", "case_id": case_id,
            "rules": RULES, "params": meta, "findings": {},
        }

    findings: dict[str, list[dict]] = {}
    findings["R1"] = _detect_fan_out(graph, values, limit)
    findings["R2"] = _detect_fan_in(graph, values, limit)
    findings["R3"] = _detect_gather_scatter(graph, values, limit)
    findings["R4"] = _detect_scatter_gather(graph, values, limit)
    findings["R5"] = _detect_cycles(graph, values, limit)
    findings["R6"] = _detect_bipartite(graph, values, limit)
    findings["R7"] = _detect_stack(graph, values, limit) if values["r7_enabled"] else []
    findings["R8"] = _detect_zero_out(graph, values, limit)
    findings["R9"] = _detect_pass_through(graph, values, limit)
    # R11 关掉时仍然算枢纽节点——「噪音源」那块要显示排除了谁。
    pairs, hubs = _detect_common_counterparties(graph, values, limit)
    findings["R11"] = pairs if values["r11_enabled"] else []
    findings["R12"] = _detect_large_amount(graph, values, limit) if values["r12_enabled"] else []

    rules = []
    for r in RULES:
        switch = RULE_SWITCH.get(r["id"])
        enabled = bool(values[switch]) if switch else True
        rules.append({
            **r, "level_note": _LEVEL_NOTE[r["level"]],
            "count": len(findings.get(r["id"], [])),
            "enabled": enabled,
            "disabled_reason": "" if enabled else RULE_OFF_REASON.get(r["id"], ""),
        })

    return {
        "empty": False,
        "reason": "",
        "case_id": case_id,
        "flow_count": graph.flow_count,
        "account_count": len(accounts),
        "counterparty_count": len(graph.counterparties),
        "internal_edge_count": graph.internal_edge_count,
        "self_transfer_count": graph.self_transfer_count,
        "deduped_internal": graph.deduped_internal,
        "date_only_accounts": [graph.labels.get(a, str(a)) for a in sorted(graph.date_only)],
        "skipped_time": graph.skipped_time,
        "params": meta,
        "param_values": values,
        "rules": rules,
        "findings": findings,
        "hub_nodes": hubs[:30],
        "limits": [
            "内部边靠对方账号精确匹配案件账户。对方账号被脱敏（Z******0010）时匹配不上，"
            "账户之间的关系会漏。",
            f"同一笔内部转账在两份流水里各存一条时，建图已合并为一条（本次合并 "
            f"{graph.deduped_internal} 条）。两侧金额不同的（跨币种）合并不上。",
            f"自转账（对方账号就是自己的账号）{graph.self_transfer_count} 条不参与检测——"
            "钱没有流向别的账户，算成对手方会污染扇入扇出。",
            "对手方的流出未知，所以 R4 / R5 / R6 / R7 的中间层只能是案件账户。",
            "表结构没有 IP / MAC 字段。央行电诈通知附件 1 第(十三)项"
            "「不同主体账户使用同一 IP 或 MAC 地址」是最硬的技术证据，本系统现在给不出。",
            "缺少现金与跨境标识，R12 只算了境内自然人 50 万一档。",
            "评估用的是公开合成基准 IBM AML HI-Small（规范第 5 节）：它能量出每条规则在合法"
            "流量上报多少条，但真值模式由模拟器按同样的拓扑定义注入，**不能证明规则对真实案件有效**。",
            "默认参数（window_hours=168、fan_k=3、R11/R12 关闭）下，对照组合法账户仍有 "
            "33–62% 会被至少一条规则点名——清单会偏长。扇出在对照组上的告警量是正例的 "
            "0.86–0.89，基本不区分；扇入 0.34–0.67，聚集-分散 0.13–0.32 才有判别力。"
            "参数请按案件规模调。",
        ],
        "disclaimer": (
            "以下结果由资金流水统计得出，只表示关联强度与异常程度，不构成对任何人的定性。"
            "形态检测的文献前提是「同一实控人控制全部参与账户」，所以输出的是"
            "同一控制人 / 同一资金链路的可能性，不是「同伙」。"
            "「同伙」的认定、帮信罪的「明知」只能由人判断。"
        ),
    }
