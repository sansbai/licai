"""案件资金分析的 HTTP 层。挂在 /api/cases 下，和账本接口互不打扰。

做成 APIRouter 而不是往 api.py 里堆函数，是为了这个模块能被整体摘掉：
删掉 include_router 那一行，账本就回到加功能之前的样子。
"""
from __future__ import annotations

import time
import uuid
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from . import analysis, case_db, case_ingest, case_repo, ml_screen

router = APIRouter(prefix="/api/cases", tags=["cases"])

# 解析结果暂存：token -> {ts, path, parsed, account_id}
_CACHE: dict[str, dict] = {}
_CACHE_TTL = 60 * 60


def _prune() -> None:
    now = time.time()
    for key in [k for k, v in _CACHE.items() if now - v["ts"] > _CACHE_TTL]:
        _CACHE.pop(key, None)


def _case_or_404(case_id: int) -> dict:
    case = case_repo.get_case(case_id)
    if not case:
        raise HTTPException(404, "案件不存在")
    return case


# --------------------------------------------------------------------------- 案件

class CaseIn(BaseModel):
    name: str = ""
    case_no: str = ""
    agency: str = ""
    note: str = ""
    status: str | None = None


@router.get("")
def api_list_cases():
    return {"items": case_repo.list_cases()}


@router.post("")
def api_create_case(payload: CaseIn):
    name = payload.name.strip()
    if not name:
        raise HTTPException(400, "案件名不能为空")
    case_id = case_repo.create_case(name, payload.case_no, payload.agency, payload.note)
    return case_repo.get_case(case_id)


@router.get("/{case_id}")
def api_get_case(case_id: int):
    return _case_or_404(case_id)


@router.patch("/{case_id}")
def api_update_case(case_id: int, payload: CaseIn):
    _case_or_404(case_id)
    case_repo.update_case(case_id, **payload.model_dump(exclude_unset=True))
    return case_repo.get_case(case_id)


@router.delete("/{case_id}")
def api_delete_case(case_id: int):
    _case_or_404(case_id)
    case_repo.delete_case(case_id)
    return {"ok": True}


@router.get("/{case_id}/summary")
def api_case_summary(case_id: int):
    _case_or_404(case_id)
    return case_repo.case_summary(case_id)


# --------------------------------------------------------------------------- 主体

class SubjectIn(BaseModel):
    name: str = ""
    role: str = "unknown"
    id_no: str = ""
    phones: str = ""
    note: str = ""


@router.get("/{case_id}/subjects")
def api_list_subjects(case_id: int):
    _case_or_404(case_id)
    return {"items": case_repo.list_subjects(case_id)}


@router.post("/{case_id}/subjects")
def api_create_subject(case_id: int, payload: SubjectIn):
    _case_or_404(case_id)
    if not payload.name.strip():
        raise HTTPException(400, "姓名不能为空")
    sid = case_repo.create_subject(
        case_id, payload.name, payload.role, payload.id_no, payload.phones, payload.note
    )
    return {"id": sid}


@router.patch("/{case_id}/subjects/{subject_id}")
def api_update_subject(case_id: int, subject_id: int, payload: SubjectIn):
    _case_or_404(case_id)
    case_repo.update_subject(case_id, subject_id, **payload.model_dump(exclude_unset=True))
    return {"ok": True}


@router.delete("/{case_id}/subjects/{subject_id}")
def api_delete_subject(case_id: int, subject_id: int):
    _case_or_404(case_id)
    case_repo.delete_subject(case_id, subject_id)
    return {"ok": True}


# --------------------------------------------------------------------------- 涉案账户

class AccountIn(BaseModel):
    account_no: str = ""
    kind: str = "bank"
    bank: str = ""
    holder: str = ""
    phone: str = ""
    note: str = ""
    subject_id: int | None = None
    role: str = "unknown"


class CaseAccountIn(BaseModel):
    subject_id: int | None = None
    role: str | None = None
    note: str | None = None


@router.get("/{case_id}/accounts")
def api_list_accounts(case_id: int):
    _case_or_404(case_id)
    return {"items": case_repo.list_accounts(case_id)}


@router.post("/{case_id}/accounts")
def api_add_account(case_id: int, payload: AccountIn):
    _case_or_404(case_id)
    return case_repo.add_account(
        case_id, payload.account_no, payload.kind, payload.bank, payload.holder,
        payload.phone, payload.note, payload.subject_id, payload.role,
    )


@router.patch("/{case_id}/accounts/{account_id}")
def api_update_account(case_id: int, account_id: int, payload: CaseAccountIn):
    _case_or_404(case_id)
    data = payload.model_dump(exclude_unset=True)
    case_repo.update_case_account(case_id, account_id, **data)
    case_repo.update_account_entity(account_id, **{k: v for k, v in data.items() if k in ("note",)})
    return {"ok": True}


@router.delete("/{case_id}/accounts/{account_id}")
def api_remove_account(case_id: int, account_id: int):
    _case_or_404(case_id)
    ok, msg = case_repo.remove_account_from_case(case_id, account_id)
    if not ok:
        raise HTTPException(400, msg)
    return {"ok": True}


@router.delete("/{case_id}/accounts/{account_id}/flows")
def api_clear_flows(case_id: int, account_id: int):
    _case_or_404(case_id)
    removed = case_repo.delete_flows_of_account(case_id, account_id)
    return {"ok": True, "removed": removed}


# --------------------------------------------------------------------------- 导入

@router.post("/{case_id}/import/preview")
async def api_preview(
    case_id: int,
    file: UploadFile = File(...),
    account_id: int = Form(0),
):
    _case_or_404(case_id)
    if not account_id:
        raise HTTPException(400, "先选这笔流水属于哪张卡")
    if not case_repo.get_account(case_id, account_id):
        raise HTTPException(400, "这张卡不在当前案件里")

    _prune()
    suffix = Path(file.filename or "bill").suffix or ".dat"
    tmp_dir = case_db.DATA_DIR / "uploads"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_path = tmp_dir / f"case-{uuid.uuid4().hex}{suffix}"
    tmp_path.write_bytes(await file.read())

    try:
        parsed = case_ingest.parse_case_file(
            tmp_path, account_id=account_id, filename=file.filename or tmp_path.name
        )
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(400, str(exc))

    token = uuid.uuid4().hex
    _CACHE[token] = {"ts": time.time(), "path": str(tmp_path), "parsed": parsed, "account_id": account_id}

    previous = case_repo.find_import_by_hash(case_id, parsed["file_hash"])
    return {
        "token": token,
        "filename": parsed["filename"],
        "file_hash": parsed["file_hash"],
        "channel": parsed["channel"],
        "format": parsed["format"],
        "headers": parsed["headers"],
        "header_row_no": parsed["header_row_no"],
        "count": len(parsed["items"]),
        "preview_items": case_ingest.preview_items(parsed),
        "reconcile": parsed["reconcile"],
        "errors": parsed["errors"][:20],
        "imported_before": bool(previous),
        "imported_at": previous["created_at"] if previous else "",
    }


class CommitIn(BaseModel):
    token: str


@router.post("/{case_id}/import/commit")
def api_commit(case_id: int, payload: CommitIn):
    _case_or_404(case_id)
    cached = _CACHE.get(payload.token)
    if not cached:
        raise HTTPException(400, "预览已过期，请重新上传")
    parsed = cached["parsed"]
    if not parsed["items"]:
        raise HTTPException(400, "没有可导入的流水")

    account_id = cached["account_id"]
    case_db.backup_db("import")
    inserted, dup = case_repo.insert_flows(
        case_id, account_id, parsed["items"],
        filename=parsed["filename"], file_hash=parsed["file_hash"],
        channel=parsed["channel"], raw_rows=parsed["rows"],
    )
    case_repo.log_import(
        case_id, account_id,
        filename=parsed["filename"], file_hash=parsed["file_hash"], channel=parsed["channel"],
        total_rows=len(parsed["items"]) + len(parsed["errors"]),
        inserted_rows=inserted, duplicate_rows=dup,
        skipped_rows=len(parsed["errors"]), errors=parsed["errors"],
        reconcile=parsed["reconcile"],
    )
    _CACHE.pop(payload.token, None)
    Path(cached["path"]).unlink(missing_ok=True)
    return {"ok": True, "inserted": inserted, "duplicate": dup}


@router.get("/{case_id}/imports")
def api_list_imports(case_id: int):
    _case_or_404(case_id)
    return {"items": case_repo.list_imports(case_id)}


# --------------------------------------------------------------------------- 分析

@router.get("/{case_id}/analysis")
def api_analysis(
    case_id: int,
    window_hours: float | None = None,
    scatter_gather_window_hours: float | None = None,
    fan_k: int | None = None,
    cycle_min_len: int | None = None,
    cycle_max_len: int | None = None,
    zero_out_ratio: float | None = None,
    pass_through_similarity: float | None = None,
    hub_degree_ratio: float | None = None,
    platform_words_enabled: int | None = None,
    limit: int = 50,
):
    """跑全部形态检测规则。

    所有参数都是可覆盖的工程默认值——规范第 2 节里等级 E 的参数不允许写死，
    使用者要能自己调。返回值按规则分组，不打分。
    """
    _case_or_404(case_id)
    overrides = {
        "window_hours": window_hours,
        "scatter_gather_window_hours": scatter_gather_window_hours,
        "fan_k": fan_k,
        "cycle_min_len": cycle_min_len,
        "cycle_max_len": cycle_max_len,
        "zero_out_ratio": zero_out_ratio,
        "pass_through_similarity": pass_through_similarity,
        "hub_degree_ratio": hub_degree_ratio,
        "platform_words_enabled": platform_words_enabled,
    }
    return analysis.analyze(
        case_id,
        params={k: v for k, v in overrides.items() if v is not None},
        limit=max(1, min(200, limit)),
    )


# --------------------------------------------------------------------------- 模型初筛

@router.post("/{case_id}/ml-screen")
async def api_ml_screen(case_id: int, file: UploadFile = File(...),
                        display: int = Form(100)):
    """上传「交易明细 CSV」，用 exe 内置模型给每笔交易打分排序（只出线索）。

    不写库、不改流水：纯读取 + 排序，和案件里已导入的流水互不影响。
    display 控制返回多少条（默认 100；前端点「显示全部重点关注」时会传前 1% 的数量）。
    """
    _case_or_404(case_id)
    data = await file.read()
    try:
        return ml_screen.screen_bytes(data, filename=file.filename or "交易明细.csv",
                                      display_limit=display)
    except ml_screen.ScreenError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:  # 模型文件损坏、依赖缺失等
        raise HTTPException(500, f"初筛失败：{exc}")


# --------------------------------------------------------------------------- 流水

@router.get("/{case_id}/flows")
def api_list_flows(
    case_id: int,
    account_id: str = "",
    direction: str = "",
    date_from: str = "",
    date_to: str = "",
    keyword: str = "",
    min_amount: str = "",
    only_refund: int = 0,
    page: int = 1,
    page_size: int = 50,
):
    _case_or_404(case_id)
    filters = {
        "account_id": account_id or None,
        "direction": direction or None,
        "date_from": date_from or None,
        "date_to": date_to or None,
        "keyword": keyword or None,
        "min_amount": min_amount or None,
        "only_refund": bool(only_refund),
    }
    return case_repo.list_flows(case_id, filters, page, page_size)
