"""单笔交易特征：和 `机器学习实验_朴素贝叶斯/朴素贝叶斯_单笔交易洗钱识别_训练.py` 完全一致。

只依赖 numpy（不引入 pandas），方便 PyInstaller 打进 exe。
输入是一列列已经拆好的字段，输出：
  num  (n, 16) float32 —— 给高斯朴素贝叶斯 / 逻辑回归 / 梯度提升树
  cat  (n, 14) uint8   —— 类别码（独热给多项式、补集、伯努利 NB；原生码给梯度提升树）
"""
from __future__ import annotations

import numpy as np

# 金额分箱边界（对金额数值取 log10；与训练脚本一致）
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
]
CAT_NAMES = [
    "支付方式", "收款币种", "付款银行组", "收款银行组", "小时",
    "收款金额分箱", "付款金额分箱",
    "是否自转账", "是否同行", "是否跨币种",
    "收款金额为整数", "收款金额小于1", "收款金额大于1万", "收付金额相等",
]

TOP_BANKS = 15
NUM_DIM = len(NUM_NAMES)
CAT_DIM = len(CAT_NAMES)


def _codes(values, mapping, default: int) -> np.ndarray:
    return np.fromiter((mapping.get(str(v), default) for v in values),
                       dtype=np.int32, count=len(values))


def featurize(vocab, *, hours, weekdays, amt_r, amt_p, cur_r, cur_p,
              fmt, fb, fa, tb, ta):
    """把逐行字段算成 (num, cat)。

    vocab: (formats, currencies, top_from, top_to)，就是训练时 scan_vocab 的结果。
    hours / weekdays: 与记录等长的整数数组（weekday 周一=0，与 pandas day_of_week 一致）。
    amt_r / amt_p: 收款金额 / 付款金额（正数）。
    其余是等长字符串列表：支付方式、两侧币种、两侧银行、两侧账号。
    """
    formats, currencies, top_from, top_to = vocab
    n = len(amt_r)
    fmt_map = {k: i for i, k in enumerate(formats)}
    cur_map = {k: i for i, k in enumerate(currencies)}
    fb_map = {k: i for i, k in enumerate(top_from)}
    tb_map = {k: i for i, k in enumerate(top_to)}
    other_fb, other_tb = len(top_from), len(top_to)

    amt_r = np.asarray(amt_r, dtype=np.float64)
    amt_p = np.asarray(amt_p, dtype=np.float64)
    hours = np.asarray(hours, dtype=np.float32)
    weekdays = np.asarray(weekdays, dtype=np.float32)

    log_r = np.log10(amt_r + 1e-6).astype(np.float32)
    log_p = np.log10(amt_p + 1e-6).astype(np.float32)

    # 没见过的类别：训练脚本里 fillna(-1) 后又兜底成 0，这里保持一致
    fmt_code = np.where(_codes(fmt, fmt_map, -1) < 0, 0, _codes(fmt, fmt_map, -1))
    cur_r_code = np.where(_codes(cur_r, cur_map, -1) < 0, 0, _codes(cur_r, cur_map, -1))
    cur_p_code = np.where(_codes(cur_p, cur_map, -1) < 0, 0, _codes(cur_p, cur_map, -1))
    fb_code = _codes(fb, fb_map, other_fb)
    tb_code = _codes(tb, tb_map, other_tb)

    fb_a = np.asarray([str(x) for x in fb], dtype=object)
    fa_a = np.asarray([str(x) for x in fa], dtype=object)
    tb_a = np.asarray([str(x) for x in tb], dtype=object)
    ta_a = np.asarray([str(x) for x in ta], dtype=object)
    self_tx = ((fb_a == tb_a) & (fa_a == ta_a))
    same_bank = (fb_a == tb_a)
    cross_cur = (cur_r_code != cur_p_code)

    whole_r = np.abs(amt_r - np.round(amt_r)) < 1e-6
    whole_p = np.abs(amt_p - np.round(amt_p)) < 1e-6
    lt1 = amt_r < 1.0
    gt10k = amt_r > 10_000.0
    eq_amt = np.abs(amt_r - amt_p) < 1e-9
    wknd = (weekdays >= 5)

    num = np.zeros((n, NUM_DIM), dtype=np.float32)
    num[:, 0] = log_r
    num[:, 1] = log_p
    num[:, 2] = log_p - log_r
    num[:, 3] = np.sin(2 * np.pi * hours / 24.0)
    num[:, 4] = np.cos(2 * np.pi * hours / 24.0)
    num[:, 5] = np.sin(2 * np.pi * weekdays / 7.0)
    num[:, 6] = np.cos(2 * np.pi * weekdays / 7.0)
    num[:, 7] = wknd.astype(np.float32)
    num[:, 8] = self_tx.astype(np.float32)
    num[:, 9] = same_bank.astype(np.float32)
    num[:, 10] = cross_cur.astype(np.float32)
    num[:, 11] = whole_r.astype(np.float32)
    num[:, 12] = whole_p.astype(np.float32)
    num[:, 13] = lt1.astype(np.float32)
    num[:, 14] = gt10k.astype(np.float32)
    num[:, 15] = eq_amt.astype(np.float32)

    recv_bin = np.clip(np.digitize(log_r, BIN_EDGES), 0, len(BIN_EDGES)).astype(np.uint8)
    paid_bin = np.clip(np.digitize(log_p, BIN_EDGES), 0, len(BIN_EDGES)).astype(np.uint8)

    cat = np.zeros((n, CAT_DIM), dtype=np.uint8)
    cat[:, 0] = fmt_code.astype(np.uint8)
    cat[:, 1] = cur_r_code.astype(np.uint8)
    cat[:, 2] = fb_code.astype(np.uint8)
    cat[:, 3] = tb_code.astype(np.uint8)
    cat[:, 4] = np.clip(hours, 0, 23).astype(np.uint8)
    cat[:, 5] = recv_bin
    cat[:, 6] = paid_bin
    cat[:, 7] = self_tx.astype(np.uint8)
    cat[:, 8] = same_bank.astype(np.uint8)
    cat[:, 9] = cross_cur.astype(np.uint8)
    cat[:, 10] = whole_r.astype(np.uint8)
    cat[:, 11] = lt1.astype(np.uint8)
    cat[:, 12] = gt10k.astype(np.uint8)
    cat[:, 13] = eq_amt.astype(np.uint8)
    return num, cat
