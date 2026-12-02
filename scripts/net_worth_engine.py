"""
Finance Assistant Net Worth Engine.

Calculate, snapshot, and track net worth over time.
"""

from __future__ import annotations

import os
from datetime import date, datetime
from typing import Optional

try:
    from finance_storage import (
        get_net_worth_snapshot_path, ensure_subdir,
        load_json, save_json,
    )
    from account_manager import get_accounts, get_total_balance
    from investment_tracker import get_portfolio
    from debt_optimizer import get_debts
    from currency import format_money
except ImportError:
    import sys
    sys.path.insert(0, os.path.dirname(__file__))
    from finance_storage import get_net_worth_snapshot_path, ensure_subdir, load_json, save_json
    from account_manager import get_accounts, get_total_balance
    from investment_tracker import get_portfolio
    from debt_optimizer import get_debts
    from currency import format_money


def calculate_net_worth() -> dict:
    """Calculate current net worth from all sources."""
    # Bank accounts
    accounts = get_accounts()

    try:
        from profile_manager import get_profile
        _profile = get_profile() or {}
        _primary_currency = _profile.get("meta", {}).get("primary_currency", "EUR")
    except Exception:
        _primary_currency = "EUR"

    try:
        from currency import convert
        _convert = True
    except Exception:
        _convert = False

    _warned_pairs: set = set()

    def _to_primary(amount: float, cur: str) -> float:
        """Convert to primary currency; warn (once per pair) and use raw on failure."""
        if not _convert or cur == _primary_currency:
            return amount
        try:
            converted_amount, _confidence = convert(amount, cur, _primary_currency)
            return converted_amount
        except Exception as exc:
            if (cur, _primary_currency) not in _warned_pairs:
                _warned_pairs.add((cur, _primary_currency))
                import sys
                print(f"Warning: {cur}→{_primary_currency} conversion failed, "
                      f"net worth mixes currencies: {exc}", file=sys.stderr)
            return amount

    cash_assets = 0.0
    for a in accounts:
        if a.get("is_asset", True) and a.get("include_in_net_worth", True):
            bal = float(a.get("current_balance", 0))
            cash_assets += _to_primary(bal, a.get("currency", _primary_currency))

    cash_liabilities = 0.0
    for a in accounts:
        if not a.get("is_asset", True) and a.get("include_in_net_worth", True):
            bal = abs(float(a.get("current_balance", 0)))
            cash_liabilities += _to_primary(bal, a.get("currency", _primary_currency))

    # Investments
    portfolio = get_portfolio()
    investment_value = 0.0
    for h in portfolio.get("holdings", []):
        val = float(h.get("current_value", 0))
        investment_value += _to_primary(val, h.get("currency", _primary_currency))

    # Debts
    debts = get_debts()
    debt_total = sum(
        _to_primary(float(d.get("balance", 0)), d.get("currency", _primary_currency))
        for d in debts
    )

    total_assets = cash_assets + investment_value
    total_liabilities = cash_liabilities + debt_total
    net_worth = total_assets - total_liabilities

    return {
        "date": date.today().isoformat(),
        "currency": _primary_currency,
        "net_worth": round(net_worth, 2),
        "total_assets": round(total_assets, 2),
        "total_liabilities": round(total_liabilities, 2),
        "breakdown": {
            "cash_and_savings": round(cash_assets, 2),
            "investments": round(investment_value, 2),
            "credit_card_balance": round(cash_liabilities, 2),
            "loans_and_debt": round(debt_total, 2),
        },
        "account_count": len(accounts),
        "holding_count": len(portfolio.get("holdings", [])),
        "debt_count": len(debts),
    }


def take_snapshot() -> dict:
    """Take a point-in-time net worth snapshot and persist it."""
    nw = calculate_net_worth()
    today = date.today().isoformat()
    from demo_data import demo_share
    share = demo_share(get_accounts(), get_portfolio().get("holdings", []), get_debts())
    if share:
        nw["demo_data"] = share  # lets --wipe-demo find it
    save_json(get_net_worth_snapshot_path(today), nw)

    # Snapshots used to be written to SQLite only once, by the first-boot
    # migration — every snapshot taken after that point was invisible to
    # timeline_engine, which reads the "net_worth" snapshot type SQLite-only.
    try:
        from db import get_conn, is_initialized
        if is_initialized():
            import json as _json
            with get_conn() as conn:
                # Delete+insert, not plain INSERT — matches the JSON path's
                # overwrite-per-day semantics (no UNIQUE(type, date) constraint
                # exists on this table, so a same-day retake would otherwise
                # accumulate duplicate rows).
                conn.execute(
                    "DELETE FROM snapshots WHERE type = ? AND date = ?", ("net_worth", today)
                )
                conn.execute(
                    "INSERT INTO snapshots (type, date, data) VALUES (?, ?, ?)",
                    ("net_worth", today, _json.dumps(nw)),
                )
    except Exception:
        pass  # SQLite mirror is best-effort; JSON write above already succeeded

    return nw


def backfill_net_worth_history(months: int = 12) -> dict:
    """Derive historical net-worth snapshots from account transaction
    history, for a user importing years of data who otherwise gets
    trend='no_history' until months of forward snapshots accumulate.

    Cash-accounts only (not holdings/debts — those have no dated history
    to walk backward through in the same way). Each derived point is
    clearly marked source='derived' so it's distinguishable from a real
    take_snapshot() reading. Never overwrites an existing snapshot date,
    real or derived.

    Balance-as-of a past date = current_balance - sum(every transaction
    on that account dated AFTER that checkpoint) — walking the running
    balance backward through time.
    """
    from account_manager import get_accounts
    from transaction_logger import get_transactions
    import calendar as _calendar

    try:
        from profile_manager import get_profile
        primary_currency = (get_profile() or {}).get("meta", {}).get("primary_currency", "EUR")
    except Exception:
        primary_currency = "EUR"

    accounts = [a for a in get_accounts() if a.get("include_in_net_worth", True)]
    if not accounts:
        return {"created": 0, "skipped": 0, "note": "No accounts to derive history from."}

    # Month-end checkpoints, oldest first, excluding the current month
    # (take_snapshot() owns today; this only fills in the past).
    today = date.today()
    checkpoints = []
    y, m = today.year, today.month
    for _ in range(months):
        m -= 1
        if m == 0:
            m, y = 12, y - 1
        last_day = _calendar.monthrange(y, m)[1]
        checkpoints.append(date(y, m, last_day))
    checkpoints.reverse()

    # Pull every transaction per account once, across the years the
    # checkpoints span (plus the current year, since "after checkpoint"
    # includes transactions up to today).
    years_needed = {c.year for c in checkpoints} | {today.year}
    txns_by_account: dict[str, list[dict]] = {}
    for acc in accounts:
        rows: list[dict] = []
        for yr in years_needed:
            rows.extend(get_transactions(account_id=acc["id"], year=yr))
        txns_by_account[acc["id"]] = rows

    from demo_data import demo_share
    share = demo_share(accounts)
    created, skipped = 0, 0
    for checkpoint in checkpoints:
        date_str = checkpoint.isoformat()
        if get_net_worth_snapshot_path(date_str).exists():
            skipped += 1
            continue

        cash_assets = 0.0
        cash_liabilities = 0.0
        for acc in accounts:
            current_balance = float(acc.get("current_balance") or 0.0)
            after_checkpoint = sum(
                float(t.get("amount", 0))
                for t in txns_by_account[acc["id"]]
                if t.get("date", "") > date_str
            )
            balance_then = current_balance - after_checkpoint
            acc_currency = acc.get("currency", primary_currency)
            if acc_currency == primary_currency:
                converted = balance_then
            else:
                try:
                    from currency import convert
                    converted, _confidence = convert(balance_then, acc_currency, primary_currency)
                except Exception:
                    converted = balance_then
            if acc.get("is_asset", True):
                cash_assets += converted
            else:
                cash_liabilities += abs(converted)

        net_worth = round(cash_assets - cash_liabilities, 2)
        snapshot = {
            "date": date_str,
            "currency": primary_currency,
            "net_worth": net_worth,
            "total_assets": round(cash_assets, 2),
            "total_liabilities": round(cash_liabilities, 2),
            "breakdown": {
                "cash_and_savings": round(cash_assets, 2),
                "investments": 0.0,
                "credit_card_balance": round(cash_liabilities, 2),
                "loans_and_debt": 0.0,
            },
            "account_count": len(accounts),
            "holding_count": 0,
            "debt_count": 0,
            "source": "derived",
            "note": "Derived from account transaction history — cash accounts only, "
                    "does not include investments or debts at that point in time.",
        }
        if share:
            snapshot["demo_data"] = share
        save_json(get_net_worth_snapshot_path(date_str), snapshot)
        created += 1

    return {"created": created, "skipped": skipped, "months_requested": months}


def get_snapshots(start_date: Optional[str] = None, end_date: Optional[str] = None) -> list[dict]:
    """Retrieve net worth snapshots within a date range."""
    snapshot_dir = ensure_subdir("net_worth", "snapshots")
    snapshots = []

    for f in sorted(snapshot_dir.iterdir()):
        if not f.name.endswith(".json"):
            continue
        date_str = f.stem
        if start_date and date_str < start_date:
            continue
        if end_date and date_str > end_date:
            continue
        data = load_json(f)
        if data:
            snapshots.append(data)

    return snapshots


def calculate_net_worth_trend(months: int = 12) -> dict:
    """Calculate net worth trend from historical snapshots."""
    snapshots = get_snapshots()
    if not snapshots:
        current = calculate_net_worth()
        return {
            "current": current,
            "trend": "no_history",
            "snapshots": [],
            "suggestion": "Take regular snapshots to track your net worth over time.",
        }

    current = snapshots[-1] if snapshots else calculate_net_worth()

    # Calculate change
    if len(snapshots) >= 2:
        oldest = snapshots[0]
        change = current["net_worth"] - oldest["net_worth"]
        pct_change = (change / abs(oldest["net_worth"]) * 100) if oldest["net_worth"] != 0 else 0
        trend = "growing" if change > 0 else "declining" if change < 0 else "flat"
    else:
        change = 0
        pct_change = 0
        trend = "insufficient_data"

    return {
        "current": current,
        "trend": trend,
        "change": round(change, 2),
        "change_pct": round(pct_change, 1),
        "snapshot_count": len(snapshots),
        "first_snapshot_date": snapshots[0].get("date") if snapshots else None,
        "latest_snapshot_date": snapshots[-1].get("date") if snapshots else None,
    }


def format_net_worth_display() -> str:
    nw = calculate_net_worth()
    bd = nw["breakdown"]
    cur = nw["currency"]

    lines = [
        "═══ Your Net Worth ═══\n",
        f"  Net Worth: {format_money(nw['net_worth'], cur)}\n",
        "  Assets:",
        f"    Cash & Savings:  {format_money(bd['cash_and_savings'], cur)}",
        f"    Investments:     {format_money(bd['investments'], cur)}",
        f"    Total Assets:    {format_money(nw['total_assets'], cur)}\n",
        "  Liabilities:",
        f"    Credit Cards:    {format_money(bd['credit_card_balance'], cur)}",
        f"    Loans & Debt:    {format_money(bd['loans_and_debt'], cur)}",
        f"    Total Liab.:     {format_money(nw['total_liabilities'], cur)}\n",
        f"  ══════════════════════",
        f"  NET WORTH:         {format_money(nw['net_worth'], cur)}",
    ]

    # Add trend if available
    trend = calculate_net_worth_trend()
    if trend["trend"] not in ("no_history", "insufficient_data"):
        sign = "+" if trend["change"] >= 0 else ""
        lines.append(f"\n  Trend: {sign}{format_money(trend['change'], cur)} ({sign}{trend['change_pct']}%)")
        lines.append(f"  Since: {trend['first_snapshot_date']}")

    return "\n".join(lines)
