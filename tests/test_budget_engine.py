"""Tests for budget_engine.py."""
import pytest
from datetime import datetime

from budget_engine import (
    create_budget, get_budget, get_budget_variance,
    suggest_budget_from_history, format_budget_display,
    update_budget_actuals, update_actual, get_variance,
)
from transaction_logger import add_transaction


def test_create_budget(isolated_finance_dir):
    budget = create_budget(2026, 4, method="custom", income_target=3500,
                           category_limits={"housing": 1200, "food": 400, "transport": 200})
    assert budget["year"] == 2026
    assert budget["month"] == 4
    assert budget["category_limits"]["housing"] == 1200


def test_get_budget(isolated_finance_dir):
    create_budget(2026, 4, income_target=3500)
    budget = get_budget(2026, 4)
    assert budget is not None
    assert budget["income_target"] == 3500


def test_50_30_20_method(isolated_finance_dir):
    budget = create_budget(2026, 4, method="50-30-20", income_target=4000)
    assert budget["method_breakdown"]["needs"] == 2000.0
    assert budget["method_breakdown"]["wants"] == 1200.0
    assert budget["method_breakdown"]["savings"] == 800.0


def test_budget_variance(isolated_finance_dir):
    create_budget(2026, 4, category_limits={"food": 400, "transport": 200})
    add_transaction("2026-04-01", "expense", -350, "food", "Groceries")
    add_transaction("2026-04-01", "expense", -250, "transport", "BVG + fuel")

    from budget_engine import update_budget_actuals
    update_budget_actuals(2026, 4)
    variance = get_budget_variance(2026, 4)

    assert variance["categories"]["food"]["status"] in ("under", "warn")  # 87.5% → warn tier
    assert variance["categories"]["transport"]["status"] == "over"
    assert "transport" in variance["overspend_categories"]


def test_format_budget_display(isolated_finance_dir):
    budget = create_budget(2026, 4, income_target=3500, category_limits={"food": 400})
    display = format_budget_display(budget)
    assert "2026-04" in display
    assert "food" in display


def test_suggest_budget_from_history(isolated_finance_dir):
    today = datetime.now().strftime("%Y-%m")
    add_transaction(f"{today}-05", "expense", -300, "food", "Groceries")
    add_transaction(f"{today}-10", "income", 3000, "salary", "Paycheck")

    suggestion = suggest_budget_from_history(months_back=1)
    assert suggestion["suggested_limits"]["food"] == 300.0
    assert "salary" not in suggestion["suggested_limits"]


def test_suggest_budget_from_history_excludes_transfers(isolated_finance_dir):
    """Issue #7: a transfer/investment/debt_payment must not be suggested
    as a spending category limit just because its amount is negative."""
    today = datetime.now().strftime("%Y-%m")
    add_transaction(f"{today}-05", "expense", -300, "food", "Groceries")
    add_transaction(f"{today}-06", "transfer", -5000, "savings", "Move to savings")
    add_transaction(f"{today}-07", "investment", -1000, "investment", "Buy ETF")
    add_transaction(f"{today}-08", "debt_payment", -400, "debt_payment", "Loan principal")

    suggestion = suggest_budget_from_history(months_back=1)
    assert suggestion["suggested_limits"]["food"] == 300.0
    assert "savings" not in suggestion["suggested_limits"]
    assert "investment" not in suggestion["suggested_limits"]
    assert "debt_payment" not in suggestion["suggested_limits"]


# ── DB-present: update_actual() used to have zero callers ──────────────────

def test_update_budget_actuals_db_present_syncs_actual_amount(isolated_finance_dir_db):
    """Regression: budget_categories.actual_amount stayed 0 forever once the
    DB was active — update_actual() existed but nothing called it, so
    get_budget()'s SQLite branch (which reads actual_amount directly) always
    reported 0 spent, and overspend/'warn' statuses could never fire."""
    create_budget(2026, 4, category_limits={"food": 400, "transport": 200})
    add_transaction("2026-04-01", "expense", -350, "food", "Groceries")

    update_budget_actuals(2026, 4)

    variance = get_variance("2026-04")
    food = next(v for v in variance if v["category"] == "food")
    assert food["actual"] == 350.0  # not the pre-fix 0
    assert food["status"] == "warn"  # 350/400 = 87.5% > 85% threshold


def test_update_actual_upserts_unbudgeted_category(isolated_finance_dir_db):
    """A category with spending but no set limit has no pre-existing row —
    update_actual() must upsert, not silently no-op on a bare UPDATE."""
    create_budget(2026, 4, category_limits={"food": 400})
    assert update_actual("2026-04", "surprise_category", 75.0) is True

    variance = get_variance("2026-04")
    surprise = next(v for v in variance if v["category"] == "surprise_category")
    assert surprise["actual"] == 75.0
    assert surprise["status"] == "unbudgeted"


@pytest.fixture(autouse=True)
def _registered_accounts(isolated_finance_dir):
    """Writes are only allowed into registered accounts."""
    from account_manager import add_account
    for account_id in ['default']:
        add_account({"id": account_id, "name": account_id, "type": "checking"})
