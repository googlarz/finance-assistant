"""Install trust: own venv, and doctor reports real problems as errors."""
import importlib
from pathlib import Path

import doctor
import venv_bootstrap

ROOT = Path(__file__).parent.parent


def test_doctor_fails_when_cryptography_missing(monkeypatch):
    real = importlib.import_module

    def fake(name, *args, **kwargs):
        if name == "cryptography":
            raise ImportError(name)
        return real(name, *args, **kwargs)

    monkeypatch.setattr(importlib, "import_module", fake)
    check = doctor._check_requirements()
    assert check["status"] == "fail"
    assert "cryptography" in check["message"]


def test_doctor_fails_when_locales_empty(monkeypatch, tmp_path):
    (tmp_path / "locales").mkdir()
    monkeypatch.setattr(doctor, "__file__", str(tmp_path / "scripts" / "doctor.py"))
    assert doctor._check_locales_submodule()["status"] == "fail"


def test_install_sh_installs_into_own_venv():
    script = (ROOT / "install.sh").read_text()
    assert "-m venv" in script
    assert '"$VPY" -m pip install' in script
    assert '"$PY" -m pip' not in script


def test_bootstrap_reexecs_into_venv(monkeypatch, tmp_path):
    monkeypatch.setenv("FINANCE_SKILL_VENV_REEXEC", "")  # restores the env after the test
    python = tmp_path / ".venv" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("")
    python.chmod(0o755)
    (tmp_path / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\n")
    calls = []
    monkeypatch.setattr("os.execv", lambda path, argv: calls.append(path))
    venv_bootstrap.use_skill_venv(str(tmp_path))
    assert calls == [str(python)]
    monkeypatch.setattr("sys.prefix", str(tmp_path / ".venv"))
    venv_bootstrap.use_skill_venv(str(tmp_path))
    assert len(calls) == 1


def test_bootstrap_noop_without_venv(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr("os.execv", lambda path, argv: calls.append(path))
    venv_bootstrap.use_skill_venv(str(tmp_path))
    assert calls == []


def test_fire_label_states_horizon_and_median_year():
    import monte_carlo
    result = monte_carlo.simulate(
        "fire", {"current_savings": 180000, "monthly_contribution": 1500,
                 "annual_expenses": 36000}, n_simulations=200)
    description = result["probability"]["description"]
    assert "within the 50-year horizon" in description
    assert "median year" in description
    assert "FIRE by" not in description
