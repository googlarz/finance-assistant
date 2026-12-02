"""Review findings: transfer detection, upgrader account guard, wipe safety,
bank sync signs, venv bootstrap, encrypted profile delete."""
import json
import os
import site
import subprocess
import sys
from pathlib import Path

import pytest

import account_manager as am
import data_safety as ds
import recurring_engine as re_
import transaction_logger as tl
import venv_bootstrap
from finance_storage import get_finance_dir, get_transactions_path, save_json

ROOT = Path(__file__).resolve().parent.parent
PASS = "Correct-Horse-Battery-42"
GUARD = "FINANCE_SKILL_VENV_REEXEC"
crypto_required = pytest.mark.skipif(not ds._CRYPTO_AVAILABLE, reason="cryptography missing")


@pytest.fixture(autouse=True)
def clean_env(tmp_path, monkeypatch):
    (tmp_path / "home").mkdir()
    for name in ("FINANCE_PASSPHRASE", "FINANCE_PROFILE_PATH"):
        monkeypatch.delenv(name, raising=False)


# ── 1: own transfers ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "Umbuchung Tagesgeldkonto von Max Mustermann",
    "Übertrag auf Tagesgeldkonto für Oma Hilde",
    "Umbuchung auf Girokonto Vermieter Schmidt Miete Mai",
    "Transfer to Isa Yilmaz rent",
    "Transfer to current account J SMITH RENT",
    "Internal transfer fee",
    "Dauerauftrag aufs Tagesgeldkonto Oma Hilde",
    "Interner Übertrag Gebühr",
])
def test_payment_to_someone_is_not_own_transfer(text):
    assert tl.is_own_transfer(text) is False


@pytest.mark.parametrize("text", [
    "Umbuchung Tagesgeldkonto 1234567",
    "Übertrag auf Sparkonto ****4321",
    "Transfer to savings XXXX1234",
    "Transfer to checking account ...9876",
    "Internal transfer 000123",
    "Interner Übertrag auf Tagesgeld",
])
def test_digits_or_mask_after_account_still_transfer(text):
    assert tl.is_own_transfer(text) is True


# ── 2: upgraders and the account guard ───────────────────────────────────────

def _legacy_default_json(currency="GBP"):
    save_json(get_transactions_path("default", 2025), {"transactions": [
        {"id": "old", "date": "2025-03-01", "amount": -5.0, "type": "expense",
         "currency": currency, "account_id": "default"}]})


def _ids():
    return sorted(a["id"] for a in am.list_accounts())


def test_default_with_transactions_is_registered_on_write():
    _legacy_default_json()
    tl.add_transaction("2026-01-05", "expense", -1, "food", "x")
    assert _ids() == ["default"]
    assert am.get_account("default")["currency"] == "GBP"
    tl.add_transaction("2026-01-06", "expense", -1, "food", "y")
    assert _ids() == ["default"]


def test_default_in_sqlite_only_is_registered():
    from db import get_conn, init_db
    init_db()
    with get_conn() as conn:
        conn.execute("INSERT INTO transactions (id, account_id, date, amount, currency, created_at) "
                     "VALUES ('o', 'default', '2025-01-01', -1, 'EUR', 'x')")
    assert am.check_import_account("default", dry_run=False) is None
    assert _ids() == ["default"]


def test_default_without_transactions_is_never_registered():
    save_json(get_transactions_path("default", 2025), {"transactions": []})
    save_json(get_transactions_path("default_2", 2025), {"transactions": [{"id": "n"}]})
    with pytest.raises(am.UnknownAccountError):
        tl.add_transaction("2026-01-05", "expense", -1, "food", "x")
    with pytest.raises(am.UnknownAccountError):
        am.resolve_account_id(None)
    assert _ids() == []


def test_other_unknown_account_is_never_registered():
    save_json(get_transactions_path("giro", 2025), {"transactions": [{"id": "n"}]})
    with pytest.raises(am.UnknownAccountError):
        tl.add_transaction("2026-01-05", "expense", -1, "food", "x", account_id="giro")
    assert _ids() == []


def test_dry_run_accepts_legacy_default_without_writing():
    _legacy_default_json()
    assert am.check_import_account("default", dry_run=True) is None
    assert am.resolve_account_id(None, register=False) == "default"
    assert _ids() == []
    assert am.resolve_account_id(None) == "default"
    assert _ids() == ["default"]


def test_recurring_without_any_account_fails_and_saves_nothing():
    with pytest.raises(am.UnknownAccountError):
        re_.add_recurring("Rent", -900.0, "housing")
    assert re_.get_recurrings() == []


def test_recurring_unknown_account_rejected():
    am.add_account({"id": "giro", "name": "Giro", "type": "checking"})
    with pytest.raises(am.UnknownAccountError):
        re_.add_recurring("Rent", -900.0, "housing", account_id="girro")
    assert re_.get_recurrings() == []


def test_recurring_defaults_to_only_account_then_registered_default():
    am.add_account({"id": "giro", "name": "Giro", "type": "checking"})
    assert re_.add_recurring("Rent", -900.0, "housing")["account_id"] == "giro"
    am.add_account({"id": "default", "name": "Main", "type": "checking"})
    assert re_.add_recurring("Gym", -30.0, "subscriptions")["account_id"] == "default"


def test_recurring_ambiguous_account_rejected():
    for account_id in ("a", "b"):
        am.add_account({"id": account_id, "name": account_id, "type": "checking"})
    with pytest.raises(am.UnknownAccountError):
        re_.add_recurring("Rent", -900.0, "housing")


# ── 4: wipe names the project and guards shared files ────────────────────────

def _shared_files(tmp_path):
    base = tmp_path / "home" / ".finance"
    (base / "inbox").mkdir(parents=True, exist_ok=True)
    files = [base / "inbox" / "bank.csv", base / "digest.log"]
    for f in files:
        f.write_text("x")
    return files


def _cli(args, tmp_path, passphrase=None):
    env = {**os.environ, "HOME": str(tmp_path / "home"), "FINANCE_PROJECT_DIR": str(tmp_path),
           "PYTHONUSERBASE": site.getuserbase()}
    env.pop("FINANCE_PASSPHRASE", None)
    if passphrase:
        env["FINANCE_PASSPHRASE"] = passphrase
    return subprocess.run(
        [sys.executable, str(ROOT / "skill.py"), *args], env=env, cwd=str(tmp_path), text=True,
        capture_output=True, stdin=subprocess.DEVNULL, start_new_session=True, timeout=60)


def _project_data():
    am.add_account({"id": "real", "name": "Giro", "type": "checking"})


def test_wipe_preview_and_result_name_project_and_shared(tmp_path):
    _project_data()
    inbox_file = _shared_files(tmp_path)[0]

    preview = ds.delete_all_data()
    assert preview["project_dir"] == str(tmp_path.resolve())
    assert preview["project_data_found"] is True
    assert str(inbox_file) in preview["shared_paths"]
    assert not any(str(get_finance_dir()) in p for p in preview["shared_paths"])
    assert "shared by all projects" in preview["warning"]

    result = ds.delete_all_data(confirm=True)
    assert result["action"] == "deleted"
    assert str(tmp_path.resolve()) in result["message"]
    assert "shared by all projects" in result["message"]


def test_cli_wipe_preview_labels_shared_paths(tmp_path):
    _project_data()
    inbox_file = _shared_files(tmp_path)[0]
    proc = _cli(["--wipe-all"], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert f"Project directory: {tmp_path.resolve()}" in proc.stdout
    line = next(l for l in proc.stdout.splitlines() if str(inbox_file) in l)
    assert "shared by all projects" in line
    line = next(l for l in proc.stdout.splitlines() if "accounts.json" in l)
    assert "shared by all projects" not in line


def test_wipe_without_project_data_is_refused(tmp_path):
    files = _shared_files(tmp_path)
    result = ds.delete_all_data(confirm=True)
    assert result["action"] == "refused"
    assert str(tmp_path.resolve()) in result["message"]
    assert all(f.exists() for f in files)


def test_wipe_shared_only_never_claims_all_data_deleted(tmp_path):
    files = _shared_files(tmp_path)
    result = ds.delete_all_data(confirm=True, shared_only=True)
    assert result["action"] == "deleted"
    assert not any(f.exists() for f in files)
    assert "All financial data" not in result["message"]
    assert "no project data was deleted" in result["message"].lower()


def test_cli_wipe_without_project_data_needs_extra_flag(tmp_path):
    files = _shared_files(tmp_path)

    preview = _cli(["--wipe-all"], tmp_path)
    assert preview.returncode == 0 and "--shared-only" in preview.stdout

    refused = _cli(["--wipe-all", "--confirm"], tmp_path)
    assert refused.returncode == 1
    assert "--shared-only" in refused.stderr
    assert all(f.exists() for f in files)
    assert not get_finance_dir().exists()

    done = _cli(["--wipe-all", "--confirm", "--shared-only"], tmp_path)
    assert done.returncode == 0, done.stderr
    assert not any(f.exists() for f in files)
    assert "All financial data" not in done.stdout


def test_shared_only_flag_does_not_delete_project_data(tmp_path):
    _project_data()
    files = _shared_files(tmp_path)
    result = ds.delete_all_data(confirm=True, shared_only=True)
    assert result["action"] == "refused"
    assert get_finance_dir().exists() and all(f.exists() for f in files)


# ── 6: verify the backup before wiping ───────────────────────────────────────

def _wipe_with_backup(tmp_path):
    return ds.cli_wipe(["--wipe-all", "--confirm", "--backup-first",
                        "--to", str(tmp_path / "b.enc")])


@crypto_required
@pytest.mark.parametrize("damage", ["corrupt", "missing_file"])
def test_bad_backup_stops_the_wipe(tmp_path, monkeypatch, capsys, damage):
    import backup
    _project_data()
    monkeypatch.setenv("FINANCE_PASSPHRASE", PASS)
    real = backup.create_backup

    def bad(**kwargs):
        if damage == "corrupt":
            result = real(**kwargs)
            Path(result["path"]).write_bytes(Path(result["path"]).read_bytes()[:40])
        else:  # a readable archive that lacks the data
            other = tmp_path / "other" / ".finance"
            other.mkdir(parents=True)
            (other / "x.json").write_text("{}")
            result = real(source_dir=other, **kwargs)
        return result

    monkeypatch.setattr(backup, "create_backup", bad)
    assert _wipe_with_backup(tmp_path) == 1
    assert "Nothing was deleted" in capsys.readouterr().err
    assert (get_finance_dir() / "accounts" / "accounts.json").exists()


@crypto_required
def test_good_backup_reports_env_passphrase_not_value(tmp_path, monkeypatch, capsys):
    _project_data()
    monkeypatch.setenv("FINANCE_PASSPHRASE", PASS)
    assert _wipe_with_backup(tmp_path) == 0
    out = capsys.readouterr()
    assert "FINANCE_PASSPHRASE" in out.out
    assert "verified" in out.out
    assert PASS not in out.out + out.err
    assert not get_finance_dir().exists()


# ── 7: --wipe-demo reports removed snapshots with real accounts ──────────────

def _demo_with_real_history():
    from demo_data import seed_demo_data
    from net_worth_engine import backfill_net_worth_history, take_snapshot
    seed_demo_data()
    am.add_account({"id": "real", "name": "Giro", "type": "checking", "current_balance": 100.0})
    take_snapshot()
    backfill_net_worth_history(months=2)


def test_wipe_demo_counts_removed_mixed_snapshots():
    from demo_data import wipe_demo_data
    _demo_with_real_history()
    assert wipe_demo_data()["mixed_snapshots_removed"] == 2


def test_cli_wipe_demo_says_real_account_snapshots_were_removed(tmp_path):
    _demo_with_real_history()
    proc = _cli(["--wipe-demo"], tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert "2 of the removed snapshot(s) also included your real accounts" in proc.stdout


def test_cli_wipe_demo_silent_when_no_real_accounts(tmp_path):
    from demo_data import seed_demo_data
    from net_worth_engine import take_snapshot
    seed_demo_data()
    take_snapshot()
    proc = _cli(["--wipe-demo"], tmp_path)
    assert "real accounts were removed" not in proc.stdout
    assert "also included your real accounts" not in proc.stdout


# ── 5: bank sync keeps the sign of transfers ─────────────────────────────────

def test_bank_sync_keeps_signed_amount_for_transfers(monkeypatch):
    import bank_sync
    am.add_account({"id": "giro", "name": "Giro", "type": "checking"})
    rows = [{"transaction_id": i, "date": "2026-03-01", "amount": amount, "description": text}
            for i, amount, text in (("1", -500.0, "Umbuchung Tagesgeld"),
                                    ("2", 500.0, "Übertrag vom Girokonto"),
                                    ("3", -20.0, "REWE"))]
    monkeypatch.setattr(bank_sync, "get_account_transactions", lambda *a, **k: rows)
    bank_sync.sync_account("gc", "giro")
    got = {t["description"]: (t["type"], t["amount"])
           for t in tl.get_transactions("giro", 2026)}
    assert got["Umbuchung Tagesgeld"] == ("transfer", -500.0)
    assert got["Übertrag vom Girokonto"] == ("transfer", 500.0)
    assert got["REWE"] == ("expense", 20.0)  # unchanged behaviour


# ── 8: venv bootstrap and installer ──────────────────────────────────────────

def _fake_venv(root: Path, cfg=True):
    python = root / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("")
    python.chmod(0o755)
    if cfg:
        (root / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\n")
    return python


def test_bootstrap_requires_pyvenv_cfg(monkeypatch, tmp_path):
    monkeypatch.setenv(GUARD, "")
    calls = []
    monkeypatch.setattr("os.execv", lambda path, argv: calls.append(path))
    _fake_venv(tmp_path, cfg=False)
    venv_bootstrap.use_skill_venv(str(tmp_path))
    assert calls == []


def test_bootstrap_never_reexecs_twice(monkeypatch, tmp_path):
    monkeypatch.setenv(GUARD, "")
    calls = []
    monkeypatch.setattr("os.execv", lambda path, argv: calls.append(path))
    python = _fake_venv(tmp_path)
    venv_bootstrap.use_skill_venv(str(tmp_path))
    venv_bootstrap.use_skill_venv(str(tmp_path))  # sys.prefix still not the venv
    assert calls == [str(python)]


def _run_install(tmp_path, existing_venv):
    dest = tmp_path / "dest"
    (dest / ".git").mkdir(parents=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    # fake venv python: has pip, but "pip install" fails
    vpy = '#!/bin/sh\n[ "$3" = install ] && exit 1\nexit 0\n'
    (tmp_path / "vpy").write_text(vpy)
    scripts = {
        "git": "#!/bin/sh\nexit 0\n",
        "fakepy": ('#!/bin/sh\nif [ "$2" = venv ]; then mkdir -p "$4/bin"; '
                   f'cp "{tmp_path}/vpy" "$4/bin/python"; chmod +x "$4/bin/python"; fi\nexit 0\n'),
    }
    for name, body in scripts.items():
        (bin_dir / name).write_text(body)
        (bin_dir / name).chmod(0o755)
    if existing_venv:
        python = dest / ".venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        python.write_text(vpy)
        python.chmod(0o755)
    env = {**os.environ, "HOME": str(tmp_path / "home"), "FINANCE_ASSISTANT_DIR": str(dest),
           "PYTHON": str(bin_dir / "fakepy"), "PATH": f"{bin_dir}:{os.environ['PATH']}"}
    proc = subprocess.run(["bash", str(ROOT / "install.sh")], env=env, capture_output=True,
                          text=True, timeout=60)
    return proc, dest / ".venv"


def test_install_removes_venv_it_created_when_pip_fails(tmp_path):
    proc, venv = _run_install(tmp_path, existing_venv=False)
    assert proc.returncode != 0
    assert not venv.exists()


def test_install_keeps_existing_venv_when_pip_fails(tmp_path):
    proc, venv = _run_install(tmp_path, existing_venv=True)
    assert proc.returncode != 0
    assert venv.exists()


# ── 10: delete_profile on encrypted data ─────────────────────────────────────

def test_delete_profile_encrypted_says_decrypt_first():
    from finance_storage import get_profile_path
    from profile_manager import delete_profile
    path = get_profile_path()
    path.write_text(json.dumps({"_encrypted": "fernet", "salt": "x", "data": "y"}))
    with pytest.raises(RuntimeError, match="decrypt it first"):  # DataEncryptedError
        delete_profile()
    assert path.exists()
