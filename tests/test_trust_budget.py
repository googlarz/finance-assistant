"""Budget trust: saved settings round-trip, actuals always follow the ledger."""

from datetime import date

import pytest

import account_manager
import budget_engine as be
import transaction_logger as tl

Y, M = date.today().year, date.today().month
DAY = f"{Y}-{M:02d}-01"


@pytest.fixture(params=["json", "sqlite"])
def backend(request, isolated_finance_dir):
    if request.param == "sqlite":
        request.getfixturevalue("isolated_finance_dir_db")
    account_manager.add_account({"id": "giro", "name": "Giro", "type": "checking"})
    return request.param


def _spend(amount, category="food", **kwargs):
    return tl.add_transaction(DAY, "expense", -amount, category, "shop",
                              account_id="giro", **kwargs)["transaction_added"]


def _food_spent(month=M):
    return be.get_budget_variance(Y, month)["categories"]["food"]["actual"]


@pytest.mark.parametrize("method", ["50-30-20", "80-20", "zero-based"])
def test_saved_budget_reads_back_method_and_income(backend, method):
    saved = be.create_budget(Y, M, method=method, income_target=4000,
                             category_limits={"food": 300})
    loaded = be.get_budget(Y, M)
    assert loaded["method"] == method
    assert loaded["income_target"] == 4000
    assert loaded["category_limits"] == {"food": 300}
    assert loaded.get("method_breakdown") == saved.get("method_breakdown")


def test_recreated_budget_drops_removed_limits(backend):
    be.create_budget(Y, M, category_limits={"food": 300, "dining": 100})
    be.create_budget(Y, M, category_limits={"food": 250})
    assert be.get_budget(Y, M)["category_limits"] == {"food": 250}


def test_refresh_keeps_method_when_db_initialized_after_budget(isolated_finance_dir):
    be.create_budget(Y, M, method="50-30-20", income_target=4000)
    from db import init_db
    init_db()
    be.update_budget_actuals(Y, M)
    assert be.get_budget(Y, M)["method"] == "50-30-20"
    assert be.get_budget(Y, M)["category_limits"]["savings"] == 800


@pytest.mark.parametrize("month", [M, None])
def test_delete_transaction_lowers_actual(backend, month):
    be.create_budget(Y, month, category_limits={"food": 300})
    keep, drop = _spend(20), _spend(80)
    assert _food_spent(month) == 100
    assert tl.delete_transaction("giro", drop["id"])
    assert _food_spent(month) == 20
    assert tl.delete_transaction("giro", keep["id"])
    assert _food_spent(month) == 0
    assert be.get_budget_variance(Y, month)["total_actual"] == 0


def test_delete_import_clears_actual(backend):
    be.create_budget(Y, M, category_limits={"food": 300})
    _spend(80, import_ref="imp-1")
    be.refresh_budgets([DAY])
    assert _food_spent() == 80
    assert tl.delete_import("imp-1")["deleted_count"] == 1
    assert _food_spent() == 0


@pytest.mark.parametrize("refresh", [False, True])
def test_stored_variance_follows_deletion(backend, refresh):
    be.create_budget(Y, M, category_limits={"food": 300})
    txn = _spend(80)
    tl.delete_transaction("giro", txn["id"])
    if refresh:
        be.update_budget_actuals(Y, M)
    food = next(v for v in be.get_variance(f"{Y}-{M:02d}") if v["category"] == "food")
    assert food["actual"] == 0


@pytest.mark.parametrize("month", [M, None])
def test_new_budget_shows_earlier_spend(backend, month):
    _spend(45)
    created = be.create_budget(Y, month, category_limits={"food": 300})
    assert created["actuals"]["food"]["spent"] == 45
    assert be.get_budget(Y, month)["actuals"]["food"]["spent"] == 45
    assert _food_spent(month) == 45
    key = f"{Y}-{month:02d}" if month else str(Y)
    food = next(v for v in be.get_variance(key) if v["category"] == "food")
    assert food["actual"] == 45
