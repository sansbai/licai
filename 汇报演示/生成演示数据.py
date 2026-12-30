"""生成汇报演示用的 4 份「账户流水」CSV（供界面里逐个账户导入）。

数据来源：samples/HI-Small_Trans.csv 中，公开基准洗钱尝试 #2 涉及的 4 个账户
（2022-09-01 至 2022-09-10）的全部流水。每个账户拆成一个 CSV，字段按银行账单
的常见写法来，金额、时间、对方账号都能被 app/case_ingest.py 正常识别。

用法：
    python 汇报演示/生成演示数据.py
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.case_ingest_ibm import load_attempts, scan_accounts  # noqa: E402

TRANS = ROOT / "samples" / "HI-Small_Trans.csv"
PATTERNS = ROOT / "data" / "bench" / "ibm-hi-small" / "HI-Small_Patterns.txt"
OUT_DIR = Path(__file__).resolve().parent / "演示数据" / "账户流水"
LIST_PATH = Path(__file__).resolve().parent / "演示数据" / "账户清单.csv"
ATTEMPT = 2

# 账户标签 → 基准里的账户键（bank:account）
ACCOUNTS = [
    ("A", "0048309:811C599A0", "账户A（归集）"),
    ("B", "0119:811C597B0", "账户B"),
    ("C", "0150240:812D22980", "账户C"),
    ("D", "0222:811B83280", "账户D"),
]
HEADERS = ["交易时间", "交易金额", "收/支", "对方户名", "对方账号", "摘要", "余额"]


def main() -> int:
    attempts = load_attempts(PATTERNS)
    att = attempts[ATTEMPT]
    keys = {key for _, key, _ in ACCOUNTS}
    assert keys <= set(att["accounts"]), "演示账户不在这次洗钱尝试里"

    scanned = scan_accounts(TRANS, keys)
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    manifest = []
    dates = []
    for label, key, holder in ACCOUNTS:
        items = sorted(scanned["by_account"].get(key) or [],
                       key=lambda x: x["occurred_at"])
        bank, account = key.split(":", 1)
        fname = f"账户{label}_{bank}_{account}.csv"
        with open(OUT_DIR / fname, "w", encoding="utf-8-sig", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(HEADERS)
            for it in items:
                w.writerow([
                    it["occurred_at"],
                    f"{it['amount_cents'] / 100:.2f}",
                    "收入" if it["direction"] == "income" else "支出",
                    "",  # 对方户名：基准里没有姓名，留空
                    it["counterparty_account"],
                    it["summary"],
                    "",
                ])
        if items:
            dates += [items[0]["occurred_at"][:10], items[-1]["occurred_at"][:10]]
        manifest.append({
            "账户": f"账户{label}",
            "账号": key,
            "类型": "银行卡",
            "银行/机构": f"银行 {bank}",
            "户名": holder,
            "角色": "嫌疑人账户",
            "流水文件": f"账户流水/{fname}",
            "笔数": len(items),
            "日期范围": f"{items[0]['occurred_at'][:10]} ~ {items[-1]['occurred_at'][:10]}" if items else "",
        })

    with open(LIST_PATH, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(manifest[0].keys()))
        w.writeheader()
        w.writerows(manifest)

    print(f"账户流水已写到：{OUT_DIR}")
    for row in manifest:
        print(f"  {row['账户']}  {row['账号']:22s} {row['笔数']:4d} 笔  {row['日期范围']}")
    print(f"账户清单：{LIST_PATH}")
    print(f"全部日期：{min(dates)} ~ {max(dates)}，合计 {sum(r['笔数'] for r in manifest)} 笔")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
