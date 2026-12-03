"""账单导入：表头定位 → 列映射 → 归一化 → 预览对账 → 提交去重合并。"""
from __future__ import annotations

import datetime
import hashlib
import re
from pathlib import Path

from . import db, repo, sheet
from .money import clean, is_blank, parse_datetime, to_cents

# --------------------------------------------------------------------------- 列名别名

FIELD_ALIASES = {
    "time": ["交易时间", "交易创建时间", "付款时间", "记账日期", "交易日期", "入账日期", "日期", "发生时间"],
    "amount": ["金额(元)", "金额（元）", "交易金额(元)", "金额", "交易金额", "发生额", "本次交易金额", "交易金额(人民币)"],
    "income_amount": ["收入金额", "贷方发生额", "存入金额", "收入额", "贷方金额"],
    "expense_amount": ["支出金额", "借方发生额", "支取金额", "支出额", "借方金额"],
    "direction": ["收/支", "收/支出", "收支", "收支类型", "借贷标志", "交易方向", "借贷方向"],
    "payee": ["交易对方", "对方账号与户名", "对方户名", "对方名称", "商户名称", "对手信息", "收款方", "付款方", "交易商户"],
    "item": ["商品", "商品名称", "商品说明", "交易摘要", "摘要", "用途", "交易描述", "附言说明"],
    "txn_id": ["交易单号", "交易订单号", "交易号", "流水号", "交易流水号", "银行流水号", "凭证号", "凭证类型"],
    "status": ["当前状态", "交易状态", "状态", "交易结果"],
    "category": ["交易分类", "分类"],
    "note": ["备注", "交易地点/附言", "附言", "交易地点"],
    "pay_method": ["支付方式", "收/付款方式", "付款方式", "交易渠道", "支付渠道"],
    "balance": ["账户余额", "余额", "联机余额"],
}

# 交易未成立：仍入库（用于和银行扣款对账），但不计入统计
CLOSED_STATUS = {"交易关闭", "已撤销", "已取消", "交易失败", "失败", "已关闭", "支付失败"}
# 退款类状态：单独标记 is_refund，从支出里抵扣而不是计入收入
REFUND_STATUS = {"已全额退款", "退款成功", "已退款", "部分退款"}
# 摘要里的退款/退货字样（银行流水没有状态列，只能看摘要）
REFUND_WORDS = re.compile(r"消费退货|退货|退款|冲正|撤销退回")
# 还款/充值属于账户间搬钱，不是消费
TRANSFER_WORDS = re.compile(r"^还款$|^充值$|信用卡还款|转账|转入|转出")

DIRECTION_MAP = {
    "收入": "income", "收款": "income", "贷": "income", "贷方": "income",
    "转入": "income", "存入": "income", "入账": "income", "+": "income",
    "支出": "expense", "付款": "expense", "借": "expense", "借方": "expense",
    "转出": "expense", "支取": "expense", "出账": "expense", "-": "expense",
    "不计收支": "transfer", "不计入收支": "transfer", "中性": "transfer",
    "中性交易": "transfer", "转账": "transfer", "/": "transfer",
}

# 支付宝自带分类 → 内部类别
ALIPAY_CATEGORY = {
    "餐饮美食": "餐饮娱乐", "交通出行": "交通", "日用百货": "购物", "服饰装扮": "购物",
    "数码电器": "购物", "母婴亲子": "购物", "医疗健康": "医疗", "文化休闲": "餐饮娱乐",
    "运动户外": "餐饮娱乐", "美容美发": "购物", "生活服务": "购物",
    "家居家装": "购物", "家装家饰": "购物", "教育培训": "教育", "酒店旅游": "旅行",
    "充值缴费": "缴费", "爱车养车": "交通", "宠物": "其他", "保险": "缴费",
    "转账红包": "人情往来", "信用借还": "其他", "投资理财": "理财收益",
    "退款": "",
}

# 关键词 → 类别。顺序即优先级：越具体的商户/商品越靠前，平台词只做兜底。
# 顺序错了会连环误判，比如「淘宝」排在「药房」前面，买药就成了购物。
KEYWORD_RULES: list[tuple[str, str]] = [
    # 充值且带校园特征才算校园卡；「浙江警察学院 pos」这种刷卡消费留给餐饮娱乐
    ("校园卡", r"(?=[\s\S]*(?:警察学院|城市学院|学院|大学|校园|饭卡|一卡通))(?=[\s\S]*充值)"),
    ("医疗", r"医院|药房|药店|诊所|体检|门诊|医疗|医药|脱脂棉|口罩|创可贴"),
    # 「地铁口」「XX路店」这类地址词很常见，用否定断言挡掉，否则奶茶店会被判成交通
    ("交通", r"滴滴|高德打车|优步|uber|轨道交通|地铁(?!口)|公交|出租车|打车|加油|中石油|中石化|停车|高铁|铁路|12306|航空|机场|车费|哈啰|青桔|乘车|骑安|单车|共享单车"),
    ("缴费", r"话费|电费|水费|燃气|宽带|物业|中国移动|中国联通|中国电信|保险"),
    ("餐饮娱乐", r"美团|饿了么|外卖|餐厅|饭店|面馆|快餐|食堂|小吃|烧烤|火锅|烘焙|面包|吐司|咖啡|奶茶|茶饮|瑞幸|星巴克|喜茶|蜜雪|霸王茶姬|茉莉奶白|一点点|华莱士|肯德基|麦当劳|汉堡|炸鸡|轻食|拌饭|饭团|盒饭|鳗鱼饭|肥牛饭|能量碗|粥|米村|白鹿|外婆家|塔可星|农家菜|煲|水果|早餐|熟食|饮料|农夫山泉|东鹏|便利店|无人售货机|自动售货|美食|收钱码|一卡通|pos|学院|大学|电影|影院|游戏|steam|ktv|网吧|健身|演出|门票|腾讯|福利周|桌游|玩具|盲盒|手办"),
    ("教育", r"培训|书店|课程|教育|驾校|学费|网课"),
    # 只用平台词和场所词，不要把裸的「旅行」放进来：商品名叫「旅行收纳袋」会被误判
    ("旅行", r"携程|去哪儿|飞猪|酒店|民宿|机票|度假|旅行网"),
    ("人情往来", r"红包|礼金|转账|随礼|发给|群收款|二维码收款|钉钉"),
    # 平台词兜底：淘宝/京东买的东西若前面没被更具体的词抓走，一律算购物
    ("购物", r"淘宝|天猫|京东|拼多多|当当|闪购|商城|旗舰店|专卖店|百货|超市|宜家|花艺|书签|鞋|夹克|外套|羽绒|耳机|假发|洗面奶|洁面|收纳|文具|图书|驿站|快递"),
]


def _norm_name(text: str) -> str:
    return clean(text).replace(" ", "").replace("\u3000", "")


def _map_headers(headers: list[str]) -> dict[str, int]:
    """按别名表把列名映射到字段，一列只占用一次，长别名优先。"""
    normalized = [_norm_name(h) for h in headers]
    mapping: dict[str, int] = {}
    used: set[int] = set()

    pairs = []
    for field, aliases in FIELD_ALIASES.items():
        for alias in aliases:
            pairs.append((len(alias), field, _norm_name(alias)))
    pairs.sort(key=lambda x: -x[0])

    for _, field, alias in pairs:
        if field in mapping:
            continue
        for idx, name in enumerate(normalized):
            if idx in used or not name:
                continue
            if name == alias:
                mapping[field] = idx
                used.add(idx)
                break
    # 第二轮做包含匹配，处理 "金额(元)" 之外的变体
    for _, field, alias in pairs:
        if field in mapping:
            continue
        for idx, name in enumerate(normalized):
            if idx in used or not name:
                continue
            if alias and alias in name and len(alias) >= 2:
                mapping[field] = idx
                used.add(idx)
                break
    return mapping


def _score_header(cells: list[str]) -> tuple[int, dict[str, int]]:
    mapping = _map_headers(cells)
    has_amount = "amount" in mapping or ("income_amount" in mapping and "expense_amount" in mapping)
    if "time" not in mapping or not has_amount:
        return 0, mapping
    return len(mapping), mapping


def locate_header(rows: list[list[str]], scan_limit: int = 80) -> tuple[int, list[str], dict[str, int]]:
    best = (-1, 0, [], {})
    for idx, row in enumerate(rows[:scan_limit]):
        score, mapping = _score_header(row)
        if score > best[0]:
            best = (score, idx, row, mapping)
    if best[0] < 3 or not best[3]:
        raise sheet.SheetError(
            "没能识别出表头。这个文件可能不是账单明细，或格式变化太大。"
            "可以先用 Excel 打开确认有「交易时间 / 金额」这类列名。"
        )
    return best[1], [clean(c) for c in best[2]], best[3]


def detect_source(headers: list[str], mapping: dict[str, int]) -> str:
    names = " ".join(_norm_name(h) for h in headers)
    if "微信" in names or ("当前状态" in names and "交易单号" in names):
        return "wechat"
    if "支付宝" in names or "交易分类" in names or "交易订单号" in names:
        return "alipay"
    return "bank"


# --------------------------------------------------------------------------- 对账

_SUMMARY_PATTERNS = {
    "total": re.compile(r"共\s*(\d+)\s*笔"),
    "income": re.compile(r"收入[：:]\s*(\d+)\s*笔\s*([\d,]+\.?\d*)\s*元"),
    "expense": re.compile(r"支出[：:]\s*(\d+)\s*笔\s*([\d,]+\.?\d*)\s*元"),
    "transfer": re.compile(r"(?:不计收支|中性交易)[：:]\s*(\d+)\s*笔\s*([\d,]+\.?\d*)\s*元"),
    # 银行流水的写法：总支出：6,119.22    总收入：7,986.07
    "gross_expense": re.compile(r"总支出[：:]\s*([\d,]+\.?\d*)"),
    "gross_income": re.compile(r"总收入[：:]\s*([\d,]+\.?\d*)"),
}

_COUNT_KEYS = {"total"}


def read_declared_summary(rows: list[list[str]], header_idx: int) -> dict:
    """从表头前的说明区读出文件自报的笔数与金额，用于对账。"""
    text = "\n".join(" ".join(r) for r in rows[:header_idx])
    out: dict = {}
    for key, pattern in _SUMMARY_PATTERNS.items():
        match = pattern.search(text)
        if not match:
            continue
        if key in _COUNT_KEYS:
            out["total_rows"] = int(match.group(1))
        elif key.startswith("gross_"):
            out[f"{key}_cents"] = to_cents(match.group(1))
        else:
            out[f"{key}_count"] = int(match.group(1))
            out[f"{key}_cents"] = to_cents(match.group(2))
    return out


# --------------------------------------------------------------------------- 归一化

def _guess_category(direction: str, payee: str, item: str, raw_category: str = "",
                    source: str = "") -> str:
    if direction == "transfer":
        return ""
    text = f"{payee} {item}"
    if direction == "income":
        if re.search(r"工资|薪资|代发", text):
            return "工资"
        if re.search(r"奖金|绩效", text):
            return "奖金"
        if re.search(r"报销", text):
            return "报销"
        if re.search(r"利息|收益|余额宝|理财|结息", text):
            return "理财收益"
        # 银行「汇兑」多为家人定期转入，单独列出来，免得和劳动收入混在一起
        if re.search(r"汇兑|生活费|家庭", text):
            return "家人转入"
        if re.search(r"红包", text):
            return "红包收入"
        if re.search(r"转账", text):
            return "红包收入"
        # 微信/支付宝里别人打来的钱都是往来款，不是劳务收入
        if source in ("wechat", "alipay"):
            return "红包收入"
        return "其他收入"
    for name, pattern in KEYWORD_RULES:
        if re.search(pattern, text, re.IGNORECASE):
            return name
    # 关键词没抓住才回落到账单自带的分类：支付宝的商户类目偶尔很偏，
    # 比如把美团外卖标成「文化休闲」、把洗面奶标成「美容美发」
    if raw_category:
        mapped = ALIPAY_CATEGORY.get(_norm_name(raw_category), "")
        if mapped:
            return mapped
    return "其他"


BANK_TRANSFER_WORDS = re.compile(r"还款|信用卡|转账|转存|提现|充值|零钱通|余额宝转入|理财购买|基金")
BANK_INCOME_WORDS = re.compile(r"工资|代发|奖金|利息|退税|报销|分红|结息")
BANK_REFUND_WORDS = re.compile(r"退货|退款|冲正")


def _infer_bank_direction(summary_text: str, signed_cents: int) -> tuple[str, int, int]:
    """银行流水没有「收支」列时，靠摘要 + 正负号推断。返回 (方向, 是否计入统计, 是否退款)。

    还款/转账/提现属于账户间搬钱，必须排除，否则支出会虚高；
    退货退款归到「支出方向 + 退款标记」，由后续配对决定是抵销还是计入。
    """
    text = summary_text or ""
    if BANK_REFUND_WORDS.search(text):
        return "expense", 0, 1
    if BANK_TRANSFER_WORDS.search(text):
        return "transfer", 0, 0
    if BANK_INCOME_WORDS.search(text):
        return "income", 1, 0
    if signed_cents < 0:
        return "expense", 1, 0
    if signed_cents > 0:
        return "income", 1, 0
    return "transfer", 0, 0


def _row_dedup_key(source: str, txn_id: str, occurred_at: str, direction: str,
                   amount_cents: int, account_id: int, payee: str, item: str, seq: int) -> str:
    txn_id = clean(txn_id)
    if txn_id and txn_id not in {"/", "-"}:
        return f"{source}:{txn_id}"
    raw = f"{account_id}|{occurred_at}|{direction}|{amount_cents}|{payee}|{item}"
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:24]
    return f"h:{digest}#{seq}"


def normalize(rows: list[list[str]], header_idx: int, mapping: dict[str, int], *,
              source: str, account_id: int, mode: str = "auto"
              ) -> tuple[list[dict], list[dict], dict]:
    items: list[dict] = []
    errors: list[dict] = []
    skipped = {"closed": 0, "zero": 0, "dup": 0}
    seen_keys: dict[str, int] = {}

    def cell(row: list[str], field: str) -> str:
        idx = mapping.get(field)
        if idx is None or idx >= len(row):
            return ""
        return row[idx]

    for offset, row in enumerate(rows[header_idx + 1:], start=1):
        line_no = header_idx + 1 + offset
        if not any(clean(c) for c in row):
            continue

        occurred_at = parse_datetime(cell(row, "time"))
        if not occurred_at:
            errors.append({"line": line_no, "reason": f"日期无法识别：{cell(row, 'time')!r}"})
            continue

        raw_direction = clean(cell(row, "direction"))
        # 注意：空字符串不能当成 transfer，否则「没有收支列」的银行流水会全变转账
        direction = DIRECTION_MAP.get(raw_direction) if raw_direction else None
        status = clean(cell(row, "status"))
        payee = clean(cell(row, "payee"))
        item = clean(cell(row, "item"))
        raw_category = clean(cell(row, "category"))
        note = clean(cell(row, "note"))
        pay_method = clean(cell(row, "pay_method"))

        # 退款识别：状态列优先，其次看摘要/商品名的「退货/退款」字样
        is_refund = 1 if status in REFUND_STATUS else 0
        if not is_refund and REFUND_WORDS.search(f"{item} {note}"):
            is_refund = 1
        is_closed = status in CLOSED_STATUS

        # 金额：三种表达
        amount_cents = 0
        signed = 0
        try:
            if mapping.get("income_amount") is not None or mapping.get("expense_amount") is not None:
                inc_raw = cell(row, "income_amount")
                exp_raw = cell(row, "expense_amount")
                inc = to_cents(inc_raw) if not is_blank(inc_raw) else 0
                exp = to_cents(exp_raw) if not is_blank(exp_raw) else 0
                signed = abs(inc) - abs(exp)
                amount_cents = max(abs(inc), abs(exp))
                if direction is None:
                    direction = "income" if abs(inc) >= abs(exp) and inc else "expense"
            else:
                signed = to_cents(cell(row, "amount"))
                amount_cents = abs(signed)
                # 这里不要急着按正负号定方向：银行流水要先看摘要（还款/退货）再决定
        except ValueError as exc:
            errors.append({"line": line_no, "reason": str(exc)})
            continue

        if amount_cents == 0:
            skipped["zero"] += 1
            continue

        forced_include: int | None = None
        if is_refund:
            # 退款统一归到「支出方向」，靠 is_refund 与正常支出区分；
            # 这样跨源合并、统计相减都能走同一套逻辑
            direction = "expense"
        elif direction is None:
            if source == "bank":
                summary_text = " ".join(x for x in (item, payee, note) if x)
                direction, forced_include, bank_refund = _infer_bank_direction(summary_text, signed)
                if bank_refund:
                    is_refund = 1
            elif mode == "fixed":
                direction = "expense"
            elif signed < 0:
                direction = "expense"
            elif signed > 0:
                direction = "income"
            else:
                errors.append({"line": line_no, "reason": f"收支方向无法识别：{raw_direction!r}"})
                continue
        elif is_closed:
            # 交易关闭的行 direction 可能被标成「不计收支」，但它是真实扣款的对手方，
            # 必须留在支出方向才能和银行流水配对
            if direction == "transfer":
                direction = "expense"

        # include：关闭/退款先置 0，退款由 link_refunds 决定最终是否计入
        include = 0 if (is_closed or is_refund or direction == "transfer" or forced_include == 0) else 1

        txn_id = cell(row, "txn_id")
        dedup_key = _row_dedup_key(source, txn_id, occurred_at, direction,
                                   amount_cents, account_id, payee, item, offset)
        if dedup_key in seen_keys:
            skipped["dup"] += 1
            continue
        seen_keys[dedup_key] = 1

        items.append({
            "line": line_no,
            "occurred_at": occurred_at,
            "direction": direction,
            "amount_cents": amount_cents,
            "signed_cents": signed,
            "account_id": account_id,
            "category_name": "" if is_refund else _guess_category(direction, payee, item, raw_category, source),
            "payee": payee if not is_blank(payee) else "",
            "item": item if not is_blank(item) else "",
            "note": note if not is_blank(note) else "",
            "status": status,
            "pay_method": pay_method,
            "is_refund": is_refund,
            "source": source,
            "source_txn_id": clean(txn_id),
            "include_in_stats": include,
            "dedup_key": dedup_key,
        })

    return items, errors, skipped


def reconcile(declared: dict, items: list[dict], errors: list[dict], skipped: dict | None = None) -> dict:
    """把解析结果与文件自报的汇总对比，生成「对账条」。

    口径：收入/支出只统计 include_in_stats=1 且非退款的行；退款单独列出。
    关闭行虽然入库（要拿去和银行扣款配对），但对账时不算进支出。
    """
    skipped = skipped or {"closed": 0, "zero": 0, "dup": 0}
    income = sum(i["amount_cents"] for i in items
                 if i["direction"] == "income" and i["include_in_stats"])
    expense = sum(i["amount_cents"] for i in items
                  if i["direction"] == "expense" and not i["is_refund"] and i["include_in_stats"])
    refund = sum(i["amount_cents"] for i in items if i["is_refund"])
    transfer = sum(i["amount_cents"] for i in items if i["direction"] == "transfer")
    closed = sum(i["amount_cents"] for i in items if i["status"] in CLOSED_STATUS)
    income_cnt = sum(1 for i in items if i["direction"] == "income" and i["include_in_stats"])
    expense_cnt = sum(1 for i in items if i["direction"] == "expense" and not i["is_refund"] and i["include_in_stats"])
    transfer_cnt = sum(1 for i in items if i["direction"] == "transfer")
    refund_cnt = sum(1 for i in items if i["is_refund"])

    # 文件里的每一行要么入库、要么因零金额/文件内重复被跳过
    accounted = len(items) + skipped.get("zero", 0) + skipped.get("dup", 0)

    result = {
        "parsed_rows": len(items),
        "parsed_income_cents": income,
        "parsed_expense_cents": expense,
        "parsed_refund_cents": refund,
        "parsed_refund_count": refund_cnt,
        "parsed_transfer_cents": transfer,
        "parsed_income_count": income_cnt,
        "parsed_expense_count": expense_cnt,
        "parsed_transfer_count": transfer_cnt,
        "skipped_rows": len(errors),
        "skipped_closed": skipped.get("closed", 0),
        "skipped_zero": skipped.get("zero", 0),
        "skipped_dup": skipped.get("dup", 0),
        "has_declared": bool(declared),
        "checks": [],
        "note": "",
    }

    notes = []
    if refund_cnt:
        notes.append(f"{refund_cnt} 笔退款/退货已单独标记，从支出中抵扣")
    if closed:
        notes.append(f"{skipped.get('closed', 0)} 笔交易关闭已保留用于对账，不计入统计")
    if skipped.get("zero"):
        notes.append(f"{skipped['zero']} 笔零金额已跳过")
    if skipped.get("dup"):
        notes.append(f"{skipped['dup']} 笔文件内重复已跳过")
    result["note"] = "；".join(notes)

    if not declared:
        return result

    gross_expense = sum(-i.get("signed_cents", 0) for i in items if i.get("signed_cents", 0) < 0)
    gross_income = sum(i.get("signed_cents", 0) for i in items if i.get("signed_cents", 0) > 0)

    for key, label, parsed_value in (
        ("total_rows", "总笔数", accounted),
        ("income_cents", "收入金额", income),
        ("expense_cents", "支出金额", expense),
        ("transfer_cents", "不计收支", transfer + refund),
        ("gross_expense_cents", "总支出（含转账）", gross_expense),
        ("gross_income_cents", "总收入（含转账）", gross_income),
    ):
        if key in declared:
            declared_value = declared[key]
            result["checks"].append({
                "label": label,
                "declared": declared_value,
                "parsed": parsed_value,
                "ok": declared_value == parsed_value,
                "diff": parsed_value - declared_value,
            })
    return result


def parse_file(path: str | Path, *, account_id: int | None = None,
               source: str | None = None, bank_mapping: dict | None = None) -> dict:
    rows, meta = sheet.read_table(path)
    header_idx, headers, mapping = locate_header(rows)
    if bank_mapping:
        mapping = {k: int(v) for k, v in bank_mapping.get("columns", {}).items() if v not in (None, "", -1)}
        mode = bank_mapping.get("mode", "auto")
    else:
        mode = "auto"

    src = source or detect_source(headers, mapping)
    if account_id is None:
        account_id = _default_account(src)

    items, errors, skipped = normalize(rows, header_idx, mapping, source=src,
                                       account_id=account_id, mode=mode)
    declared = read_declared_summary(rows, header_idx)
    rec = reconcile(declared, items, errors, skipped)

    raw = Path(path).read_bytes()
    return {
        "filename": Path(path).name,
        "file_hash": hashlib.sha1(raw).hexdigest(),
        "source": src,
        "account_id": account_id,
        "format": meta,
        "header_row_no": header_idx,
        "headers": headers,
        "mapping": mapping,
        "mode": mode,
        "items": items,
        "errors": errors[:50],
        "reconcile": rec,
        "declared": declared,
    }


def _default_account(source: str) -> int:
    wanted = {"wechat": "wechat", "alipay": "alipay", "bank": "bank"}.get(source, "cash")
    for acc in repo.list_accounts():
        if acc["kind"] == wanted:
            return int(acc["id"])
    accounts = repo.list_accounts()
    if not accounts:
        raise sheet.SheetError("还没有任何账户，请先在设置里建一个")
    return int(accounts[0]["id"])


# --------------------------------------------------------------------------- 提交

def commit(parsed: dict, *, create_batch: bool = True) -> dict:
    """写入数据库：先备份 → 批量插入 → 跨源合并 → 回写批次统计。"""
    db.backup_db("import")
    stats = {
        "total_rows": len(parsed["items"]) + len(parsed["errors"]),
        "inserted_rows": 0,
        "duplicate_rows": 0,
        "skipped_rows": len(parsed["errors"]),
        "error_rows": len(parsed["errors"]),
        "errors": parsed["errors"],
    }
    batch_id = repo.create_batch(
        parsed["source"], parsed["filename"], parsed["file_hash"],
        parsed["account_id"], parsed["header_row_no"], parsed["mapping"], stats,
    ) if create_batch else None

    new_ids: list[int] = []
    for item in parsed["items"]:
        data = dict(item)
        data.pop("line", None)
        data.pop("category_name", None)
        data["category_id"] = repo.category_id_by_name(item.get("category_name") or "")
        data["import_batch_id"] = batch_id
        inserted, tx_id = repo.insert_transaction(data)
        if inserted:
            stats["inserted_rows"] += 1
            new_ids.append(tx_id)
        else:
            stats["duplicate_rows"] += 1

    resolved = resolve_refunds(new_ids) if new_ids else 0
    merged = merge_cross_source(new_ids, batch_id) if new_ids else 0
    grouped = merge_group_payment(new_ids, batch_id) if new_ids else 0
    if batch_id:
        repo.update_batch(
            batch_id,
            inserted_rows=stats["inserted_rows"],
            duplicate_rows=stats["duplicate_rows"],
            skipped_rows=stats["skipped_rows"],
            error_rows=stats["error_rows"],
            errors_json=__import__("json").dumps(stats["errors"], ensure_ascii=False),
        )
    return {"batch_id": batch_id, **stats, "merged_rows": merged,
            "refund_rows": resolved, "group_rows": grouped}


def resolve_refunds(new_ids: list[int]) -> int:
    """判定退款的归属，决定它是否计入统计。

    三种情形（用支付宝「交易关闭」和银行扣款两个线索区分）：

    1. 有同额的「交易关闭」记录 → 扣款发生过、订单又取消、钱已退回，
       净额为 0，退款不计入（原扣款会被跨源合并排除）。
    2. 没有关闭记录，但同额退款已经在别的表里计入过 → 这是同一笔被记了两次，本笔不再计。
    3. 都没有 → 原购买在账期之外（比如上个月买的票这个月退），
       钱确实流回来了，退款计入并从支出里抵扣。

    返回「计入统计的退款笔数」。
    """
    count = 0
    for tx_id in new_ids:
        row = repo.get_transaction(tx_id)
        if not row or not row["is_refund"]:
            continue
        closed = repo.find_closed_txn(row["amount_cents"], row["occurred_date"], 120, tx_id)
        if closed:
            repo.set_include(tx_id, 0)
            continue
        twin = repo.find_same_refund(row["amount_cents"], row["occurred_date"], 3, tx_id)
        if twin:
            repo.set_include(tx_id, 0)
            continue
        repo.set_include(tx_id, 1)
        count += 1
    return count


CHANNEL_SOURCES = {"wechat", "alipay"}
CLOSED_STATUS_SQL = ("交易关闭", "已撤销", "已取消", "交易失败", "失败", "已关闭", "支付失败")


def _account_card_hint(account_id: int) -> str:
    """从账户名里取卡号后四位，如「建设银行储蓄卡(9696)」→ 9696。"""
    acct = repo.get_account(account_id)
    if not acct:
        return ""
    match = re.search(r"[（(](\d{3,6})[)）]", acct["name"] or "")
    return match.group(1) if match else ""


def merge_cross_source(new_ids: list[int], batch_id: int | None) -> int:
    """只合并「银行 ↔ 渠道」这一对：金额完全相同、方向与退款标记相同、日期相差 ≤3 天。

    两条约束比单纯比金额更严格：
    - 退款只和退款配对，避免「一笔退款吃掉一笔正常消费」；
    - 银行的扣款只认渠道里写明「走这张卡」的记录，避免同额不同笔被误合并
      （实测有建行 22.00 被挂到微信 22.00 上的情况，两者其实是不同交易）。
    """
    merged_count = 0
    for tx_id in new_ids:
        row = repo.get_transaction(tx_id)
        if not row or row["direction"] == "transfer":
            continue
        if row["source"] not in CHANNEL_SOURCES and row["source"] != "bank":
            continue

        center = datetime.date.fromisoformat(row["occurred_date"])
        window_from = (center - datetime.timedelta(days=3)).isoformat()
        window_to = (center + datetime.timedelta(days=3)).isoformat()

        candidates = [
            c for c in repo.transactions_for_merge(
                row["direction"], window_from, window_to, batch_id or -1,
                is_refund=row["is_refund"],
            )
            if c["id"] != tx_id and c["amount_cents"] == row["amount_cents"]
        ]
        if row["source"] == "bank":
            candidates = [c for c in candidates if c["source"] in CHANNEL_SOURCES]
            hint = _account_card_hint(row["account_id"])
            if hint:
                strict = [c for c in candidates if hint in (c.get("pay_method") or "")]
                if strict:
                    candidates = strict
        else:
            candidates = [c for c in candidates if c["source"] == "bank"]

        if not candidates:
            continue
        candidates.sort(
            key=lambda c: abs((datetime.date.fromisoformat(c["occurred_date"]) - center).days)
        )
        partner = candidates[0]
        if row["source"] == "bank":
            repo.set_merged(tx_id, partner["id"])
        else:
            repo.set_merged(partner["id"], tx_id)
        merged_count += 1
    return merged_count


def merge_group_payment(new_ids: list[int], batch_id: int | None) -> int:
    """识别「合并支付」：银行一次扣款，渠道侧拆成多笔订单。

    实测案例：建行 11-11 扣 681.06，支付宝同一天有 7 笔成功消费（合计 595.42）
    加 1 笔已关闭的 85.64，正好等于 681.06。只按一对一匹配会漏掉这笔，
    导致 595.42 被重复计算。

    做法：对仍未匹配的银行支出，在前后一天的同源渠道记录里找子集，
    凑出的金额等于该笔扣款，且至少两笔，就把银行这笔移出统计
    （金额已由渠道记录代表）。

    与导入顺序无关：先导银行时银行行是新的；先导支付宝时，本次导入的渠道行
    会把前后一天还没合并的银行扣款一并拉回来重算——否则那笔扣款永远配不上。
    """
    if not new_ids:
        return 0

    rows = [r for r in (repo.get_transaction(tx_id) for tx_id in new_ids) if r]
    bank_rows = [
        r for r in rows
        if r["source"] == "bank" and r["direction"] == "expense"
        and not r["is_refund"] and not r["merged_into_id"] and r["include_in_stats"]
    ]
    seen = {r["id"] for r in bank_rows}

    dates = sorted(r["occurred_date"] for r in rows if r["source"] in CHANNEL_SOURCES)
    if dates:
        lo = (datetime.date.fromisoformat(dates[0]) - datetime.timedelta(days=1)).isoformat()
        hi = (datetime.date.fromisoformat(dates[-1]) + datetime.timedelta(days=1)).isoformat()
        for r in repo.unmerged_bank_expenses(lo, hi):
            if r["id"] not in seen:
                bank_rows.append(r)
                seen.add(r["id"])

    grouped = 0
    for row in bank_rows:
        center = datetime.date.fromisoformat(row["occurred_date"])
        pool = [
            c for c in repo.channel_rows_near(
                (center - datetime.timedelta(days=1)).isoformat(),
                (center + datetime.timedelta(days=1)).isoformat(),
            )
            if c["id"] != row["id"] and c["merged_into_id"] is None
        ]
        # 单笔能对上就不算合并支付，交给一对一合并处理
        pool = [c for c in pool if c["amount_cents"] != row["amount_cents"]]
        if len(pool) < 2:
            continue

        subset = _find_subset(pool, row["amount_cents"])
        if not subset or len(subset) < 2:
            continue
        # 挂到其中一笔渠道记录上，明细里能追到「这笔扣款代表哪几笔订单」
        subset.sort(key=lambda c: c["id"])
        repo.set_merged(row["id"], subset[0]["id"])
        grouped += 1
    return grouped


def _find_subset(rows: list[dict], target: int, max_items: int = 12) -> list[dict] | None:
    """在候选里找金额之和正好等于 target 的组合（回溯，规模小，带剪枝）。"""
    rows = [r for r in rows if r["amount_cents"] <= target]
    rows.sort(key=lambda r: -r["amount_cents"])

    def walk(start: int, remaining: int, picked: list[dict]) -> list[dict] | None:
        if remaining == 0:
            return list(picked)
        if remaining < 0 or len(picked) >= max_items:
            return None
        for i in range(start, len(rows)):
            if rows[i]["amount_cents"] > remaining:
                continue
            picked.append(rows[i])
            found = walk(i + 1, remaining - rows[i]["amount_cents"], picked)
            picked.pop()
            if found:
                return found
        return None

    return walk(0, target, [])
