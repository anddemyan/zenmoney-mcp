# zenmoney-mcp

An unofficial, community-built [Model Context Protocol](https://modelcontextprotocol.io) (MCP) server for [ZenMoney](https://zenmoney.app) (Дзен-мани). It talks to the official ZenMoney API v8 over stdio and lets an AI assistant read your finances and create, update or delete transactions.

## Why this server

- **Full credit card details.** `get_accounts` returns `credit_limit` plus the derived `available_balance` and `debt` for credit cards, along with interest rate, grace-period and repayment settings.
- **10 tools, read and write.** Besides the usual accounts, transactions, categories and budgets, it adds `sync_data` (force a fresh sync without waiting for the cache TTL) and `get_reminders` (planned payments and their scheduled occurrences).
- **Transfers update correctly.** `update_transaction` updates both sides of a transfer; `amount` sets both sides of a same-currency transfer, while `outcome`/`income` handle cross-currency transfers.
- **Safe writes.** Every transaction sent to the API is reduced to the documented ZenMoney transaction fields, because undocumented fields can make the API answer with HTTP 500.
- **No telemetry.** The server talks only to the ZenMoney API (by default `https://api.zenmoney.app`) and never logs or prints your token.

## Tools

| Tool | Access | Description |
| --- | --- | --- |
| `sync_data` | read | Force a fresh sync with the ZenMoney API; returns `server_timestamp` and entity counts. |
| `get_accounts` | read | List accounts with balance, `credit_limit`, `debt` / `available_balance` (credit cards), currency, bank, and deposit/loan parameters. Optional `include_archived`. |
| `get_transactions` | read | List transactions, newest first, filtered by `date_from` / `date_to`, `account_id`, `category_id`, `merchant_id`, `search` (payee/comment substring), `include_deleted`; paginated with `limit` (max 500) and `offset`. |
| `get_categories` | read | List categories with parent hierarchy and budget flags. |
| `get_budgets` | read | List budgets for all months or a single `month` (`YYYY-MM`). |
| `get_reminders` | read | List reminders and reminder markers (planned payments, not confirmed bank operations), filtered by state. |
| `suggest_category` | read | Ask ZenMoney which category/merchant fits a payee string. |
| `create_transaction` | write | Create an expense, income or transfer (including cross-currency transfers). |
| `update_transaction` | write | Update fields of an existing transaction, including both sides of a transfer. |
| `delete_transaction` | write | Soft-delete a transaction (`deleted = true`). |

Read tools are marked with `readOnlyHint`; `delete_transaction` is marked as destructive.

## Getting a token

1. Open <https://zerro.app/token> and sign in with your ZenMoney account.
2. Copy the access token.

> **Keep the token secret.** ZenMoney API tokens are not limited to read-only access: anyone who has your token can read and modify your financial data. Do not commit it, paste it into chats, or share it.

The token can be provided either as an environment variable or in a file:

- Environment variable `ZENMONEY_ACCESS_TOKEN` (or `ZENMONEY_TOKEN`).
- A file at `~/.config/zenmoney-mcp/token` containing only the token, e.g.:

  ```bash
  mkdir -p ~/.config/zenmoney-mcp
  nano ~/.config/zenmoney-mcp/token   # paste the token, save
  chmod 600 ~/.config/zenmoney-mcp/token
  ```

## Quick start

Requires [uv](https://docs.astral.sh/uv/) (`uvx` is included). `uvx` downloads and runs the server directly from GitHub; no manual installation is needed.

### Cursor

Create or edit `.cursor/mcp.json` (project) or `~/.cursor/mcp.json` (global).

Option A: token in an environment variable:

```json
{
  "mcpServers": {
    "zenmoney": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/anddemyan/zenmoney-mcp", "zenmoney-mcp"],
      "env": {
        "ZENMONEY_ACCESS_TOKEN": "YOUR_TOKEN"
      }
    }
  }
}
```

Option B: token in `~/.config/zenmoney-mcp/token` (no `env` block needed):

```json
{
  "mcpServers": {
    "zenmoney": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/anddemyan/zenmoney-mcp", "zenmoney-mcp"]
    }
  }
}
```

### Claude Desktop

Edit `claude_desktop_config.json`:

- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`

Option A: token in an environment variable:

```json
{
  "mcpServers": {
    "zenmoney": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/anddemyan/zenmoney-mcp", "zenmoney-mcp"],
      "env": {
        "ZENMONEY_ACCESS_TOKEN": "YOUR_TOKEN"
      }
    }
  }
}
```

Option B: token file. If the desktop app does not find the default file (for example because it runs with a different home directory), point `ZENMONEY_TOKEN_FILE` at it explicitly:

```json
{
  "mcpServers": {
    "zenmoney": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/anddemyan/zenmoney-mcp", "zenmoney-mcp"],
      "env": {
        "ZENMONEY_TOKEN_FILE": "/absolute/path/to/.config/zenmoney-mcp/token"
      }
    }
  }
}
```

On Windows, `~` means your user profile folder (for example `C:\Users\<you>\.config\zenmoney-mcp\token`). If `uvx` is not on the app's `PATH`, use its full path as `command`.

Restart the client after changing the configuration.

### From a local checkout

```bash
git clone https://github.com/anddemyan/zenmoney-mcp
cd zenmoney-mcp
uv run zenmoney-mcp          # or: python -m zenmoney_mcp
```

## Environment variables

| Variable | Default | Description |
| --- | --- | --- |
| `ZENMONEY_ACCESS_TOKEN` | – | ZenMoney access token. Highest priority. |
| `ZENMONEY_TOKEN` | – | Alias for `ZENMONEY_ACCESS_TOKEN`, used if it is not set. |
| `ZENMONEY_TOKEN_FILE` | `~/.config/zenmoney-mcp/token` | Path to a file containing the token; used if neither token variable is set. |
| `ZENMONEY_API_URL` | `https://api.zenmoney.app` | Base URL of the ZenMoney API. |
| `ZENMONEY_SYNC_TTL` | `60` | Seconds the in-memory cache is reused before the next incremental sync. `sync_data` always forces a sync. |

## Development

```bash
git clone https://github.com/anddemyan/zenmoney-mcp
cd zenmoney-mcp
uv run --extra dev pytest        # with uv
```

Or with a plain virtual environment:

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"
pytest
```

The tests use an in-process fake of the ZenMoney API and a local HTTP server; they never contact ZenMoney and need no token.

## Disclaimer

This is an **unofficial community MCP server**. It is not affiliated with, endorsed by or supported by ZenMoney. It uses the official ZenMoney API. Use it at your own risk, especially the write tools, which modify your real financial data.

## License

[MIT](LICENSE)
