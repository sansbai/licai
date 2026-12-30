#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""IBM AML HI-Small：用朴素贝叶斯给每笔交易做「疑似洗钱 / 正常」二分类。

代码所在：机器学习实验_朴素贝叶斯/加特征_测试/朴素贝叶斯_含账户历史特征_训练.py
归档说明：这是「加入账户历史行为特征」的负面对照版本（2026-12-25 归档），
          按固定标准未通过，已从正式流程回退；保留用于汇报展示「试过什么、为什么不用」。
方法：朴素贝叶斯（高斯 / 多项式 / 补集 / 伯努利四种一起对照）
评估标准：写死在文件里的 STANDARD，运行时最先打印，不能看完结果再改。

三条口径，写结论时必须一起带上：
  1. 随机 60/40 切分有「同账户泄漏」：同一个账户的交易会同时出现在训练和测试里，
     指标偏乐观。另外跑一份按付款账户分组 / 按时间切分的对照。
  2. 类别极不平衡（约 0.1% 正例），准确率没有意义，重点看召回、命中率、排序分。
  3. 数据末尾 09/11–09/18 共 1108 行里有 655 笔洗钱（59.1%），与正文 0.10% 的
     比例完全不符，按项目既有约定排除，不参与训练和评估。

账户历史特征（2026-12-25 加入，只算严格早于本笔的记录）：
  - 数值版 8 列（原有 16 + 8 = 24 列）：过去 24h/7d 付款笔数与金额、过去 7d 收款笔数与金额、
    账户存在天数、距上次交易间隔、是否首次交易 —— 给高斯 NB（以及以后的逻辑回归/树模型）。
  - 分档版 5 列：同样的行为切成固定档进类别列，独热后给多项式 / 补集 / 伯努利 NB
    （原始类别列 14 列 → 19 列）。账号只用于分组统计，不作为模型输入。

用法（在项目根目录执行）：
    .venv/Scripts/python.exe "机器学习实验_朴素贝叶斯/朴素贝叶斯_单笔交易洗钱识别_训练.py" --split all
    .venv/Scripts/python.exe "机器学习实验_朴素贝叶斯/朴素贝叶斯_单笔交易洗钱识别_训练.py" --limit 200000 --split random
"""

from __future__ import annotations

import argparse
import collections
import csv
import json
import os
import sys
import time

import numpy as np
import pandas as pd
from scipy import sparse
from sklearn.metrics import (accuracy_score, average_precision_score, brier_score_loss,
                             confusion_matrix, roc_auc_score)
from sklearn.model_selection import train_test_split
from sklearn.naive_bayes import BernoulliNB, ComplementNB, GaussianNB, MultinomialNB
from sklearn.preprocessing import OneHotEncoder

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(SCRIPT_DIR))  # 归档在 加特征_测试/ 下，向上两级才是项目根目录
CSV = os.path.join(ROOT, "samples", "HI-Small_Trans.csv")
OUT_DIR = os.path.join(SCRIPT_DIR, "运行结果")
FIG_DIR = os.path.join(OUT_DIR, "截图")

# ============================ 先定死的评判标准 ============================
# 标准在看结果之前就写好，每次运行原样打印，不根据结果改门槛。
# 只看「最可疑的前 1%」这一档：约 2 万笔，和实际能安排复核的人力更接近。
STANDARD = {
    "task": "把测试集按可疑程度从高到低排，取最可疑的前 1%（约 2 万笔）交人复核",
    "baseline": "瞎排：前 1% 里只有约 1% 的真洗钱被找到，命中率约 0.09%；排序分约 0.0009",
    "tiers": [
        {"name": "优秀", "ap": 0.050, "recall_top1": 0.40, "hit_rate": "约 3.6%"},
        {"name": "良好", "ap": 0.020, "recall_top1": 0.25, "hit_rate": "约 2.2%"},
        {"name": "合格", "ap": 0.010, "recall_top1": 0.15, "hit_rate": "约 1.3%"},
    ],
    "prob_rule": "概率可信 = 布里尔分数低于基线（永远猜正常）；否则只能当排序分，不能当真实风险",
}

# 与项目既有约定一致：主期只取 09/01–09/10，末尾 09/11 起整段排除
TAIL_FROM = "2022/09/11"
TOP_BANKS = 15
COLS = ["TS", "FB", "FA", "TB", "TA", "AMT_R", "CUR_R", "AMT_P", "CUR_P", "FMT", "LABEL"]

# 金额分箱边界（对金额数值取 log10；数据未给汇率，跨币种只作粗粒度形态）
BIN_EDGES = np.array([-3, -2, -1, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9], dtype=np.float32)
BIN_LABELS = ["<0.001", "0.001~0.01", "0.01~0.1", "0.1~1", "1~10", "10~100",
              "100~1千", "1千~1万", "1万~10万", "10万~100万", "100万~1000万",
              "1000万~1亿", "1亿~10亿", ">=10亿"]

NUM_NAMES = [
    "log10_收款金额", "log10_付款金额", "log10_付款/收款比",
    "小时_sin", "小时_cos", "星期_sin", "星期_cos", "是否周末",
    "是否自转账", "是否同行", "是否跨币种",
    "收款金额为整数", "付款金额为整数",
    "收款金额小于1", "收款金额大于1万", "收付金额相等",
    # 以下 8 列为账户历史行为（数值版，2026-12-25）：全部只算严格早于本笔的记录
    "log1p_过去24h付款笔数", "log1p_过去24h付款金额",
    "log1p_过去7d付款笔数", "log1p_过去7d收款笔数", "log1p_过去7d收款金额",
    "log1p_账户存在天数", "log1p_距上次交易分钟", "首次交易标记",
]
CAT_NAMES = [
    "支付方式", "收款币种", "付款银行组", "收款银行组", "小时",
    "收款金额分箱", "付款金额分箱",
    "是否自转账", "是否同行", "是否跨币种",
    "收款金额为整数", "收款金额小于1", "收款金额大于1万", "收付金额相等",
    # 以下 5 列为账户历史行为的分档（与上面数值版一一对应，给文本式 NB 用）
    "过去24h付款笔数档", "过去7d付款笔数档", "过去7d收款笔数档",
    "距上次交易间隔档", "账户存在天数档",
]
H24_LABELS = ["0笔", "1笔", "2-3笔", "4-7笔", "8笔及以上"]
H7_LABELS = ["0笔", "1-2笔", "3-5笔", "6-15笔", "16笔及以上"]
GAP_LABELS = ["首次", "1小时内", "1-6小时", "6-24小时", "1-3天", "3天以上"]
AGE_LABELS = ["当天", "1-2天", "3-6天", "7天及以上"]
HEX_MAP = {f"{i:02X}": i for i in range(256)}


# --------------------------------------------------------------------------- 词典

def scan_vocab(path: str, limit: int | None = None):
    """扫一遍表头之外的行，取支付方式、币种、两侧 Top 银行。"""
    fmt = collections.Counter()
    cur = collections.Counter()
    fb = collections.Counter()
    tb = collections.Counter()
    n = 0
    with open(path, encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        next(reader)
        for row in reader:
            n += 1
            if limit is not None and n > limit:
                break
            if len(row) != 11 or row[0][:10] >= TAIL_FROM:
                continue
            fmt[row[9]] += 1
            cur[row[6]] += 1
            cur[row[8]] += 1
            fb[row[1]] += 1
            tb[row[3]] += 1
    formats = [k for k, _ in fmt.most_common()]
    currencies = [k for k, _ in cur.most_common()]
    top_from = [k for k, _ in fb.most_common(TOP_BANKS)]
    top_to = [k for k, _ in tb.most_common(TOP_BANKS)]
    return formats, currencies, top_from, top_to


def count_lines(path: str) -> int:
    n = 0
    with open(path, "rb") as f:
        while True:
            b = f.read(8 << 20)
            if not b:
                break
            n += b.count(b"\n")
    return n - 1  # 去掉表头


# --------------------------------------------------------------------------- 特征

def load_features(path: str, limit: int | None, vocab):
    """分块读取，边读边做特征，返回紧凑数组（内存不随原始表膨胀）。"""
    formats, currencies, top_from, top_to = vocab
    fmt_map = {k: i for i, k in enumerate(formats)}
    cur_map = {k: i for i, k in enumerate(currencies)}
    fb_map = {k: i for i, k in enumerate(top_from)}
    tb_map = {k: i for i, k in enumerate(top_to)}
    other_fb, other_tb = len(top_from), len(top_to)

    total = count_lines(path)
    if limit is not None:
        total = min(total, limit)
    y = np.zeros(total, dtype=np.uint8)
    ts_min = np.zeros(total, dtype=np.int32)
    group = np.zeros(total, dtype=np.uint8)  # 按付款账户末两位十六进制分桶
    num = np.zeros((total, len(NUM_NAMES)), dtype=np.float32)
    cat = np.zeros((total, len(CAT_NAMES)), dtype=np.uint8)
    # 账户历史行为要用到的原始字段：账号编号（只用于分组统计，不进模型）+ 原始金额
    fa_id = np.zeros(total, dtype=np.int32)
    ta_id = np.zeros(total, dtype=np.int32)
    amt_p_raw = np.zeros(total, dtype=np.float64)
    amt_r_raw = np.zeros(total, dtype=np.float64)
    acct_map: dict[str, int] = {}

    dtypes = {0: str, 1: str, 2: str, 3: str, 4: str, 5: float, 6: str,
              7: float, 8: str, 9: str, 10: float}
    pos = 0
    seen = 0
    t0 = time.time()
    reader = pd.read_csv(path, header=None, names=COLS, dtype=dtypes, skiprows=1, chunksize=250_000)
    for chunk in reader:
        if limit is not None and seen >= limit:
            break
        if limit is not None and seen + len(chunk) > limit:
            chunk = chunk.iloc[: limit - seen]
        seen += len(chunk)
        ts = chunk["TS"].astype(str)
        keep = (ts.str.slice(0, 10) < TAIL_FROM).to_numpy()
        if not keep.any():
            continue
        c = chunk.loc[keep]
        n = len(c)
        s, e = pos, pos + n
        pos = e

        dt = pd.to_datetime(c["TS"], format="%Y/%m/%d %H:%M", errors="coerce")
        hour = dt.dt.hour.fillna(0).to_numpy(np.float32)
        weekday = dt.dt.day_of_week.fillna(0).to_numpy(np.float32)
        ts_min[s:e] = ((dt - pd.Timestamp("2022-09-01")).dt.total_seconds() // 60).fillna(0).astype("int32").to_numpy()

        amt_r = pd.to_numeric(c["AMT_R"], errors="coerce").fillna(0.0).to_numpy(np.float64)
        amt_p = pd.to_numeric(c["AMT_P"], errors="coerce").fillna(0.0).to_numpy(np.float64)
        amt_r_raw[s:e] = amt_r
        amt_p_raw[s:e] = amt_p

        # 账号 -> 临时整数编号（同一份数据里跨块保持一致；编号只拿来分组统计）
        fa_s = c["FA"].astype(str)
        ta_s = c["TA"].astype(str)
        for _side in (fa_s, ta_s):
            for _a in pd.unique(_side):
                if _a not in acct_map:
                    acct_map[_a] = len(acct_map)
        fa_id[s:e] = fa_s.map(acct_map).to_numpy(np.int32)
        ta_id[s:e] = ta_s.map(acct_map).to_numpy(np.int32)
        log_r = np.log10(amt_r + 1e-6).astype(np.float32)
        log_p = np.log10(amt_p + 1e-6).astype(np.float32)

        fmt_code = c["FMT"].map(fmt_map).fillna(-1).astype(np.int16).to_numpy()
        cur_r = c["CUR_R"].map(cur_map).fillna(-1).astype(np.int16).to_numpy()
        cur_p = c["CUR_P"].map(cur_map).fillna(-1).astype(np.int16).to_numpy()
        # 没见过的码（极少）归到最后一类之外的兜底：用 0 处理并保证非负
        fmt_code = np.where(fmt_code < 0, 0, fmt_code)
        cur_r = np.where(cur_r < 0, 0, cur_r)
        cur_p = np.where(cur_p < 0, 0, cur_p)

        fb_code = c["FB"].map(fb_map).fillna(other_fb).astype(np.int16).to_numpy()
        tb_code = c["TB"].map(tb_map).fillna(other_tb).astype(np.int16).to_numpy()

        self_tx = (c["FB"].astype(str) + ":" + c["FA"].astype(str)) == (c["TB"].astype(str) + ":" + c["TA"].astype(str))
        self_tx = self_tx.to_numpy()
        same_bank = (c["FB"].astype(str) == c["TB"].astype(str)).to_numpy()
        cross_cur = (cur_r != cur_p).astype(np.float32)
        whole_r = (np.abs(amt_r - np.round(amt_r)) < 1e-6)
        whole_p = (np.abs(amt_p - np.round(amt_p)) < 1e-6)
        lt1 = amt_r < 1.0
        gt10k = amt_r > 10_000.0
        eq_amt = np.abs(amt_r - amt_p) < 1e-9
        wknd = (weekday >= 5).astype(np.float32)

        hr = hour.astype(np.float32)
        num[s:e, 0] = log_r
        num[s:e, 1] = log_p
        num[s:e, 2] = log_p - log_r
        num[s:e, 3] = np.sin(2 * np.pi * hr / 24.0)
        num[s:e, 4] = np.cos(2 * np.pi * hr / 24.0)
        num[s:e, 5] = np.sin(2 * np.pi * weekday / 7.0)
        num[s:e, 6] = np.cos(2 * np.pi * weekday / 7.0)
        num[s:e, 7] = wknd
        num[s:e, 8] = self_tx.astype(np.float32)
        num[s:e, 9] = same_bank.astype(np.float32)
        num[s:e, 10] = cross_cur
        num[s:e, 11] = whole_r.astype(np.float32)
        num[s:e, 12] = whole_p.astype(np.float32)
        num[s:e, 13] = lt1.astype(np.float32)
        num[s:e, 14] = gt10k.astype(np.float32)
        num[s:e, 15] = eq_amt.astype(np.float32)

        recv_bin = np.clip(np.digitize(log_r, BIN_EDGES), 0, len(BIN_EDGES)).astype(np.uint8)
        paid_bin = np.clip(np.digitize(log_p, BIN_EDGES), 0, len(BIN_EDGES)).astype(np.uint8)
        cat[s:e, 0] = fmt_code
        cat[s:e, 1] = cur_r
        cat[s:e, 2] = fb_code
        cat[s:e, 3] = tb_code
        cat[s:e, 4] = hour.astype(np.uint8)
        cat[s:e, 5] = recv_bin
        cat[s:e, 6] = paid_bin
        cat[s:e, 7] = self_tx.astype(np.uint8)
        cat[s:e, 8] = same_bank.astype(np.uint8)
        cat[s:e, 9] = cross_cur.astype(np.uint8)
        cat[s:e, 10] = whole_r.astype(np.uint8)
        cat[s:e, 11] = lt1.astype(np.uint8)
        cat[s:e, 12] = gt10k.astype(np.uint8)
        cat[s:e, 13] = eq_amt.astype(np.uint8)

        last2 = c["FA"].astype(str).str.slice(-2).str.upper().map(HEX_MAP).fillna(0).astype(np.uint8).to_numpy()
        group[s:e] = (last2 >= 154).astype(np.uint8)  # 约 60% / 40%
        y[s:e] = pd.to_numeric(c["LABEL"], errors="coerce").fillna(0).astype(np.uint8).to_numpy()

        if pos % 1_000_000 < n:
            print(f"  已读 {pos:,} 行（过滤后），{time.time() - t0:.0f}s", flush=True)

    print(f"  已读 {pos:,} 行（过滤后），耗时 {time.time() - t0:.1f}s，开始算账户历史行为...", flush=True)
    hist_num, hist_cat = add_history_features(ts_min[:pos], fa_id[:pos], ta_id[:pos],
                                              amt_p_raw[:pos], amt_r_raw[:pos])
    num[:pos, 16:len(NUM_NAMES)] = hist_num
    cat[:pos, 14:len(CAT_NAMES)] = hist_cat

    y = y[:pos]
    ts_min = ts_min[:pos]
    group = group[:pos]
    num = num[:pos]
    cat = cat[:pos]
    print(f"  特征构建完成：{pos:,} 行，{len(NUM_NAMES)} 个数值特征"
          f"（原有 16 + 历史行为 8），{len(CAT_NAMES)} 个类别列"
          f"（原有 14 + 历史分档 5），耗时 {time.time() - t0:.1f}s", flush=True)
    return y, num, cat, ts_min, group


def add_history_features(ts_min, fa_id, ta_id, amt_p, amt_r):
    """账户历史行为特征：只用「严格早于本笔」的记录，按账户分别做滚动统计。

    口径：一个账户的事件 = 它作为付款方的交易 + 作为收款方的交易；
    对每笔交易的付款账户，统计它在更早时间里的行为。
    返回 (数值版 (n,8) float32, 分档版 (n,5) uint8)。
    """
    n = len(ts_min)
    ts = ts_min.astype(np.int64)
    C = 10_000_000  # 大于时间轴总分钟数，把 (账户, 时间) 拼成有序整数：账户号*C + 分钟
    W24, W7D = 1440, 10080

    # ---- 付款事件表：按 (付款账户, 时间) 排序 ----
    op = np.lexsort((ts, fa_id))
    pa = fa_id[op].astype(np.int64)
    pt = ts[op]
    pa_amt = amt_p[op].astype(np.float64)
    Vp = pa * C + pt
    pref_p = np.concatenate(([0.0], np.cumsum(pa_amt)))
    end_p = np.searchsorted(Vp, Vp, side="left")  # 同(账户,时间)第一条 = 严格早于本笔的上界
    s24 = np.searchsorted(Vp, pa * C + pt - W24, side="left")
    s7 = np.searchsorted(Vp, pa * C + pt - W7D, side="left")
    cnt24_s = end_p - s24
    cnt7_s = end_p - s7
    sum24_s = pref_p[end_p] - pref_p[s24]
    del Vp, pref_p

    # ---- 同一付款账户过去的收款事件 ----
    orr = np.lexsort((ts, ta_id))
    ra = ta_id[orr].astype(np.int64)
    rt = ts[orr]
    ra_amt = amt_r[orr].astype(np.float64)
    Vr = ra * C + rt
    pref_r = np.concatenate(([0.0], np.cumsum(ra_amt)))
    key_r = pa * C + pt
    r_end = np.searchsorted(Vr, key_r, side="left")
    r_start = np.searchsorted(Vr, key_r - W7D, side="left")
    rcnt7_s = r_end - r_start
    ramt7_s = pref_r[r_end] - pref_r[r_start]
    del Vr, pref_r, ra, rt, ra_amt, orr, key_r

    # ---- 账户全部事件（收+付）：距上次交易、是否首次出现、账户首见时间 ----
    e_acct = np.concatenate([fa_id, ta_id]).astype(np.int64)
    e_ts = np.concatenate([ts, ts])
    oe = np.lexsort((e_ts, e_acct))
    ea = e_acct[oe]
    et = e_ts[oe]
    del e_acct, e_ts
    Ve = ea * C + et
    first_idx = np.searchsorted(Ve, Ve, side="left")
    del Ve
    prev = first_idx - 1
    prev_ok = prev >= 0
    prev_safe = np.clip(prev, 0, None)
    same_acct = prev_ok & (ea[prev_safe] == ea)
    gap_e = np.where(same_acct, et - et[prev_safe], 0.0)
    del first_idx, prev, prev_ok, prev_safe

    # 账户存在天数：该账户（任一方向）最早一次出现到本笔
    n_acct = int(max(fa_id.max(), ta_id.max())) + 1
    fpos = np.searchsorted(ea, np.arange(n_acct, dtype=np.int64), side="left")
    first_t = et[np.clip(fpos, 0, 2 * n - 1)]
    age_min = ts - first_t[fa_id].astype(np.int64)
    del ea, et

    # 把排序后的结果映射回原始行顺序（事件数组前 n 个就是付款方事件，下标与行号一致）
    pose = np.empty(2 * n, dtype=np.int64)
    pose[oe] = np.arange(2 * n)
    del oe
    p_ev = pose[:n]
    del pose
    gap_row = gap_e[p_ev]
    has_prev = same_acct[p_ev]
    del gap_e, same_acct, p_ev

    def back(v_sorted):
        out = np.empty(n, dtype=np.float64)
        out[op] = v_sorted
        return out

    cnt24 = back(cnt24_s)
    sum24 = back(sum24_s)
    cnt7 = back(cnt7_s)
    rcnt7 = back(rcnt7_s)
    ramt7 = back(ramt7_s)
    del op, pa, pt, pa_amt, cnt24_s, cnt7_s, sum24_s, rcnt7_s, ramt7_s

    hist_num = np.zeros((n, 8), dtype=np.float32)
    hist_num[:, 0] = np.log1p(cnt24)
    hist_num[:, 1] = np.log1p(sum24)
    hist_num[:, 2] = np.log1p(cnt7)
    hist_num[:, 3] = np.log1p(rcnt7)
    hist_num[:, 4] = np.log1p(ramt7)
    hist_num[:, 5] = np.log1p(age_min / 1440.0)
    hist_num[:, 6] = np.where(has_prev, np.log1p(gap_row), 0.0)
    hist_num[:, 7] = (~has_prev).astype(np.float32)

    # ---- 分档版：读起来是一组固定档位，给多项式 / 补集 / 伯努利 NB 独热用 ----
    def bin_code(x, edges):
        return np.clip(np.digitize(x, edges), 0, len(edges)).astype(np.uint8)

    age_days = age_min / 1440.0
    gap_cat = np.where(has_prev, 1 + np.digitize(gap_row, [60, 360, 1440, 4320]), 0)
    hist_cat = np.zeros((n, 5), dtype=np.uint8)
    hist_cat[:, 0] = bin_code(cnt24, [1, 2, 4, 8])
    hist_cat[:, 1] = bin_code(cnt7, [1, 3, 6, 16])
    hist_cat[:, 2] = bin_code(rcnt7, [1, 3, 6, 16])
    hist_cat[:, 3] = np.clip(gap_cat, 0, 5).astype(np.uint8)
    hist_cat[:, 4] = bin_code(age_days, [1, 3, 7])
    return hist_num, hist_cat


# --------------------------------------------------------------------------- 切分

def make_split(kind: str, y, ts_min, group):
    idx = np.arange(len(y))
    if kind == "random":
        tr, te = train_test_split(idx, test_size=0.4, random_state=42, stratify=y)
        return np.sort(tr), np.sort(te)
    if kind == "account":
        tr = idx[group == 0]
        te = idx[group == 1]
        return tr, te
    if kind == "time":
        k = int(len(y) * 0.6)
        cutoff = np.partition(ts_min, k)[k]
        tr = idx[ts_min < cutoff]
        te = idx[ts_min >= cutoff]
        return tr, te
    raise ValueError(kind)


# --------------------------------------------------------------------------- 评估

def evaluate(y_true, proba, train_prev: float) -> dict:
    pred = (proba >= 0.5).astype(np.uint8)
    tn, fp, fn, tp = confusion_matrix(y_true, pred, labels=[0, 1]).ravel()
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
    out = {
        "n_test": int(len(y_true)),
        "n_pos": int(y_true.sum()),
        "accuracy": float(accuracy_score(y_true, pred)),
        "precision": float(prec),
        "recall": float(rec),
        "f1": float(f1),
        "confusion_matrix": {"tn": int(tn), "fp": int(fp), "fn": int(fn), "tp": int(tp)},
        "ap": float(average_precision_score(y_true, proba)),
        "roc_auc": float(roc_auc_score(y_true, proba)),
        "brier": float(brier_score_loss(y_true, proba)),
        "brier_baseline": float(train_prev * (1 - train_prev)),
        "mean_proba_pos": float(proba[y_true == 1].mean()) if (y_true == 1).any() else 0.0,
        "mean_proba_neg": float(proba[y_true == 0].mean()) if (y_true == 0).any() else 0.0,
    }
    # 告警预算：按概率从高到低取前 k 笔，看能抓到多少真洗钱
    order = np.argsort(-proba, kind="stable")
    ys = y_true[order]
    for frac in (0.001, 0.005, 0.01):
        k = max(1, int(len(y_true) * frac))
        tp_k = int(ys[:k].sum())
        out[f"top{frac * 100:g}pct"] = {
            "k": k, "tp": tp_k,
            "precision": float(tp_k / k),
            "recall": float(tp_k / max(1, int(y_true.sum()))),
        }
    return out


def reliability(y_true, proba, bins=10):
    """等频分箱的校准曲线数据（返回每箱：平均预测概率、真实正例率、样本数）。"""
    edges = np.quantile(proba, np.linspace(0, 1, bins + 1))
    edges = np.unique(edges)
    if len(edges) < 2:
        return {"mean_pred": [float(proba.mean())], "frac_pos": [float(y_true.mean())], "count": [len(y_true)]}
    idx = np.clip(np.digitize(proba, edges[1:-1]), 0, len(edges) - 2)
    mp, fp, cnt = [], [], []
    for b in range(len(edges) - 1):
        m = idx == b
        if not m.any():
            continue
        mp.append(float(proba[m].mean()))
        fp.append(float(y_true[m].mean()))
        cnt.append(int(m.sum()))
    return {"mean_pred": mp, "frac_pos": fp, "count": cnt}


def ece(y_true, proba, bins=10) -> float:
    r = reliability(y_true, proba, bins)
    n = len(y_true)
    return float(sum(c * abs(a - b) for a, b, c in zip(r["mean_pred"], r["frac_pos"], r["count"])) / max(1, n))


# --------------------------------------------------------------------------- 主流程

def category_groups(vocab):
    """19 个类别列各自的分级顺序，码值与之一一对应（后 5 列为账户历史行为分档）。"""
    formats, currencies, top_from, top_to = vocab
    flags = ["否", "是"]
    return [
        ("支付方式", formats),
        ("收款币种", currencies),
        ("付款银行组", [f"付款行_{b}" for b in top_from] + ["其他付款行"]),
        ("收款银行组", [f"收款行_{b}" for b in top_to] + ["其他收款行"]),
        ("小时", [f"{h:02d}时" for h in range(24)]),
        ("收款金额分箱", BIN_LABELS),
        ("付款金额分箱", BIN_LABELS),
    ] + [(name, flags) for name in [
        "是否自转账", "是否同行", "是否跨币种",
        "收款金额为整数", "收款金额小于1", "收款金额大于1万", "收付金额相等"]] + [
        ("过去24h付款笔数档", H24_LABELS),
        ("过去7d付款笔数档", H7_LABELS),
        ("过去7d收款笔数档", H7_LABELS),
        ("距上次交易间隔档", GAP_LABELS),
        ("账户存在天数档", AGE_LABELS),
    ]


def build_categories(vocab):
    """OneHotEncoder 接收整数码，所以每列给出一串连续整数级别的列表。"""
    return [list(range(len(labels))) for _, labels in category_groups(vocab)]


def pretty_feature_names(vocab):
    names = []
    for prefix, labels in category_groups(vocab):
        for lab in labels:
            names.append(f"{prefix}_{lab}")
    return names


def build_models():
    return [
        ("高斯朴素贝叶斯", GaussianNB()),
        ("多项式朴素贝叶斯", MultinomialNB()),
        ("补集朴素贝叶斯", ComplementNB()),
        ("伯努利朴素贝叶斯", BernoulliNB()),
    ]


def print_standard(smoke: bool = False):
    """运行最开始先讲清楚尺子，方便截图。"""
    print("=" * 76)
    print("先定标准，再看结果（每次运行都一样，不许看完结果改门槛）")
    print(f"任务：{STANDARD['task']}。")
    print(f"瞎排的基线：{STANDARD['baseline']}。")
    print("排序等级（两个条件都要满足）：")
    for t in STANDARD["tiers"]:
        print(f"  {t['name']}：排序分 AP ≥ {t['ap']:.3f} 且 前1%召回 ≥ {t['recall_top1'] * 100:.0f}%"
              f"（对应前1%命中率{t['hit_rate']}）")
    print("  合格线都达不到 = 不合格。")
    print("概率可信（单独判）：布里尔分数 < 基线（永远猜正常）才达标；")
    print("  否则排序也许能用，但不能说『这笔有 xx% 可能是洗钱』。")
    print("提醒：就算优秀，前 1% 里也有约 96% 是误报；模型只给线索排序，不能定案。")
    if smoke:
        print("【试跑模式】--limit 只取前 N 行，正例率会变，下面的等级不用于正式结论。")
    print("=" * 76, flush=True)


def grade_rank(m: dict) -> str:
    """固定的排序等级：从高到低逐档对照，必须同时满足 AP 和前 1% 召回。"""
    for t in STANDARD["tiers"]:
        if m["ap"] >= t["ap"] and m["top1pct"]["recall"] >= t["recall_top1"]:
            return t["name"]
    return "不合格"


def grade_model(m: dict) -> None:
    m["grade_rank"] = grade_rank(m)
    m["grade_probability"] = "达标" if m["brier"] < m["brier_baseline"] else "不达标"


def fit_one(name, clf, Xtr, ytr, Xte, yte, train_prev):
    t0 = time.time()
    clf.fit(Xtr, ytr)
    proba = clf.predict_proba(Xte)[:, 1]
    m = evaluate(yte, proba, train_prev)
    grade_model(m)
    m["fit_eval_seconds"] = round(time.time() - t0, 1)
    return clf, proba, m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="all", choices=["random", "account", "time", "all"])
    ap.add_argument("--limit", type=int, default=None, help="只取前 N 行（冒烟用）")
    ap.add_argument("--out", default=OUT_DIR)
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    os.makedirs(FIG_DIR, exist_ok=True)
    print_standard(smoke=args.limit is not None)

    print("[1/4] 扫描词典（支付方式 / 币种 / Top 银行）...", flush=True)
    vocab = scan_vocab(CSV, args.limit)
    formats, currencies, top_from, top_to = vocab
    print(f"  支付方式 {len(formats)} 种；币种 {len(currencies)} 种；"
          f"银行各取 Top {TOP_BANKS}，其余归 other", flush=True)

    print("[2/4] 读取交易并构建每笔交易的特征...", flush=True)
    y, num, cat, ts_min, group = load_features(CSV, args.limit, vocab)
    n = len(y)
    print(f"  正例 {int(y.sum()):,} / {n:,} = {y.mean() * 100:.3f}%", flush=True)

    splits = ["random", "account", "time"] if args.split == "all" else [args.split]
    results = {}

    for sk in splits:
        tr, te = make_split(sk, y, ts_min, group)
        ytr, yte = y[tr], y[te]
        train_prev = float(ytr.mean())
        print(f"\n[3/4] 切分={sk}: 训练 {len(tr):,}（正例 {int(ytr.sum()):,}），"
              f"测试 {len(te):,}（正例 {int(yte.sum()):,}）", flush=True)

        encoder = OneHotEncoder(categories=build_categories(vocab), handle_unknown="ignore",
                                sparse_output=True, dtype=np.float32)
        Xtr_cat = encoder.fit_transform(cat[tr])
        Xte_cat = encoder.transform(cat[te])
        Xtr_num = num[tr]
        Xte_num = num[te]
        print(f"  数值特征矩阵 {Xtr_num.shape}；独热特征矩阵 {Xtr_cat.shape}，"
              f"每行非零 {Xtr_cat.nnz / len(tr):.1f}", flush=True)

        split_res = {"n_train": int(len(tr)), "n_test": int(len(te)),
                     "pos_train": int(ytr.sum()), "pos_test": int(yte.sum()),
                     "models": {}}
        probas = {}
        models = {}
        for name, clf in build_models():
            if name == "高斯朴素贝叶斯":
                clf, proba, m = fit_one(name, clf, Xtr_num, ytr, Xte_num, yte, train_prev)
            else:
                clf, proba, m = fit_one(name, clf, Xtr_cat, ytr, Xte_cat, yte, train_prev)
            m["ece_quantile"] = ece(yte, proba)
            probas[name] = proba.astype(np.float32)
            models[name] = clf
            split_res["models"][name] = m
            print(f"  {name}：排序等级={m['grade_rank']}｜概率可信={m['grade_probability']}｜"
                  f"排序分 AP={m['ap']:.4f}｜前1%召回={m['top1pct']['recall'] * 100:.1f}%"
                  f"｜前1%命中率={m['top1pct']['precision'] * 100:.1f}%"
                  f"｜Brier={m['brier']:.6f}（基线 {m['brier_baseline']:.6f}）"
                  f" [{m['fit_eval_seconds']}s]", flush=True)

        # 概率校准（等频 10 箱）
        split_res["reliability"] = {name: reliability(yte, p) for name, p in probas.items()}
        if sk == "random":
            split_res["tokens"] = token_insight(pretty_feature_names(vocab), models["多项式朴素贝叶斯"])
            split_res["feature_names"] = pretty_feature_names(vocab)
            # 保存测试集概率供画图（随机切分）
            np.savez_compressed(os.path.join(args.out, "random_probas.npz"),
                                y=yte, **{k.replace(" ", "_"): v for k, v in probas.items()})
        results[sk] = split_res

        del Xtr_cat, Xte_cat, Xtr_num, Xte_num, encoder

    results["meta"] = {
        "rows_main": int(n),
        "positive_main": int(y.sum()),
        "positive_rate": float(y.mean()),
        "excluded_tail_from": TAIL_FROM,
        "feature_num": NUM_NAMES,
        "feature_cat": CAT_NAMES,
        "formats": formats,
        "currencies": currencies,
        "top_from_banks": top_from,
        "top_to_banks": top_to,
        "split_note": "random=60/40 分层随机；account=按付款账户末两位哈希分桶 60/40；time=按时间前 60% 训练",
        "standard": STANDARD,
        "standard_note": "排序等级看 AP 与前1%召回，必须同时达标；概率可信看 Brier 是否低于基线",
    }
    out_path = os.path.join(args.out, "results.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2, default=str)
    print(f"\n结果已保存：{out_path}", flush=True)

    if "random" in results:
        print("\n" + "=" * 76)
        print("【对照固定标准的结论（随机 60/40 主切分）】")
        for name, m in results["random"]["models"].items():
            print(f"  {name}：排序等级={m['grade_rank']}｜概率可信={m['grade_probability']}")
            print(f"    前1%召回 {m['top1pct']['recall'] * 100:.1f}%，前1%命中率"
                  f" {m['top1pct']['precision'] * 100:.1f}%，排序分 AP {m['ap']:.4f}")
        best_ap = max(m["ap"] for m in results["random"]["models"].values())
        best = [n for n, m in results["random"]["models"].items() if m["ap"] == best_ap]
        print(f"  排序最好：{'、'.join(best)}")
        prob_ok = [n for n, m in results["random"]["models"].items() if m["grade_probability"] == "达标"]
        if prob_ok:
            print(f"  概率可信达标：{'、'.join(prob_ok)}；其余模型只能当排序分用。")
        else:
            print("  结论：排序能当线索筛选；概率全部未达标，不能对外说『这笔有 xx% 是洗钱』。")
        print("  不管等级多高，都只用于线索排序，不能认定同伙或明知。")
        print("=" * 76, flush=True)
        plot_all(results["random"], os.path.join(args.out, "random_probas.npz"),
                 os.path.join(args.out, "截图"))


def token_insight(names, mnb) -> dict:
    """多项式朴素贝叶斯把哪些「词」判为更像洗钱 / 更像正常。"""
    diff = mnb.feature_log_prob_[1] - mnb.feature_log_prob_[0]
    order = np.argsort(diff)
    return {
        "more_laundering": [[names[i], float(diff[i])] for i in order[::-1][:15]],
        "more_normal": [[names[i], float(diff[i])] for i in order[:15]],
    }


# --------------------------------------------------------------------------- 图

def plot_all(res: dict, proba_path: str, fig_dir: str | None = None):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from sklearn.metrics import precision_recall_curve
    except Exception as e:  # pragma: no cover
        print("画图跳过：", e)
        return
    fig_dir = fig_dir or FIG_DIR
    os.makedirs(fig_dir, exist_ok=True)
    plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "Arial"]
    plt.rcParams["axes.unicode_minus"] = False
    data = np.load(proba_path)
    yte = data["y"]
    colors = {"高斯朴素贝叶斯": "#1f77b4", "多项式朴素贝叶斯": "#d62728",
              "补集朴素贝叶斯": "#2ca02c", "伯努利朴素贝叶斯": "#9467bd"}

    # 图 1：PR 曲线
    fig, ax = plt.subplots(figsize=(7, 5))
    for name, m in res["models"].items():
        key = name.replace(" ", "_")
        p = data[key]
        prec, rec, _ = precision_recall_curve(yte, p)
        step = max(1, len(prec) // 2000)
        ax.plot(rec[::step], prec[::step], label=f"{name} (AP={m['ap']:.3f})", color=colors[name])
    ax.axhline(yte.mean(), ls="--", c="gray", lw=1, label=f"随机水平 ({yte.mean() * 100:.2f}%)")
    ax.set_xlabel("召回率（真洗钱里抓到了多少）")
    ax.set_ylabel("精确率（报警里有多少是真的）")
    ax.set_title("随机 60/40 切分：四种朴素贝叶斯的 PR 曲线")
    ax.set_xlim(0, 1.0)
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(os.path.join(fig_dir, "01_精确率召回曲线.png"), dpi=150)
    plt.close(fig)

    # 图 2：校准曲线（等频 10 箱）。
    # 高斯 NB 的概率全在 0.17~0.99 之间（Brier 0.84），画进来会把其他三条压成一条贴底的线，
    # 所以单独用文字注明，图上只画三种「文本式」朴素贝叶斯，并改用双对数坐标。
    fig, ax = plt.subplots(figsize=(7, 5))
    for name, r in res["reliability"].items():
        if name == "高斯朴素贝叶斯":
            continue
        x = np.clip(np.array(r["mean_pred"]), 1e-6, None)
        yv = np.clip(np.array(r["frac_pos"]), 1e-6, None)
        ax.plot(x, yv, "o-", label=name, color=colors[name], ms=4, lw=1.2)
    lo, hi = 1e-6, 0.05
    ax.plot([lo, hi], [lo, hi], "k--", lw=1, label="完美校准（预测=实际）")
    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xlim(lo, hi)
    ax.set_ylim(lo, hi)
    ax.set_xlabel("模型给的洗钱概率（等频 10 箱均值，对数轴）")
    ax.set_ylabel("箱内真实洗钱比例（对数轴）")
    ax.set_title("随机切分：概率校准曲线（高斯NB 未画：Brier=0.84，几乎全判为洗钱）")
    ax.legend(fontsize=8, loc="upper left")
    fig.tight_layout()
    fig.savefig(os.path.join(fig_dir, "02_概率校准曲线.png"), dpi=150)
    plt.close(fig)

    # 图 3：多项式 NB 的得分分布：正常交易 vs 实际洗钱，标出前 1% 告警线
    fig, ax = plt.subplots(figsize=(7, 4.5))
    p = data["多项式朴素贝叶斯"]
    lp = np.log10(np.clip(p, 1e-12, None))
    ax.hist(lp[yte == 0], bins=100, density=True, alpha=0.55, color="#9ecae1", label="正常交易")
    ax.hist(lp[yte == 1], bins=40, density=True, alpha=0.65, color="#d62728", label="实际洗钱交易")
    cut = np.log10(np.quantile(p, 0.99) + 1e-12)
    ax.axvline(cut, color="black", ls="--", lw=1.2, label="前 1% 告警线")
    ax.set_xlabel("log10(模型预测的洗钱概率)")
    ax.set_ylabel("密度")
    ax.set_title(f"多项式朴素贝叶斯：前 1% 告警抓到 {res['models']['多项式朴素贝叶斯']['top1pct']['recall'] * 100:.1f}% 的洗钱交易，精确率 {res['models']['多项式朴素贝叶斯']['top1pct']['precision'] * 100:.1f}%")
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(os.path.join(fig_dir, "03_得分分布_前1%告警线.png"), dpi=150)
    plt.close(fig)
    print("图已保存到", fig_dir, flush=True)


if __name__ == "__main__":
    main()
