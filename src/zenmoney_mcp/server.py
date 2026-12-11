"""ZenMoney MCP server (stdio). Tools: 7 read-only, 3 write."""

from __future__ import annotations

import re
import time
import uuid
from datetime import date as date_cls
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations

from .client import ZenMoneyClient, ZenMoneyError

mcp = FastMCP(
    "zenmoney",
    instructions=(
        "ZenMoney (zenmoney.app) access: read accounts (with credit limits), "
        "transactions, categories, budgets and planned reminders; create, "
        "update and soft-delete transactions. Amounts are in account currency "
        "units (not minor units). Reminders are PLANNED payments, not "
        "confirmed bank operations."
    ),
)

_client: ZenMoneyClient | None = None

ZERO_UUID = "00000000-0000-0000-0000-000000000000"
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def get_client() -> ZenMoneyClient:
    global _client
    if _client is None:
        _client = ZenMoneyClient()
    return _client


def set_client(client: ZenMoneyClient | None) -> None:
    """Replace the client (used by tests)."""
    global _client
    _client = client


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def _check_date(value: str | None, name: str) -> str | None:
    if value is None or value == "":
        return None
    if not _DATE_RE.match(value):
        raise ValueError(f"{name} must be in YYYY-MM-DD format, got {value!r}")
    try:
        date_cls.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{name} is not a valid calendar date: {value!r}") from None
    return value


def _money(value: Any) -> float | None:
    if value is None:
        return None
    return round(float(value), 2)


def _instrument(c: ZenMoneyClient, ident: Any) -> dict[str, Any] | None:
    return c.get("instrument", ident)


def _currency(c: ZenMoneyClient, ident: Any) -> str | None:
    inst = _instrument(c, ident)
    return inst.get("shortTitle") if inst else None


def _account_title(c: ZenMoneyClient, ident: Any) -> str | None:
    a = c.get("account", ident)
    return a.get("title") if a else None


def _tag_title(c: ZenMoneyClient, ident: Any) -> str | None:
    t = c.get("tag", ident)
    return t.get("title") if t else None


def _merchant_title(c: ZenMoneyClient, ident: Any) -> str | None:
    m = c.get("merchant", ident)
    return m.get("title") if m else None


def _tx_type(tx: dict[str, Any]) -> str:
    inc = float(tx.get("income") or 0)
    out = float(tx.get("outcome") or 0)
    if inc > 0 and out > 0:
        return "transfer"
    if out > 0:
        return "expense"
    if inc > 0:
        return "income"
    return "other"


def _tx_view(c: ZenMoneyClient, tx: dict[str, Any]) -> dict[str, Any]:
    tags = tx.get("tag") or []
    return {
        "id": tx.get("id"),
        "type": _tx_type(tx),
        "date": tx.get("date"),
        "outcome": _money(tx.get("outcome")),
        "outcome_currency": _currency(c, tx.get("outcomeInstrument")),
        "outcome_account_id": tx.get("outcomeAccount"),
        "outcome_account": _account_title(c, tx.get("outcomeAccount")),
        "income": _money(tx.get("income")),
        "income_currency": _currency(c, tx.get("incomeInstrument")),
        "income_account_id": tx.get("incomeAccount"),
        "income_account": _account_title(c, tx.get("incomeAccount")),
        "category_ids": list(tags),
        "categories": [_tag_title(c, t) for t in tags],
        "merchant_id": tx.get("merchant"),
        "merchant": _merchant_title(c, tx.get("merchant")),
        "payee": tx.get("payee"),
        "original_payee": tx.get("originalPayee"),
        "comment": tx.get("comment"),
        "mcc": tx.get("mcc"),
        "hold": tx.get("hold"),
        "deleted": bool(tx.get("deleted")),
        "created": tx.get("created"),
        "changed": tx.get("changed"),
    }


def _account_view(c: ZenMoneyClient, a: dict[str, Any]) -> dict[str, Any]:
    company = c.get("company", a.get("company"))
    balance = a.get("balance")
    limit = a.get("creditLimit")
    atype = a.get("type")
    available: float | None = None
    debt: float | None = None
    note: str | None = None
    if atype == "ccard" and limit and float(limit) > 0 and balance is not None:
        # Derived from ZenMoney's own fields, NOT returned by the API.
        available = round(float(balance) + float(limit), 2)
        debt = round(max(0.0, -float(balance)), 2)
        note = (
            "available_balance = balance + credit_limit and debt = max(0, -balance) "
            "are derived assuming ZenMoney balance excludes the credit limit; "
            "verify against the bank if the numbers look off."
        )
    elif atype == "loan" and balance is not None:
        debt = round(max(0.0, -float(balance)), 2)
        note = "debt = max(0, -balance), derived."
    return {
        "id": a.get("id"),
        "title": a.get("title"),
        "type": atype,
        "currency": _currency(c, a.get("instrument")),
        "balance": _money(balance),
        "start_balance": _money(a.get("startBalance")),
        "credit_limit": _money(limit),
        "debt": debt,
        "available_balance": available,
        "derived_note": note,
        "in_balance": a.get("inBalance"),
        "savings": a.get("savings"),
        "archive": bool(a.get("archive")),
        "company_id": a.get("company"),
        "company": (company.get("title") if company else None),
        "percent": a.get("percent"),
        "capitalization": a.get("capitalization"),
        "end_date_offset": a.get("endDateOffset"),
        "end_date_offset_interval": a.get("endDateOffsetInterval"),
        "payoff_step": a.get("payoffStep"),
        "payoff_interval": a.get("payoffInterval"),
        "start_date": a.get("startDate"),
    }


def _require_account(c: ZenMoneyClient, ident: str, name: str) -> dict[str, Any]:
    a = c.get("account", ident)
    if a is None:
        raise ValueError(f"{name}: account {ident!r} not found (call get_accounts)")
    return a


def _merge_tags(c: ZenMoneyClient, category_id: str | None, tag_ids: list[str] | None) -> list[str] | None:
    """Return list of tag ids, or None when nothing was specified."""
    if category_id is None and tag_ids is None:
        return None
    ids: list[str] = []
    for t in ([category_id] if category_id else []) + list(tag_ids or []):
        if t not in ids:
            ids.append(t)
    for t in ids:
        if c.get("tag", t) is None:
            raise ValueError(f"category {t!r} not found (call get_categories)")
    return ids


def _positive(value: float | None, name: str) -> float:
    if value is None or not float(value) > 0:
        raise ValueError(f"{name} must be a number greater than 0")
    return round(float(value), 2)


# --------------------------------------------------------------------------
# read-only tools
# --------------------------------------------------------------------------

RO = ToolAnnotations(readOnlyHint=True, openWorldHint=True)


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True, title="Sync ZenMoney data"))
async def sync_data() -> dict[str, Any]:
    """Force a fresh sync with the ZenMoney API; returns server_timestamp and entity counts."""
    c = get_client()
    await c.ensure_synced(force_sync=True)
    return {"server_timestamp": c.server_timestamp, "counts": c.counts()}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True, title="List accounts"))
async def get_accounts(include_archived: bool = False) -> dict[str, Any]:
    """List accounts with balance, credit_limit, debt/available_balance (cards), company, deposit/loan params."""
    c = get_client()
    await c.ensure_synced()
    accounts = [
        _account_view(c, a)
        for a in c.items("account")
        if include_archived or not a.get("archive")
    ]
    accounts.sort(key=lambda a: (a["archive"], (a["title"] or "").lower()))
    return {"count": len(accounts), "accounts": accounts}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True, title="List transactions"))
async def get_transactions(
    date_from: str | None = None,
    date_to: str | None = None,
    account_id: str | None = None,
    category_id: str | None = None,
    merchant_id: str | None = None,
    search: str | None = None,
    include_deleted: bool = False,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    """Filter transactions (dates YYYY-MM-DD inclusive; search = case-insensitive substring of payee/originalPayee/comment). limit max 500. Newest first."""
    date_from = _check_date(date_from, "date_from")
    date_to = _check_date(date_to, "date_to")
    if limit < 1:
        raise ValueError("limit must be >= 1")
    if offset < 0:
        raise ValueError("offset must be >= 0")
    limit = min(limit, 500)
    c = get_client()
    await c.ensure_synced()
    needle = search.lower() if search else None
    matched: list[dict[str, Any]] = []
    for tx in c.items("transaction"):
        if tx.get("deleted") and not include_deleted:
            continue
        d = tx.get("date") or ""
        if date_from and d < date_from:
            continue
        if date_to and d > date_to:
            continue
        if account_id and account_id not in (tx.get("incomeAccount"), tx.get("outcomeAccount")):
            continue
        if category_id and category_id not in (tx.get("tag") or []):
            continue
        if merchant_id and tx.get("merchant") != merchant_id:
            continue
        if needle:
            hay = " ".join(str(tx.get(k) or "") for k in ("payee", "originalPayee", "comment")).lower()
            if needle not in hay:
                continue
        matched.append(tx)
    matched.sort(key=lambda t: (t.get("date") or "", t.get("created") or 0, t.get("changed") or 0), reverse=True)
    page = matched[offset : offset + limit]
    return {
        "total": len(matched),
        "offset": offset,
        "limit": limit,
        "returned": len(page),
        "transactions": [_tx_view(c, t) for t in page],
    }


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True, title="List categories"))
async def get_categories() -> dict[str, Any]:
    """List categories (tags) with parent hierarchy and budget flags."""
    c = get_client()
    await c.ensure_synced()
    out = []
    for t in c.items("tag"):
        parent = c.get("tag", t.get("parent"))
        out.append(
            {
                "id": t.get("id"),
                "title": t.get("title"),
                "parent_id": t.get("parent"),
                "parent_title": parent.get("title") if parent else None,
                "show_income": t.get("showIncome"),
                "show_outcome": t.get("showOutcome"),
                "budget_income": t.get("budgetIncome"),
                "budget_outcome": t.get("budgetOutcome"),
            }
        )
    out.sort(key=lambda t: ((t["parent_title"] or t["title"] or "").lower(), t["parent_id"] is not None, (t["title"] or "").lower()))
    return {"count": len(out), "categories": out}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True, title="List budgets"))
async def get_budgets(month: str | None = None) -> dict[str, Any]:
    """List budgets; month=YYYY-MM limits to that month (omit for all months, newest first)."""
    if month is not None and month != "" and not _MONTH_RE.match(month):
        raise ValueError(f"month must be in YYYY-MM format, got {month!r}")
    c = get_client()
    await c.ensure_synced()
    out = []
    for b in c.items("budget"):
        d = b.get("date") or ""
        if month and not d.startswith(month):
            continue
        tag = b.get("tag")
        if tag is None or tag == ZERO_UUID:
            title = None
            kind = "aggregate (no specific category)"
        else:
            title = _tag_title(c, tag)
            kind = "category"
        out.append(
            {
                "date": d,
                "month": d[:7],
                "category_id": tag,
                "category": title,
                "kind": kind,
                "income": b.get("income"),
                "outcome": b.get("outcome"),
                "income_lock": b.get("incomeLock"),
                "outcome_lock": b.get("outcomeLock"),
            }
        )
    out.sort(key=lambda b: (b["date"], b["category"] or ""), reverse=True)
    return {"count": len(out), "budgets": out}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True, title="List planned reminders"))
async def get_reminders(
    date_from: str | None = None,
    date_to: str | None = None,
    state: str | None = "planned",
) -> dict[str, Any]:
    """List reminders and reminder markers (PLANNED payments, not confirmed bank operations). state: planned|processed|deleted|any (default planned)."""
    date_from = _check_date(date_from, "date_from")
    date_to = _check_date(date_to, "date_to")
    if state in (None, "", "any", "all"):
        state = None
    elif state not in ("planned", "processed", "deleted"):
        raise ValueError("state must be one of planned, processed, deleted, any")
    c = get_client()
    await c.ensure_synced()

    def side(r: dict[str, Any]) -> dict[str, Any]:
        tags = r.get("tag") or []
        return {
            "outcome": _money(r.get("outcome")),
            "outcome_currency": _currency(c, r.get("outcomeInstrument")),
            "outcome_account_id": r.get("outcomeAccount"),
            "outcome_account": _account_title(c, r.get("outcomeAccount")),
            "income": _money(r.get("income")),
            "income_currency": _currency(c, r.get("incomeInstrument")),
            "income_account_id": r.get("incomeAccount"),
            "income_account": _account_title(c, r.get("incomeAccount")),
            "category_ids": list(tags),
            "categories": [_tag_title(c, t) for t in tags],
            "payee": r.get("payee"),
            "comment": r.get("comment"),
            "type": _tx_type(r),
        }

    reminders = []
    for r in c.items("reminder"):
        end = r.get("endDate")
        if date_from and end and end < date_from:
            continue
        if date_to and r.get("startDate") and r["startDate"] > date_to:
            continue
        reminders.append(
            {
                "id": r.get("id"),
                "interval": r.get("interval"),
                "step": r.get("step"),
                "points": r.get("points"),
                "start_date": r.get("startDate"),
                "end_date": end,
                "notify": r.get("notify"),
                **side(r),
            }
        )
    reminders.sort(key=lambda r: r["start_date"] or "")
    markers = []
    for m in c.items("reminderMarker"):
        d = m.get("date") or ""
        if state and m.get("state") != state:
            continue
        if date_from and d < date_from:
            continue
        if date_to and d > date_to:
            continue
        markers.append(
            {
                "id": m.get("id"),
                "reminder_id": m.get("reminder"),
                "date": d,
                "state": m.get("state"),
                "notify": m.get("notify"),
                **side(m),
            }
        )
    markers.sort(key=lambda m: m["date"])
    return {
        "note": "These are PLANNED reminders from ZenMoney, not confirmed bank payments.",
        "reminders_count": len(reminders),
        "reminders": reminders,
        "markers_count": len(markers),
        "reminder_markers": markers,
    }


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True, title="Suggest category"))
async def suggest_category(payee: str) -> dict[str, Any]:
    """Ask ZenMoney (/v8/suggest/) which category/merchant fits a payee string."""
    if not payee or not payee.strip():
        raise ValueError("payee must be a non-empty string")
    c = get_client()
    await c.ensure_synced()
    resp = await c.suggest(payee.strip())
    tags = resp.get("tag") or []
    if isinstance(tags, str):
        tags = [tags]
    merchant = resp.get("merchant")
    return {
        "payee": resp.get("payee", payee.strip()),
        "category_ids": list(tags),
        "categories": [{"id": t, "title": _tag_title(c, t)} for t in tags],
        "merchant_id": merchant,
        "merchant": _merchant_title(c, merchant),
    }


# --------------------------------------------------------------------------
# write tools
# --------------------------------------------------------------------------


def _now() -> int:
    return int(time.time())


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True, title="Create transaction"))
async def create_transaction(
    type: Literal["expense", "income", "transfer"],
    outcome_account_id: str | None = None,
    income_account_id: str | None = None,
    outcome: float | None = None,
    income: float | None = None,
    category_id: str | None = None,
    tag_ids: list[str] | None = None,
    payee: str | None = None,
    comment: str | None = None,
    date: str | None = None,
    mcc: int | None = None,
) -> dict[str, Any]:
    """Create an expense (outcome_account_id+outcome), income (income_account_id+income) or transfer (both accounts + outcome; income defaults to outcome if same currency, required for cross-currency). date defaults to today (YYYY-MM-DD)."""
    date = _check_date(date, "date") or date_cls.today().isoformat()
    c = get_client()
    await c.ensure_synced()
    if c.user_id is None:
        raise ZenMoneyError("ZenMoney user not found in synced data; run sync_data")
    tags = _merge_tags(c, category_id, tag_ids)
    now = _now()
    tx: dict[str, Any] = {
        "id": str(uuid.uuid4()),
        "changed": now,
        "created": now,
        "user": c.user_id,
        "deleted": False,
        "hold": None,
        "tag": tags or None,
        "merchant": None,
        "payee": payee,
        "originalPayee": None,
        "comment": comment,
        "date": date,
        "mcc": mcc,
        "opIncome": None,
        "opIncomeInstrument": None,
        "opOutcome": None,
        "opOutcomeInstrument": None,
        "latitude": None,
        "longitude": None,
        "reminderMarker": None,
        "viewed": None,
        "qrCode": None,
        "source": None,
    }
    if type == "expense":
        amount = _positive(outcome, "outcome")
        if not outcome_account_id:
            raise ValueError("outcome_account_id is required for an expense")
        if income not in (None, 0) or income_account_id not in (None, outcome_account_id):
            raise ValueError("an expense takes only outcome_account_id and outcome")
        acc = _require_account(c, outcome_account_id, "outcome_account_id")
        tx.update(
            outcome=amount, outcomeAccount=acc["id"], outcomeInstrument=acc["instrument"],
            income=0, incomeAccount=acc["id"], incomeInstrument=acc["instrument"],
        )
    elif type == "income":
        amount = _positive(income, "income")
        if not income_account_id:
            raise ValueError("income_account_id is required for an income")
        if outcome not in (None, 0) or outcome_account_id not in (None, income_account_id):
            raise ValueError("an income takes only income_account_id and income")
        acc = _require_account(c, income_account_id, "income_account_id")
        tx.update(
            income=amount, incomeAccount=acc["id"], incomeInstrument=acc["instrument"],
            outcome=0, outcomeAccount=acc["id"], outcomeInstrument=acc["instrument"],
        )
    elif type == "transfer":
        out_amount = _positive(outcome, "outcome")
        if not outcome_account_id or not income_account_id:
            raise ValueError("outcome_account_id and income_account_id are required for a transfer")
        if outcome_account_id == income_account_id:
            raise ValueError("transfer accounts must differ")
        src = _require_account(c, outcome_account_id, "outcome_account_id")
        dst = _require_account(c, income_account_id, "income_account_id")
        if income is None:
            if src["instrument"] != dst["instrument"]:
                raise ValueError(
                    "cross-currency transfer: pass 'income' (amount credited in the destination currency)"
                )
            in_amount = out_amount
        else:
            in_amount = _positive(income, "income")
        tx.update(
            outcome=out_amount, outcomeAccount=src["id"], outcomeInstrument=src["instrument"],
            income=in_amount, incomeAccount=dst["id"], incomeInstrument=dst["instrument"],
        )
    else:  # pragma: no cover - guarded by Literal
        raise ValueError("type must be expense, income or transfer")
    await c.push_transactions([tx])
    stored = c.get("transaction", tx["id"]) or tx
    return {"ok": True, "transaction": _tx_view(c, stored)}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True, title="Update transaction"))
async def update_transaction(
    transaction_id: str,
    amount: float | None = None,
    outcome: float | None = None,
    income: float | None = None,
    outcome_account_id: str | None = None,
    income_account_id: str | None = None,
    date: str | None = None,
    category_id: str | None = None,
    tag_ids: list[str] | None = None,
    payee: str | None = None,
    comment: str | None = None,
) -> dict[str, Any]:
    """Update a transaction. 'amount' sets the single amount of an expense/income, or BOTH sides of a same-currency transfer; use outcome/income explicitly for cross-currency transfers. tag_ids=[] clears categories."""
    if amount is not None and (outcome is not None or income is not None):
        raise ValueError("pass either 'amount' or explicit 'outcome'/'income', not both")
    if amount is not None:
        amount = _positive(amount, "amount")
    if outcome is not None and outcome < 0:
        raise ValueError("outcome must be >= 0")
    if income is not None and income < 0:
        raise ValueError("income must be >= 0")
    date = _check_date(date, "date")
    c = get_client()
    await c.ensure_synced()
    cur = c.get("transaction", transaction_id)
    if cur is None:
        raise ValueError(f"transaction {transaction_id!r} not found")
    if cur.get("deleted"):
        raise ValueError(f"transaction {transaction_id!r} is deleted and cannot be updated")
    tx = dict(cur)
    kind = _tx_type(cur)
    same_account = cur.get("incomeAccount") == cur.get("outcomeAccount")

    # account changes
    if outcome_account_id is not None:
        acc = _require_account(c, outcome_account_id, "outcome_account_id")
        tx["outcomeAccount"], tx["outcomeInstrument"] = acc["id"], acc["instrument"]
        if kind == "expense" and same_account and income_account_id is None:
            tx["incomeAccount"], tx["incomeInstrument"] = acc["id"], acc["instrument"]
    if income_account_id is not None:
        acc = _require_account(c, income_account_id, "income_account_id")
        tx["incomeAccount"], tx["incomeInstrument"] = acc["id"], acc["instrument"]
        if kind == "income" and same_account and outcome_account_id is None:
            tx["outcomeAccount"], tx["outcomeInstrument"] = acc["id"], acc["instrument"]

    # amounts
    if amount is not None:
        if kind == "expense":
            tx["outcome"] = amount
        elif kind == "income":
            tx["income"] = amount
        elif kind == "transfer":
            if tx.get("outcomeInstrument") != tx.get("incomeInstrument"):
                raise ValueError(
                    "cross-currency transfer: pass explicit 'outcome' and 'income' instead of 'amount'"
                )
            tx["outcome"] = amount
            tx["income"] = amount
        else:
            raise ValueError("cannot apply 'amount' to a zero-amount transaction; use outcome/income")
    if outcome is not None:
        tx["outcome"] = round(float(outcome), 2)
    if income is not None:
        tx["income"] = round(float(income), 2)

    # same-currency transfer where only one side changed through accounts keeps amounts as given.
    if not (float(tx.get("outcome") or 0) > 0 or float(tx.get("income") or 0) > 0):
        raise ValueError("a transaction must have outcome or income greater than 0")
    if float(tx.get("outcome") or 0) > 0 and float(tx.get("income") or 0) > 0:
        if tx["outcomeAccount"] == tx["incomeAccount"]:
            raise ValueError("a transfer needs two different accounts")

    if date is not None:
        tx["date"] = date
    tags = _merge_tags(c, category_id, tag_ids)
    if tags is not None:
        tx["tag"] = tags or None
    if payee is not None:
        tx["payee"] = payee
    if comment is not None:
        tx["comment"] = comment
    tx["changed"] = max(_now(), int(cur.get("changed") or 0) + 1)
    await c.push_transactions([tx])
    stored = c.get("transaction", transaction_id) or tx
    return {"ok": True, "transaction": _tx_view(c, stored)}


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=True, title="Delete transaction"))
async def delete_transaction(transaction_id: str) -> dict[str, Any]:
    """Soft-delete a transaction (deleted=true, new 'changed' timestamp)."""
    c = get_client()
    await c.ensure_synced()
    cur = c.get("transaction", transaction_id)
    if cur is None:
        raise ValueError(f"transaction {transaction_id!r} not found")
    if cur.get("deleted"):
        return {"ok": True, "already_deleted": True, "transaction": _tx_view(c, cur)}
    tx = dict(cur)
    tx["deleted"] = True
    tx["changed"] = max(_now(), int(cur.get("changed") or 0) + 1)
    await c.push_transactions([tx])
    stored = c.get("transaction", transaction_id) or tx
    return {"ok": True, "already_deleted": False, "transaction": _tx_view(c, stored)}


def main() -> None:
    """Run the MCP server over stdio (console-script entry point)."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
