#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把课程实验里排序最好的模型（梯度提升树）训练好，导出成 exe 内置的模型文件。

只训练一个模型、只导出模型 + 词典 + 指标，不覆盖实验的结果/截图。
训练口径与 `朴素贝叶斯_单笔交易洗钱识别_训练.py --split random` 完全一致：
  - 主期 09/01–09/10（排除 09/11 起末尾段）
  - 随机 60/40 分层（random_state=42, stratify=y）
  - 16 数值 + 14 类别原生整数码（不独热）
  - HistGradientBoostingClassifier(max_iter=150, learning_rate=0.1,
        early_stopping=True, random_state=42, categorical_features=16..29)

输出：<项目根>/model/laundering_gbdt.joblib

用法（项目根目录）：
    .venv/Scripts/python.exe "机器学习实验_朴素贝叶斯/导出给exe用的模型.py"
"""
from __future__ import annotations

import datetime
import importlib.util
import json
import os
import sys
import time

import joblib
import numpy as np
import sklearn
from sklearn.metrics import average_precision_score, brier_score_loss

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

TRAIN_PY = os.path.join(HERE, "朴素贝叶斯_单笔交易洗钱识别_训练.py")
OUT_PATH = os.path.join(ROOT, "model", "laundering_gbdt.joblib")


def load_train_module():
    spec = importlib.util.spec_from_file_location("ml_train", TRAIN_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    t0 = time.time()
    t = load_train_module()

    print("[1/4] 扫描词典 ...", flush=True)
    vocab = t.scan_vocab(t.CSV, None)
    formats, currencies, top_from, top_to = vocab

    print("[2/4] 读取主期数据并构建特征 ...", flush=True)
    y, num, cat, ts_min, group = t.load_features(t.CSV, None, vocab)
    tr, te = t.make_split("random", y, ts_min, group)
    ytr, yte = y[tr], y[te]
    print(f"  训练 {len(tr):,}（正例 {int(ytr.sum()):,}），测试 {len(te):,}（正例 {int(yte.sum()):,}）",
          flush=True)

    print("[3/4] 训练梯度提升树 ...", flush=True)
    name, kind, clf = next(x for x in t.build_models() if x[0] == "梯度提升树")
    assert kind == "raw"
    Xtr = np.hstack([num[tr], cat[tr].astype(np.float32)])
    Xte = np.hstack([num[te], cat[te].astype(np.float32)])
    clf.fit(Xtr, ytr)
    proba = clf.predict_proba(Xte)[:, 1].astype(np.float64)

    m = t.evaluate(yte, proba, float(ytr.mean()))
    t.grade_model(m)
    meta = {
        "model_name": "梯度提升树",
        "model_file": "model/laundering_gbdt.joblib",
        "trained_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "data": "IBM AML HI-Small（samples/HI-Small_Trans.csv）",
        "split": "随机 60/40 分层，random_state=42",
        "train_rows": int(len(tr)),
        "train_positives": int(ytr.sum()),
        "eval_rows": int(len(te)),
        "eval_positives": int(yte.sum()),
        "ap": float(m["ap"]),
        "top1pct_recall": float(m["top1pct"]["recall"]),
        "top1pct_precision": float(m["top1pct"]["precision"]),
        "top1pct_k": int(m["top1pct"]["k"]),
        "top0.1pct_recall": float(m["top0.1pct"]["recall"]),
        "brier": float(m["brier"]),
        "brier_baseline": float(m["brier_baseline"]),
        "grade_rank": m["grade_rank"],
        "grade_probability": m["grade_probability"],
        "standard": t.STANDARD,
        "score_note": "模型分只用于排序线索，不是校准后的真实概率，不能用来认定同伙或明知",
        "sklearn_version": sklearn.__version__,
    }
    bundle = {
        "model": clf,
        "vocab": [list(formats), list(currencies), list(top_from), list(top_to)],
        "num_names": list(t.NUM_NAMES),
        "cat_names": list(t.CAT_NAMES),
        "meta": meta,
    }

    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    print("[4/4] 导出模型文件 ...", flush=True)
    joblib.dump(bundle, OUT_PATH, compress=3)
    size_mb = os.path.getsize(OUT_PATH) / (1024 * 1024)

    # 自检：重新加载后在同一批样本上预测，概率必须一致
    loaded = joblib.load(OUT_PATH)
    p2 = loaded["model"].predict_proba(Xte[:5000])[:, 1]
    same = bool(np.allclose(proba[:5000], p2, atol=0, rtol=0))
    print(f"  写入 {OUT_PATH}（{size_mb:.1f} MB），重新加载预测一致：{same}", flush=True)

    print(json.dumps({k: meta[k] for k in (
        "train_rows", "train_positives", "eval_rows", "eval_positives",
        "ap", "top1pct_recall", "top1pct_precision", "brier", "brier_baseline",
        "grade_rank", "grade_probability")}, ensure_ascii=False, indent=2))
    print(f"完成，用时 {time.time() - t0:.1f}s", flush=True)
    return 0 if same else 2


if __name__ == "__main__":
    raise SystemExit(main())
