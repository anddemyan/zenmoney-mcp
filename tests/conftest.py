"""Shared fixtures: a stateful in-process fake of the ZenMoney v8 API."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from zenmoney_mcp import server
from zenmoney_mcp.client import TRANSACTION_FIELDS, ZenMoneyClient

TOKEN = "SECRET-TOKEN-abc123"
USER_ID = 42

ACC_CASH = "acc-cash"
ACC_CARD = "acc-card"
ACC_USD = "acc-usd"
ACC_OLD = "acc-old"
ACC_RUB2 = "acc-rub2"
TAG_FOOD = "tag-food"
TAG_CAFE = "tag-cafe"
TAG_SALARY = "tag-salary"
TX_EXP = "tx-expense"
TX_INC = "tx-income"
TX_TRF = "tx-transfer"
TX_XTRF = "tx-xtransfer"
TX_DEL = "tx-deleted"


def initial_state() -> dict[str, list[dict[str, Any]]]:
    return {
        "user": [{"id": USER_ID, "login": "u", "currency": 2, "changed": 1}],
        "instrument": [
            {"id": 2, "title": "Российский рубль", "shortTitle": "RUB", "symbol": "₽", "rate": 1, "changed": 1},
            {"id": 1, "title": "Доллар", "shortTitle": "USD", "symbol": "$", "rate": 90, "changed": 1},
        ],
        "company": [{"id": 4, "title": "Tinkoff", "fullTitle": "Tinkoff Bank", "changed": 1}],
        "account": [
            {"id": ACC_CASH, "title": "Cash", "type": "cash", "instrument": 2, "balance": 1000, "startBalance": 0,
             "creditLimit": 0, "inBalance": True, "savings": False, "archive": False, "company": None, "changed": 1},
            {"id": ACC_CARD, "title": "Credit card", "type": "ccard", "instrument": 2, "balance": -30000.5, "startBalance": 0,
             "creditLimit": 100000, "inBalance": True, "savings": False, "archive": False, "company": 4,
             "percent": 29.9, "capitalization": None, "endDateOffset": 1, "endDateOffsetInterval": "month",
             "payoffStep": 1, "payoffInterval": "month", "startDate": "2024-01-01", "changed": 1},
            {"id": ACC_USD, "title": "USD wallet", "type": "checking", "instrument": 1, "balance": 50, "startBalance": 0,
             "creditLimit": 0, "inBalance": True, "savings": True, "archive": False, "company": None, "changed": 1},
            {"id": ACC_OLD, "title": "Old", "type": "cash", "instrument": 2, "balance": 0, "startBalance": 0,
             "creditLimit": 0, "inBalance": False, "savings": False, "archive": True, "company": None, "changed": 1},
            {"id": ACC_RUB2, "title": "Second RUB", "type": "checking", "instrument": 2, "balance": 5, "startBalance": 0,
             "creditLimit": 0, "inBalance": True, "savings": False, "archive": False, "company": None, "changed": 1},
        ],
        "tag": [
            {"id": TAG_FOOD, "title": "Food", "parent": None, "showIncome": False, "showOutcome": True,
             "budgetIncome": False, "budgetOutcome": True, "changed": 1},
            {"id": TAG_CAFE, "title": "Cafe", "parent": TAG_FOOD, "showIncome": False, "showOutcome": True,
             "budgetIncome": False, "budgetOutcome": True, "changed": 1},
            {"id": TAG_SALARY, "title": "Salary", "parent": None, "showIncome": True, "showOutcome": False,
             "budgetIncome": True, "budgetOutcome": False, "changed": 1},
        ],
        "merchant": [{"id": "m1", "title": "Starbucks", "changed": 1}],
        "budget": [
            {"user": USER_ID, "tag": TAG_FOOD, "date": "2026-12-01", "income": 0, "outcome": 20000,
             "incomeLock": False, "outcomeLock": True, "changed": 1},
            {"user": USER_ID, "tag": TAG_FOOD, "date": "2026-11-01", "income": 0, "outcome": 15000,
             "incomeLock": False, "outcomeLock": False, "changed": 1},
            {"user": USER_ID, "tag": "00000000-0000-0000-0000-000000000000", "date": "2026-12-01", "income": 100000,
             "outcome": 90000, "incomeLock": True, "outcomeLock": False, "changed": 1},
        ],
        "reminder": [
            {"id": "r1", "user": USER_ID, "income": 0, "incomeInstrument": 2, "incomeAccount": ACC_CARD,
             "outcome": 3000, "outcomeInstrument": 2, "outcomeAccount": ACC_CARD, "tag": [TAG_FOOD], "merchant": None,
             "payee": "Rent", "comment": "monthly", "interval": "month", "step": 1, "points": [0],
             "startDate": "2026-12-05", "endDate": None, "notify": True, "changed": 1},
        ],
        "reminderMarker": [
            {"id": "rm1", "user": USER_ID, "income": 0, "incomeInstrument": 2, "incomeAccount": ACC_CARD,
             "outcome": 3000, "outcomeInstrument": 2, "outcomeAccount": ACC_CARD, "tag": [TAG_FOOD], "merchant": None,
             "payee": "Rent", "comment": None, "date": "2026-12-20", "reminder": "r1", "state": "planned",
             "notify": True, "changed": 1},
            {"id": "rm2", "user": USER_ID, "income": 0, "incomeInstrument": 2, "incomeAccount": ACC_CARD,
             "outcome": 3000, "outcomeInstrument": 2, "outcomeAccount": ACC_CARD, "tag": [TAG_FOOD], "merchant": None,
             "payee": "Rent", "comment": None, "date": "2026-11-20", "reminder": "r1", "state": "processed",
             "notify": True, "changed": 1},
        ],
        "transaction": [
            {"id": TX_EXP, "changed": 10, "created": 10, "user": USER_ID, "deleted": False, "hold": False,
             "incomeInstrument": 2, "incomeAccount": ACC_CARD, "income": 0, "outcomeInstrument": 2,
             "outcomeAccount": ACC_CARD, "outcome": 350.5, "tag": [TAG_CAFE], "merchant": "m1", "payee": "Starbucks",
             "originalPayee": "STARBUCKS #12", "comment": "latte", "date": "2026-12-10", "mcc": 5814,
             "opIncome": None, "opIncomeInstrument": None, "opOutcome": None, "opOutcomeInstrument": None,
             "latitude": None, "longitude": None, "reminderMarker": None, "viewed": None, "qrCode": None, "source": None},
            {"id": TX_INC, "changed": 11, "created": 11, "user": USER_ID, "deleted": False, "hold": None,
             "incomeInstrument": 2, "incomeAccount": ACC_CASH, "income": 5000, "outcomeInstrument": 2,
             "outcomeAccount": ACC_CASH, "outcome": 0, "tag": [TAG_SALARY], "merchant": None, "payee": "Employer",
             "originalPayee": None, "comment": None, "date": "2026-12-01", "mcc": None},
            {"id": TX_TRF, "changed": 12, "created": 12, "user": USER_ID, "deleted": False, "hold": None,
             "incomeInstrument": 2, "incomeAccount": ACC_RUB2, "income": 700, "outcomeInstrument": 2,
             "outcomeAccount": ACC_CASH, "outcome": 700, "tag": None, "merchant": None, "payee": None,
             "originalPayee": None, "comment": "to second", "date": "2026-12-05", "mcc": None},
            {"id": TX_XTRF, "changed": 13, "created": 13, "user": USER_ID, "deleted": False, "hold": None,
             "incomeInstrument": 1, "incomeAccount": ACC_USD, "income": 10, "outcomeInstrument": 2,
             "outcomeAccount": ACC_CASH, "outcome": 900, "tag": None, "merchant": None, "payee": None,
             "originalPayee": None, "comment": "fx", "date": "2026-12-06", "mcc": None},
            {"id": TX_DEL, "changed": 14, "created": 14, "user": USER_ID, "deleted": True, "hold": None,
             "incomeInstrument": 2, "incomeAccount": ACC_CASH, "income": 0, "outcomeInstrument": 2,
             "outcomeAccount": ACC_CASH, "outcome": 77, "tag": None, "merchant": None, "payee": "Ghost",
             "originalPayee": None, "comment": None, "date": "2026-12-02", "mcc": None},
        ],
    }


class FakeZenMoney:
    """Stateful fake of /v8/diff/ and /v8/suggest/ (records every request)."""

    def __init__(self) -> None:
        self.state = initial_state()
        self.server_ts = 1000
        self.requests: list[dict[str, Any]] = []
        self.headers: list[httpx.Headers] = []
        self.pending_diff: dict[str, Any] | None = None  # served on next diff, once
        self.fail_status: int | None = None
        self.fail_body: str = ""
        self.suggest_response: dict[str, Any] = {"payee": "Starbucks", "merchant": "m1", "tag": [TAG_CAFE]}
        self.redirect = False

    @property
    def diff_calls(self) -> list[dict[str, Any]]:
        return [r for r in self.requests if r["path"] == "/v8/diff/"]

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        self.requests.append({"path": request.url.path, "body": body})
        self.headers.append(request.headers)
        if self.redirect:
            return httpx.Response(302, headers={"Location": "https://evil.example/"})
        if self.fail_status is not None:
            return httpx.Response(self.fail_status, text=self.fail_body)
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, text="unauthorized")
        if request.url.path == "/v8/suggest/":
            return httpx.Response(200, json=self.suggest_response)
        if request.url.path != "/v8/diff/":
            return httpx.Response(404)
        # emulate the real API: undocumented transaction fields -> HTTP 500
        for tx in body.get("transaction") or []:
            extra = set(tx) - set(TRANSACTION_FIELDS)
            if extra:
                return httpx.Response(500, text="Internal Server Error")
        resp: dict[str, Any] = {}
        if self.pending_diff is not None:
            resp = dict(self.pending_diff)
            self.pending_diff = None
            self.server_ts += 1
            resp["serverTimestamp"] = self.server_ts
            return httpx.Response(200, json=resp)
        if not body.get("serverTimestamp"):
            resp = {k: v for k, v in self.state.items()}
        for tx in body.get("transaction") or []:
            lst = self.state["transaction"]
            for i, old in enumerate(lst):
                if old["id"] == tx["id"]:
                    lst[i] = {**old, **tx}
                    break
            else:
                lst.append(tx)
        self.server_ts += 1
        resp["serverTimestamp"] = self.server_ts
        return httpx.Response(200, json=resp)


@pytest.fixture
def fake() -> FakeZenMoney:
    return FakeZenMoney()


@pytest.fixture
def client(fake: FakeZenMoney):
    c = ZenMoneyClient(
        token=TOKEN,
        base_url="https://api.zenmoney.app",
        sync_ttl=60,
        transport=httpx.MockTransport(fake.handler),
    )
    server.set_client(c)
    yield c
    server.set_client(None)
