from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from zenmoney_mcp import client as cl
from zenmoney_mcp.client import (
    TRANSACTION_FIELDS,
    TokenNotConfiguredError,
    ZenMoneyAPIError,
    ZenMoneyClient,
    resolve_token,
    sanitize_transaction,
)

from .conftest import ACC_CASH, TOKEN, TX_EXP, USER_ID


# ---------------- token resolution ----------------


def test_token_env_priority(tmp_path):
    f = tmp_path / "t"
    f.write_text("file-token\n")
    env = {"ZENMONEY_ACCESS_TOKEN": " a ", "ZENMONEY_TOKEN": "b", "ZENMONEY_TOKEN_FILE": str(f)}
    assert resolve_token(env) == "a"
    env.pop("ZENMONEY_ACCESS_TOKEN")
    assert resolve_token(env) == "b"


def test_token_empty_env_ignored(tmp_path):
    f = tmp_path / "t"
    f.write_text("  file-token \n\n")
    env = {"ZENMONEY_ACCESS_TOKEN": "  ", "ZENMONEY_TOKEN": "", "ZENMONEY_TOKEN_FILE": str(f)}
    assert resolve_token(env) == "file-token"


def test_token_default_file(monkeypatch, tmp_path):
    f = tmp_path / "token"
    f.write_text("dflt\n")
    monkeypatch.setattr(cl, "DEFAULT_TOKEN_FILE", str(f))
    assert resolve_token({}) == "dflt"


def test_default_token_path_constant():
    assert Path(cl.DEFAULT_TOKEN_FILE) == Path.home() / ".config" / "zenmoney-mcp" / "token"


def test_token_missing_is_actionable_and_leaks_nothing(tmp_path):
    missing = tmp_path / "nope"
    with pytest.raises(TokenNotConfiguredError) as ei:
        resolve_token({"ZENMONEY_TOKEN_FILE": str(missing)})
    msg = str(ei.value)
    assert "ZENMONEY_ACCESS_TOKEN" in msg and "ZENMONEY_TOKEN_FILE" in msg and str(missing) in msg


def test_token_empty_file_error(tmp_path):
    f = tmp_path / "t"
    f.write_text("  \n")
    with pytest.raises(TokenNotConfiguredError, match="empty"):
        resolve_token({"ZENMONEY_TOKEN_FILE": str(f)})


def test_token_unreadable_file_does_not_leak(tmp_path):
    d = tmp_path / "dir"
    d.mkdir()  # is_file() False -> "no token file"
    with pytest.raises(TokenNotConfiguredError):
        resolve_token({"ZENMONEY_TOKEN_FILE": str(d)})


async def test_client_without_token_raises_clean_error(monkeypatch, tmp_path, fake):
    for n in ("ZENMONEY_ACCESS_TOKEN", "ZENMONEY_TOKEN"):
        monkeypatch.delenv(n, raising=False)
    monkeypatch.setenv("ZENMONEY_TOKEN_FILE", str(tmp_path / "none"))
    c = ZenMoneyClient(transport=httpx.MockTransport(fake.handler))
    with pytest.raises(TokenNotConfiguredError):
        await c.sync()
    assert fake.requests == []


# ---------------- config ----------------


def test_base_url_env_and_default(monkeypatch):
    monkeypatch.delenv("ZENMONEY_API_URL", raising=False)
    assert ZenMoneyClient(token="x").base_url == "https://api.zenmoney.app"
    monkeypatch.setenv("ZENMONEY_API_URL", "https://example.test/")
    assert ZenMoneyClient(token="x").base_url == "https://example.test"


def test_ttl_env_and_default(monkeypatch):
    monkeypatch.delenv("ZENMONEY_SYNC_TTL", raising=False)
    assert ZenMoneyClient(token="x").sync_ttl == 60.0
    monkeypatch.setenv("ZENMONEY_SYNC_TTL", "5")
    assert ZenMoneyClient(token="x").sync_ttl == 5.0
    monkeypatch.setenv("ZENMONEY_SYNC_TTL", "garbage")
    assert ZenMoneyClient(token="x").sync_ttl == 60.0


async def test_http_client_settings(client, fake):
    await client.sync()
    http = client._client()
    assert http.follow_redirects is False
    assert http.timeout.read == 60.0 and http.timeout.connect == 60.0
    assert fake.headers[0]["authorization"] == f"Bearer {TOKEN}"


# ---------------- sync / TTL ----------------


async def test_initial_sync_populates_cache(client, fake):
    await client.sync()
    assert fake.diff_calls[0]["body"]["serverTimestamp"] == 0
    assert "currentClientTimestamp" in fake.diff_calls[0]["body"]
    counts = client.counts()
    assert counts["account"] == 5 and counts["transaction"] == 5 and counts["budget"] == 3
    assert client.server_timestamp == 1001
    assert client.user_id == USER_ID


async def test_ttl_and_force_sync(fake):
    now = [0.0]
    c = ZenMoneyClient(token=TOKEN, sync_ttl=60, transport=httpx.MockTransport(fake.handler),
                       monotonic=lambda: now[0])
    await c.ensure_synced()
    await c.ensure_synced()
    assert len(fake.diff_calls) == 1
    now[0] = 30
    await c.ensure_synced()
    assert len(fake.diff_calls) == 1
    await c.ensure_synced(force_sync=True)
    assert len(fake.diff_calls) == 2
    now[0] = 200
    await c.ensure_synced()
    assert len(fake.diff_calls) == 3
    # incremental: second request carries the previous server timestamp
    assert fake.diff_calls[1]["body"]["serverTimestamp"] == 1001


async def test_ttl_zero_always_syncs(fake):
    c = ZenMoneyClient(token=TOKEN, sync_ttl=0, transport=httpx.MockTransport(fake.handler))
    await c.ensure_synced()
    await c.ensure_synced()
    assert len(fake.diff_calls) == 2


async def test_diff_upsert_and_deletion(client, fake):
    await client.sync()
    fake.pending_diff = {
        "transaction": [{"id": TX_EXP, "changed": 99, "outcome": 1.0, "date": "2026-12-10"}],
        "account": [{"id": "acc-new", "title": "New", "instrument": 2, "type": "cash", "changed": 5}],
        "deletion": [
            {"id": "tx-income", "object": "transaction", "stamp": 5, "user": USER_ID},
            {"id": "acc-old", "object": "account", "stamp": 5, "user": USER_ID},
            {"id": "tag-cafe", "object": "tag", "stamp": 5, "user": USER_ID},
            {"id": "unknown", "object": "transaction", "stamp": 5, "user": USER_ID},
            {"id": "x", "object": "bogus", "stamp": 5, "user": USER_ID},
        ],
    }
    await client.sync()
    assert client.get("transaction", "tx-income") is None
    assert client.get("account", "acc-old") is None
    assert client.get("tag", "tag-cafe") is None
    assert client.get("account", "acc-new")["title"] == "New"
    assert client.get("transaction", TX_EXP)["outcome"] == 1.0


async def test_diff_budget_upsert_and_deletion(client, fake):
    await client.sync()
    fake.pending_diff = {
        "budget": [{"user": USER_ID, "tag": "tag-food", "date": "2026-12-01", "outcome": 1, "income": 0, "changed": 9}],
    }
    await client.sync()
    assert client.counts()["budget"] == 3
    assert [b for b in client.items("budget") if b["tag"] == "tag-food" and b["date"] == "2026-12-01"][0]["outcome"] == 1
    fake.pending_diff = {"deletion": [{"id": f"{USER_ID};tag-food;2026-11-01", "object": "budget", "stamp": 1, "user": USER_ID}]}
    await client.sync()
    assert client.counts()["budget"] == 2


# ---------------- field whitelist ----------------


def test_sanitize_transaction_whitelist():
    tx = {f: 1 for f in TRANSACTION_FIELDS}
    tx.update({"bogus": 1, "outcomeAccountTitle": "x", "_id": 2})
    out = sanitize_transaction(tx)
    assert set(out) == set(TRANSACTION_FIELDS)
    assert len(TRANSACTION_FIELDS) == 29


async def test_push_strips_extra_fields(client, fake):
    await client.sync()
    tx = dict(client.get("transaction", TX_EXP))
    tx.update({"extra": "boom", "accountName": "x"})
    tx["changed"] = 500
    await client.push_transactions([tx])  # fake returns HTTP 500 on undocumented fields
    sent = fake.diff_calls[-1]["body"]["transaction"][0]
    assert "extra" not in sent and "accountName" not in sent
    assert set(sent) <= set(TRANSACTION_FIELDS)
    assert client.get("transaction", TX_EXP)["changed"] == 500
    assert "extra" not in client.get("transaction", TX_EXP)


async def test_push_syncs_first_when_cold(client, fake):
    tx = {"id": "n1", "changed": 1, "created": 1, "user": USER_ID, "deleted": False, "date": "2026-12-11",
          "outcome": 1, "outcomeAccount": ACC_CASH, "outcomeInstrument": 2,
          "income": 0, "incomeAccount": ACC_CASH, "incomeInstrument": 2}
    await client.push_transactions([tx])
    assert len(fake.diff_calls) == 2
    assert fake.diff_calls[1]["body"]["serverTimestamp"] == 1001
    assert client.get("transaction", "n1") is not None


# ---------------- errors / secrecy ----------------


async def test_http_401_message_has_no_token(fake):
    c = ZenMoneyClient(token="wrong-token-xyz", transport=httpx.MockTransport(fake.handler))
    with pytest.raises(ZenMoneyAPIError) as ei:
        await c.sync()
    assert "wrong-token-xyz" not in str(ei.value) and "401" in str(ei.value)


async def test_http_500_body_is_scrubbed(client, fake):
    fake.fail_status = 500
    fake.fail_body = f"oops Bearer {TOKEN} leaked"
    with pytest.raises(ZenMoneyAPIError) as ei:
        await client.sync()
    msg = str(ei.value)
    assert "500" in msg and TOKEN not in msg and "***" in msg


async def test_redirect_not_followed(client, fake):
    fake.redirect = True
    with pytest.raises(ZenMoneyAPIError, match="redirect"):
        await client.sync()
    assert len(fake.requests) == 1


async def test_network_error_is_clean(fake):
    def boom(request):
        raise httpx.ConnectError(f"connect failed Authorization: Bearer {TOKEN}", request=request)

    c = ZenMoneyClient(token=TOKEN, transport=httpx.MockTransport(boom))
    with pytest.raises(ZenMoneyAPIError) as ei:
        await c.sync()
    assert TOKEN not in str(ei.value) and "ConnectError" in str(ei.value)


async def test_timeout_is_clean(fake):
    def slow(request):
        raise httpx.ReadTimeout("t", request=request)

    c = ZenMoneyClient(token=TOKEN, transport=httpx.MockTransport(slow))
    with pytest.raises(ZenMoneyAPIError, match="timed out"):
        await c.sync()


async def test_non_json_response(client, fake):
    def h(request):
        return httpx.Response(200, text="<html>")

    client._http = None
    client._transport = httpx.MockTransport(h)
    with pytest.raises(ZenMoneyAPIError, match="non-JSON"):
        await client.sync()
