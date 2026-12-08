"""HTTP 接口层。只做参数校验与编排，业务都在 repo / stats / ingest / nlq。"""
from __future__ import annotations

import time
import uuid
import datetime
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import balance, db, ingest, money, nlq, paths, repo, stats
from .case_api import router as case_router

STATIC_DIR = paths.resource_dir() / "static"

app = FastAPI(title="流水账本", docs_url=None, redoc_url=None)

# 资金分析是独立模块：独立库、独立路由。删掉这一行就和加功能之前完全一样。
app.include_router(case_router)

# 解析结果临时缓存：token -> (时间戳, 原始行, 表头行号, 表头, 解析上下文)
_CACHE: dict[str, dict] = {}
_CACHE_TTL = 30 * 60


def _prune_cache() -> None:
    now = time.time()
    for key in [k for k, v in _CACHE.items() if now - v["ts"] > _CACHE_TTL]:
        _CACHE.pop(key, None)


@app.on_event("startup")
def _startup() -> None:
    db.init_db()


# --------------------------------------------------------------------------- 元信息

@app.get("/api/meta")
def api_meta():
    return {
        "accounts": repo.list_accounts(),
        "categories": repo.list_categories(),
        "latest_month": repo.latest_month(),
    }


@app.get("/api/dashboard")
def api_dashboard(month: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}$")):
    data = stats.dashboard(month)
    return _jsonify(data)


# --------------------------------------------------------------------------- 流水

@app.get("/api/transactions")
def api_transactions(
    date_from: str = "",
    date_to: str = "",
    account_id: str = "",
    category_id: str = "",
    direction: str = "",
    keyword: str = "",
    include_merged: int = 0,
    page: int = 1,
    page_size: int = 50,
):
    filters = {
        "date_from": date_from or None,
        "date_to": date_to or None,
        "account_id": account_id or None,
        "category_id": category_id or None,
        "direction": direction or None,
        "keyword": keyword or None,
        "include_merged": bool(include_merged),
    }
    return _jsonify(repo.list_transactions(filters, page, page_size))


class TxIn(BaseModel):
    occurred_at: str = Field(default="")
    direction: str = "expense"
    amount: float | str = 0
    account_id: int
    to_account_id: int | None = None
    category_id: int | None = None
    payee: str = ""
    item: str = ""
    note: str = ""
    include_in_stats: int = 1


def _prepare_tx(payload: TxIn) -> dict:
    occurred_at = money.parse_datetime(payload.occurred_at) or money.now()
    try:
        amount_cents = money.to_cents_abs(payload.amount)
    except ValueError as exc:
        raise HTTPException(400, f"金额格式不对：{exc}")
    if amount_cents <= 0:
        raise HTTPException(400, "金额必须大于 0")
    if payload.direction not in ("income", "expense", "transfer"):
        raise HTTPException(400, "收支类型不对")
    category_id = payload.category_id
    if payload.direction == "transfer":
        category_id = None
    return {
        "occurred_at": occurred_at,
        "direction": payload.direction,
        "amount_cents": amount_cents,
        "account_id": payload.account_id,
        "to_account_id": payload.to_account_id,
        "category_id": category_id,
        "payee": payload.payee.strip(),
        "item": payload.item.strip(),
        "note": payload.note.strip(),
        "include_in_stats": 0 if payload.direction == "transfer" else int(payload.include_in_stats),
    }


@app.post("/api/transactions")
def api_create_tx(payload: TxIn):
    data = _prepare_tx(payload)
    data.update({"source": "manual", "source_txn_id": "", "status": "", "dedup_key": None})
    inserted, tx_id = repo.insert_transaction(data)
    if not inserted:
        raise HTTPException(400, "写入失败")
    return _jsonify(repo.get_transaction(tx_id))


@app.put("/api/transactions/{tx_id}")
def api_update_tx(tx_id: int, payload: TxIn):
    if not repo.get_transaction(tx_id):
        raise HTTPException(404, "这笔记录不存在")
    repo.update_transaction(tx_id, **_prepare_tx(payload))
    return _jsonify(repo.get_transaction(tx_id))


@app.delete("/api/transactions/{tx_id}")
def api_delete_tx(tx_id: int):
    repo.delete_transaction(tx_id)
    return {"ok": True}


@app.post("/api/transactions/{tx_id}/unmerge")
def api_unmerge_tx(tx_id: int):
    repo.unmerge(tx_id)
    return {"ok": True}


# --------------------------------------------------------------------------- 账户 / 类别

class AccountIn(BaseModel):
    name: str
    kind: str = "other"
    aliases: str = ""


@app.post("/api/accounts")
def api_create_account(payload: AccountIn):
    try:
        return {"id": repo.create_account(payload.name, payload.kind, payload.aliases)}
    except Exception as exc:
        raise HTTPException(400, f"建账户失败：{exc}")


@app.put("/api/accounts/{account_id}")
def api_update_account(account_id: int, payload: AccountIn):
    repo.update_account(account_id, name=payload.name, kind=payload.kind, aliases=payload.aliases)
    return {"ok": True}


@app.delete("/api/accounts/{account_id}")
def api_delete_account(account_id: int):
    try:
        repo.delete_account(account_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True}


class BalanceIn(BaseModel):
    amount: str = Field(description="余额，元，字符串形式，如 865.68")
    date: str = Field(default="", description="这个余额是哪天结束时的，默认今天")


@app.get("/api/assets")
def api_assets(as_of: str = ""):
    return balance.snapshot(as_of or None)


@app.get("/api/assets/history")
def api_assets_history(date_from: str = "", date_to: str = ""):
    return _jsonify(balance.history(date_from or None, date_to or None))


@app.patch("/api/accounts/{account_id}/balance")
def api_update_balance(account_id: int, payload: BalanceIn):
    """校准：把此刻的真实余额记成锚点，之后的流水会自动往上加减。"""
    if not repo.get_account(account_id):
        raise HTTPException(404, "账户不存在")
    try:
        cents = money.to_cents(payload.amount)
    except (ValueError, ArithmeticError):
        raise HTTPException(400, "余额格式不对，填数字就行，比如 865.68")
    raw = (payload.date or "").strip()
    if raw:
        try:
            datetime.datetime.fromisoformat(raw)
        except ValueError:
            raise HTTPException(400, "日期格式应为 2026-12-02 或 2026-12-02 18:30:00")
        at = raw
    else:
        at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    balance.set_anchor(account_id, at, cents, "手工校准")
    return {"ok": True, "date": at, "balance_cents": cents}


@app.get("/api/accounts/{account_id}/anchors")
def api_list_anchors(account_id: int):
    return balance.list_anchors(account_id)


@app.delete("/api/accounts/{account_id}/anchors/{date}")
def api_delete_anchor(account_id: int, date: str):
    balance.delete_anchor(account_id, date)
    return {"ok": True}


class CategoryIn(BaseModel):
    name: str
    direction_hint: str = "expense"


@app.post("/api/categories")
def api_create_category(payload: CategoryIn):
    try:
        return {"id": repo.create_category(payload.name, payload.direction_hint)}
    except Exception as exc:
        raise HTTPException(400, f"建类别失败：{exc}")


@app.put("/api/categories/{category_id}")
def api_update_category(category_id: int, payload: CategoryIn):
    repo.update_category(category_id, name=payload.name, direction_hint=payload.direction_hint)
    return {"ok": True}


@app.delete("/api/categories/{category_id}")
def api_delete_category(category_id: int):
    try:
        repo.delete_category(category_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True}


# --------------------------------------------------------------------------- 导入

@app.post("/api/import/preview")
async def api_import_preview(
    file: UploadFile = File(...),
    account_id: int = Form(0),
    source: str = Form(""),
    mapping_json: str = Form(""),
):
    _prune_cache()
    suffix = Path(file.filename or "bill").suffix or ".dat"
    tmp = db.DATA_DIR / "uploads"
    tmp.mkdir(parents=True, exist_ok=True)
    tmp_path = tmp / f"{uuid.uuid4().hex}{suffix}"
    tmp_path.write_bytes(await file.read())

    try:
        import json

        bank_mapping = json.loads(mapping_json) if mapping_json else None
        parsed = ingest.parse_file(
            tmp_path,
            account_id=account_id or None,
            source=source or None,
            bank_mapping=bank_mapping,
        )
    except Exception as exc:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(400, str(exc))

    token = uuid.uuid4().hex
    rows, meta = parsed["items"], parsed["format"]
    _CACHE[token] = {
        "ts": time.time(),
        "path": str(tmp_path),
        "parsed": parsed,
    }
    return _jsonify({
        "token": token,
        "filename": parsed["filename"],
        "source": parsed["source"],
        "account_id": parsed["account_id"],
        "format": meta,
        "headers": parsed["headers"],
        "header_row_no": parsed["header_row_no"],
        "mapping": parsed["mapping"],
        "count": len(rows),
        "preview_items": rows[:100],
        "reconcile": parsed["reconcile"],
        "errors": parsed["errors"][:20],
    })


class RemapIn(BaseModel):
    token: str
    columns: dict[str, int] = {}
    mode: str = "auto"
    source: str = ""
    account_id: int = 0
    remember: bool = False
    remember_name: str = ""


@app.post("/api/import/remap")
def api_import_remap(payload: RemapIn):
    cached = _CACHE.get(payload.token)
    if not cached:
        raise HTTPException(400, "预览已过期，请重新上传文件")
    bank_mapping = {"columns": payload.columns, "mode": payload.mode}
    parsed = ingest.parse_file(
        cached["path"],
        account_id=payload.account_id or None,
        source=payload.source or None,
        bank_mapping=bank_mapping,
    )
    cached["parsed"] = parsed
    cached["ts"] = time.time()
    if payload.remember and payload.columns:
        _save_bank_map(payload.remember_name or parsed["source"], parsed["headers"], payload.columns, payload.mode)
    return _jsonify({
        "token": payload.token,
        "source": parsed["source"],
        "count": len(parsed["items"]),
        "preview_items": parsed["items"][:100],
        "reconcile": parsed["reconcile"],
        "mapping": parsed["mapping"],
        "errors": parsed["errors"][:20],
    })


class CommitIn(BaseModel):
    token: str


@app.post("/api/import/commit")
def api_import_commit(payload: CommitIn):
    cached = _CACHE.get(payload.token)
    if not cached:
        raise HTTPException(400, "预览已过期，请重新上传文件")
    parsed = cached["parsed"]
    if not parsed["items"]:
        raise HTTPException(400, "没有可导入的记录")
    result = ingest.commit(parsed)
    _CACHE.pop(payload.token, None)
    Path(cached["path"]).unlink(missing_ok=True)
    return _jsonify(result)


@app.get("/api/batches")
def api_batches():
    return _jsonify(repo.list_batches())


@app.delete("/api/batches/{batch_id}")
def api_delete_batch(batch_id: int):
    removed = repo.delete_batch(batch_id)
    return {"ok": True, "removed": removed}


def _save_bank_map(name: str, headers: list[str], columns: dict, mode: str) -> None:
    import json

    path = db.DATA_DIR / "bank_maps.json"
    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data[name] = {"headers": headers, "columns": columns, "mode": mode}
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


# --------------------------------------------------------------------------- 对话

class ChatIn(BaseModel):
    text: str


@app.post("/api/chat")
def api_chat(payload: ChatIn):
    return _jsonify(nlq.handle(payload.text))


# --------------------------------------------------------------------------- 静态资源

@app.get("/")
def index():
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _jsonify(obj):
    """把 dict/list 里可能出现的 Decimal、date 之类转成 JSON 友好格式。"""
    import datetime as _dt
    import decimal

    if isinstance(obj, dict):
        return {k: _jsonify(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonify(v) for v in obj]
    if isinstance(obj, decimal.Decimal):
        return int(obj)
    if isinstance(obj, (_dt.date, _dt.datetime)):
        return obj.isoformat()
    return obj
