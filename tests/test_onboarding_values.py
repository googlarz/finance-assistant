"""
Onboarding parsers must never store a wrong number silently: ages are not money,
thousands separators and rates are read correctly, monthly/annual markers are
honoured, and anything ambiguous comes back as needs_confirmation (nothing saved).
"""

import pytest

from onboarding import (
    complete_step,
    get_onboarding_state,
    get_step_value_preview,
    parse_step_response,
)


def _p(step, text, locale="de"):
    return parse_step_response(step, text, locale=locale)


# ── employment ────────────────────────────────────────────────────────────────

EMPLOYMENT_OK = [
    # text, employment_type, gross_annual, currency
    ("I'm 34 years old, employed, earning £52,000 a year", "employed", 52000, "GBP"),
    ("aged 29, employed, 48000 gbp per year", "employed", 48000, "GBP"),
    ("Ich bin 34 Jahre alt, angestellt, 60.000 € jährlich", "employed", 60000, "EUR"),
    ("angestellt, 4.500 € brutto monatlich", "employed", 54000, "EUR"),
    ("Employed, €5,000 per month", "employed", 60000, "EUR"),
    ("freelancer, 3k a month", "freelancer", 36000, None),
    ("Employed, €65k/year", "employed", 65000, "EUR"),
    ("employed, 65.000 EUR", "employed", 65000, "EUR"),
]


@pytest.mark.parametrize("text,etype,gross,cur", EMPLOYMENT_OK)
def test_employment_values(text, etype, gross, cur):
    r = _p("employment", text)
    assert not r.get("needs_confirmation"), r
    assert r["employment_type"] == etype
    assert r["gross_annual"] == gross
    if cur:
        assert r.get("currency") == cur


def test_age_alone_is_never_salary():
    r = _p("employment", "Employed, 34 years old")
    assert r["employment_type"] == "employed"
    assert "gross_annual" not in r
    assert not r.get("needs_confirmation")


@pytest.mark.parametrize("text", [
    "employed, 5000",        # per month or per year?
    "employed, 65",          # 65 thousand?
    "employed, 34",          # an age or a salary?
    "Employed, €65k and a 5k bonus",   # two amounts
])
def test_employment_ambiguous_returns_confirmation(text):
    r = _p("employment", text)
    assert r["needs_confirmation"] is True
    assert r["question"] and isinstance(r["question"], str)
    assert "gross_annual" not in r


def test_employment_confirmation_offers_ready_to_save_options():
    r = _p("employment", "employed, 5000")
    amounts = sorted(o["data"]["gross_annual"] for o in r["options"])
    assert amounts == [5000, 60000]


# ── housing ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text,cost", [
    ("Renting in Berlin, €1.200 monatlich", 1200),
    ("Miete 14.400 € pro Jahr", 1200),
    ("Renting, 2 bedroom flat, £1,350 a month", 1350),
    ("Mortgage, €1,500/month in Munich", 1500),
])
def test_housing_values(text, cost):
    r = _p("housing", text)
    assert not r.get("needs_confirmation"), r
    assert r["monthly_cost"] == cost


def test_housing_implausible_monthly_cost_needs_confirmation():
    r = _p("housing", "Mortgage, 250,000")
    assert r["needs_confirmation"] is True
    assert "monthly_cost" not in r


# ── debts ─────────────────────────────────────────────────────────────────────

DEBTS_OK = [
    # text, type, balance, rate
    ("credit card £1,200 at 22.9%", "credit_card", 1200.0, 0.229),
    ("credit card 1200 at 19%", "credit_card", 1200.0, 0.19),
    ("Kreditkarte 1.200 € zu 19 %", "credit_card", 1200.0, 0.19),
    ("student loan 18k at 4.5 percent", "student_loan", 18000.0, 0.045),
    ("credit card 3000 paying 200 per month at 19%", "credit_card", 3000.0, 0.19),
]


@pytest.mark.parametrize("text,dtype,balance,rate", DEBTS_OK)
def test_debt_values(text, dtype, balance, rate):
    r = _p("debts", text)
    assert not r.get("needs_confirmation"), r
    assert len(r["debts"]) == 1
    d = r["debts"][0]
    assert d["type"] == dtype
    assert d["balance"] == balance
    assert d["rate"] == pytest.approx(rate)


def test_debt_thousands_separator_does_not_split_into_two_debts():
    r = _p("debts", "credit card £1,200 at 22.9%")
    assert [d["name"] for d in r["debts"]] == ["Credit Card"]


def test_debt_bare_number_after_at_is_confirmed_not_guessed():
    r = _p("debts", "credit card 1200 at 19")
    assert r["needs_confirmation"] is True
    assert "19" in r["question"]
    assert "debts" not in r


@pytest.mark.parametrize("text", ["no thanks", "nein danke", "keine Schulden", "no"])
def test_debts_negative_answers_mean_no_debts(text):
    assert _p("debts", text).get("no_debts") is True


# ── goals / investments ───────────────────────────────────────────────────────

def test_goal_amount_with_plain_digits_and_year():
    r = _p("goals", "Emergency fund €10000 by 2027")
    assert r["goals"][0]["target_amount"] == 10000


def test_goal_german_year_is_not_an_amount():
    r = _p("goals", "Urlaub 3.000 € bis 2026")
    assert r["goals"][0]["target_amount"] == 3000


def test_investment_thousands_separator_not_split():
    r = _p("investments", "€20,000 in ETFs at Scalable")
    assert len(r["investments"]) == 1
    assert r["investments"][0]["value"] == 20000.0


def test_investment_monthly_amount_is_not_a_value():
    r = _p("investments", "ETF savings plan 200 per month")
    assert r["needs_confirmation"] is True
    assert "investments" not in r


# ── tax ───────────────────────────────────────────────────────────────────────

def test_tax_digit_without_steuerklasse_keyword_is_not_a_tax_class():
    r = _p("tax", "Berlin, 2 Kinder, keine Kirchensteuer")
    assert "steuerklasse" not in r
    assert r["kirchensteuer"] is False


def test_tax_bare_digit_answer_is_a_tax_class():
    assert _p("tax", "3")["steuerklasse"] == 3


def test_kirchensteuer_nein():
    assert _p("tax", "Steuerklasse 4, Kirchensteuer: nein")["kirchensteuer"] is False


def test_tax_step_does_not_erase_employment_type():
    from profile_manager import get_profile
    complete_step("employment", {"employment_type": "employed", "gross_annual": 60000})
    complete_step("tax", {"steuerklasse": 3, "locale": "de"})
    assert get_profile()["employment"]["type"] == "employed"
    assert get_profile()["tax_profile"]["tax_class"] == 3


def test_employment_currency_is_saved_not_forced_to_eur():
    from profile_manager import get_profile
    complete_step("employment", {"employment_type": "employed", "gross_annual": 52000,
                                 "currency": "GBP"})
    assert get_profile()["employment"]["currency"] == "GBP"


# ── budget consent ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text", ["nein danke", "no thanks", "not ok", "nope", "lieber nicht"])
def test_budget_refusal_is_not_consent(text):
    r = _p("budget", text)
    assert r.get("confirmed") is not True
    assert "budget_method" not in r
    assert r.get("needs_clarification") is True


@pytest.mark.parametrize("text", ["yes", "ok", "no problem, sounds good", "ja klar", "passt", "50/30/20"])
def test_budget_consent(text):
    r = _p("budget", text)
    assert r["confirmed"] is True and r["budget_method"] == "50-30-20"


def test_budget_unrelated_answer_is_not_consent():
    r = _p("budget", "hmm what does that mean?")
    assert r.get("confirmed") is not True
    assert r.get("needs_clarification") is True


def test_budget_explicit_method_wins_over_no():
    assert _p("budget", "no, zero-based please")["budget_method"] == "zero-based"


# ── "I will save ... OK?" echo + refusal to save unconfirmed data ─────────────

def test_preview_echoes_numbers_before_saving():
    msg = get_step_value_preview("employment", {"gross_annual": 52000, "currency": "GBP"})
    assert "I will save: gross annual income: GBP 52,000 — OK?" in msg


def test_preview_housing_and_debt_and_tax_class():
    assert "I will save: monthly housing cost: EUR 1,200 — OK?" in get_step_value_preview(
        "housing", {"monthly_cost": 1200})
    msg = get_step_value_preview("debts", {"debts": [
        {"name": "Credit Card", "balance": 1200.0, "rate": 0.229, "type": "credit_card"}]})
    assert "I will save: Credit Card: balance EUR 1,200, rate 22.9% — OK?" in msg
    assert "I will save: tax class: 3 — OK?" in get_step_value_preview("tax", {"steuerklasse": 3})


def test_preview_has_no_echo_for_non_numeric_steps():
    assert "I will save" not in get_step_value_preview("budget", {"budget_method": "50-30-20"})


def test_complete_step_returns_what_was_saved():
    state = complete_step("employment", {"gross_annual": 60000, "currency": "EUR"})
    assert "gross annual income: EUR 60,000" in state["saved"][0]


def test_complete_step_refuses_data_that_needs_confirmation():
    parsed = _p("employment", "employed, 5000")
    with pytest.raises(ValueError):
        complete_step("employment", parsed)
    assert "employment" not in get_onboarding_state().get("completed_steps", [])


# ── MCP onboard_step path ─────────────────────────────────────────────────────

class TestMcpOnboardStep:
    @pytest.fixture(autouse=True)
    def _mcp(self):
        pytest.importorskip("mcp")

    def test_ambiguous_answer_is_not_saved(self, isolated_finance_dir_db):
        import mcp_server
        r = mcp_server.onboard_step("employment", "employed, 5000")
        assert r["needs_confirmation"] is True
        assert "employment" not in get_onboarding_state().get("completed_steps", [])

    def test_clear_answer_is_saved_with_echo(self, isolated_finance_dir_db):
        import mcp_server
        r = mcp_server.onboard_step("employment", "employed, €5,000 per month")
        assert r["parsed"]["gross_annual"] == 60000
        assert "employment" in r["completed_steps"]
        assert "gross annual income: EUR 60,000" in r["saved"][0]

    def test_dry_run_saves_nothing(self, isolated_finance_dir_db):
        import mcp_server
        r = mcp_server.onboard_step("employment", "employed, €65k/year", dry_run=True)
        assert "I will save: gross annual income: EUR 65,000 — OK?" in r["confirmation"]
        assert "employment" not in get_onboarding_state().get("completed_steps", [])
