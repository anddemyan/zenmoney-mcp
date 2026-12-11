"""ZenMoney API v8 client with in-memory incremental sync.

The access token is never logged, printed or included in error messages.
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any, Callable, Mapping

import httpx

DEFAULT_API_URL = "https://api.zenmoney.app"
DEFAULT_TOKEN_FILE = Path.home() / ".config" / "zenmoney-mcp" / "token"
DEFAULT_SYNC_TTL = 60.0

ENTITIES: tuple[str, ...] = (
    "user",
    "instrument",
    "company",
    "account",
    "tag",
    "merchant",
    "budget",
    "reminder",
    "reminderMarker",
    "transaction",
)

# Documented ZenMoney v8 Transaction fields. Anything else is stripped before
# pushing, because undocumented fields can make /v8/diff/ answer with HTTP 500.
TRANSACTION_FIELDS: tuple[str, ...] = (
    "id",
    "changed",
    "created",
    "user",
    "deleted",
    "hold",
    "incomeInstrument",
    "incomeAccount",
    "income",
    "outcomeInstrument",
    "outcomeAccount",
    "outcome",
    "tag",
    "merchant",
    "payee",
    "originalPayee",
    "comment",
    "date",
    "mcc",
    "opIncome",
    "opIncomeInstrument",
    "opOutcome",
    "opOutcomeInstrument",
    "latitude",
    "longitude",
    "reminderMarker",
    "viewed",
    "qrCode",
    "source",
)


class ZenMoneyError(Exception):
    """Base error; messages are safe to show to users (no secrets)."""


class TokenNotConfiguredError(ZenMoneyError):
    """No ZenMoney access token could be found."""


class ZenMoneyAPIError(ZenMoneyError):
    """The ZenMoney API (or the network) failed."""


# --------------------------------------------------------------------------
# Token resolution
# --------------------------------------------------------------------------


def resolve_token(env: Mapping[str, str] | None = None) -> str:
    """Resolve the access token: env vars first, then token file.

    Order: ZENMONEY_ACCESS_TOKEN, ZENMONEY_TOKEN, then the file named by
    ZENMONEY_TOKEN_FILE (or the default path). Never includes the token in
    any error message.
    """
    e = os.environ if env is None else env
    for name in ("ZENMONEY_ACCESS_TOKEN", "ZENMONEY_TOKEN"):
        value = (e.get(name) or "").strip()
        if value:
            return value

    path_str = (e.get("ZENMONEY_TOKEN_FILE") or "").strip() or DEFAULT_TOKEN_FILE
    path = Path(path_str).expanduser()
    try:
        if path.is_file():
            value = path.read_text(encoding="utf-8").strip()
            if value:
                return value
            reason = f"the token file {path} is empty"
        else:
            reason = f"no token file found at {path}"
    except OSError as exc:  # unreadable file; do not echo contents
        reason = f"the token file {path} could not be read ({type(exc).__name__})"

    raise TokenNotConfiguredError(
        "ZenMoney access token is not configured: "
        f"{reason}. Set ZENMONEY_ACCESS_TOKEN (or ZENMONEY_TOKEN) in the MCP "
        "server environment, or put the token into a file and point "
        "ZENMONEY_TOKEN_FILE at it (default: "
        f"{DEFAULT_TOKEN_FILE}). A token can be obtained at https://zerro.app/token ."
    )


def sanitize_transaction(tx: Mapping[str, Any]) -> dict[str, Any]:
    """Keep only documented ZenMoney v8 Transaction fields."""
    return {k: tx[k] for k in TRANSACTION_FIELDS if k in tx}


def _entity_key(entity: str, obj: Mapping[str, Any]) -> str | None:
    if entity == "budget":
        return f"{obj.get('tag')}|{obj.get('date')}"
    key = obj.get("id")
    return None if key is None else str(key)


# --------------------------------------------------------------------------
# Client
# --------------------------------------------------------------------------


class ZenMoneyClient:
    def __init__(
        self,
        token: str | None = None,
        base_url: str | None = None,
        sync_ttl: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._token = token
        self.base_url = (
            base_url or os.environ.get("ZENMONEY_API_URL") or DEFAULT_API_URL
        ).rstrip("/")
        if sync_ttl is None:
            raw = os.environ.get("ZENMONEY_SYNC_TTL", "").strip()
            try:
                sync_ttl = float(raw) if raw else DEFAULT_SYNC_TTL
            except ValueError:
                sync_ttl = DEFAULT_SYNC_TTL
        self.sync_ttl = max(0.0, sync_ttl)
        self._transport = transport
        self._clock = clock
        self._monotonic = monotonic
        self._http: httpx.AsyncClient | None = None
        self._lock = asyncio.Lock()
        self.server_timestamp: int = 0
        self._last_sync: float | None = None
        self.data: dict[str, dict[str, dict[str, Any]]] = {e: {} for e in ENTITIES}

    # -- token / http ------------------------------------------------------

    @property
    def token(self) -> str:
        if not self._token:
            self._token = resolve_token()
        return self._token

    def _client(self) -> httpx.AsyncClient:
        if self._http is None:
            self._http = httpx.AsyncClient(
                follow_redirects=False,
                timeout=60.0,
                transport=self._transport,
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
            )
        return self._http

    async def aclose(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    def _scrub(self, text: str) -> str:
        tok = self._token
        if tok:
            text = text.replace(tok, "***")
        return text

    async def _post(self, path: str, payload: Any) -> Any:
        http = self._client()  # may raise TokenNotConfiguredError
        url = f"{self.base_url}{path}"
        try:
            resp = await http.post(url, json=payload)
        except httpx.TimeoutException:
            raise ZenMoneyAPIError(f"ZenMoney API request to {path} timed out") from None
        except httpx.HTTPError as exc:
            raise ZenMoneyAPIError(
                self._scrub(f"ZenMoney API request to {path} failed: {type(exc).__name__}")
            ) from None

        status = resp.status_code
        if 300 <= status < 400:
            raise ZenMoneyAPIError(
                f"ZenMoney API {path} answered with redirect HTTP {status} "
                "(redirects are not followed); check ZENMONEY_API_URL"
            )
        if status in (401, 403):
            raise ZenMoneyAPIError(
                f"ZenMoney API rejected the access token (HTTP {status}). "
                "The token is invalid or expired; get a new one at https://zerro.app/token"
            )
        if status >= 400:
            excerpt = self._scrub((resp.text or "")[:200].replace("\n", " "))
            raise ZenMoneyAPIError(
                f"ZenMoney API {path} returned HTTP {status}"
                + (f": {excerpt}" if excerpt else "")
            )
        try:
            body = resp.json()
        except ValueError:
            raise ZenMoneyAPIError(
                f"ZenMoney API {path} returned a non-JSON response"
            ) from None
        return body

    # -- cache -------------------------------------------------------------

    def items(self, entity: str) -> list[dict[str, Any]]:
        return list(self.data[entity].values())

    def get(self, entity: str, key: Any) -> dict[str, Any] | None:
        if key is None:
            return None
        return self.data[entity].get(str(key))

    def counts(self) -> dict[str, int]:
        return {e: len(self.data[e]) for e in ENTITIES}

    @property
    def user_id(self) -> int | None:
        users = self.items("user")
        return users[0].get("id") if users else None

    def apply_diff(self, resp: Mapping[str, Any]) -> None:
        """Merge a /v8/diff/ response into the in-memory cache."""
        if not isinstance(resp, Mapping):
            return
        ts = resp.get("serverTimestamp")
        if isinstance(ts, (int, float)):
            self.server_timestamp = int(ts)
        for entity in ENTITIES:
            for obj in resp.get(entity) or []:
                if not isinstance(obj, dict):
                    continue
                key = _entity_key(entity, obj)
                if key is not None:
                    self.data[entity][key] = obj
        for d in resp.get("deletion") or []:
            if not isinstance(d, dict):
                continue
            entity = d.get("object")
            if entity not in self.data:
                continue
            self._remove(entity, d.get("id"))

    def _remove(self, entity: str, ident: Any) -> None:
        if ident is None:
            return
        bucket = self.data[entity]
        if bucket.pop(str(ident), None) is not None:
            return
        if entity == "budget":
            # budgets have no id; the deletion id may be the composite key or
            # contain tag and date parts.
            sid = str(ident)
            for key, b in list(bucket.items()):
                if b.get("id") is not None and str(b["id"]) == sid:
                    bucket.pop(key, None)
                    continue
                tag, date = b.get("tag"), b.get("date")
                if tag is not None and date is not None and str(tag) in sid and str(date) in sid:
                    bucket.pop(key, None)

    # -- sync --------------------------------------------------------------

    def _fresh(self) -> bool:
        return (
            self._last_sync is not None
            and (self._monotonic() - self._last_sync) < self.sync_ttl
        )

    async def sync(self) -> dict[str, Any]:
        """Unconditional incremental sync."""
        async with self._lock:
            return await self._sync_locked()

    async def _sync_locked(self) -> dict[str, Any]:
        resp = await self._post(
            "/v8/diff/",
            {
                "currentClientTimestamp": int(self._clock()),
                "serverTimestamp": self.server_timestamp,
            },
        )
        self.apply_diff(resp)
        self._last_sync = self._monotonic()
        return resp

    async def ensure_synced(self, force_sync: bool = False) -> None:
        async with self._lock:
            if force_sync or not self._fresh():
                await self._sync_locked()

    # -- writes ------------------------------------------------------------

    async def push_transactions(self, transactions: list[Mapping[str, Any]]) -> dict[str, Any]:
        """Push create/update/delete of transactions via /v8/diff/.

        Undocumented fields are stripped. The local cache is updated with the
        pushed objects and the server's answer.
        """
        clean = [sanitize_transaction(t) for t in transactions]
        async with self._lock:
            if self._last_sync is None:
                await self._sync_locked()
            resp = await self._post(
                "/v8/diff/",
                {
                    "currentClientTimestamp": int(self._clock()),
                    "serverTimestamp": self.server_timestamp,
                    "transaction": clean,
                },
            )
            returned = {
                str(t.get("id"))
                for t in (resp.get("transaction") or [])
                if isinstance(t, dict)
            } if isinstance(resp, dict) else set()
            self.apply_diff(resp)
            for tx in clean:
                if str(tx.get("id")) not in returned:
                    self.data["transaction"][str(tx["id"])] = tx
            self._last_sync = self._monotonic()
            return resp

    async def suggest(self, payee: str) -> dict[str, Any]:
        resp = await self._post("/v8/suggest/", {"payee": payee})
        return resp if isinstance(resp, dict) else {}
