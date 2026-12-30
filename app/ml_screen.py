"""模型初筛：把「交易明细 CSV」交给内置的梯度提升树模型，给每笔交易排一个可疑顺序。

定位（与整个项目的边界一致）：
- 只输出「排序线索」，模型分不是校准后的概率，不能理解为「这笔有 xx% 是洗钱」；
- 不认定同伙、不认定明知，只告诉办案人先看最前面的哪些笔；
- 模型在 IBM AML 公开基准（模拟数据）上训练，换成真实账单需要重新训练。

输入 CSV 需要的列（中文表头即可；也认原始的英文表头）：
  交易时间、付款银行、付款账号、收款银行、收款账号、
  收款金额、收款币种、付款金额、付款币种、支付方式
其中「交易流水号」可有可无，用来对照。
"""
from __future__ import annotations

import csv
import io
import math
import re
import threading
import time
from datetime import datetime
from pathlib import Path

import joblib
import numpy as np
# 让 PyInstaller 静态分析能看到 sklearn（模型是 joblib 反序列化出来的，动态导入抓不到）
from sklearn.ensemble import HistGradientBoostingClassifier  # noqa: F401

from . import ml_features, paths

MODEL_PATH = paths.resource_dir() / "model" / "laundering_gbdt.joblib"
MAX_BYTES = 60 * 1024 * 1024
MAX_ROWS = 300_000
ALERT_RATIO = 0.01
DISPLAY_LIMIT = 100

_BUNDLE = None
_LOCK = threading.Lock()


class ScreenError(ValueError):
    """用户能看懂的原因（表头不对、没有有效行、文件太大……）。"""


# --------------------------------------------------------------------------- 表头

def _norm(text) -> str:
    return re.sub(r"[\s_\-—－:：()（）]+", "", str(text or "")).lower()


_ALIASES = {
    "time": {"交易时间", "交易日期时间", "交易日期", "时间", "记账时间", "入账时间",
             "timestamp", "datetime", "transactiontime", "time"},
    "from_bank": {"付款银行", "付款行", "付款行号", "付款银行代码", "frombank", "frombankcode",
                  "senderbank"},
    "from_account": {"付款账号", "付款账户", "付款卡号", "转出账号", "付款人账号", "fromaccount",
                     "fromaccountno", "senderaccount"},
    "to_bank": {"收款银行", "收款行", "收款行号", "收款银行代码", "tobank", "tobankcode",
                "receiverbank"},
    "to_account": {"收款账号", "收款账户", "收款卡号", "转入账号", "收款人账号", "toaccount",
                   "toaccountno", "receiveraccount"},
    "amount_received": {"收款金额", "收款金额元", "收入金额", "amountreceived"},
    "currency_received": {"收款币种", "receivingcurrency"},
    "amount_paid": {"付款金额", "付款金额元", "支出金额", "amountpaid"},
    "currency_paid": {"付款币种", "paymentcurrency"},
    "payment_format": {"支付方式", "交易方式", "结算方式", "paymentformat", "paymentmethod"},
    "amount_only": {"交易金额", "交易金额元", "金额", "发生额", "amount"},
    "txn_id": {"交易流水号", "流水号", "交易流水", "交易单号", "交易序号", "transactionid", "txnid"},
}
_ACCOUNT_NAMES = {"account", "账号", "账户", "账号卡号", "accountnumber"}
_OPTIONAL = [("from_bank", "付款银行"), ("to_bank", "收款银行"),
             ("currency_received", "收款币种"), ("currency_paid", "付款币种"),
             ("payment_format", "支付方式")]


def _map_headers(cells: list[str]) -> dict[str, int]:
    norm = [_norm(c) for c in cells]
    mapping: dict[str, int] = {}
    for idx, name in enumerate(norm):
        if not name:
            continue
        if name in _ACCOUNT_NAMES:
            # 原始英文表头有两个都叫 Account 的列：先付款、后收款
            if "from_account" not in mapping:
                mapping["from_account"] = idx
            elif "to_account" not in mapping:
                mapping["to_account"] = idx
            continue
        for field, aliases in _ALIASES.items():
            if field in mapping:
                continue
            if name in aliases:
                mapping[field] = idx
                break
    return mapping


def _decode(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise ScreenError("CSV 编码无法识别，请用 Excel 或记事本另存为 UTF-8 后再试。")


def _detect_delimiter(text: str) -> str:
    sample = "\n".join(text.splitlines()[:8])
    try:
        return csv.Sniffer().sniff(sample, delimiters=",\t;|").delimiter
    except csv.Error:
        return ","


# --------------------------------------------------------------------------- 字段解析

_TIME_FORMATS = (
    "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
    "%Y/%m/%d", "%Y-%m-%d", "%Y%m%d %H%M%S", "%Y%m%d",
)


def _parse_time(text: str) -> datetime | None:
    s = str(text or "").strip().replace("T", " ")
    if not s:
        return None
    for fmt in _TIME_FORMATS:
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    # 带毫秒或时区后缀的 ISO 时间：截到秒再试一次
    m = re.match(r"^(\d{4}[-/]\d{1,2}[-/]\d{1,2}[ T]\d{1,2}:\d{2}(?::\d{2})?)", s)
    if m and m.group(1) != s:
        return _parse_time(m.group(1))
    return None


_CLEAN_NUM = re.compile(r"[,\s，¥￥$元]")


def _to_float(text) -> float | None:
    s = _CLEAN_NUM.sub("", str(text or ""))
    if not s:
        return None
    try:
        value = float(s)
    except ValueError:
        return None
    if not math.isfinite(value):
        return None
    return abs(value)


def _cell(row: list[str], idx: int | None) -> str:
    if idx is None or idx >= len(row):
        return ""
    return str(row[idx] or "").strip()


# --------------------------------------------------------------------------- 模型

def _load_bundle() -> dict:
    global _BUNDLE
    if _BUNDLE is not None:
        return _BUNDLE
    with _LOCK:
        if _BUNDLE is None:
            if not MODEL_PATH.exists():
                raise ScreenError("内置模型文件缺失（model/laundering_gbdt.joblib），无法初筛。")
            _BUNDLE = joblib.load(MODEL_PATH)
    return _BUNDLE


def model_info() -> dict:
    """给界面展示的模型说明（不暴露内部细节）。"""
    try:
        meta = _load_bundle().get("meta", {})
    except Exception:
        return {"available": False, "name": "梯度提升树"}
    return {
        "available": True,
        "name": meta.get("model_name", "梯度提升树"),
        "trained_at": meta.get("trained_at", ""),
        "train_rows": meta.get("train_rows", 0),
        "train_positives": meta.get("train_positives", 0),
        "ap": meta.get("ap"),
        "top1pct_recall": meta.get("top1pct_recall"),
        "top1pct_precision": meta.get("top1pct_precision"),
        "grade_rank": meta.get("grade_rank", ""),
        "grade_probability": meta.get("grade_probability", ""),
        "score_note": meta.get("score_note", ""),
    }


# --------------------------------------------------------------------------- 解析 CSV

def parse_transactions(data: bytes) -> dict:
    if len(data) > MAX_BYTES:
        raise ScreenError("文件超过 60MB，请拆分后再初筛。")
    if not data.strip():
        raise ScreenError("文件是空的。")
    text = _decode(data)
    delim = _detect_delimiter(text)
    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)

    head: list[list[str]] = []
    for _ in range(40):
        try:
            head.append(next(reader))
        except StopIteration:
            break
    best = (-1, -1, {})
    for idx, row in enumerate(head):
        mp = _map_headers(row)
        if "time" not in mp:
            continue
        if "amount_paid" not in mp and "amount_received" not in mp and "amount_only" not in mp:
            continue
        score = len(mp)
        if score > best[0]:
            best = (score, idx, mp)
    if best[1] < 0:
        raise ScreenError(
            "没认出表头。需要至少包含这些列：交易时间、付款银行、付款账号、收款银行、收款账号、"
            "收款金额、收款币种、付款金额、付款币种、支付方式（表头可以是中文或英文）。")
    _, header_idx, mp = best
    headers = [str(c or "").strip() for c in head[header_idx]]

    missing = [label for key, label in _OPTIONAL if key not in mp]

    if "from_account" not in mp or "to_account" not in mp:
        raise ScreenError("表头缺少「付款账号」或「收款账号」列，无法确定交易双方。")

    def rows_iter():
        for row in head[header_idx + 1:]:
            yield row
        yield from reader

    hours, wdays = [], []
    amt_r, amt_p = [], []
    cur_r, cur_p = [], []
    fmt_l, fb_l, fa_l, tb_l, ta_l = [], [], [], [], []
    times, txn_ids = [], []
    skipped = 0

    for row in rows_iter():
        if not row or not any(str(c).strip() for c in row):
            continue
        dt = _parse_time(_cell(row, mp.get("time")))
        if dt is None:
            skipped += 1
            continue

        if "amount_only" in mp and "amount_paid" not in mp and "amount_received" not in mp:
            a = _to_float(_cell(row, mp.get("amount_only")))
            ar = ap = a
        else:
            ar_in = _to_float(_cell(row, mp.get("amount_received")))
            ap_in = _to_float(_cell(row, mp.get("amount_paid")))
            ar = ar_in if ar_in is not None else ap_in
            ap = ap_in if ap_in is not None else ar_in
            if "amount_only" in mp:
                a0 = _to_float(_cell(row, mp.get("amount_only")))
                if ar is None:
                    ar = a0
                if ap is None:
                    ap = a0
        if ar is None or ap is None:
            skipped += 1
            continue

        if len(times) >= MAX_ROWS:
            raise ScreenError(f"文件超过 {MAX_ROWS:,} 行，请拆分后再初筛。")

        hours.append(dt.hour)
        wdays.append(dt.weekday())
        amt_r.append(ar)
        amt_p.append(ap)
        cur_r.append(_cell(row, mp.get("currency_received")))
        cur_p.append(_cell(row, mp.get("currency_paid")))
        fmt_l.append(_cell(row, mp.get("payment_format")))
        fb_l.append(_cell(row, mp.get("from_bank")))
        fa_l.append(_cell(row, mp.get("from_account")))
        tb_l.append(_cell(row, mp.get("to_bank")))
        ta_l.append(_cell(row, mp.get("to_account")))
        raw_time = _cell(row, mp.get("time"))
        times.append(raw_time)
        txn_ids.append(_cell(row, mp.get("txn_id")))

    if not times:
        raise ScreenError("没有解析出任何有效交易：请检查交易时间和金额列的内容。")

    return {
        "headers": headers,
        "missing": missing,
        "skipped_rows": skipped,
        "hours": hours,
        "weekdays": wdays,
        "amt_r": np.asarray(amt_r, dtype=np.float64),
        "amt_p": np.asarray(amt_p, dtype=np.float64),
        "cur_r": cur_r, "cur_p": cur_p, "fmt": fmt_l,
        "fb": fb_l, "fa": fa_l, "tb": tb_l, "ta": ta_l,
        "times": times, "txn_ids": txn_ids,
    }


# --------------------------------------------------------------------------- 初筛

def screen_bytes(data: bytes, filename: str = "upload.csv",
                 alert_ratio: float = ALERT_RATIO,
                 display_limit: int = DISPLAY_LIMIT) -> dict:
    t0 = time.time()
    bundle = _load_bundle()
    parsed = parse_transactions(data)
    n = len(parsed["times"])

    num, cat = ml_features.featurize(
        bundle["vocab"],
        hours=parsed["hours"], weekdays=parsed["weekdays"],
        amt_r=parsed["amt_r"], amt_p=parsed["amt_p"],
        cur_r=parsed["cur_r"], cur_p=parsed["cur_p"], fmt=parsed["fmt"],
        fb=parsed["fb"], fa=parsed["fa"], tb=parsed["tb"], ta=parsed["ta"],
    )
    X = np.hstack([num, cat.astype(np.float32)])
    scores = bundle["model"].predict_proba(X)[:, 1].astype(np.float64)

    ratio = min(0.5, max(0.0001, float(alert_ratio)))
    alert_k = max(1, int(round(n * ratio)))
    alert_k = min(alert_k, n)
    order = np.argsort(-scores, kind="stable")
    show = max(1, min(int(display_limit), 3000, n))

    items = []
    for rank, idx in enumerate(order[:show], start=1):
        idx = int(idx)
        items.append({
            "rank": rank,
            "score": float(scores[idx]),
            "alert": rank <= alert_k,
            "txn_id": parsed["txn_ids"][idx],
            "time": parsed["times"][idx],
            "from_bank": parsed["fb"][idx],
            "from_account": parsed["fa"][idx],
            "to_bank": parsed["tb"][idx],
            "to_account": parsed["ta"][idx],
            "amount_received": float(parsed["amt_r"][idx]),
            "amount_paid": float(parsed["amt_p"][idx]),
            "currency_received": parsed["cur_r"][idx],
            "currency_paid": parsed["cur_p"][idx],
            "payment_format": parsed["fmt"][idx],
        })

    meta = bundle.get("meta", {})
    return {
        "ok": True,
        "filename": filename,
        "total_rows": int(n),
        "skipped_rows": int(parsed["skipped_rows"]),
        "missing_columns": parsed["missing"],
        "alert_ratio": ratio,
        "alert_k": int(alert_k),
        "alert_score_cutoff": float(scores[order[alert_k - 1]]),
        "shown": len(items),
        "items": items,
        "score_stats": {
            "max": float(scores.max()),
            "mean": float(scores.mean()),
            "min": float(scores.min()),
        },
        "model": {
            "name": meta.get("model_name", "梯度提升树"),
            "trained_at": meta.get("trained_at", ""),
            "train_rows": meta.get("train_rows", 0),
            "train_positives": meta.get("train_positives", 0),
            "ap": meta.get("ap"),
            "top1pct_recall": meta.get("top1pct_recall"),
            "top1pct_precision": meta.get("top1pct_precision"),
            "grade_rank": meta.get("grade_rank", ""),
            "grade_probability": meta.get("grade_probability", ""),
            "score_note": meta.get("score_note", ""),
        },
        "elapsed_ms": int(round((time.time() - t0) * 1000)),
        "disclaimer": (
            "模型只按单笔交易的字段排序：分数越低不代表没问题，排进前 1% 也不代表有问题；"
            "模型分不是真实概率，不能用来认定同伙或明知，只能作为先查哪一笔的线索。"
        ),
    }
