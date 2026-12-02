"""Trust-critical deletion and backup behaviour: profile-only delete, explicit
full wipe, backup/restore without a terminal, demo net worth snapshot cleanup."""
import os
import site
import subprocess
import sys
from pathlib import Path

import pytest

import audit_log
import data_safety as ds
from account_manager import add_account, list_accounts
from finance_storage import ensure_subdir, get_finance_dir, get_net_worth_snapshot_path, save_json
from net_worth_engine import backfill_net_worth_history, get_snapshots, take_snapshot
from profile_manager import delete_profile, get_profile, update_profile
from transaction_logger import add_transaction, get_transactions

SKILL = str(Path(__file__).resolve().parent.parent / "skill.py")
PASS = "Correct-Horse-Battery-42"
crypto_required = pytest.mark.skipif(not ds._CRYPTO_AVAILABLE, reason="cryptography missing")


@pytest.fixture(autouse=True)
def fake_home(tmp_path, monkeypatch):
    """The wipe touches HOME-anchored files; never let it see the real HOME."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("FINANCE_PASSPHRASE", raising=False)
    monkeypatch.delenv("FINANCE_PROFILE_PATH", raising=False)
    return home


def _seed_real_data():
    update_profile({"personal": {"name": "Sam"}, "meta": {"created": True}})
    add_account({"id": "real", "name": "Giro", "type": "checking", "current_balance": 100.0})
    add_transaction("2026-01-05", "expense", -10, "groceries", "Bakery", "real")
    originals = ensure_subdir("originals")
    (originals / "stmt.csv").write_text("date,amount\n")
    audit_log._AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(audit_log._AUDIT_PATH, "a") as f:
        f.write("{}\n")


def _tree(root: Path) -> set:
    return {str(p) for p in root.rglob("*") if p.is_file()}


# ── delete_profile ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("db", [False, True])
def test_delete_profile_removes_only_profile(db):
    if db:
        from db import init_db
        init_db()
    _seed_real_data()
    originals = get_finance_dir() / "originals" / "stmt.csv"

    assert delete_profile() is True

    assert get_profile() == {}
    assert [a["id"] for a in list_accounts()] == ["real"]
    assert len(get_transactions(account_id="real", year=2026)) == 1
    assert originals.exists()
    assert audit_log._AUDIT_PATH.exists()
    assert delete_profile() is False


def test_delete_profile_clears_sqlite_profile_rows():
    from db import get_conn, init_db
    init_db()
    update_profile({"personal": {"name": "Sam"}})
    with get_conn() as conn:
        conn.execute("INSERT INTO profile(key, value, updated_at) VALUES ('personal', '{}', 'x')")
    delete_profile()
    with get_conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM profile").fetchone()[0] == 0


def test_delete_profile_does_not_resurrect_legacy_profile(tmp_path):
    legacy = tmp_path / ".taxde"
    legacy.mkdir()
    (legacy / "taxde_profile.json").write_text('{"meta": {"locale": "de"}}')
    (legacy / "other.json").write_text("{}")
    assert delete_profile() is True
    assert get_profile() == {}
    assert (legacy / "other.json").exists()


# ── full wipe ────────────────────────────────────────────────────────────────

def _seed_home(home: Path) -> list:
    base = home / ".finance"
    (base / "inbox").mkdir(parents=True)
    files = [base / "inbox" / "bank.csv", base / "digest.log", base / "dashboard.html"]
    for f in files:
        f.write_text("x")
    (base / "keep-me.txt").write_text("x")
    return files


def test_wipe_preview_lists_everything_and_deletes_nothing(fake_home, tmp_path):
    _seed_real_data()
    home_files = _seed_home(fake_home)
    before = _tree(tmp_path)

    result = ds.delete_all_data()

    assert result["action"] == "preview"
    assert _tree(tmp_path) == before
    listed = set(result["paths"])
    expected = _tree(get_finance_dir()) | {str(f) for f in home_files} | {str(audit_log._AUDIT_PATH)}
    expected = {str(Path(p).resolve()) for p in expected}
    assert expected <= {str(Path(p).resolve()) for p in listed}
    assert not any("keep-me" in p for p in listed)


def test_wipe_confirmed_removes_listed_files_only(fake_home, tmp_path):
    _seed_real_data()
    _seed_home(fake_home)
    listed = ds.delete_all_data()["paths"]

    assert ds.delete_all_data(confirm=True)["action"] == "deleted"

    assert not any(Path(p).exists() for p in listed)
    assert not get_finance_dir().exists()
    assert (fake_home / ".finance" / "keep-me.txt").exists()


def _run(args, tmp_path, home, passphrase=None):
    env = {**os.environ, "HOME": str(home), "FINANCE_PROJECT_DIR": str(tmp_path),
           "PYTHONUSERBASE": site.getuserbase()}  # keep user-installed packages visible
    env.pop("FINANCE_PASSPHRASE", None)
    if passphrase:
        env["FINANCE_PASSPHRASE"] = passphrase
    # new session: no controlling terminal, so getpass cannot reach /dev/tty
    return subprocess.run(
        [sys.executable, SKILL, *args], env=env, cwd=str(tmp_path), text=True,
        capture_output=True, stdin=subprocess.DEVNULL, start_new_session=True, timeout=60,
    )


def test_cli_wipe_without_confirm_only_lists(fake_home, tmp_path):
    _seed_real_data()
    before = _tree(get_finance_dir())
    proc = _run(["--wipe-all"], tmp_path, fake_home)
    assert proc.returncode == 0, proc.stderr
    assert "stmt.csv" in proc.stdout
    assert "--backup-first" in proc.stdout
    assert "Nothing was deleted" in proc.stdout
    assert _tree(get_finance_dir()) == before


def test_cli_wipe_confirm_deletes(fake_home, tmp_path):
    _seed_real_data()
    proc = _run(["--wipe-all", "--confirm"], tmp_path, fake_home)
    assert proc.returncode == 0, proc.stderr
    assert not get_finance_dir().exists()


def test_cli_wipe_backup_failure_deletes_nothing(fake_home, tmp_path):
    _seed_real_data()
    proc = _run(["--wipe-all", "--confirm", "--backup-first", "--to", str(tmp_path / "b.enc")],
                tmp_path, fake_home)  # no passphrase, no terminal
    assert proc.returncode == 1
    assert "FINANCE_PASSPHRASE" in proc.stderr
    assert "Traceback" not in proc.stderr
    assert (get_finance_dir() / "originals" / "stmt.csv").exists()


@pytest.mark.parametrize("target", [".finance/b.enc", "home/.finance/inbox/b.enc"])
def test_cli_wipe_refuses_backup_inside_wiped_area(fake_home, tmp_path, target):
    _seed_real_data()
    _seed_home(fake_home)
    proc = _run(["--wipe-all", "--confirm", "--backup-first", "--to", str(tmp_path / target)],
                tmp_path, fake_home, passphrase=PASS)
    assert proc.returncode == 1
    assert get_finance_dir().exists()


@crypto_required
def test_cli_wipe_with_backup_then_restore_without_terminal(fake_home, tmp_path):
    _seed_real_data()
    target = tmp_path / "b.enc"
    proc = _run(["--wipe-all", "--confirm", "--backup-first", "--to", str(target)],
                tmp_path, fake_home, passphrase=PASS)
    assert proc.returncode == 0, proc.stderr
    assert target.exists() and not get_finance_dir().exists()
    assert PASS not in proc.stdout + proc.stderr

    restored = _run(["--backup-restore", str(target)], tmp_path, fake_home, passphrase=PASS)
    assert restored.returncode == 0, restored.stderr
    assert (get_finance_dir() / "originals" / "stmt.csv").exists()
    assert PASS not in restored.stdout + restored.stderr


# ── backup without a terminal ────────────────────────────────────────────────

@crypto_required
def test_cli_backup_uses_env_passphrase(fake_home, tmp_path):
    _seed_real_data()
    target = tmp_path / "b.enc"
    proc = _run(["--backup", "--to", str(target)], tmp_path, fake_home, passphrase=PASS)
    assert proc.returncode == 0, proc.stderr
    assert target.exists()
    assert PASS not in proc.stdout + proc.stderr


@pytest.mark.parametrize("command", ["--backup", "--backup-restore"])
def test_cli_backup_without_passphrase_or_terminal(fake_home, tmp_path, command):
    _seed_real_data()
    blob = tmp_path / "b.enc"
    if command == "--backup":
        args = ["--backup", "--to", str(blob)]
    else:
        blob.write_bytes(b"x" * 64)
        args = ["--backup-restore", str(blob)]
    proc = _run(args, tmp_path, fake_home)
    assert proc.returncode == 1
    assert "FINANCE_PASSPHRASE" in proc.stderr
    assert "Traceback" not in proc.stderr


def test_cli_backup_weak_env_passphrase_not_echoed(fake_home, tmp_path):
    _seed_real_data()
    proc = _run(["--backup", "--to", str(tmp_path / "b.enc")], tmp_path, fake_home,
                passphrase="weakpw")
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    assert "weakpw" not in proc.stdout + proc.stderr
    assert not (tmp_path / "b.enc").exists()


def test_backup_without_cryptography_says_what_to_install(monkeypatch):
    import backup
    monkeypatch.setattr(ds, "_CRYPTO_AVAILABLE", False)
    monkeypatch.delattr(ds, "_derive_fernet_key", raising=False)
    with pytest.raises(RuntimeError, match="pip install cryptography"):
        backup._encrypt_bytes(b"x", PASS)


# ── demo net worth snapshots ─────────────────────────────────────────────────

@pytest.fixture(params=[False, True], ids=["json", "db"])
def store(request):
    if request.param:
        from db import init_db
        init_db()
    return request.param


def _db_snapshot_dates(store):
    if not store:
        return []
    from db import get_conn
    with get_conn() as conn:
        return [r[0] for r in conn.execute("SELECT date FROM snapshots WHERE type='net_worth'")]


def _old_real_snapshot():
    real = {"date": "2020-01-31", "net_worth": 5.0, "account_count": 1,
            "holding_count": 0, "debt_count": 0, "breakdown": {"cash_and_savings": 5.0}}
    save_json(get_net_worth_snapshot_path("2020-01-31"), real)


def test_wipe_demo_removes_demo_snapshots_only(store):
    from demo_data import seed_demo_data, wipe_demo_data
    _old_real_snapshot()
    seed_demo_data()
    take_snapshot()
    backfill_net_worth_history(months=3)

    result = wipe_demo_data()

    assert [s["date"] for s in get_snapshots()] == ["2020-01-31"]
    assert result["snapshots"] == 4
    assert _db_snapshot_dates(store) == []


def test_wipe_demo_removes_untagged_legacy_demo_snapshot(store):
    from demo_data import seed_demo_data, wipe_demo_data
    seed_demo_data()
    snap = take_snapshot()
    snap.pop("demo_data", None)
    save_json(get_net_worth_snapshot_path(snap["date"]), snap)
    _old_real_snapshot()

    wipe_demo_data()

    assert [s["date"] for s in get_snapshots()] == ["2020-01-31"]


def test_wipe_demo_keeps_snapshot_containing_real_data(store):
    from demo_data import seed_demo_data, wipe_demo_data
    seed_demo_data()
    add_account({"id": "real", "name": "Giro", "type": "checking", "current_balance": 100.0})
    take_snapshot()
    backfill_net_worth_history(months=2)  # derived + mixed: regenerable, so removed

    result = wipe_demo_data()

    remaining = get_snapshots()
    assert len(remaining) == 1 and remaining[0].get("source") != "derived"
    assert result["snapshots"] == 2
    assert result["mixed_snapshots_kept"] == 1


def test_real_snapshot_is_not_tagged_demo():
    add_account({"id": "real", "name": "Giro", "type": "checking", "current_balance": 100.0})
    assert "demo_data" not in take_snapshot()


def test_cli_wipe_demo_reports_snapshots(fake_home, tmp_path):
    from demo_data import seed_demo_data
    seed_demo_data()
    take_snapshot()
    proc = _run(["--wipe-demo"], tmp_path, fake_home)
    assert proc.returncode == 0, proc.stderr
    assert "1 net worth snapshot" in proc.stdout
    assert get_snapshots() == []
