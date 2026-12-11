from __future__ import annotations

import json
from datetime import date

import pytest

from zenmoney_mcp import server
from zenmoney_mcp.client import TRANSACTION_FIELDS, ZenMoneyAPIError

from .conftest import (
    ACC_CARD, ACC_CASH, ACC_OLD, ACC_RUB2, ACC_USD, TAG_CAFE, TAG_FOOD, TAG_SALARY,
    TOKEN, TX_DEL, TX_EXP, TX_INC, TX_TRF, TX_XTRF, USER_ID,
)

READ_ONLY = {"sync_data", "get_accounts", "get_transactions", "get_categories",
             "get_budgets", "get_reminders", "suggest_category"}
ALL_TOOLS = READ_ONLY | {"create_transaction", "update_transaction", "delete_transaction"}


def last_pushed(fake):
    return fake.diff_calls[-1]["body"]["transaction"][0]


# ---------------- registration / annotations ----------------


async def test_tool_registry_and_annotations():
    tools = {t.name: t for t in await server.mcp.list_tools()}
    assert set(tools) == ALL_TOOLS and len(tools) == 10
    for name, t in tools.items():
        assert t.annotations is not None
        assert t.inputSchema["type"] == "object"
        assert t.description
        if name in READ_ONLY:
            assert t.annotations.readOnlyHint is True, name
        else:
            assert t.annotations.readOnlyHint is False, name
    assert tools["create_transaction"].annotations.destructiveHint is False
    assert tools["update_transaction"].annotations.destructiveHint is False
    assert tools["delete_transaction"].annotations.destructiveHint is True
    props = tools["get_transactions"].inputSchema["properties"]
    for k in ("date_from", "date_to", "account_id", "category_id", "merchant_id", "search",
              "include_deleted", "limit", "offset"):
        assert k in props
    assert tools["create_transaction"].inputSchema["required"] == ["type"]
    assert tools["update_transaction"].inputSchema["required"] == ["transaction_id"]


async def test_call_tool_through_mcp_layer(client):
    result = await server.mcp.call_tool("get_categories", {})
    text = result[0][0].text if isinstance(result, tuple) else result[0].text
    assert "Cafe" in text


# ---------------- sync_data ----------------


async def test_sync_data_forces_sync(client, fake):
    out = await server.sync_data()
    assert out["server_timestamp"] == 1001
    assert out["counts"]["account"] == 5 and out["counts"]["transaction"] == 5
    assert set(out["counts"]) == {"user", "instrument", "company", "account", "tag", "merchant",
                                  "budget", "reminder", "reminderMarker", "transaction"}
    await server.sync_data()
    assert len(fake.diff_calls) == 2  # forced even within TTL


async def test_reads_use_cache_within_ttl(client, fake):
    await server.get_accounts()
    await server.get_categories()
    await server.get_transactions()
    assert len(fake.diff_calls) == 1


# ---------------- get_accounts ----------------


async def test_get_accounts_exposes_credit_limit_and_all_fields(client):
    out = await server.get_accounts()
    by_id = {a["id"]: a for a in out["accounts"]}
    assert ACC_OLD not in by_id and out["count"] == 4
    card = by_id[ACC_CARD]
    assert card["credit_limit"] == 100000
    assert card["balance"] == -30000.5
    assert card["debt"] == 30000.5
    assert card["available_balance"] == 69999.5
    assert card["derived_note"]
    assert card["currency"] == "RUB" and card["company"] == "Tinkoff"
    assert card["percent"] == 29.9 and card["end_date_offset"] == 1
    assert card["end_date_offset_interval"] == "month" and card["payoff_step"] == 1
    assert card["payoff_interval"] == "month" and card["start_date"] == "2024-01-01"
    for key in ("id", "title", "type", "currency", "balance", "start_balance", "credit_limit", "debt",
                "in_balance", "savings", "archive", "company", "percent", "capitalization",
                "end_date_offset", "end_date_offset_interval", "payoff_step", "payoff_interval", "start_date"):
        assert key in card
    cash = by_id[ACC_CASH]
    assert cash["credit_limit"] == 0 and cash["debt"] is None and cash["available_balance"] is None
    assert by_id[ACC_USD]["currency"] == "USD" and by_id[ACC_USD]["savings"] is True


async def test_get_accounts_include_archived(client):
    out = await server.get_accounts(include_archived=True)
    assert out["count"] == 5
    assert out["accounts"][-1]["id"] == ACC_OLD and out["accounts"][-1]["archive"] is True


async def test_loan_debt_derived(client, fake):
    fake.state["account"].append({"id": "loan", "title": "Loan", "type": "loan", "instrument": 2,
                                  "balance": -5000, "creditLimit": 0, "archive": False, "changed": 1})
    out = await server.get_accounts()
    loan = [a for a in out["accounts"] if a["id"] == "loan"][0]
    assert loan["debt"] == 5000 and loan["credit_limit"] == 0


# ---------------- get_transactions ----------------


async def test_get_transactions_default_and_enrichment(client):
    out = await server.get_transactions()
    assert out["total"] == 4  # deleted excluded
    ids = [t["id"] for t in out["transactions"]]
    assert ids == [TX_EXP, TX_XTRF, TX_TRF, TX_INC]  # newest first
    exp = out["transactions"][0]
    assert exp["type"] == "expense" and exp["outcome_account"] == "Credit card"
    assert exp["outcome_currency"] == "RUB" and exp["categories"] == ["Cafe"]
    assert exp["payee"] == "Starbucks" and exp["comment"] == "latte" and exp["hold"] is False
    assert exp["deleted"] is False and exp["date"] == "2026-12-10" and exp["outcome"] == 350.5
    assert exp["merchant"] == "Starbucks"
    types = {t["id"]: t["type"] for t in out["transactions"]}
    assert types[TX_INC] == "income" and types[TX_TRF] == "transfer" and types[TX_XTRF] == "transfer"
    x = [t for t in out["transactions"] if t["id"] == TX_XTRF][0]
    assert x["outcome_currency"] == "RUB" and x["income_currency"] == "USD" and x["income_account"] == "USD wallet"


async def test_get_transactions_filters(client):
    assert (await server.get_transactions(date_from="2026-12-06"))["total"] == 2
    assert (await server.get_transactions(date_to="2026-12-01"))["total"] == 1
    assert (await server.get_transactions(date_from="2026-12-05", date_to="2026-12-06"))["total"] == 2
    assert (await server.get_transactions(account_id=ACC_CASH))["total"] == 3
    assert (await server.get_transactions(account_id=ACC_RUB2))["total"] == 1
    assert (await server.get_transactions(category_id=TAG_CAFE))["total"] == 1
    assert (await server.get_transactions(category_id=TAG_SALARY))["total"] == 1
    assert (await server.get_transactions(merchant_id="m1"))["total"] == 1
    assert (await server.get_transactions(search="STARBUCKS"))["total"] == 1  # payee/originalPayee
    assert (await server.get_transactions(search="#12"))["total"] == 1
    assert (await server.get_transactions(search="LATTE"))["total"] == 1  # comment
    assert (await server.get_transactions(search="nothing-here"))["total"] == 0


async def test_get_transactions_deleted_and_paging(client):
    out = await server.get_transactions(include_deleted=True)
    assert out["total"] == 5
    assert [t for t in out["transactions"] if t["id"] == TX_DEL][0]["deleted"] is True
    page = await server.get_transactions(limit=2, offset=1)
    assert page["total"] == 4 and page["returned"] == 2
    assert [t["id"] for t in page["transactions"]] == [TX_XTRF, TX_TRF]
    assert (await server.get_transactions(limit=9999))["limit"] == 500


@pytest.mark.parametrize("kwargs", [
    {"date_from": "2026/12/01"}, {"date_to": "12-01-2026"}, {"date_from": "2026-13-45"},
    {"limit": 0}, {"offset": -1},
])
async def test_get_transactions_validation(client, kwargs):
    with pytest.raises(ValueError):
        await server.get_transactions(**kwargs)


# ---------------- categories / budgets / reminders / suggest ----------------


async def test_get_categories_hierarchy(client):
    out = await server.get_categories()
    by = {c["id"]: c for c in out["categories"]}
    assert out["count"] == 3
    assert by[TAG_CAFE]["parent_id"] == TAG_FOOD and by[TAG_CAFE]["parent_title"] == "Food"
    assert by[TAG_FOOD]["parent_id"] is None and by[TAG_FOOD]["parent_title"] is None
    assert by[TAG_SALARY]["show_income"] is True and by[TAG_SALARY]["budget_income"] is True
    assert by[TAG_FOOD]["show_outcome"] is True and by[TAG_FOOD]["budget_outcome"] is True
    # parent listed before its child
    order = [c["id"] for c in out["categories"]]
    assert order.index(TAG_FOOD) < order.index(TAG_CAFE)


async def test_get_budgets(client):
    out = await server.get_budgets()
    assert out["count"] == 3
    dec = await server.get_budgets(month="2026-12")
    assert dec["count"] == 2
    food = [b for b in dec["budgets"] if b["category_id"] == TAG_FOOD][0]
    assert food["category"] == "Food" and food["outcome"] == 20000 and food["outcome_lock"] is True
    assert food["income"] == 0 and food["income_lock"] is False
    agg = [b for b in dec["budgets"] if b["category"] is None][0]
    assert agg["income"] == 100000 and "aggregate" in agg["kind"]
    assert (await server.get_budgets(month="2025-01"))["count"] == 0
    with pytest.raises(ValueError):
        await server.get_budgets(month="2026-13")
    with pytest.raises(ValueError):
        await server.get_budgets(month="12-2026")


async def test_get_reminders(client):
    out = await server.get_reminders()
    assert "PLANNED" in out["note"] and "not confirmed" in out["note"]
    assert out["reminders_count"] == 1 and out["reminders"][0]["payee"] == "Rent"
    assert out["reminders"][0]["interval"] == "month"
    assert out["markers_count"] == 1 and out["reminder_markers"][0]["id"] == "rm1"
    assert out["reminder_markers"][0]["categories"] == ["Food"]
    assert out["reminder_markers"][0]["outcome_account"] == "Credit card"
    assert (await server.get_reminders(state="processed"))["reminder_markers"][0]["id"] == "rm2"
    assert (await server.get_reminders(state="any"))["markers_count"] == 2
    assert (await server.get_reminders(state="deleted"))["markers_count"] == 0
    assert (await server.get_reminders(state="any", date_from="2026-12-01"))["markers_count"] == 1
    assert (await server.get_reminders(state="any", date_to="2026-11-30"))["markers_count"] == 1
    with pytest.raises(ValueError):
        await server.get_reminders(state="bogus")
    with pytest.raises(ValueError):
        await server.get_reminders(date_from="nope")


async def test_suggest_category(client, fake):
    out = await server.suggest_category("  Starbucks ")
    req = [r for r in fake.requests if r["path"] == "/v8/suggest/"][0]
    assert req["body"] == {"payee": "Starbucks"}
    assert out["categories"] == [{"id": TAG_CAFE, "title": "Cafe"}]
    assert out["merchant"] == "Starbucks" and out["merchant_id"] == "m1"
    fake.suggest_response = {"payee": "X", "tag": TAG_FOOD}
    out = await server.suggest_category("X")
    assert out["category_ids"] == [TAG_FOOD] and out["merchant"] is None
    fake.suggest_response = {}
    out = await server.suggest_category("Y")
    assert out["categories"] == []
    with pytest.raises(ValueError):
        await server.suggest_category("  ")


# ---------------- create_transaction ----------------


async def test_create_expense(client, fake):
    out = await server.create_transaction(type="expense", outcome_account_id=ACC_CASH, outcome=12.345,
                                          category_id=TAG_FOOD, tag_ids=[TAG_CAFE, TAG_FOOD], payee="Shop",
                                          comment="c", date="2026-12-09", mcc=5411)
    sent = last_pushed(fake)
    assert set(sent) <= set(TRANSACTION_FIELDS)
    assert sent["outcome"] == 12.35 or sent["outcome"] == 12.34  # rounded to cents
    assert sent["income"] == 0 and sent["incomeAccount"] == ACC_CASH and sent["outcomeAccount"] == ACC_CASH
    assert sent["incomeInstrument"] == sent["outcomeInstrument"] == 2
    assert sent["tag"] == [TAG_FOOD, TAG_CAFE] and sent["payee"] == "Shop" and sent["mcc"] == 5411
    assert sent["date"] == "2026-12-09" and sent["deleted"] is False and sent["user"] == USER_ID
    assert sent["created"] == sent["changed"] and sent["id"]
    assert out["transaction"]["type"] == "expense" and out["transaction"]["categories"] == ["Food", "Cafe"]
    assert (await server.get_transactions(search="shop"))["total"] == 1  # visible via cache


async def test_create_expense_defaults_date_today(client, fake):
    await server.create_transaction(type="expense", outcome_account_id=ACC_CASH, outcome=1)
    assert last_pushed(fake)["date"] == date.today().isoformat()
    assert last_pushed(fake)["tag"] is None


async def test_create_income(client, fake):
    out = await server.create_transaction(type="income", income_account_id=ACC_USD, income=25,
                                          category_id=TAG_SALARY, payee="Client")
    sent = last_pushed(fake)
    assert sent["income"] == 25 and sent["outcome"] == 0
    assert sent["incomeAccount"] == sent["outcomeAccount"] == ACC_USD
    assert sent["incomeInstrument"] == sent["outcomeInstrument"] == 1
    assert out["transaction"]["type"] == "income" and out["transaction"]["income_currency"] == "USD"


async def test_create_transfer_same_currency_defaults_income(client, fake):
    out = await server.create_transaction(type="transfer", outcome_account_id=ACC_CASH,
                                          income_account_id=ACC_RUB2, outcome=100, comment="move")
    sent = last_pushed(fake)
    assert sent["outcome"] == 100 and sent["income"] == 100
    assert sent["outcomeAccount"] == ACC_CASH and sent["incomeAccount"] == ACC_RUB2
    assert out["transaction"]["type"] == "transfer"


async def test_create_transfer_cross_currency(client, fake):
    with pytest.raises(ValueError, match="cross-currency"):
        await server.create_transaction(type="transfer", outcome_account_id=ACC_CASH,
                                        income_account_id=ACC_USD, outcome=900)
    assert not fake.diff_calls[-1]["body"].get("transaction")
    await server.create_transaction(type="transfer", outcome_account_id=ACC_CASH,
                                    income_account_id=ACC_USD, outcome=900, income=10)
    sent = last_pushed(fake)
    assert sent["outcome"] == 900 and sent["income"] == 10
    assert sent["outcomeInstrument"] == 2 and sent["incomeInstrument"] == 1


@pytest.mark.parametrize("kwargs", [
    dict(type="expense", outcome_account_id=ACC_CASH, outcome=0),
    dict(type="expense", outcome_account_id=ACC_CASH, outcome=-5),
    dict(type="expense", outcome=5),
    dict(type="expense", outcome_account_id="nope", outcome=5),
    dict(type="expense", outcome_account_id=ACC_CASH, outcome=5, income=3),
    dict(type="expense", outcome_account_id=ACC_CASH, outcome=5, category_id="nope"),
    dict(type="expense", outcome_account_id=ACC_CASH, outcome=5, date="2026-02-30"),
    dict(type="income", income_account_id=ACC_CASH),
    dict(type="income", income=5),
    dict(type="income", income_account_id=ACC_CASH, income=5, outcome=2),
    dict(type="transfer", outcome_account_id=ACC_CASH, outcome=5),
    dict(type="transfer", outcome_account_id=ACC_CASH, income_account_id=ACC_CASH, outcome=5),
    dict(type="transfer", outcome_account_id=ACC_CASH, income_account_id=ACC_RUB2, outcome=0),
    dict(type="transfer", outcome_account_id=ACC_CASH, income_account_id=ACC_RUB2, outcome=5, income=0),
])
async def test_create_validation_errors(client, fake, kwargs):
    with pytest.raises(ValueError):
        await server.create_transaction(**kwargs)
    # nothing was pushed
    assert all(not r["body"].get("transaction") for r in fake.diff_calls)


# ---------------- update_transaction ----------------


async def test_update_expense_amount_and_fields(client, fake):
    out = await server.update_transaction(TX_EXP, amount=500, comment="new", payee="SB", date="2026-12-11",
                                          category_id=TAG_FOOD)
    sent = last_pushed(fake)
    assert sent["outcome"] == 500 and sent["income"] == 0
    assert sent["comment"] == "new" and sent["payee"] == "SB" and sent["date"] == "2026-12-11"
    assert sent["tag"] == [TAG_FOOD] and sent["changed"] > 10
    assert sent["originalPayee"] == "STARBUCKS #12" and sent["mcc"] == 5814  # preserved
    assert out["transaction"]["outcome"] == 500
    assert (await server.get_transactions(search="new"))["total"] == 1


async def test_update_income_amount(client, fake):
    await server.update_transaction(TX_INC, amount=7000)
    sent = last_pushed(fake)
    assert sent["income"] == 7000 and sent["outcome"] == 0


async def test_update_transfer_amount_updates_both_sides(client, fake):
    out = await server.update_transaction(TX_TRF, amount=950)
    sent = last_pushed(fake)
    assert sent["outcome"] == 950 and sent["income"] == 950
    assert out["transaction"]["type"] == "transfer"
    assert out["transaction"]["outcome"] == 950 and out["transaction"]["income"] == 950
    assert sent["outcomeAccount"] == ACC_CASH and sent["incomeAccount"] == ACC_RUB2


async def test_update_transfer_cross_currency_requires_explicit(client, fake):
    with pytest.raises(ValueError, match="cross-currency"):
        await server.update_transaction(TX_XTRF, amount=100)
    await server.update_transaction(TX_XTRF, outcome=1000, income=11)
    sent = last_pushed(fake)
    assert sent["outcome"] == 1000 and sent["income"] == 11
    await server.update_transaction(TX_XTRF, income=12)  # one side only
    sent = last_pushed(fake)
    assert sent["outcome"] == 1000 and sent["income"] == 12


async def test_update_accounts(client, fake):
    # expense: moving outcome account moves the mirrored income side too
    await server.update_transaction(TX_EXP, outcome_account_id=ACC_USD)
    sent = last_pushed(fake)
    assert sent["outcomeAccount"] == sent["incomeAccount"] == ACC_USD
    assert sent["outcomeInstrument"] == sent["incomeInstrument"] == 1
    # income: moving income account moves the mirrored outcome side
    await server.update_transaction(TX_INC, income_account_id=ACC_RUB2)
    sent = last_pushed(fake)
    assert sent["incomeAccount"] == sent["outcomeAccount"] == ACC_RUB2
    # transfer: each side independently
    await server.update_transaction(TX_TRF, income_account_id=ACC_CARD)
    sent = last_pushed(fake)
    assert sent["incomeAccount"] == ACC_CARD and sent["outcomeAccount"] == ACC_CASH


async def test_update_clear_tags_and_preserve(client, fake):
    await server.update_transaction(TX_EXP, tag_ids=[])
    assert last_pushed(fake)["tag"] is None
    await server.update_transaction(TX_EXP, comment="")
    assert last_pushed(fake)["comment"] == ""
    await server.update_transaction(TX_INC, payee="P")
    assert last_pushed(fake)["tag"] == [TAG_SALARY]  # untouched


async def test_update_strips_undocumented_fields(client, fake):
    await client.sync()
    client.data["transaction"][TX_EXP]["junk"] = "x"  # e.g. field leaked in from elsewhere
    client.data["transaction"][TX_EXP]["accountTitle"] = "y"
    await server.update_transaction(TX_EXP, comment="z")  # fake would 500 on extras
    sent = last_pushed(fake)
    assert "junk" not in sent and "accountTitle" not in sent
    assert set(sent) <= set(TRANSACTION_FIELDS)


@pytest.mark.parametrize("kwargs", [
    dict(amount=0), dict(amount=-1), dict(amount=5, outcome=5), dict(amount=5, income=5),
    dict(outcome=-1), dict(date="bad"), dict(category_id="nope"), dict(outcome_account_id="nope"),
    dict(income=10),  # expense would become transfer on the same account
    dict(outcome=0),  # no amount left
])
async def test_update_validation(client, fake, kwargs):
    with pytest.raises(ValueError):
        await server.update_transaction(TX_EXP, **kwargs)
    assert all(not r["body"].get("transaction") for r in fake.diff_calls)


async def test_update_missing_or_deleted(client):
    with pytest.raises(ValueError, match="not found"):
        await server.update_transaction("zzz", amount=1)
    with pytest.raises(ValueError, match="deleted"):
        await server.update_transaction(TX_DEL, amount=1)


# ---------------- delete_transaction ----------------


async def test_delete_transaction(client, fake):
    out = await server.delete_transaction(TX_EXP)
    sent = last_pushed(fake)
    assert sent["deleted"] is True and sent["changed"] > 10 and sent["id"] == TX_EXP
    assert set(sent) <= set(TRANSACTION_FIELDS)
    assert out["transaction"]["deleted"] is True and out["already_deleted"] is False
    ids = [t["id"] for t in (await server.get_transactions())["transactions"]]
    assert TX_EXP not in ids
    ids = [t["id"] for t in (await server.get_transactions(include_deleted=True))["transactions"]]
    assert TX_EXP in ids


async def test_delete_twice_and_missing(client, fake):
    n = len(fake.diff_calls)
    out = await server.delete_transaction(TX_DEL)
    assert out["already_deleted"] is True
    assert len(fake.diff_calls) == n + 1 and not fake.diff_calls[-1]["body"].get("transaction")
    with pytest.raises(ValueError, match="not found"):
        await server.delete_transaction("zzz")


# ---------------- error handling ----------------


async def test_api_errors_propagate_cleanly(client, fake):
    fake.fail_status = 500
    fake.fail_body = f"boom {TOKEN}"
    with pytest.raises(ZenMoneyAPIError) as ei:
        await server.get_accounts()
    assert TOKEN not in str(ei.value)


async def test_tool_error_is_reported_as_mcp_error_without_token(client, fake):
    fake.fail_status = 500
    fake.fail_body = f"boom {TOKEN}"
    with pytest.raises(Exception) as ei:
        await server.mcp.call_tool("get_accounts", {})
    assert TOKEN not in str(ei.value) and "500" in str(ei.value)


async def test_tool_arg_validation_via_mcp(client):
    with pytest.raises(Exception):
        await server.mcp.call_tool("create_transaction", {"type": "bogus"})


async def test_no_token_in_any_output(client, fake):
    outs = [await server.sync_data(), await server.get_accounts(), await server.get_transactions(),
            await server.get_categories(), await server.get_budgets(), await server.get_reminders()]
    assert TOKEN not in json.dumps(outs)
