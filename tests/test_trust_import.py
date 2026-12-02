"""Trust fixes: no writes into unregistered accounts, one import summary,
own transfers kept out of income/spending, whole-word category keywords."""

import json
import os
import time

import pytest

from account_manager import add_account
from transaction_logger import add_transaction, auto_categorize, get_transactions
from transaction_normalizer import normalize_transactions
from import_router import import_file

CSV = (
    "Date,Description,Amount\n"
    "2026-03-01,REWE Markt,-45.50\n"
    "2026-03-05,Gehalt Maerz,3000.00\n"
    "2026-03-20,Umbuchung Tagesgeld,-500.00\n"
)


@pytest.fixture
def csv_file(tmp_path):
    path = tmp_path / "statement.csv"
    path.write_text(CSV, encoding="utf-8")
    return str(path)


@pytest.fixture
def giro():
    return add_account({"id": "giro", "name": "Giro", "type": "checking"})


def _files(root):
    """Every data file that holds imported rows, originals or the import log."""
    base = root / ".finance"
    return sorted(
        str(p.relative_to(base)) for p in base.rglob("*")
        if p.is_file() and ("transactions" in p.parts or "originals" in p.parts
                            or "import" in p.name or p.name == "investments.json"
                            or "trade" in p.name)
    ) if base.exists() else []


def _assert_clear_error(message, *needles):
    assert "nothing was written" in message.lower()
    assert "add_account" in message
    for needle in needles:
        assert needle in message


# ── Task 1: unregistered accounts ────────────────────────────────────────────

def test_add_transaction_unknown_account_writes_nothing(isolated_finance_dir, giro):
    with pytest.raises(ValueError) as exc:
        add_transaction("2026-03-01", "expense", -5, "food", "x", "girro")
    _assert_clear_error(str(exc.value), "girro", "giro", "Giro")
    assert _files(isolated_finance_dir) == []


def test_add_transaction_no_accounts_says_so(isolated_finance_dir):
    with pytest.raises(ValueError) as exc:
        add_transaction("2026-03-01", "expense", -5, "food", "x")
    _assert_clear_error(str(exc.value), "No accounts are registered")
    assert _files(isolated_finance_dir) == []


def test_add_transaction_registered_account_works(giro):
    add_transaction("2026-03-01", "expense", -5, "food", "x", "giro")
    assert len(get_transactions("giro", 2026)) == 1


def test_account_named_default_is_legitimate():
    add_account({"name": "default"})
    add_transaction("2026-03-01", "expense", -5, "food", "x")
    assert len(get_transactions("default", 2026)) == 1


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("account_id", ["girro", "default", "all", "__preview__x"])
def test_import_unknown_account(isolated_finance_dir, giro, csv_file, dry_run, account_id):
    result = import_file(csv_file, account_id, dry_run=dry_run)
    _assert_clear_error(result["error"], account_id, "giro")
    assert _files(isolated_finance_dir) == []


def test_preview_sentinel_cannot_commit(isolated_finance_dir, csv_file):
    assert import_file(csv_file, "__preview__", dry_run=True)["to_import"] == 3
    assert "error" in import_file(csv_file, "__preview__", dry_run=False)
    assert _files(isolated_finance_dir) == []


@pytest.mark.parametrize("name,content", [
    ("x.mt940", ":20:A\n:25:1\n:60F:C260301EUR0,00\n:61:2603010301D5,00NMSCNONREF\n:86:x\n"),
    ("x.ofx", "OFXHEADER:100\n<OFX><STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20260301<TRNAMT>-5<NAME>x</STMTTRN></OFX>\n"),
    ("x.pdf", "%PDF-1.4\n"),
    ("x.png", "png"),
    ("x.bin", "???"),
    ("trades.csv", "Date,Symbol,Side,Quantity,Price\n2026-03-01,VWCE,buy,2,100\n"),
])
def test_every_importer_rejects_unknown_account(isolated_finance_dir, giro, tmp_path, name, content):
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    result = import_file(str(path), "girro", dry_run=False)
    _assert_clear_error(result["error"], "girro")
    assert _files(isolated_finance_dir) == []


def test_broker_and_llm_direct_calls_reject_unknown_account(isolated_finance_dir, giro, tmp_path):
    from broker_importer import import_broker_csv
    from llm_import import ingest_extracted
    path = tmp_path / "trades.csv"
    path.write_text("Date,Symbol,Side,Quantity,Price\n2026-03-01,VWCE,buy,2,100\n")
    assert "girro" in import_broker_csv(str(path), "girro", dry_run=False)["error"]
    rows = [{"date": "2026-03-01", "amount": -5, "description": "x"}]
    assert "girro" in ingest_extracted(rows, "girro", dry_run=False)["error"]
    assert _files(isolated_finance_dir) == []


def test_routed_import_with_unmapped_rows_and_unknown_fallback(isolated_finance_dir, giro, tmp_path):
    path = tmp_path / "monarch.csv"
    path.write_text(
        "Date,Merchant,Category,Account,Original Statement,Notes,Amount,Tags\n"
        "2026-03-01,REWE,Groceries,Giro,REWE,,-5.00,\n"
        "2026-03-02,Shop,Groceries,Other Bank,Shop,,-6.00,\n"
    )
    result = import_file(str(path), "default", dry_run=False, route_by_account=True)
    _assert_clear_error(result["error"], "default", "giro")
    assert result["unmapped_accounts"] == ["Other Bank"]
    assert _files(isolated_finance_dir) == []


def test_routed_import_fully_mapped_needs_no_fallback(giro, tmp_path):
    path = tmp_path / "monarch.csv"
    path.write_text(
        "Date,Merchant,Category,Account,Original Statement,Notes,Amount,Tags\n"
        "2026-03-01,REWE,Groceries,Giro,REWE,,-5.00,\n"
    )
    result = import_file(str(path), "default", dry_run=False, route_by_account=True)
    assert result["imported"] == 1
    assert result["summary"]["accounts"] == ["giro"]


def test_bank_sync_rejects_unknown_account(isolated_finance_dir, giro, monkeypatch):
    import bank_sync
    monkeypatch.setattr(bank_sync, "get_account_transactions", lambda *a, **k: pytest.fail("fetched"))
    result = bank_sync.sync_account("gc1", "girro")
    assert "girro" in result["error"]
    assert result["new_transactions"] == 0
    assert _files(isolated_finance_dir) == []


# ── Task 1: summary ──────────────────────────────────────────────────────────

def test_preview_summary(giro, csv_file):
    s = import_file(csv_file, "giro", dry_run=True)["summary"]
    assert s["accounts"] == ["giro"]
    assert s["rows"] == 3
    assert (s["date_from"], s["date_to"]) == ("2026-03-01", "2026-03-20")
    assert s["income"] == {"EUR": 3000.0}
    assert s["expenses"] == {"EUR": 45.5}
    assert s["transfers"] == 1
    for needle in ("Giro", "3 rows", "2026-03-01", "2026-03-20", "3000.00", "45.50", "1 transfer"):
        assert needle in s["text"]


def test_summary_after_reimport_is_empty(giro, csv_file):
    import_file(csv_file, "giro", dry_run=False)
    s = import_file(csv_file, "giro", dry_run=True)["summary"]
    assert s["rows"] == 0 and s["income"] == {} and s["date_from"] is None


def test_llm_preview_has_summary(giro):
    from llm_import import ingest_extracted
    rows = [{"date": "2026-03-01", "amount": -5, "description": "x"}]
    s = ingest_extracted(rows, "giro", dry_run=True)["summary"]
    assert s["rows"] == 1 and s["expenses"] == {"EUR": 5.0}


# ── Task 1: inbox ────────────────────────────────────────────────────────────

def _drop_in_inbox():
    from finance_storage import get_inbox_dir
    path = get_inbox_dir() / "statement.csv"
    path.write_text(CSV, encoding="utf-8")
    old = time.time() - 3600
    os.utime(path, (old, old))
    return path


def test_inbox_without_accounts_previews_but_writes_nothing(isolated_finance_dir, monkeypatch):
    import inbox_scanner
    monkeypatch.setattr(inbox_scanner, "_send_notification", lambda *a: None)
    _drop_in_inbox()
    entry = inbox_scanner.scan_inbox(commit=True)["new_files"][0]
    assert entry["status"] == "pending"
    assert entry["preview"]["transaction_count"] == 3
    assert entry["preview"]["date_range"] == "2026-03-01 to 2026-03-20"
    assert "No accounts" in entry["import_result"]["error"]
    assert not any(f.startswith(("accounts/transactions", "originals")) for f in _files(isolated_finance_dir))


def test_inbox_import_unknown_account_reports_failure(giro):
    import inbox_scanner
    result = inbox_scanner._do_import(_drop_in_inbox(), account_id="girro")
    assert result["success"] is False
    assert "girro" in result["error"]


# ── Task 1: MCP ──────────────────────────────────────────────────────────────

@pytest.fixture
def mcp_server():
    pytest.importorskip("mcp.server.mcpserver")
    import mcp_server
    return mcp_server


def test_mcp_add_transaction_unknown_account(mcp_server, isolated_finance_dir, giro):
    result = mcp_server.add_transaction("2026-03-01", -5, "x", account_id="girro")
    _assert_clear_error(result["error"], "girro", "giro")
    assert _files(isolated_finance_dir) == []


def test_mcp_omitted_account_uses_the_only_one(mcp_server, giro, csv_file):
    assert mcp_server.add_transaction("2026-03-01", -5, "x")["account_id"] == "giro"
    assert mcp_server.import_preview(csv_file)["account_id"] == "giro"


def test_mcp_omitted_account_is_ambiguous_with_two(mcp_server, giro, csv_file):
    add_account({"id": "spar", "name": "Spar", "type": "savings"})
    for result in (mcp_server.add_transaction("2026-03-01", -5, "x"),
                   mcp_server.import_preview(csv_file),
                   mcp_server.commit_import(csv_file, 3)):
        _assert_clear_error(result["error"], "giro", "spar")


def test_mcp_commit_unknown_account(mcp_server, isolated_finance_dir, giro, csv_file):
    result = mcp_server.commit_import(csv_file, 3, account_id="girro")
    _assert_clear_error(result["error"], "girro", "giro")
    assert _files(isolated_finance_dir) == []


def test_mcp_add_own_transfer(mcp_server, giro):
    txn = mcp_server.add_transaction("2026-03-01", -500, "Umbuchung Tagesgeld", account_id="giro")
    assert txn["type"] == "transfer"


# ── Task 2: own transfers ────────────────────────────────────────────────────

OWN_TRANSFERS = [
    "Umbuchung Tagesgeld",
    "Umbuchung auf Tagesgeldkonto",
    "Übertrag Sparkonto",
    "UEBERTRAG VOM GIROKONTO",
    "Eigenübertrag",
    "Dauerauftrag aufs Tagesgeld",
    "transfer to savings",
    "TRANSFER TO SAVINGS ACCOUNT",
    "Transfer from checking",
    "Online Transfer to SAV ...1234",
    "Internal transfer",
    "Transfer to my ISA",
]

NOT_OWN_TRANSFERS = [
    "Überweisung an Max Mustermann",
    "Übertrag an Oma",
    "Umbuchung Flug Lufthansa",
    "Transfer to John Smith",
    "Transfer to Anna's savings",
    "Wire transfer to Savings Bank of Walpole",
    "Bank transfer rent March",
    "Zinsen Tagesgeld",
    "Airport transfer",
]


@pytest.mark.parametrize("description", OWN_TRANSFERS)
def test_own_transfer_is_typed_transfer(description):
    row = normalize_transactions(
        [{"date": "2026-03-01", "amount": -100, "description": description}], "giro", "csv")[0]
    assert row["type"] == "transfer"


@pytest.mark.parametrize("description", NOT_OWN_TRANSFERS)
def test_other_payments_stay_flows(description):
    row = normalize_transactions(
        [{"date": "2026-03-01", "amount": -100, "description": description}], "giro", "csv")[0]
    assert row["type"] == "expense"


def test_parser_sign_type_is_overridden_for_own_transfer():
    row = normalize_transactions(
        [{"date": "2026-03-01", "amount": 100, "type": "income",
          "description": "Umbuchung Tagesgeld"}], "giro", "ofx")[0]
    assert row["type"] == "transfer"


def test_own_transfer_not_in_totals(giro, csv_file):
    from transaction_logger import get_totals
    import_file(csv_file, "giro", dry_run=False)
    totals = get_totals("giro", 2026)
    assert sum(v["expense"] for v in totals.values()) == 45.5
    assert sum(v["income"] for v in totals.values()) == 3000.0


# ── Task 2: categories ───────────────────────────────────────────────────────

# (description, amount, expected category, expected type)
TABLE = [
    ("Umbuchung Tagesgeld", -500, "other_expense", "transfer"),
    ("transfer to savings", -200, "other_expense", "transfer"),
    ("REWE SAGT DANKE 1234", -45, "food", "expense"),
    ("Kaltmiete März", -900, "housing", "expense"),
    ("Hausratversicherung Jahresbeitrag", -80, "insurance", "expense"),
    ("Buchhandlung Hugendubel", -25, "education", "expense"),
    ("Buchungsgebühr Konzertkasse", -3, "other_expense", "expense"),
    ("Kommunikation GmbH", -30, "other_expense", "expense"),
    ("DB Vertrieb Bahn Ticket", -60, "transport", "expense"),
    ("Gehalt April", 3200, "salary", "income"),
    ("TESCO STORES 2041", -33, "food", "expense"),
    ("SAINSBURY'S S/MKT", -21, "food", "expense"),
    ("TFL TRAVEL CH", -8, "transport", "expense"),
    ("LB HACKNEY COUNCIL TAX", -140, "taxes", "expense"),
    ("Monthly salary ACME", 4000, "salary", "income"),
    ("WHOLE FOODS MARKET", -70, "food", "expense"),
    ("SHELL OIL 5744", -40, "transport", "expense"),
    ("NETFLIX.COM", -16, "subscriptions", "expense"),
    ("Parent teacher community unit", -15, "other_expense", "expense"),
    ("Current account maintenance", -5, "other_expense", "expense"),
]


def test_table_has_twenty_rows():
    assert len(TABLE) == 20


@pytest.mark.parametrize("description,amount,category,ttype", TABLE)
def test_description_table(description, amount, category, ttype):
    row = normalize_transactions(
        [{"date": "2026-03-01", "amount": amount, "description": description}], "giro", "csv")[0]
    assert (row["category"], row["type"]) == (category, ttype)


@pytest.mark.parametrize("description,category", [
    ("Stromabschlag Vattenfall", "housing"),
    ("Zahnarzt Dr. Weber", "healthcare"),
    ("Fahrschule Meyer", "education"),
    ("Steuererstattung", "refund"),
    ("Guthabenzinsen", "investment"),
    ("PAYPAL *SPOTIFYDE", "subscriptions"),
    ("MCDONALDS 123", "dining"),
    ("Nettogehalt", "salary"),
    ("Schwarztee Laden", "other_expense"),
    ("Belohnung", "other_expense"),
])
def test_compounds_and_inner_matches(description, category):
    assert auto_categorize(description, -10)[0] == category


# ── Budget follow-ups ────────────────────────────────────────────────────────

def _budget_for_today(limit):
    from datetime import date
    from budget_engine import create_budget
    today = date.today()
    create_budget(today.year, today.month, category_limits={"food": limit})
    return today


def _stored_food(today):
    from finance_storage import get_finance_dir
    path = get_finance_dir() / "budgets" / f"{today.year}-{today.month:02d}.json"
    return json.loads(path.read_text())["actuals"].get("food", {}).get("spent", 0)


@pytest.mark.parametrize("how", ["transaction", "import"])
def test_delete_refreshes_stored_actuals(giro, how):
    from transaction_logger import delete_import, delete_transaction
    today = _budget_for_today(100)
    txn = add_transaction(today.isoformat(), "expense", -40, "food", "x", "giro",
                          import_ref="ref1")["transaction_added"]
    assert _stored_food(today) == 40
    if how == "transaction":
        assert delete_transaction("giro", txn["id"])
    else:
        assert delete_import("ref1")["deleted_count"] == 1
    assert _stored_food(today) == 0


@pytest.mark.parametrize("amount,alert", [(-150, True), (-50, False)])
def test_ambient_snapshot_over_budget(giro, amount, alert):
    from financial_monitor import get_ambient_snapshot
    today = _budget_for_today(100)
    add_transaction(today.isoformat(), "expense", amount, "food", "x", "giro")
    assert ("Over budget: food" in get_ambient_snapshot({})) is alert
