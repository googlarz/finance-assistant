"""
Guided onboarding wizard for new Finance Assistant users.
9 steps, saves progress after each step, resumable.
State stored in .finance/onboarding_state.json
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

try:
    from finance_storage import get_finance_dir, save_json, load_json
    from profile_manager import update_profile, get_profile
except ImportError:
    import sys
    sys.path.insert(0, os.path.dirname(__file__))
    from finance_storage import get_finance_dir, save_json, load_json
    from profile_manager import update_profile, get_profile

try:
    from data_coach import get_unlock_nudge, format_nudge as _format_nudge
    _coach_available = True
except ImportError:
    _coach_available = False


STEPS = [
    "basics",       # name, country, currency
    "employment",   # type, gross income, employer
    "housing",      # rent/own, monthly cost, location
    "goals",        # at least one savings goal
    "debts",        # loans, credit cards, etc.
    "investments",  # stocks, ETFs, pension, etc.
    "accounts",     # at least one bank account
    "tax",          # locale-specific: Steuerklasse / tax code / etc.
    "budget",       # auto-suggest 50/30/20 or custom
]

STEP_LABELS = {
    "basics": "Basics",
    "employment": "Employment",
    "housing": "Housing",
    "goals": "Savings Goals",
    "debts": "Debts",
    "investments": "Investments",
    "accounts": "Accounts",
    "tax": "Tax",
    "budget": "Budget",
}

# Country code → locale mapping
_COUNTRY_TO_LOCALE: dict[str, str] = {
    "germany": "de", "deutschland": "de", "de": "de",
    "uk": "uk", "united kingdom": "uk", "england": "uk", "gb": "uk", "britain": "uk",
    "ireland": "ie", "éire": "ie", "ie": "ie",
    "france": "fr", "frankreich": "fr", "fr": "fr",
    "netherlands": "nl", "holland": "nl", "nl": "nl",
    "poland": "pl", "polska": "pl", "pl": "pl",
    "usa": "us", "us": "us", "united states": "us", "america": "us",
}

_COUNTRY_CURRENCY: dict[str, str] = {
    "de": "EUR", "fr": "EUR", "nl": "EUR", "ie": "EUR",
    "uk": "GBP",
    "pl": "PLN",
    "us": "USD",
}

_LOCALE_NAMES: dict[str, str] = {
    "de": "German",
    "uk": "UK",
    "ie": "Irish",
    "fr": "French",
    "nl": "Dutch",
    "pl": "Polish",
    "us": "US",
}


# ── State file ────────────────────────────────────────────────────────────────

def _get_state_path() -> Path:
    return get_finance_dir() / "onboarding_state.json"


def get_onboarding_state() -> dict:
    """Load current onboarding state from .finance/onboarding_state.json"""
    path = _get_state_path()
    default: dict[str, Any] = {
        "completed_steps": [],
        "skipped_steps": [],
        "step_data": {},
        "started": False,
    }
    return load_json(path, default=default) or default


def save_onboarding_state(state: dict) -> None:
    """Save onboarding state atomically."""
    save_json(_get_state_path(), state)


# ── Progress queries ──────────────────────────────────────────────────────────

def is_onboarding_complete() -> bool:
    """True if all steps completed or skipped."""
    state = get_onboarding_state()
    done = set(state.get("completed_steps", [])) | set(state.get("skipped_steps", []))
    return all(s in done for s in STEPS)


def get_current_step() -> str:
    """Return the current incomplete step name, or 'complete'."""
    state = get_onboarding_state()
    done = set(state.get("completed_steps", [])) | set(state.get("skipped_steps", []))
    for step in STEPS:
        if step not in done:
            return step
    return "complete"


def get_step_progress() -> dict:
    """
    Return:
    {
      "current_step": str,
      "step_number": int,       # 1-9
      "total_steps": int,       # 9
      "completed_steps": [str],
      "remaining_steps": [str],
      "pct_complete": int,
    }
    """
    state = get_onboarding_state()
    completed = state.get("completed_steps", [])
    skipped = state.get("skipped_steps", [])
    done = set(completed) | set(skipped)

    current = get_current_step()
    remaining = [s for s in STEPS if s not in done]

    if current == "complete":
        step_number = len(STEPS)
    else:
        step_number = STEPS.index(current) + 1

    total = len(STEPS)
    finished_count = len(done)
    pct = int(finished_count / total * 100)

    return {
        "current_step": current,
        "step_number": step_number,
        "total_steps": total,
        "completed_steps": completed,
        "skipped_steps": skipped,
        "remaining_steps": remaining,
        "pct_complete": pct,
    }


# ── Prompts ───────────────────────────────────────────────────────────────────

def get_step_prompt(step: str, locale: str = None) -> str:
    """
    Return the question Claude should ask for this step.
    Warm, conversational prompts that explain what each step unlocks.
    """
    locale = locale or "default"
    idx = STEPS.index(step) + 1 if step in STEPS else 0
    total = len(STEPS)

    profile = get_profile() or {}
    name = profile.get("personal", {}).get("name", "")

    if step == "basics":
        return (
            f"Step {idx} of {total} — Let's get you set up — this takes about 5 minutes, "
            "and the more you tell me, the more specific I can be with my advice.\n\n"
            "To start: what's your name, and which country are you based in?\n\n"
            "(Once I know where you are, I'll automatically set up the right currency and tax rules.)"
        )

    if step == "employment":
        greeting = f"Hey {name}! " if name else ""
        return (
            f"Step {idx} of {total} — Employment\n\n"
            f"{greeting}Income is the foundation of almost everything I can help with — "
            "your tax situation, how fast you can realistically save, whether your budget makes sense.\n\n"
            "Are you employed, self-employed, or freelance? And roughly what's your gross annual income?\n\n"
            "(Ballpark is fine — I just need an order of magnitude. E.g. 'Employed, around €65k')"
        )

    if step == "housing":
        return (
            f"Step {idx} of {total} — Housing\n\n"
            "Do you rent or own? And what's your monthly housing cost — rent or mortgage payment?\n\n"
            "This is usually the biggest line item, so getting it right matters. It also lets me benchmark "
            "how much you're paying against typical ranges and, when the time comes, give you an honest "
            "rent-vs-buy comparison.\n\n"
            "(E.g. 'Renting in Berlin, €1,200/month' or 'Mortgage, €980/month')"
        )

    if step == "goals":
        name_part = f", {name}" if name else ""
        return (
            f"Step {idx} of {total} — Savings Goals\n\n"
            f"What are you working toward{name_part}?\n\n"
            "This is where we go from just tracking money to actually doing something with it. "
            "Tell me one thing you're saving for — an emergency fund, a house deposit, a trip, "
            "retiring early, paying off debt, whatever's on your mind.\n\n"
            "Give me a name, a rough target amount, and when you'd like to get there. "
            "E.g. 'Emergency fund €10k by end of year' or 'Japan trip €3k in 8 months'. "
            "You can add more goals later."
        )

    if step == "debts":
        return (
            f"Step {idx} of {total} — Debts\n\n"
            "Any debts worth mentioning? — loans, credit cards, overdrafts, a mortgage, student debt?\n\n"
            "This one has a big impact on advice. If you have high-interest debt, the single most useful "
            "thing I can do is show you the optimal payoff order and exactly how much interest you can save. "
            "Even if you're just curious, the numbers are usually eye-opening.\n\n"
            "You can say 'no debts' or 'skip' if this doesn't apply.\n\n"
            "(E.g. 'Credit card €3k at 18%, car loan €8k at 6%' — just rough figures)"
        )

    if step == "investments":
        currency = profile.get("meta", {}).get("primary_currency", "EUR")
        return (
            f"Step {idx} of {total} — Investments\n\n"
            "Do you have any investments or a pension? — stocks, ETFs, a brokerage account, "
            "a company pension, ISA, a Riester/Rürup contract?\n\n"
            "Even a ballpark total is useful. It lets me track your net worth properly, calculate your "
            "FIRE timeline, and flag whether your allocation makes sense for where you're headed.\n\n"
            "Say 'nothing yet' to skip — there's no wrong answer here.\n\n"
            f"(E.g. 'About {currency} 20k in ETFs at a brokerage account, plus a company pension' or 'Just starting out, nothing yet')"
        )

    if step == "accounts":
        return (
            f"Step {idx} of {total} — Accounts\n\n"
            "Last piece of the infrastructure: what bank accounts do you have?\n\n"
            "Just names and types — no account numbers or IBANs needed. Once I have these, I can track "
            "your balances per account and import your bank statements directly if you want.\n\n"
            "(E.g. 'DKB checking, ING savings' or 'Monzo current, Marcus savings')"
        )

    if step == "tax":
        if locale == "de":
            return (
                f"Step {idx} of {total} — Tax\n\n"
                "Almost done — a few quick tax questions so I can give you accurate numbers.\n\n"
                "Germany's tax system has a few variables that change the calculation significantly:\n"
                "• What's your Steuerklasse? (1–6)\n"
                "• Do you pay Kirchensteuer?\n"
                "• Which Bundesland are you in?\n\n"
                "(E.g. 'Klasse 1, no Kirchensteuer, Berlin' — or just what you know, "
                "I'll fill in defaults for the rest)"
            )
        if locale == "uk":
            return (
                f"Step {idx} of {total} — Tax\n\n"
                "Almost done — just a couple of UK tax questions.\n\n"
                "• What's your tax code? (It's on your payslip — usually something like 1257L)\n"
                "• Do you file a Self Assessment return?\n\n"
                "(E.g. '1257L, no self-assessment' — skip if you're not sure, PAYE defaults are fine)"
            )
        if locale == "fr":
            return (
                f"Step {idx} of {total} — Tax\n\n"
                "Presque terminé — quelques questions fiscales rapides.\n\n"
                "• Quelle est votre situation familiale ? (célibataire, marié·e, pacsé·e)\n"
                "• Combien de parts fiscales ?\n\n"
                "(Par exemple : 'Célibataire, 1 part' ou 'Marié·e avec 2 enfants, 3 parts')"
            )
        if locale == "nl":
            return (
                f"Step {idx} of {total} — Tax\n\n"
                "Almost there — one Dutch tax question.\n\n"
                "Your Box 3 assets — savings and investments combined — are taxed differently if they "
                "exceed €57,000. Do yours?\n\n"
                "(E.g. 'No, well below that' or 'Yes, around €80k')"
            )
        if locale == "pl":
            return (
                f"Step {idx} of {total} — Tax\n\n"
                "Prawie gotowe — kilka szybkich pytań podatkowych.\n\n"
                "• Czy masz mniej niż 26 lat? (ulga dla młodych — brak podatku do €85,5k)\n"
                "• Czy rozliczasz się wspólnie z małżonkiem?\n\n"
                "(Np. 'Tak, mam 24 lata' lub 'Nie, rozliczam się samodzielnie')"
            )
        if locale == "us":
            return (
                f"Step {idx} of {total} — Tax\n\n"
                "A few quick questions for your federal tax estimate.\n\n"
                "• What's your filing status? (single / married filing jointly / head of household)\n"
                "• W-2 employee or self-employed / 1099?\n"
                "• Did you make pre-tax 401(k) contributions this year? If so, roughly how much?\n"
                "• Any HSA contributions?\n\n"
                "If you have your most recent pay stub handy, Box 2 ('Federal income tax withheld') "
                "is the number I'll use to estimate your refund.\n\n"
                "(Skip anything you're not sure about — defaults are fine to start)"
            )
        # Generic fallback
        return (
            f"Step {idx} of {total} — Tax\n\n"
            "A few tax questions to help with planning:\n"
            "• What's your filing status? (single, married, etc.)\n"
            "• Any special tax situations worth noting?\n"
            "(Keep it brief — we can go deeper later)"
        )

    if step == "budget":
        emp = profile.get("employment", {})
        gross = emp.get("annual_gross")
        currency = profile.get("meta", {}).get("primary_currency", "EUR")
        if gross:
            monthly = gross / 12
            needs = monthly * 0.50
            wants = monthly * 0.30
            savings = monthly * 0.20
            income_line = (
                f"Based on your income of {currency} {monthly:,.0f}/month, that's:\n"
                f"  • {currency} {needs:,.0f} needs / "
                f"{currency} {wants:,.0f} wants / "
                f"{currency} {savings:,.0f} savings"
            )
        else:
            income_line = "Enter your monthly take-home and I'll calculate the splits."

        return (
            f"Step {idx} of {total} — Budget\n\n"
            "One last thing — let's set up your budget so I can track spending against it.\n\n"
            "The simplest starting point is the 50/30/20 rule:\n"
            "  • 50% needs (housing, food, transport, utilities)\n"
            "  • 30% wants (dining out, entertainment, subscriptions)\n"
            "  • 20% savings and debt repayment\n\n"
            f"{income_line}\n\n"
            "Want to go with this, or adjust the splits? (You can always change it later.)"
        )

    return f"Step {idx} of {total} — {STEP_LABELS.get(step, step)}\n\nLet's set up your {step}."


# ── Value previews ────────────────────────────────────────────────────────────

def _append_coach_nudge(base_msg: str, profile: dict) -> str:
    """Append a one-line data-coach nudge if available and message is short enough."""
    if not _coach_available:
        return base_msg
    if len(base_msg) > 300:
        return base_msg
    try:
        nudge = get_unlock_nudge(profile)
        if nudge:
            return base_msg + f"\n\nNext: add {nudge['add']} and I can show you {nudge['unlocks'][0].lower()}."
    except Exception:
        pass
    return base_msg


def get_step_value_preview(step: str, data: dict) -> str:
    """
    Returns a short sentence showing what just became possible after a step completes.
    Called by the skill after complete_step() succeeds.
    """
    profile = get_profile() or {}
    base = _step_value_preview_inner(step, data, profile)
    confirm = _save_confirmation(step, data, profile)
    if confirm:
        base = f"{confirm}\n{base}"
    return _append_coach_nudge(base, profile)


def _save_lines(step: str, data: dict, profile: dict) -> list[str]:
    """Human-readable 'field: value' lines for the numeric fields about to be saved."""
    cur = (data.get("currency") or profile.get("meta", {}).get("primary_currency") or "EUR")
    lines: list[str] = []
    if step == "employment" and data.get("gross_annual"):
        lines.append(f"gross annual income: {cur} {_fmt(data['gross_annual'])}")
    elif step == "housing" and data.get("monthly_cost"):
        lines.append(f"monthly housing cost: {cur} {_fmt(data['monthly_cost'])}")
    elif step == "goals":
        for g in data.get("goals") or []:
            if g.get("target_amount"):
                lines.append(f"{g.get('name', 'goal')} target: {cur} {_fmt(g['target_amount'])}")
    elif step == "debts":
        for d in data.get("debts") or []:
            line = f"{d.get('name', 'debt')}: balance {cur} {_fmt(d.get('balance', 0))}"
            if d.get("rate"):
                line += f", rate {d['rate'] * 100:g}%"
            lines.append(line)
    elif step == "investments":
        for i in data.get("investments") or []:
            if i.get("value"):
                lines.append(f"{i.get('name', 'investment')}: value {cur} {_fmt(i['value'])}")
    elif step == "tax" and data.get("steuerklasse"):
        lines.append(f"tax class: {data['steuerklasse']}")
    return lines


def _save_confirmation(step: str, data: dict, profile: dict) -> str:
    lines = _save_lines(step, data, profile)
    return f"I will save: {'; '.join(lines)} — OK?" if lines else ""


def _step_value_preview_inner(step: str, data: dict, profile: dict) -> str:
    currency = profile.get("meta", {}).get("primary_currency", "EUR")

    if step == "basics":
        locale = data.get("locale", "de")
        locale_name = _LOCALE_NAMES.get(locale, locale.upper())
        return f"Got it — I've set up {currency} and {locale_name} tax rules. Let's keep going."

    if step == "employment":
        gross = data.get("gross_annual")
        if gross:
            # Rough effective rate: 28% for <50k, 32% for 50-80k, 35% for >80k
            if gross < 50000:
                rate = 0.28
            elif gross <= 80000:
                rate = 0.32
            else:
                rate = 0.35
            takehome = int(gross * (1 - rate) / 12)
            return (
                f"Based on {currency} {gross:,}/year, your take-home is roughly "
                f"{currency} {takehome:,}/month after tax. "
                "I can sharpen this once we get to the tax step."
            )
        return "Got it — I'll use your income details to calibrate your plan."

    if step == "housing":
        cost = data.get("monthly_cost")
        if cost:
            emp = profile.get("employment", {})
            gross = emp.get("annual_gross")
            if gross:
                # Use same rough take-home calculation
                if gross < 50000:
                    rate = 0.28
                elif gross <= 80000:
                    rate = 0.32
                else:
                    rate = 0.35
                takehome_monthly = gross * (1 - rate) / 12
                pct = cost / takehome_monthly * 100
                if pct < 28:
                    label = "well within the comfortable range"
                elif pct <= 35:
                    label = "on the higher side"
                else:
                    label = "a significant chunk"
                return (
                    f"Housing at {currency} {cost}/month is {pct:.0f}% of your estimated take-home — "
                    f"{label}."
                )
            return f"Got it. Once I know your income I can benchmark this properly."
        return "Got it. Once I know your income I can benchmark this properly."

    if step == "goals":
        goals = data.get("goals", [])
        if goals:
            g = goals[0]
            goal_name = g.get("name", "your goal")
            timeline = g.get("timeline", "")
            target = g.get("target_amount")
            if timeline:
                return f"Love it — {goal_name} by {timeline}. I'll track your progress and let you know if you're on pace."
            elif target:
                return f"Love it — {goal_name} ({currency} {target:,}). I'll track your progress and let you know if you're on pace."
            else:
                return "Got it. Once you have a target amount in mind, I can tell you exactly what to save each month."
        return "Got it. Once you have a target amount in mind, I can tell you exactly what to save each month."

    if step == "debts":
        if data.get("no_debts"):
            return "Good news — no debt means all your surplus goes straight toward your goals."
        debts = data.get("debts", [])
        if debts:
            total_debt = sum(d.get("balance", 0) for d in debts)
            return (
                f"With {currency} {total_debt:,.0f} in debt, the first thing I can look at is the "
                "optimal payoff order. We'll do that properly once setup is done."
            )
        return "Got it. I'll factor this in once setup is done."

    if step == "investments":
        if data.get("no_investments"):
            return "No problem — we'll look at investment options once you're set up."
        investments = data.get("investments", [])
        if investments:
            total = sum(i.get("value", 0) for i in investments)
            if total > 0:
                return (
                    f"With {currency} {total:,.0f} invested so far, your FIRE journey has already started. "
                    "I'll track progress and flag rebalancing when needed."
                )
            return "Got it — I'll track your investments and flag rebalancing when needed."
        return "No problem — we'll look at investment options once you're set up."

    if step == "accounts":
        return "Got your accounts noted. You can import statements anytime with 'import [filename]'."

    if step == "tax":
        import datetime
        year = datetime.date.today().year
        return f"Tax setup done. I can now run accurate projections for {year}."

    if step == "budget":
        emp = profile.get("employment", {})
        gross = emp.get("annual_gross")
        if gross:
            monthly = gross / 12
            needs = monthly * 0.50
            wants = monthly * 0.30
            savings = monthly * 0.20
            return (
                f"Budget set up: {currency} {needs:,.0f} needs / "
                f"{currency} {wants:,.0f} wants / "
                f"{currency} {savings:,.0f} savings per month. "
                "I'll track against this as you log transactions."
            )
        return "Budget method saved. Add your income and I'll give you the actual numbers."

    return f"Got it — {step} step complete."


# ── Parse responses ───────────────────────────────────────────────────────────

def parse_step_response(step: str, user_text: str, locale: str = "de") -> dict:
    """
    Extract structured data from a natural language response.
    Returns a dict of extracted fields, or {"needs_clarification": True, "question": str}.
    Uses regex + heuristics — deterministic, no LLM calls.
    """
    text = user_text.strip()
    lower = text.lower()

    if step == "basics":
        return _parse_basics(text, lower)

    if step == "employment":
        return _parse_employment(text, lower)

    if step == "housing":
        return _parse_housing(text, lower)

    if step == "goals":
        return _parse_goals(text, lower)

    if step == "debts":
        return _parse_debts(text, lower)

    if step == "investments":
        return _parse_investments(text, lower)

    if step == "accounts":
        return _parse_accounts(text, lower)

    if step == "tax":
        return _parse_tax(text, lower, locale)

    if step == "budget":
        return _parse_budget(text, lower)

    return {"raw": text}


# ── Number scanning ───────────────────────────────────────────────────────────
# One scanner for every step: finds each number once, reads thousands separators,
# currency and k/tsd, and labels it money / percent / non-money (age, duration,
# year, room count) plus an explicit per-month / per-year marker if there is one.
# Parsers never guess: anything unclear goes back as needs_confirmation.

_NUM = r"\d{1,3}(?:[.,]\d{3})+(?:[.,]\d{1,2})?(?!\d)|\d+(?:[.,]\d+)?"
_CUR = r"(?:€|£|\$|zł|(?:eur|euros?|gbp|usd|chf|pln|pounds?|dollars?)(?![a-z]))"
_CAND_RE = re.compile(
    r"(?<![\w.])(?<!\d,)"
    r"(?:(?P<pre>" + _CUR + r")\s*)?"
    r"(?P<num>" + _NUM + r")"
    r"(?P<k>\s*(?:k|tsd\.?|tausend|thousand))?"
    r"(?![\w])"
    r"(?:\s*(?P<post>" + _CUR + r"))?",
    re.I,
)
_CUR_CODES = {
    "€": "EUR", "eur": "EUR", "euro": "EUR", "euros": "EUR",
    "£": "GBP", "gbp": "GBP", "pound": "GBP", "pounds": "GBP",
    "$": "USD", "usd": "USD", "dollar": "USD", "dollars": "USD",
    "chf": "CHF", "zł": "PLN", "pln": "PLN",
}
_PERCENT_AFTER = re.compile(r"\s*(?:%|percent|per\s?cent|prozent|procent|pct\b)", re.I)
_UNIT_AFTER = re.compile(
    r"\s*-?\s*(?:bed(?:room)?s?|br|rooms?|zimmer|zi|kids?|children|kinder|people|"
    r"persons?|sqm|m2|qm|sq\.?\s?m|square)(?![a-z])", re.I)
_AGE_AFTER = re.compile(
    r"\s*-?\s*(?:years?|yrs?|y\.?o\.?|y/o|jahre[n]?|jährig\w*|jahr|j\.|lata|lat|ans|jaar)(?![a-z])",
    re.I)
_DURATION_AFTER = re.compile(
    r"\s*-?\s*(?:months?|monate[n]?|monat|mon\.|weeks?|wochen?|days?|tage[n]?)(?![a-z])", re.I)
_AGE_BEFORE = re.compile(
    r"(?:\bage[d]?|\balter|\bi'?m|\bi am|\bich bin|\bmam|\bik ben)\s*[:=]?\s*$", re.I)
_YEAR_BEFORE = re.compile(
    r"(?:\b(?:since|seit|in|ab|until|bis|by|von|from|year|jahr|vor|end of|ende)\s+|"
    r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec|januar|februar|märz|"
    r"mai|juni|juli|okt|dez)[a-zä]*\.?\s*)$", re.I)
_MONTH_AFTER = re.compile(
    r"\b(?:month(?:ly)?|mo|monat(?:lich)?|monatl|mtl|mth)\b", re.I)
_YEAR_AFTER = re.compile(
    r"\b(?:year(?:ly)?|yr|annum|annual(?:ly)?|pa|jahr(?:es)?|jährlich|jaehrlich|jährl|"
    r"jahresgehalt|jahresbrutto)\b|\bp\.a\.", re.I)
_MONTH_BEFORE = re.compile(
    r"(?:monthly|monatlich|monatl\.?|mtl\.?|per month|pro monat|every month|jeden monat)\W*$", re.I)
_YEAR_BEFORE_MARK = re.compile(
    r"(?:annual(?:ly)?|yearly|jährlich|jaehrlich|jahres\w*|per year|pro jahr)\W*$", re.I)
_AT_BEFORE = re.compile(r"(?:\bat|@)\s*$", re.I)


def _to_float(tok: str) -> float:
    """'1,200' / '1.200' / '1.200,50' / '1,200.50' / '22.9' / '5,5' -> float."""
    has_dot, has_comma = "." in tok, "," in tok
    if has_dot and has_comma:
        dec = "." if tok.rfind(".") > tok.rfind(",") else ","
        thou = "," if dec == "." else "."
        return float(tok.replace(thou, "").replace(dec, "."))
    sep = "." if has_dot else "," if has_comma else None
    if sep is None:
        return float(tok)
    parts = tok.split(sep)
    if len(parts) > 2:
        return float(tok.replace(sep, ""))
    head, tail = parts
    if len(tail) == 3 and 1 <= len(head) <= 3 and head != "0":
        return float(head + tail)
    return float(head + "." + tail)


def _clean_num(v: float):
    v = round(float(v), 2)
    return int(v) if v == int(v) else v


def _fmt(v: float) -> str:
    v = _clean_num(v)
    return f"{v:,}" if isinstance(v, int) else f"{v:,.2f}"


def _scan_numbers(text: str) -> list[dict]:
    """Every number in text with kind: money | percent | nonmoney (age, duration, year,
    room/people count), its currency, k-suffix and per-month/per-year marker."""
    found = []
    for m in _CAND_RE.finditer(text):
        try:
            value = _to_float(m.group("num"))
        except ValueError:
            continue
        cur_tok = (m.group("pre") or m.group("post") or "").lower()
        currency = _CUR_CODES.get(cur_tok)
        has_k = bool(m.group("k"))
        if has_k:
            value *= 1000
        strong = bool(currency or has_k)
        before, after = text[:m.start()], text[m.end():]
        c = {"value": value, "raw": m.group(0).strip(), "currency": currency,
             "strong": strong, "kind": "money", "period": None,
             "start": m.start(), "end": m.end()}
        if _PERCENT_AFTER.match(after):
            c["kind"] = "percent"
        elif has_k and m.group("num") == "401":
            c["kind"] = "nonmoney"  # US "401k" retirement plan, not 401,000
        elif not strong:
            plain = m.group("num")
            if (_UNIT_AFTER.match(after) or _AGE_AFTER.match(after)
                    or _DURATION_AFTER.match(after)
                    or (value <= 120 and _AGE_BEFORE.search(before))
                    or (re.fullmatch(r"(?:19[5-9]|20\d)\d", plain) and _YEAR_BEFORE.search(before))):
                c["kind"] = "nonmoney"
        if c["kind"] == "money":
            c["period"] = _period_of(before, after)
        found.append(c)
    return found


def _period_of(before: str, after: str) -> str | None:
    """'month' / 'year' if a marker sits next to the number, else None."""
    win = re.split(r"\d", after[:25])[0]
    hits = [(mm.start(), "month") for mm in _MONTH_AFTER.finditer(win)]
    hits += [(mm.start(), "year") for mm in _YEAR_AFTER.finditer(win)]
    if hits:
        return min(hits)[1]
    tail = re.split(r"\d", before[-25:])[-1]
    if _MONTH_BEFORE.search(tail):
        return "month"
    if _YEAR_BEFORE_MARK.search(tail):
        return "year"
    return None


def _confirmation(field: str, question: str, options: list | None = None, **partial) -> dict:
    """Parse result for an ambiguous number: nothing is saved until the user answers.
    options are ready-to-save data dicts for complete_step()."""
    out = dict(partial)
    out.update({"needs_confirmation": True, "field": field, "question": question,
                "options": options or []})
    return out


def _parse_basics(text: str, lower: str) -> dict:
    result: dict[str, Any] = {}

    # Extract name — "I'm Alex", "my name is Alex", "I am Alex"
    name_match = re.search(
        r"(?i:i(?:'m| am)|my name is|name[:\s]+)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+)?)",
        text
    )
    if name_match:
        result["name"] = name_match.group(1).strip()

    # Extract country
    def _country_hit(country_str: str) -> bool:
        if len(country_str) > 2:
            return bool(re.search(r'\b' + re.escape(country_str) + r'\b', lower))
        # "de", "us", "at" are also ordinary words/name particles: only accept DE, US, ...
        return bool(re.search(r'\b' + re.escape(country_str.upper()) + r'\b', text))

    for country_str, code in sorted(_COUNTRY_TO_LOCALE.items(), key=lambda kv: -len(kv[0])):
        if _country_hit(country_str):
            result["country"] = "GB" if code == "uk" else code.upper()
            result["locale"] = code
            result["currency"] = _COUNTRY_CURRENCY.get(code, "EUR")
            break

    if not result:
        return {"needs_clarification": True, "question": "Could you tell me your name and country?"}

    return result


def _parse_employment(text: str, lower: str) -> dict:
    result: dict[str, Any] = {}

    # Employment type
    if re.search(r'\b(self.?employed|selbst.?st[äa]ndig)\b', lower):
        result["employment_type"] = "self_employed"
    elif re.search(r'\bfreelance[rd]?\b', lower):
        result["employment_type"] = "freelancer"
    elif re.search(r'\b(employed|angestellt|employee)\b', lower):
        result["employment_type"] = "employed"
    elif re.search(r'\b(retired|rentner|pension)\b', lower):
        result["employment_type"] = "retired"

    # Gross income: ages, durations and years are skipped; a per-month marker is x12;
    # a bare small number or several different amounts are asked about, never guessed.
    cands = [c for c in _scan_numbers(text) if c["kind"] == "money" and c["value"] > 0]
    use = [c for c in cands if c["strong"] or c["period"]] or cands
    currency = next((c["currency"] for c in use if c["currency"]), None)
    if currency:
        result["currency"] = currency
    annual = {}
    for c in use:
        annual.setdefault(_clean_num(c["value"] * 12 if c["period"] == "month" else c["value"]), c)
    if len(annual) > 1:
        listed = " and ".join(c["raw"] for c in annual.values())
        return _confirmation(
            "gross_annual",
            f"I found more than one amount ({listed}). Which one is your gross annual income?",
            [{"label": f"{_fmt(v)} per year", "data": {**result, "gross_annual": v}} for v in annual],
            **{k: v for k, v in result.items()})
    if annual:
        (val, c), = annual.items()
        if c["period"] is None and c["value"] < 12000:
            v = c["value"]
            if v < 1000 and not c["strong"]:
                q = (f"Did you mean a gross annual income of {_fmt(v * 1000)}? '{c['raw']}' on its own "
                     "could also be an age or a monthly figure. Please give the exact amount and "
                     "whether it is per month or per year.")
                opts = [{"label": f"{_fmt(v * 1000)} per year",
                         "data": {**result, "gross_annual": _clean_num(v * 1000)}}]
            else:
                q = (f"Is {_fmt(v)} your gross income per year, or per month "
                     f"(which would be {_fmt(v * 12)} per year)?")
                opts = [{"label": f"{_fmt(v)} per year", "data": {**result, "gross_annual": _clean_num(v)}},
                        {"label": f"{_fmt(v)} per month ({_fmt(v * 12)} per year)",
                         "data": {**result, "gross_annual": _clean_num(v * 12)}}]
            return _confirmation("gross_annual", q, opts, **result)
        result["gross_annual"] = val

    if not result:
        return {"needs_clarification": True, "question": "Are you employed, self-employed, or freelance? And roughly what's your gross annual income?"}

    return result


def _parse_housing(text: str, lower: str) -> dict:
    result: dict[str, Any] = {}

    # Housing type
    if re.search(r'\b(rent(ing|er)?|miete[rn]?|tenant)\b', lower):
        result["housing_type"] = "rent"
    elif re.search(r'\b(mortgage|hypothek|mortgaged)\b', lower):
        result["housing_type"] = "mortgage"
    elif re.search(r'\b(own(er)?|eigentuemer|eigentümer|bought|freehold)\b', lower):
        result["housing_type"] = "own"

    # Monthly cost: per-year amounts are divided by 12; implausible or competing
    # numbers are asked about, never guessed.
    cands = [c for c in _scan_numbers(text) if c["kind"] == "money" and c["value"] > 0]
    use = [c for c in cands if c["strong"] or c["period"]] or cands
    monthly = {}
    for c in use:
        monthly.setdefault(_clean_num(c["value"] / 12 if c["period"] == "year" else c["value"]), c)
    if len(monthly) > 1:
        listed = " and ".join(c["raw"] for c in monthly.values())
        return _confirmation(
            "monthly_cost",
            f"I found more than one amount ({listed}). Which one is your monthly housing cost?",
            [{"label": f"{_fmt(v)} per month",
              "data": {**{k: x for k, x in result.items()}, "monthly_cost": v}} for v in monthly],
            **result)
    if monthly:
        (val, c), = monthly.items()
        if 100 <= val <= 20000:
            result["monthly_cost"] = val
        else:
            return _confirmation(
                "monthly_cost",
                f"Is {c['raw']} your housing cost per month? {_fmt(val)} a month looks unusual "
                "(for example a total mortgage or a price rather than the monthly payment).",
                [], **result)

    # City — common pattern: "in Berlin", "in Munich", "in London"
    city_match = re.search(r'\bin\s+([A-Z][a-zA-Zä-üÄ-Ü\s\-]+?)(?:\s*[,\.€£$\d]|$)', text)
    if city_match:
        city = city_match.group(1).strip().rstrip(",.")
        if len(city) > 1 and city.lower() not in ("a", "the", "an"):
            result["city"] = city

    if not result:
        return {"needs_clarification": True, "question": "Do you rent or own? What's your monthly housing cost?"}

    return result


def _parse_accounts(text: str, lower: str) -> dict:
    result: dict[str, Any] = {}
    accounts = []

    # Common banks and account type keywords
    bank_pattern = re.compile(
        r'\b(dkb|ing|sparkasse|volksbank|commerzbank|deutsche bank|n26|revolut|'
        r'barclays|lloyds|hsbc|natwest|santander|monzo|starling|wise|'
        r'bnp|socgen|crédit agricole|bnp paribas|abn amro|rabobank|'
        r'pkobp|pko|mbank|ing bank)\b',
        re.IGNORECASE
    )
    type_pattern = re.compile(r'\b(checking|current|savings?|depot|brokerage|investment|tagesgeld|girokonto)\b', re.IGNORECASE)

    for bank_match in bank_pattern.finditer(text):
        bank_name = bank_match.group(1)
        start = bank_match.start()
        bank_starts = [m.start() for m in bank_pattern.finditer(text)]
        nxt = next((b for b in bank_starts if b > start), len(text))
        prev_end = max([m.end() for m in bank_pattern.finditer(text) if m.end() <= start], default=0)
        # Type keyword belongs to the nearest bank: look after this bank (up to the next
        # one), then just before it (back to the previous one)
        type_m = type_pattern.search(text[bank_match.end():min(nxt, bank_match.end() + 30)])
        if not type_m:
            type_m = type_pattern.search(text[max(prev_end, start - 30):start])
        acc_type = type_m.group(1).lower() if type_m else "checking"
        # Normalize
        if acc_type in ("current", "girokonto"):
            acc_type = "checking"
        elif acc_type in ("tagesgeld",):
            acc_type = "savings"
        accounts.append({"bank": bank_name, "type": acc_type})

    # Also parse free-form "X checking, Y savings"
    if not accounts:
        free_pattern = re.compile(
            r'([A-Za-z][A-Za-z\s]+?)\s+(checking|current|savings?|depot|brokerage)',
            re.IGNORECASE
        )
        for m in free_pattern.finditer(text):
            bank = m.group(1).strip()
            acc_type = m.group(2).lower()
            if acc_type in ("current",):
                acc_type = "checking"
            if len(bank) <= 40:
                accounts.append({"bank": bank, "type": acc_type})

    if accounts:
        result["accounts"] = accounts
    else:
        # Store raw text as fallback
        result["accounts_raw"] = text

    return result


def _parse_goals(text: str, lower: str) -> dict:
    result: dict[str, Any] = {}
    goals = []

    # Target amount: €10k, €3,000, 10000. Years, durations, percentages and per-month
    # amounts are not targets; small bare numbers are ignored; several amounts are asked.
    target_cands = [c for c in _scan_numbers(text)
                    if c["kind"] == "money" and c["period"] is None
                    and (c["strong"] or c["value"] >= 100)]
    distinct = {}
    for c in target_cands:
        distinct.setdefault(_clean_num(c["value"]), c)
    if len(distinct) > 1:
        listed = " and ".join(c["raw"] for c in distinct.values())
        return _confirmation(
            "target_amount",
            f"I found more than one amount ({listed}). Which one is the target for this goal?")
    parsed_amounts = list(distinct)

    # Timeline: "by end of year", "in 8 months", "by Dec 2025"
    timeline_match = re.search(
        r'(?:by\s+(?:end of\s+)?(?:the\s+)?year|'
        r'in\s+(\d+)\s+months?|'
        r'by\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s*\d{4}|'
        r'by\s+\d{4})',
        lower
    )
    timeline = timeline_match.group(0) if timeline_match else None

    # Goal name heuristics
    goal_keywords = re.search(
        r'\b(emergency fund|notgroschen|trip|vacation|urlaub|car|auto|house|'
        r'wedding|hochzeit|education|ausbildung|retirement|rente|laptop|'
        r'investment|anlage)\b',
        lower
    )
    goal_name = goal_keywords.group(1).title() if goal_keywords else "Savings Goal"

    goals.append({
        "name": goal_name,
        "target_amount": parsed_amounts[0] if parsed_amounts else None,
        "timeline": timeline,
        "raw": text,
    })

    result["goals"] = goals
    return result


def _split_segments(text: str, extra: str = "") -> list[str]:
    """Split a list answer on commas/'and'/'und', but not inside 1,200 or 5,5."""
    return re.split(r",\s+|,(?!\d)|;|\s+and\s+|\s+und\s+" + extra, text)


def _segment_name(seg: str, cands: list[dict]) -> str:
    """Segment text without its numbers, currency and 'at'/'@' filler."""
    out, pos = [], 0
    for c in sorted(cands, key=lambda c: c["start"]):
        out.append(seg[pos:c["start"]])
        pos = c["end"]
        m = _PERCENT_AFTER.match(seg[pos:])
        if m:
            pos += m.end()
    out.append(seg[pos:])
    name = re.sub(r"(?:\bat\b|@|\bzu\b|\bmit\b)", " ", " ".join(out), flags=re.I)
    name = re.sub(r"[^\w\s\-äöüÄÖÜß]", " ", name)
    return " ".join(name.split()).title()[:40]


def _parse_debts(text: str, lower: str) -> dict:
    """Parse debt information from user response."""
    result: dict[str, Any] = {}

    # Check for "no debts" / "debt free" / "skip" / "no thanks"
    if (re.search(r'\b(no debts?|debt.?free|skip|none|nothing|no thanks|nein danke|'
                  r'keine schulden|schuldenfrei)\b', lower)
            or re.fullmatch(r'\s*(?:no|nope|nein|nee)\W*', lower)):
        result["no_debts"] = True
        return result

    debts = []

    # Common debt type patterns
    debt_type_map = {
        r'\bcredit\s*card\b|\bkreditkarte\b': "credit_card",
        r'\bmortgage\b|\bhypothek\b|\bbaufinanzierung\b': "mortgage",
        r'\bstudent\s*(?:loan|debt)\b|\bstudienkredit\b|\bbaf[öo]g\b': "student_loan",
        r'\bcar\s*loan\b|\bautokredit\b|\bkfz-kredit\b': "loan",
        r'\boverdraft\b|\bdispo\b|\büberziehung\b': "overdraft",
        r'\b(?:personal\s*)?loan\b|\b(?:ratenkredit|kredit|darlehen)\b': "loan",
    }

    for segment in _split_segments(text):
        seg_lower = segment.lower().strip()
        if not seg_lower:
            continue

        debt_type = "other"
        debt_name = None

        for pattern, dtype in debt_type_map.items():
            m = re.search(pattern, seg_lower)
            if m:
                debt_type = dtype
                debt_name = m.group(0).strip().title()
                break

        if debt_name is None and not re.search(r'\d', seg_lower):
            continue  # Skip segments with no debt type and no number

        cands = _scan_numbers(segment)
        rates = [c for c in cands if c["kind"] == "percent"]
        # a bare number right after "at"/"@" is probably a rate, but we do not guess
        guesses = [c for c in cands if c["kind"] == "money" and not c["strong"]
                   and c["value"] <= 100 and _AT_BEFORE.search(segment[:c["start"]])]
        money = [c for c in cands if c["kind"] == "money" and c not in guesses]
        balances = {}
        for c in money:
            if c["period"] is None:
                balances.setdefault(_clean_num(c["value"]), c)

        if guesses:
            g = guesses[0]
            return _confirmation(
                "debts",
                f"In '{segment.strip()}', is {g['raw']} an interest rate ({g['raw']}% a year)? "
                "Please confirm the rate and tell me the balance you owe.")
        if len(balances) > 1:
            listed = " and ".join(c["raw"] for c in balances.values())
            return _confirmation(
                "debts", f"In '{segment.strip()}' I found more than one amount ({listed}). "
                "Which one is the balance you still owe?")
        if len({_clean_num(c["value"]) for c in rates}) > 1 or any(c["value"] > 100 for c in rates):
            return _confirmation(
                "debts", f"I could not read one clear interest rate in '{segment.strip()}'. "
                "What is the yearly rate, in percent?")

        balance = float(next(iter(balances))) if balances else None
        rate = round(rates[0]["value"] / 100, 6) if rates else None

        if balance is None:
            if debt_name is not None and (money or rate):
                # only a payment or a rate, e.g. "credit card at 19%": no balance to save
                return _confirmation(
                    "debts", f"For '{segment.strip()}' I do not see what you still owe in total "
                    "(a payment or a rate is not the balance). What is the current balance?")
            if rate and debts and debts[-1]["rate"] == 0.0 and debt_name is None:
                debts[-1]["rate"] = rate  # "credit card 3k, 18%"
            continue

        if debt_name is None:
            debt_name = _segment_name(segment, cands) or "Debt"

        debts.append({
            "name": debt_name,
            "balance": balance,
            "rate": rate or 0.0,
            "type": debt_type,
        })

    if debts:
        result["debts"] = debts
    elif not result.get("no_debts"):
        # No structured debts found but user didn't say "no debts" — store raw
        result["debts_raw"] = text

    return result


def _parse_investments(text: str, lower: str) -> dict:
    """Parse investment information from user response."""
    result: dict[str, Any] = {}

    # Check for "nothing yet" / "none" / "skip"
    if (re.search(r'\b(nothing yet|no investments?|none|skip|not yet|just starting|no thanks|'
                  r'nein danke|keine investitionen|noch nichts)\b', lower)
            or re.fullmatch(r'\s*(?:no|nope|nein|nee)\W*', lower)):
        result["no_investments"] = True
        return result

    investments = []

    # Investment type keywords
    type_map = [
        (r'\betf[s]?\b', "etf"),
        (r'\bstock[s]?\b', "stock"),
        (r'\bpension\b', "pension"),
        (r'\bisa\b', "isa"),
        (r'\briester\b', "riester"),
        (r'\br[uü]rup\b', "ruerup"),
        (r'\bcrypto\b', "crypto"),
        (r'\bsavings?\b', "savings"),
        (r'\bindex\s*fund\b', "etf"),
        (r'\bbrokerage\b', "stock"),
    ]

    # Split by commas (not inside 1,200), "plus", "and"
    segments = _split_segments(text, r"|\s+plus\s+")

    for segment in segments:
        seg_lower = segment.lower().strip()
        if not seg_lower:
            continue

        inv_type = "other"
        inv_name = segment.strip()

        for pattern, itype in type_map:
            if re.search(pattern, seg_lower):
                inv_type = itype
                # Build name: include "at Provider" if present
                at_match = re.search(r'\bat\s+(\w+)', seg_lower)
                type_match = re.search(pattern, seg_lower)
                if type_match:
                    base = type_match.group(0).upper() if len(type_match.group(0)) <= 4 else type_match.group(0).title()
                    if at_match:
                        inv_name = f"{base} at {at_match.group(1).title()}"
                    else:
                        inv_name = base
                break

        money = [c for c in _scan_numbers(segment) if c["kind"] == "money"]
        values = {}
        for c in money:
            if c["period"] is None:
                values.setdefault(_clean_num(c["value"]), c)
        if len(values) > 1:
            listed = " and ".join(c["raw"] for c in values.values())
            return _confirmation(
                "investments", f"In '{segment.strip()}' I found more than one amount ({listed}). "
                "Which one is the current value?")
        if not values and money:
            return _confirmation(
                "investments", f"In '{segment.strip()}' I only see a per-month or per-year amount "
                f"({money[0]['raw']}), which sounds like a contribution. What is the current value "
                "of this investment (0 if you have not built it up yet)?")
        value = float(next(iter(values))) if values else None

        # Only add if we found a known investment type
        if inv_type != "other" or value:
            investments.append({
                "name": inv_name,
                "value": value or 0.0,
                "type": inv_type,
            })

    if investments:
        result["investments"] = investments
    elif not result.get("no_investments"):
        result["investments_raw"] = text

    return result


def _parse_tax(text: str, lower: str, locale: str) -> dict:
    result: dict[str, Any] = {}

    if locale == "de":
        # Steuerklasse 1–6
        # a digit only counts next to "Klasse"/"class"/"StKl", or as the whole answer
        sk_match = (re.search(r'(?:klasse|class|stkl\.?)\s*([1-6])\b', lower)
                    or re.fullmatch(r'\s*([1-6])\W*', lower))
        if sk_match:
            result["steuerklasse"] = int(sk_match.group(1))
        # Also match "Klasse IV" roman numeral
        sk_roman = re.search(r'klasse\s+(I{1,3}|IV|V|VI)\b', lower, re.IGNORECASE)
        if sk_roman and "steuerklasse" not in result:
            roman_map = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6}
            result["steuerklasse"] = roman_map.get(sk_roman.group(1).upper(), 1)

        # Kirchensteuer
        if (re.search(r'\b(no|ohne|kein[e]?)\s+kirchensteuer\b', lower)
                or re.search(r'kirchensteuer\W+(?:nein|no|keine?)\b', lower)):
            result["kirchensteuer"] = False
        elif re.search(r'\bkirchensteuer\b', lower):
            result["kirchensteuer"] = True

        # Bundesland
        bundeslaender = [
            "Berlin", "Bavaria", "Bayern", "Baden-Württemberg", "Brandenburg",
            "Bremen", "Hamburg", "Hessen", "Mecklenburg-Vorpommern",
            "Niedersachsen", "Nordrhein-Westfalen", "NRW", "Rheinland-Pfalz",
            "Saarland", "Sachsen", "Sachsen-Anhalt", "Schleswig-Holstein",
            "Thüringen",
        ]
        for bl in bundeslaender:
            if bl.lower() in lower:
                result["bundesland"] = bl
                break

    elif locale == "uk":
        # Tax code e.g. 1257L
        tax_code_match = re.search(r'\b(\d{3,4}[LMN])\b', text.upper())
        if tax_code_match:
            result["tax_code"] = tax_code_match.group(1)
        # Self assessment
        if re.search(r'\b(no|not|don.t)\s+(do\s+)?self.?assess', lower):
            result["self_assessment"] = False
        elif re.search(r'\bself.?assess', lower):
            result["self_assessment"] = True

    elif locale == "fr":
        # Situation familiale
        if re.search(r'\b(celibataire|célibataire|single)\b', lower):
            result["situation_familiale"] = "celibataire"
        elif re.search(r'\b(mari[ée]|married)\b', lower):
            result["situation_familiale"] = "marie"
        elif re.search(r'\b(pacs[ée]?|civil partnership)\b', lower):
            result["situation_familiale"] = "pacse"
        # Parts
        parts_match = re.search(r'(\d+(?:[.,]\d)?)\s+parts?', lower)
        if parts_match:
            try:
                result["parts_fiscales"] = float(parts_match.group(1).replace(",", "."))
            except ValueError:
                pass

    elif locale == "nl":
        # Box 3 threshold
        if re.search(r'\b(no|nee|not|under|below|beneath)\b', lower):
            result["box3_above_threshold"] = False
        elif re.search(r'\b(yes|ja|above|over)\b', lower):
            result["box3_above_threshold"] = True

    elif locale == "pl":
        # Under 26 (ulga dla młodych)
        age_match = re.search(r'\b(2[0-5])\s+(?:lat|year)', lower)
        if age_match:
            result["under_26"] = int(age_match.group(1)) < 26
        elif re.search(r'\b(tak|yes)\b.*\b26\b|\b26\b.*\b(tak|yes)\b', lower):
            result["under_26"] = True
        elif re.search(r'\b(nie|no)\b', lower):
            result["under_26"] = False

        # Joint filing
        if re.search(r'\b(wspólnie|joint(ly)?|razem)\b', lower):
            result["joint_filing"] = True
        elif re.search(r'\b(samodzielnie|individual|sam|sama)\b', lower):
            result["joint_filing"] = False

    if not result:
        result["tax_raw"] = text

    return result


def _parse_budget(text: str, lower: str) -> dict:
    result: dict[str, Any] = {}

    # "no problem" is consent; any other refusal ("nein danke", "no thanks", "not ok")
    # is not, and an answer we cannot read is asked about, never taken as a yes.
    cleaned = re.sub(r"\b(no problem|no worries|kein problem|nichts dagegen)\b", " ", lower)
    refused = re.search(
        r"\b(no|nein|nope|nee|nö|not|don'?t|dont|nicht|kein\w*|never)\b", cleaned)
    leading_no = re.match(r"\s*(?:no|nein)\s*[,.;:!-]", cleaned)
    method_named = re.search(r"\b(custom|zero.?based?|zero|envelope)\b", cleaned)
    refused_hard = re.search(r"\b(not|don'?t|dont|nicht|never)\b", cleaned)
    if refused and not (leading_no and method_named and not refused_hard):
        return {
            "needs_clarification": True, "declined": True, "confirmed": False,
            "question": "No problem, I will not set a budget method yet. Would you rather use "
                        "another one (zero-based, envelope, custom) or skip this step?",
        }

    if (re.search(r'\b(yes|yeah|sure|ok|okay|sounds good|go ahead|use it|fine|perfect|great|'
                  r'ja|klar|gerne|passt|einverstanden|in ordnung)\b', cleaned)
            or re.search(r'50\s*[/-]\s*30\s*[/-]\s*20', cleaned)):
        result["budget_method"] = "50-30-20"
        result["confirmed"] = True
    elif re.search(r'\b(custom|adjust|change|different|own|modify)\b', cleaned):
        result["budget_method"] = "custom"
        result["confirmed"] = False
    elif re.search(r'\b(zero.?based?|zero)\b', cleaned):
        result["budget_method"] = "zero-based"
        result["confirmed"] = True
    elif re.search(r'\b(envelope)\b', cleaned):
        result["budget_method"] = "envelope"
        result["confirmed"] = True
    else:
        return {
            "needs_clarification": True, "confirmed": False,
            "question": "Shall I use the 50/30/20 budget (needs/wants/savings), or would you "
                        "prefer zero-based, envelope or custom?",
        }

    return result


# ── Step completion ───────────────────────────────────────────────────────────

def complete_step(step: str, data: dict) -> dict:
    """
    Mark step as complete and save the data to the profile.
    Calls profile_manager to update the relevant fields.
    Returns updated onboarding state; state["saved"] lists the numeric values written
    ("field: value"). Data that still needs_confirmation is refused, never saved.
    """
    if data.get("needs_confirmation"):
        raise ValueError(
            "Not saved: this answer still needs confirmation — ask the user: "
            + str(data.get("question", "")))
    state = get_onboarding_state()

    # Save step data in state
    state.setdefault("step_data", {})[step] = data
    state.setdefault("started", True)

    if step not in state.get("completed_steps", []):
        state.setdefault("completed_steps", []).append(step)

    # Remove from skipped if previously skipped
    state["skipped_steps"] = [s for s in state.get("skipped_steps", []) if s != step]

    # Persist to profile
    _apply_step_to_profile(step, data)
    _persist_to_engines(step, data)

    save_onboarding_state(state)
    state["saved"] = _save_lines(step, data, get_profile() or {})
    return state


def _persist_to_engines(step: str, data: dict) -> None:
    """Hand wizard answers to the real engines (idempotent by name).

    Before this, accounts/goals/debts/holdings/budget lived only in
    profile.meta.onboarding_* and every engine stayed empty after setup.
    """
    profile = get_profile()
    currency = profile.get("meta", {}).get("primary_currency") or "EUR"

    if step == "accounts":
        from account_manager import add_account, list_accounts
        have = {a.get("name", "").lower() for a in list_accounts()}
        for a in data.get("accounts") or []:
            name = f"{a['bank']} {a['type']}".title()
            if name.lower() in have:
                continue
            kind = a["type"] if a["type"] in ("checking", "savings") else "investment"
            add_account({"name": name, "type": kind, "institution": a["bank"],
                         "currency": currency})
            have.add(name.lower())

    elif step == "goals":
        from goal_tracker import add_goal, get_goals
        have = {g.get("name", "").lower() for g in get_goals()}
        for g in data.get("goals") or []:
            if g["name"].lower() in have or not g.get("target_amount"):
                continue
            add_goal({"name": g["name"], "target_amount": g["target_amount"],
                      "currency": currency})
            have.add(g["name"].lower())

    elif step == "debts":
        from debt_optimizer import add_debt, get_debts
        have = {d.get("name", "").lower() for d in get_debts()}
        for d in data.get("debts") or []:
            if d["name"].lower() in have:
                continue
            add_debt({"name": d["name"], "type": d["type"], "balance": d["balance"],
                      "interest_rate": d["rate"], "currency": currency})
            have.add(d["name"].lower())

    elif step == "investments":
        from investment_tracker import add_holding, get_portfolio
        have = {h.get("name", "").lower() for h in get_portfolio().get("holdings", [])}
        for i in data.get("investments") or []:
            if i["name"].lower() in have:
                continue
            add_holding({"name": i["name"], "type": i["type"],
                         "current_value": i["value"], "cost_basis": i["value"],
                         "currency": currency})
            have.add(i["name"].lower())

    elif step == "budget":
        gross = profile.get("employment", {}).get("annual_gross")
        if gross:
            import datetime
            from budget_engine import create_budget, get_budget
            today = datetime.date.today()
            if not get_budget(today.year, today.month):
                create_budget(today.year, today.month,
                              method=data.get("budget_method", "50-30-20"),
                              income_target=round(gross / 12, 2), currency=currency)


def _apply_step_to_profile(step: str, data: dict) -> None:
    """Write parsed step data into the finance profile."""
    if step == "basics":
        updates: dict[str, Any] = {}
        if data.get("name"):
            updates.setdefault("personal", {})["name"] = data["name"]
        if data.get("country"):
            updates.setdefault("personal", {})["country"] = data["country"]
        if data.get("locale"):
            updates.setdefault("meta", {})["locale"] = data["locale"]
            updates.setdefault("tax_profile", {})["locale"] = data["locale"]
        if data.get("currency"):
            updates.setdefault("meta", {})["primary_currency"] = data["currency"]
        if updates:
            update_profile(updates)

    elif step == "employment":
        updates = {}
        if data.get("employment_type"):
            updates.setdefault("employment", {})["type"] = data["employment_type"]
        if data.get("gross_annual"):
            updates.setdefault("employment", {})["annual_gross"] = data["gross_annual"]
            updates.setdefault("employment", {})["currency"] = (
                data.get("currency")
                or (get_profile() or {}).get("meta", {}).get("primary_currency") or "EUR")
        if updates:
            update_profile(updates)

    elif step == "housing":
        updates = {}
        type_map = {"rent": "renter", "own": "owner", "mortgage": "mortgage"}
        if data.get("housing_type"):
            updates.setdefault("housing", {})["type"] = type_map.get(data["housing_type"], data["housing_type"])
        if data.get("monthly_cost"):
            updates.setdefault("housing", {})["monthly_rent_or_mortgage"] = data["monthly_cost"]
        if data.get("city"):
            updates.setdefault("personal", {})["city"] = data["city"]
        if updates:
            update_profile(updates)

    elif step == "goals":
        if data.get("goals"):
            update_profile({"meta": {"onboarding_goals": data["goals"]}})

    elif step == "debts":
        if data.get("no_debts"):
            update_profile({"meta": {"onboarding_no_debts": True}})
        elif data.get("debts"):
            update_profile({"meta": {"onboarding_debts": data["debts"]}})

    elif step == "investments":
        if data.get("no_investments"):
            update_profile({"meta": {"onboarding_no_investments": True}})
        elif data.get("investments"):
            update_profile({"meta": {"onboarding_investments": data["investments"]}})

    elif step == "accounts":
        # Accounts stored in a separate file; for now save as profile note
        if data.get("accounts") or data.get("accounts_raw"):
            update_profile({"meta": {"onboarding_accounts": data.get("accounts") or data.get("accounts_raw")}})

    elif step == "tax":
        updates = {}
        locale = data.get("locale", "de")
        if data.get("steuerklasse"):
            updates.setdefault("tax_profile", {})["tax_class"] = data["steuerklasse"]
        if "kirchensteuer" in data:
            updates.setdefault("tax_profile", {})["church_tax"] = data["kirchensteuer"]
        if data.get("bundesland"):
            updates.setdefault("personal", {})["region"] = data["bundesland"]
        # Store locale-specific extras
        extra_keys = ["tax_code", "self_assessment", "situation_familiale", "parts_fiscales",
                      "box3_above_threshold", "under_26", "joint_filing"]
        extra = {k: data[k] for k in extra_keys if k in data}
        if extra:
            updates.setdefault("tax_profile", {})["extra"] = extra
        if updates:
            update_profile(updates)

    elif step == "budget":
        method = data.get("budget_method", "50-30-20")
        update_profile({"preferences": {"budgeting_method": method}})


def skip_step(step: str) -> dict:
    """Mark a step as skipped (user said 'skip'). Can be revisited later."""
    state = get_onboarding_state()
    state.setdefault("started", True)
    if step not in state.get("skipped_steps", []):
        state.setdefault("skipped_steps", []).append(step)
    # Remove from completed if it was there
    state["completed_steps"] = [s for s in state.get("completed_steps", []) if s != step]
    save_onboarding_state(state)
    return state


def reset_onboarding() -> None:
    """Clear onboarding state to restart from step 1."""
    path = _get_state_path()
    if path.exists():
        path.unlink()


# ── Messages ──────────────────────────────────────────────────────────────────

def _progress_bar(completed: list[str], skipped: list[str], total: int = 9) -> str:
    """Render a simple text progress bar."""
    done = set(completed) | set(skipped)
    bar = ""
    for step in STEPS:
        if step in set(completed):
            bar += "█"
        elif step in set(skipped):
            bar += "░"
        else:
            bar += "·"
    pct = int(len(done) / total * 100)
    return f"[{bar}] {pct}%"


def get_resume_message() -> str:
    """
    For returning users mid-onboarding.
    Shows progress and completed steps warmly.
    """
    state = get_onboarding_state()
    completed = state.get("completed_steps", [])
    skipped = state.get("skipped_steps", [])
    current = get_current_step()
    progress = get_step_progress()
    step_num = progress["step_number"]
    total = progress["total_steps"]
    bar = _progress_bar(completed, skipped)

    name_from_profile = get_profile().get("personal", {}).get("name", "")
    if name_from_profile:
        greeting = f"Welcome back, {name_from_profile}!"
    else:
        greeting = "Welcome back!"

    done_count = len(set(completed) | set(skipped))
    header = f"{greeting} We're partway through setup — {done_count} of {total} steps done."
    progress_line = f"Progress: {bar}"

    label = STEP_LABELS.get(current, current.title()) if current != "complete" else "Done"
    step_header = f"You're on Step {step_num} of {total} — {label}."

    step_status = []
    for step in STEPS:
        if step in set(completed):
            step_status.append(f"  ✓ {STEP_LABELS[step]}")
        elif step in set(skipped):
            step_status.append(f"  ~ {STEP_LABELS[step]} (skipped)")
        elif step == current:
            step_status.append(f"  → {STEP_LABELS[step]} ← you are here")
        else:
            step_status.append(f"  ○ {STEP_LABELS[step]}")

    lines = [header, step_header, progress_line, ""] + step_status

    if current != "complete":
        lines += ["", get_step_prompt(current)]

    return "\n".join(lines)


def get_completion_message(profile: dict) -> str:
    """Final message when all steps done. Warm handoff showing what's now possible."""
    name = profile.get("personal", {}).get("name", "")
    greeting = f"You're all set{', ' + name if name else ''}!"

    # Build capability list based on what's in the profile
    capabilities = []
    if profile.get("employment", {}).get("annual_gross"):
        capabilities.append("💰 Tax optimization — I'll run your numbers and find what you're leaving on the table")
    if profile.get("meta", {}).get("onboarding_goals"):
        capabilities.append("🎯 Goal tracking — I'll tell you if you're on pace and what to adjust")
    if profile.get("meta", {}).get("onboarding_debts"):
        capabilities.append("📉 Debt payoff plan — optimal order to clear it fastest")
    if profile.get("meta", {}).get("onboarding_investments"):
        capabilities.append("📈 Portfolio + FIRE timeline — where you are and when you could retire")
    capabilities.append("📊 Budget tracking — I'll flag overspends as they happen")
    capabilities.append("🔔 Daily brief — I'll surface anything worth your attention at the start of each session")

    cap_text = "\n".join(capabilities)

    return (
        f"{greeting} Here's what I can help you with now:\n\n"
        f"{cap_text}\n\n"
        "What do you want to start with? You could say 'show my financial health', "
        "'what's my tax situation', or just ask whatever's on your mind."
    )
