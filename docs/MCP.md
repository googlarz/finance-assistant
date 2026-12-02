# MCP Server

`scripts/mcp_server.py` exposes your local `.finance/`
data as MCP tools (read tools plus write tools), so a claude.ai desktop session (or any MCP client) can
see your numbers without a terminal — the structural gap the no-terminal
claude.ai/Cowork paths otherwise hit (no CSV import, no local database, no
bank sync at all).

## Read vs. write

Read tools never write. These tools write: `commit_import`, `add_account`, `add_transaction`, `assert_balance`, `set_category_rule`, `remove_category_rule`, `apply_category_rules` (preview unless `dry_run=False`), `set_transaction_category`, `onboard_step`.
`account_id` is optional for import and add-transaction when only one account exists, and accounts must exist
before any write. Imports follow a dry-run-first contract: `commit_import` refuses unless you pass the exact
`to_import` count that `import_preview` just reported, so an import can't
be committed blind. `import_preview` and `commit_import` only read files
inside the project directory (or `FINANCE_IMPORT_DIR`), never return raw
file contents, and preview never copies the file into `.finance/originals/`.

## Requirements

- Python 3.10+
- The MCP package in the skill's own virtualenv (created by `install.sh`):
  `~/.claude/skills/finance-assistant/.venv/bin/python -m pip install "mcp>=2.0.0"`

## Claude Desktop config

```json
{
  "mcpServers": {
    "finance-assistant": {
      "command": "/path/to/finance-assistant/.venv/bin/python",
      "args": ["/path/to/finance-assistant/scripts/mcp_server.py"],
      "env": {"FINANCE_PROJECT_DIR": "/path/to/your/project"}
    }
  }
}
```

## Tools

| Tool | Kind | Wraps |
|------|------|-------|
| `import_preview(file_path, account_id="default", currency="EUR")` | read | `import_router.import_file(..., dry_run=True)` |
| `get_totals(account_id="all", year=None, month=None)` | read | `transaction_logger.get_totals()` (all accounts, primary currency, by default) |
| `get_budget_variance(year, month=None)` | read | `budget_engine.get_budget_variance()` |
| `get_net_worth()` | read | `net_worth_engine.calculate_net_worth()` |
| `get_tax_summary(year=None)` | read | `tax_engine.get_tax_summary()` |
| `get_capital_gains(year, locale=None)` | read | `capital_gains.estimate_tax()` |
| `check_reconciliation()` | read | `reconciliation.check_all()` |
| `commit_import(file_path, expected_to_import, account_id, currency)` | write | `import_router.import_file(..., dry_run=False)` |
| `add_account(name, type, currency, current_balance)` | write | `account_manager.add_account()` |
| `add_transaction(date, amount, description, account_id, category, currency)` | write | `transaction_logger.add_transaction()` |
| `assert_balance(account_id, balance, on)` | write | `reconciliation.assert_balance()` |
| `onboard_step(step, answer, dry_run=false)` | write | `onboarding.parse_step_response()` + `complete_step()`; ambiguous numbers (`needs_confirmation`) are returned with a question and not saved; `dry_run` only returns the "I will save: … — OK?" line |

## Which `.finance/` directory

Same resolution every other entry point uses: `FINANCE_PROJECT_DIR` env
var, then `CLAUDE_PROJECT_DIR`, then the working directory the server
was launched from. Point your MCP client config's `cwd` (or
`env.FINANCE_PROJECT_DIR`) at the Claude Code project directory that
holds your real `.finance/` data — otherwise the server will look for
data wherever it happens to be launched from and may bootstrap a fresh,
empty store there.

## Running it

```bash
.venv/bin/python scripts/mcp_server.py
```

Runs over stdio, the standard MCP transport — configure your MCP client
(Claude Desktop, etc.) to launch this command directly.
