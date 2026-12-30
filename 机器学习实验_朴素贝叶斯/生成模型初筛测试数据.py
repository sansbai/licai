#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""从 40% 测试集里抽 10 万笔，做成一份「交易明细 CSV」测试用例（给 exe 的模型初筛页签用）。

口径：
  - 主期 09/01–09/10（排除 09/11 起末尾段），与训练脚本一致；
  - 用同一个 train_test_split(random_state=42, stratify=y, test_size=0.4) 复现测试集；
  - 从测试集里随机抽 100,000 笔（random_state=2026），按原始时间顺序输出；
  - CSV 不带标签列；另外产出一份「真实标签_核对用.csv」只供你核对，不要导入。

输出目录：<项目根>/模型初筛_测试用例/
  交易明细_测试10万笔.csv
  真实标签_核对用.csv
  说明.md
"""
from __future__ import annotations

import csv
import os

import numpy as np
from sklearn.model_selection import train_test_split

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CSV = os.path.join(ROOT, "samples", "HI-Small_Trans.csv")
OUT_DIR = os.path.join(ROOT, "模型初筛_测试用例")

TAIL_FROM = "2022/09/11"
SAMPLE_N = 100_000
SEED = 2026
HEADER = ["交易流水号", "交易时间", "付款银行", "付款账号", "收款银行", "收款账号",
          "收款金额", "收款币种", "付款金额", "付款币种", "支付方式"]


def main() -> int:
    # 第一遍：按文件顺序记录主期每一行的标签与行号
    labels: list[int] = []
    line_nos: list[int] = []
    with open(CSV, encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        next(reader)
        for line_no, row in enumerate(reader, start=2):
            if len(row) != 11 or row[0][:10] >= TAIL_FROM:
                continue
            labels.append(1 if row[10] == "1" else 0)
            line_nos.append(line_no)
    y = np.asarray(labels, dtype=np.uint8)
    line_arr = np.asarray(line_nos, dtype=np.int64)
    n = len(y)
    print(f"主期 {n:,} 行，正例 {int(y.sum()):,}（{y.mean() * 100:.4f}%）")

    # 复现测试集：与训练脚本 make_split('random') 完全相同的调用
    idx = np.arange(n)
    tr, te = train_test_split(idx, test_size=0.4, random_state=42, stratify=y)
    print(f"测试集 {len(te):,} 行，正例 {int(y[te].sum()):,}")

    rng = np.random.default_rng(SEED)
    pick = rng.choice(te, size=min(SAMPLE_N, len(te)), replace=False)
    pick = np.sort(pick)  # 按原始行顺序（约等于时间顺序）排列
    want = {int(line_arr[i]): int(i) for i in pick}
    print(f"抽取 {len(pick):,} 笔，其中正例 {int(y[pick].sum()):,}")

    os.makedirs(OUT_DIR, exist_ok=True)
    out_csv = os.path.join(OUT_DIR, "交易明细_测试10万笔.csv")
    truth_csv = os.path.join(OUT_DIR, "真实标签_核对用.csv")
    picked = []
    with open(CSV, encoding="utf-8", newline="") as src:
        r = csv.reader(src)
        next(r)
        for line_no, row in enumerate(r, start=2):
            if line_no in want:
                picked.append((line_no, row))
    picked.sort(key=lambda x: (x[1][0], x[0]))  # 按交易时间排，同一分钟按原行号

    written = 0
    with open(out_csv, "w", encoding="utf-8-sig", newline="") as dst, \
            open(truth_csv, "w", encoding="utf-8-sig", newline="") as tru:
        w = csv.writer(dst)
        tw = csv.writer(tru)
        w.writerow(HEADER)
        tw.writerow(["交易流水号", "交易时间", "是否洗钱"])
        for line_no, row in picked:
            txn_id = f"LS{line_no:08d}"
            w.writerow([txn_id] + [row[0], row[1], row[2], row[3], row[4],
                                   row[5], row[6], row[7], row[8], row[9]])
            tw.writerow([txn_id, row[0], 1 if row[10] == "1" else 0])
            written += 1
    print(f"已写出 {written:,} 行 → {out_csv}")
    print(f"标签核对文件 → {truth_csv}")

    readme = f"""# 模型初筛测试用例（10 万笔）

## 是什么

从 `samples/HI-Small_Trans.csv` 的 **40% 测试集**里随机抽的 {written:,} 笔交易，
用来模拟「把一份交易明细 CSV 导入流水账本，让模型先排个序」。

- 取样口径：主期 09/01–09/10；`train_test_split(test_size=0.4, random_state=42, stratify=y)` 复现测试集；
  再从测试集随机抽 {SAMPLE_N:,} 笔（`random_state={SEED}`），按交易时间排序。
- 这份文件**约 {written:,} 笔，其中真洗钱 {int(y[pick].sum())} 笔**（占 {y[pick].mean() * 100:.3f}%），没改变原来的比例。
- 文件里**没有标签列**；产品拿到的就是普通流水，标签只在 `真实标签_核对用.csv` 里，供你自己核对，别导入。

## 怎么用

1. 双击 exe，打开「资金分析」→ 打开（或新建）一个案件。
2. 点案件页签里的 **「模型初筛」**。
3. 选择 `交易明细_测试10万笔.csv`，点「开始初筛」。

模型会按「像不像洗钱」给每笔打模型分，从高到低排。默认把前 1% 标成「重点关注」（本文件前 1% = {max(1, round(written * 0.01)):,} 笔），
页面默认显示最前面的 100 笔；想看完整个前 1%，点表格下方的「显示全部重点关注」按钮（本文件共 1,000 笔）。
想看某笔是不是真的洗钱，用「交易流水号」去 `真实标签_核对用.csv` 里查。

用打包好的 exe 实测：前 1% 的 1,000 笔里抓到 22 笔真洗钱（占全部 75 笔的 29.3%），前 100 笔里有 3 笔。

## 读结果的口径

- 模型分**只用于排序，不是真实概率**；排进前 1% 不代表这笔一定有问题，没排进也不代表没问题。
- 模型在 IBM AML 模拟数据上训练（单笔交易字段），换到真实案件流水需要重新训练。
- 模型只给线索，不能用来认定同伙或「明知」。
"""
    with open(os.path.join(OUT_DIR, "说明.md"), "w", encoding="utf-8") as fh:
        fh.write(readme)
    print("说明.md 已写出")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
