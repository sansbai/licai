"""把「汇报演示/演示数据」里的 4 份账户流水按界面同样的步骤建成一个案件。

和界面点「新建案件 → 加人员 → 加账户 → 导入流水」走的是同一套函数：
parse_case_file → insert_flows → log_import → analysis.analyze。

用法（默认建在当前 data 目录；测试时可指定 LIUSHUI_DATA_DIR 隔离）：
    python 汇报演示/建演示案件.py
    LIUSHUI_DATA_DIR=/tmp/x python 汇报演示/建演示案件.py
"""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))

from app import analysis, case_ingest, case_repo  # noqa: E402

DATA_DIR = HERE / "演示数据"
CASE_NAME = "演示案件：4账户资金归集（公开基准）"
CASE_NO = "DEMO-001"
AGENCY = "演示"
CASE_NOTE = (
    "数据来自 IBM AML HI-Small 公开基准的洗钱尝试 #2（GATHER-SCATTER），"
    "导入这 4 个账户 2022-09-01 至 2022-09-17 的全部流水。仅用于功能演示。"
)
ACCOUNTS = [
    ("账户A（归集）", "0048309:811C599A0", "银行 0048309", "账户A_0048309_811C599A0.csv"),
    ("账户B", "0119:811C597B0", "银行 0119", "账户B_0119_811C597B0.csv"),
    ("账户C", "0150240:812D22980", "银行 0150240", "账户C_0150240_812D22980.csv"),
    ("账户D", "0222:811B83280", "银行 0222", "账户D_0222_811B83280.csv"),
]


def main() -> int:
    existing = [c for c in case_repo.list_cases() if c["name"] == CASE_NAME]
    if existing:
        print(f"已存在同名案件 #{existing[0]['id']}，跳过创建。")
        case_id = existing[0]["id"]
    else:
        case_id = case_repo.create_case(CASE_NAME, CASE_NO, AGENCY, CASE_NOTE)
        for holder, account_no, bank, filename in ACCOUNTS:
            sid = case_repo.create_subject(case_id, holder, role="suspect")
            acc = case_repo.add_account(
                case_id, account_no=account_no, kind="bank", bank=bank,
                holder=holder, subject_id=sid, role="suspect",
            )
            path = DATA_DIR / "账户流水" / filename
            parsed = case_ingest.parse_case_file(path, account_id=acc["id"], filename=filename)
            inserted, dup = case_repo.insert_flows(
                case_id, acc["id"], parsed["items"],
                filename=parsed["filename"], file_hash=parsed["file_hash"],
                channel=parsed["channel"], raw_rows=parsed["rows"],
            )
            case_repo.log_import(
                case_id, acc["id"], filename=parsed["filename"],
                file_hash=parsed["file_hash"], channel=parsed["channel"],
                total_rows=len(parsed["items"]) + len(parsed["errors"]),
                inserted_rows=inserted, duplicate_rows=dup,
                skipped_rows=len(parsed["errors"]), errors=parsed["errors"],
                reconcile=parsed["reconcile"],
            )
            print(f"  {account_no:22s} {parsed['channel']:5s} 解析 {len(parsed['items']):3d} 条，"
                  f"新增 {inserted}，重复 {dup}，未识别 {len(parsed['errors'])}")
        print(f"已建案件 #{case_id}：{CASE_NAME}")

    res = analysis.analyze(case_id, limit=50)
    print(f"形态检测：{res.get('flow_count')} 条流水 / {res.get('account_count')} 个账户，"
          f"内部转账 {res.get('internal_edge_count')} 条")
    for rule in res["rules"]:
        if rule["count"]:
            print(f"  {rule['id']} {rule['name']}：{rule['count']} 条实例")
    print("打开界面：顶部「资金分析」→ 这个案件 →「形态检测」/「模型初筛」")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
