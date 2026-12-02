"""
Finance Assistant Import Router.

Detects file format and routes to the appropriate parser.
Supports CSV (bank statements), MT940, and OFX/QFX.
"""

from __future__ import annotations

import os
import shutil
import uuid
from datetime import datetime
from typing import Optional

try:
    from finance_storage import ensure_subdir, get_import_log_path, load_json, save_json
    from account_manager import check_import_account
    from import_support import build_summary, drop_near_duplicates, read_text
    from transaction_logger import add_transaction, deduplicate, get_transactions
except ImportError:
    import sys
    sys.path.insert(0, os.path.dirname(__file__))
    from finance_storage import ensure_subdir, get_import_log_path, load_json, save_json
    from account_manager import check_import_account
    from import_support import build_summary, drop_near_duplicates, read_text
    from transaction_logger import add_transaction, deduplicate, get_transactions


def _preserve_original(file_path: str) -> str:
    """
    Copy file to the project .finance/originals/ with a timestamp prefix.

    Naming: YYYY-MM-DD_HH-MM-SS_<original_filename>
    Ensures repeated imports of the same file never overwrite each other.

    Returns the destination path, or empty string on failure (never raises).
    """
    try:
        originals_dir = ensure_subdir("originals")
        timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        dest_name = f"{timestamp}_{os.path.basename(file_path)}"
        dest = originals_dir / dest_name
        shutil.copy2(file_path, dest)
        return str(dest)
    except Exception:
        return ""


def detect_format(file_path: str) -> str:
    """Detect file format from extension and content sniffing."""
    ext = os.path.splitext(file_path)[1].lower()

    if ext in (".ofx", ".qfx"):
        return "ofx"
    if ext == ".mt940" or ext == ".sta":
        return "mt940"
    if ext == ".csv":
        return "csv"
    if ext == ".pdf":
        return "pdf"
    if ext in (".jpg", ".jpeg", ".png", ".webp"):
        return "image"

    # Content sniffing
    try:
        with open(file_path, "rb") as f:
            header_bytes = f.read(8)
        if header_bytes.startswith(b"%PDF"):
            return "pdf"
        first_lines = read_text(file_path, limit=2000)  # BOM / UTF-16 / cp1252 aware
        if "OFXHEADER" in first_lines or "<OFX>" in first_lines:
            return "ofx"
        if first_lines.startswith(":20:") or ":60F:" in first_lines:
            return "mt940"
        if "," in first_lines or ";" in first_lines or "\t" in first_lines:
            return "csv"
    except Exception:
        pass

    return "unknown"


MAX_IMPORT_BYTES = 50 * 1024 * 1024  # 50 MB


def _resolve_source_accounts(normalized: list[dict], default_account_id: str) -> list[str]:
    """Per-row account routing (#8). For each normalized txn carrying a
    source_account name, resolve it against existing Finance Assistant
    accounts (case-insensitive exact match on name) and set txn["account_id"]
    to the match. Unresolved names are left on the default account_id.

    Returns the sorted list of distinct source_account names that did NOT
    resolve to an existing account — the caller surfaces these so SKILL.md
    can ask the user to map or create them before a real (non-dry-run) import.
    """
    from account_manager import list_accounts

    name_to_id = {}
    for acc in list_accounts():
        name = (acc.get("name") or "").strip().lower()
        if name:
            name_to_id[name] = acc["id"]

    unmapped = set()
    for txn in normalized:
        source_account = (txn.get("source_account") or "").strip()
        if not source_account:
            continue
        resolved = name_to_id.get(source_account.lower())
        if resolved:
            txn["account_id"] = resolved
        else:
            unmapped.add(source_account)

    return sorted(unmapped)


def _looks_like_old_version_overlap(rows: list[dict], existing: list[dict]) -> bool:
    """Heuristic for rows stored by v4.2.3: empty descriptions, or the same
    date + |amount| stored with the opposite sign (debits saved as income)."""
    dates = [str(r.get("date", ""))[:10] for r in rows]
    if not dates:
        return False
    lo, hi = min(dates), max(dates)
    stored = [e for e in existing if lo <= str(e.get("date", ""))[:10] <= hi]
    if any(not str(e.get("description") or "").strip() for e in stored):
        return True
    stored_amounts = set()
    for e in stored:
        try:
            stored_amounts.add((str(e.get("date", ""))[:10], round(float(e.get("amount", 0)), 2)))
        except (TypeError, ValueError):
            continue
    for r in rows:
        try:
            amt = round(float(r.get("amount", 0)), 2)
        except (TypeError, ValueError):
            continue
        if amt and (str(r.get("date", ""))[:10], -amt) in stored_amounts:
            return True
    return False


def import_file(
    file_path: str,
    account_id: str,
    format_hint: Optional[str] = None,
    currency: str = "EUR",
    dry_run: bool = True,
    keep_original: bool = True,
    route_by_account: bool = False,
) -> dict:
    """Import transactions from a file. Returns preview or import result.

    Args:
        keep_original: Copy the source file to the project .finance/originals/ when
            committing (default True; dry runs never copy). The copy is timestamped so repeated imports
            of the same file never overwrite each other. Set to False to skip.
        route_by_account: For multi-account-capable formats (Mint/Monarch/YNAB),
            resolve each row's own account name against existing accounts and
            import it there instead of stamping every row with `account_id`.
            Names that don't match an existing account fall back to
            `account_id` and are listed in the result's `unmapped_accounts` —
            the v3.14.0 preview-and-ask pattern applies to those, same as an
            unrouted multi-account file. Default off: existing single-account
            behavior is unchanged unless a caller opts in.
    """
    try:
        file_size = os.path.getsize(file_path)
        if file_size > MAX_IMPORT_BYTES:
            return {
                "error": f"File too large ({file_size / 1024 / 1024:.1f} MB). Maximum is 50 MB.",
                "file": file_path,
            }
    except OSError as exc:
        return {"error": f"Cannot access file: {exc}", "file": file_path}

    fmt = format_hint or detect_format(file_path)
    # Routed imports may not need the fallback account; they are checked per row below.
    routed = route_by_account and fmt == "csv"
    if not routed:
        error = check_import_account(account_id, dry_run)
        if error:
            return {"error": error, "file": file_path}

    # Preserve the original before any parsing so we always have the raw source
    keep = keep_original and not dry_run
    original_saved = _preserve_original(file_path) if keep and not routed else ""

    # For CSV, normalize_transactions() needs the SPECIFIC bank format (e.g.
    # "monarch"), not the generic container format ("csv") — Tier 1 transfer
    # detection (#8) looks up TRANSFER_CATEGORIES by this exact name.
    parser_format = fmt

    if fmt == "csv":
        from broker_importer import looks_like_broker, import_broker_csv
        if looks_like_broker(file_path):  # trade history, not a bank statement
            return import_broker_csv(file_path, account_id=account_id, currency=currency,
                                     dry_run=dry_run)

    multi_account_warning = None
    rows_skipped = None
    skipped_bad_amount = 0
    if fmt == "csv":
        from csv_importer import parse_csv, detect_source_accounts, detect_bank_format, count_data_rows
        bank_format = detect_bank_format(file_path)
        parser_format = bank_format or "csv"
        raw = parse_csv(file_path, bank_format=bank_format, currency=currency)
        data_rows = count_data_rows(file_path, bank_format)
        rows_skipped = max(0, data_rows - len(raw))
        skipped_bad_amount = getattr(raw, "skipped_bad_amount", 0)
        source_accounts = detect_source_accounts(file_path, bank_format)
        if len(source_accounts) > 1:
            if route_by_account:
                consequence = (
                    "Rows will be routed to each account by name — see "
                    "unmapped_accounts for any that don't match an existing account."
                )
            else:
                consequence = (
                    f"but ALL rows will be imported into '{account_id}'. "
                    "Transfers between these accounts will appear as unrelated income/expense. "
                    "Consider passing route_by_account=True, or splitting the file by account."
                )
            multi_account_warning = {
                "source_accounts": source_accounts,
                "message": (
                    f"This file spans {len(source_accounts)} accounts "
                    f"({', '.join(source_accounts[:5])}{'…' if len(source_accounts) > 5 else ''}) "
                    f"{consequence}"
                ),
            }
    elif fmt == "mt940":
        from mt940_importer import parse_mt940
        raw = parse_mt940(file_path)
    elif fmt == "ofx":
        from ofx_importer import parse_ofx
        raw = parse_ofx(file_path, currency=currency)
    elif fmt == "pdf":
        from pdf_importer import parse_pdf
        raw = parse_pdf(file_path, currency=currency)
    elif fmt == "image":
        from receipt_scanner import scan_to_transaction
        txn = scan_to_transaction(file_path, account_id)
        if "error" in txn.get("scan_result", {}):
            return {
                "error": txn["scan_result"]["error"],
                "file": file_path,
                "format": "image",
            }
        result = {
            "file": os.path.basename(file_path),
            "format": "image",
            "account_id": account_id,
            "currency": txn.get("currency", currency),
            "total_parsed": 1,
            "total_normalized": 1,
            "duplicates_removed": 0,
            "to_import": 1,
            "preview": [txn],
            "summary": build_summary(
                [{**txn, "type": txn.get("type", "expense"), "currency": txn.get("currency", currency),
                  "account_id": account_id}], [account_id]),
            "dry_run": dry_run,
            "scan_confidence": txn.get("scan_result", {}).get("confidence", "low"),
            "original_saved": original_saved,
        }
        if not dry_run:
            try:
                add_transaction(
                    date=txn["date"],
                    type=txn.get("type", "expense"),
                    amount=txn["amount"],
                    category=txn.get("category", "other_expense"),
                    description=txn.get("description", ""),
                    account_id=account_id,
                    currency=txn.get("currency", currency),
                    payee=txn.get("payee", ""),
                    tags=txn.get("tags", []),
                    import_source="image",
                )
            except ValueError as exc:
                return {"error": f"Scanned receipt has an unusable date: {exc}",
                        "file": file_path, "format": "image"}
            result["imported"] = 1
            result["dry_run"] = False
        return result
    else:
        # No built-in parser matched. Don't give up — this skill runs inside
        # Claude, so hand the raw content back for LLM extraction.
        from llm_import import prepare_extraction_request
        req = prepare_extraction_request(file_path, account_id, currency)
        req["original_saved"] = original_saved
        return req

    from transaction_normalizer import normalize_transactions
    normalized = normalize_transactions(raw, account_id, parser_format, currency)

    # A known format was detected but yielded nothing (odd layout, locale variant
    # the parser doesn't cover). Fall back to LLM extraction rather than silently
    # importing zero transactions.
    if not normalized:
        if routed:
            error = check_import_account(account_id, dry_run)
            if error:
                return {"error": error, "file": file_path}
        from llm_import import prepare_extraction_request
        req = prepare_extraction_request(file_path, account_id, currency)
        req["original_saved"] = original_saved
        req["note"] = f"'{fmt}' parser matched the file type but extracted 0 rows — using LLM fallback."
        return req

    unmapped_accounts: list[str] = []
    if route_by_account:
        unmapped_accounts = _resolve_source_accounts(normalized, account_id)
    if routed:
        for target in sorted({t.get("account_id", account_id) for t in normalized}) or [account_id]:
            error = check_import_account(target, dry_run)
            if error:
                return {"error": error, "file": file_path, "unmapped_accounts": unmapped_accounts}
        if keep:
            original_saved = _preserve_original(file_path)

    # Deduplicate against existing, grouped by the account each row will
    # actually land in (identical to the old single-account behavior when
    # route_by_account left every row on the default account_id — dedup
    # against the wrong account's history would both miss real duplicates
    # and misreport their count).
    #
    # Bank exports commonly span year boundaries (December → January). Load
    # every year that appears in the file so the in-memory dedup fallback
    # doesn't silently miss the other side. SQLite dedup path loads from all
    # years already; this matters when SQLite is unavailable.
    from datetime import date as _date
    def _valid_date(v):
        try:
            _date.fromisoformat(str(v)[:10])
            return len(str(v)) >= 10
        except ValueError:
            return False
    bad_date_rows = [t for t in normalized if not _valid_date(t.get("date"))]
    normalized = [t for t in normalized if _valid_date(t.get("date"))]
    by_account: dict[str, list[dict]] = {}
    for txn in normalized:
        by_account.setdefault(txn.get("account_id", account_id), []).append(txn)

    unique: list[dict] = []
    near_removed = 0
    overlap_accounts: list[str] = []
    for target_account, rows in by_account.items():
        years_in_file = set()
        for txn in rows:
            date_str = txn.get("date", "")
            if len(date_str) >= 4:
                try:
                    years_in_file.add(int(date_str[:4]))
                except ValueError:
                    continue
        if not years_in_file:
            years_in_file = {datetime.now().year}

        existing: list = []
        for yr in years_in_file:
            existing.extend(get_transactions(account_id=target_account, year=yr))
        if _looks_like_old_version_overlap(rows, existing):
            overlap_accounts.append(target_account)
        fresh = deduplicate(rows, existing, account_id=target_account)
        # Same date + amount as a stored row whose description was only reworded
        # (bank re-export, cleaned-up memo) is the same transaction.
        fresh_ids = {id(r) for r in fresh}
        exact_matched = [r for r in rows if id(r) not in fresh_ids]
        kept = drop_near_duplicates(fresh, existing, exact_matched)
        near_removed += len(fresh) - len(kept)
        unique.extend(kept)

    result = {
        "file": os.path.basename(file_path),
        "format": fmt,
        "account_id": account_id,
        "currency": currency,
        "total_parsed": len(raw),
        "total_normalized": len(normalized),
        "duplicates_removed": len(normalized) - len(unique) - near_removed,
        "near_duplicates_removed": near_removed,
        "skipped_bad_date": len(bad_date_rows),
        "to_import": len(unique),
        "preview": unique[:10],
        "summary": build_summary(unique, [account_id]),
        "dry_run": dry_run,
        "original_saved": original_saved,
    }
    if overlap_accounts:
        result["warnings"] = [
            "Possible overlap with data imported by an older version of this tool "
            f"(account(s): {', '.join(overlap_accounts)}). Some stored rows in this date "
            "range have an empty description or the opposite sign of rows in this file, "
            "so they may be counted twice. Review those transactions and consider deleting "
            "the old import before re-importing."
        ]
    currencies = sorted({t.get("currency") for t in unique if t.get("currency")})
    if len(currencies) > 1:
        result["currencies"] = currencies  # per-row currencies (Revolut/Wise multi-currency)
    if skipped_bad_amount:
        result["skipped_bad_amount"] = skipped_bad_amount
    if rows_skipped:
        result["rows_skipped"] = rows_skipped
        result["skip_note"] = (
            f"{rows_skipped} row(s) in the file didn't parse (bad dates, bad amounts, or "
            "encoding issues) and were silently excluded from total_parsed above."
        )
    if multi_account_warning:
        result["multi_account_warning"] = multi_account_warning
    if route_by_account:
        result["routed_by_account"] = True
        if unmapped_accounts:
            result["unmapped_accounts"] = unmapped_accounts

    # Per-import transfer residual counters (#8 roadmap sketch — mechanical
    # part only; the "compare flow-implied vs. stated balance change"
    # reconciliation half needs a separate design decision on period/
    # tolerance/surfacing, not built here). If this file's own transfer
    # rows fully pair up, their amounts should net close to zero per
    # currency; a residual signals the file is missing one side of some
    # transfer(s) — e.g. only one account of a multi-account statement was
    # imported. Computed on this batch alone, so it can't say whether a
    # transfer's OTHER leg exists in a prior import — that's what
    # transfer_matcher.link_tier2_transfers() checks after the fact.
    transfer_rows = [t for t in unique if t.get("type") == "transfer"]
    if transfer_rows:
        net_by_currency: dict = {}
        for t in transfer_rows:
            cur = t.get("currency", currency)
            net_by_currency[cur] = net_by_currency.get(cur, 0.0) + float(t.get("amount", 0))
        result["transfer_residual"] = {
            "transfer_count": len(transfer_rows),
            "net_by_currency": {c: round(v, 2) for c, v in net_by_currency.items()},
        }

    if not dry_run and unique:
        # One shared ref per import — no parser ever sets import_ref itself,
        # so this was always None in practice, making delete_import()
        # (undo-a-bad-import) impossible to target. Generated here, once,
        # regardless of what any row already carried.
        import_ref = str(uuid.uuid4())
        imported = 0
        for txn in unique:
            add_transaction(
                date=txn["date"],
                type=txn.get("type", "expense"),
                amount=txn["amount"],
                category=txn.get("category", "other_expense"),
                description=txn.get("description", ""),
                account_id=txn.get("account_id", account_id),
                currency=txn.get("currency", currency),
                payee=txn.get("payee", ""),
                tags=txn.get("tags", []),
                import_source=fmt,
                import_ref=import_ref,
            )
            imported += 1
        result["imported"] = imported
        result["import_ref"] = import_ref
        result["dry_run"] = False
        try:
            from budget_engine import refresh_budgets
            refresh_budgets(t["date"] for t in unique)
        except Exception:
            pass

        # Log import
        log = load_json(get_import_log_path(), default={"imports": []})
        log_entry = {
            "timestamp": datetime.now().isoformat(),
            "file": os.path.basename(file_path),
            "format": fmt,
            "account_id": account_id,
            "imported": imported,
        }
        if original_saved:
            log_entry["original_saved"] = original_saved
        log["imports"].append(log_entry)
        save_json(get_import_log_path(), log)

    return result


def sync_bank(days_back: int = 90) -> dict:
    """
    Trigger: user says "sync bank" or "sync transactions".
    Pulls latest transactions from all linked GoCardless accounts.
    """
    try:
        from bank_sync import sync_all
    except ImportError:
        import sys
        sys.path.insert(0, os.path.dirname(__file__))
        from bank_sync import sync_all
    return sync_all(days_back=days_back)


def import_folder(
    folder_path: str,
    account_id: str = "default",
    dry_run: bool = True,
    keep_original: bool = True,
) -> dict:
    """Import all supported files from a folder."""
    results = []
    for entry in sorted(os.listdir(folder_path)):
        full_path = os.path.join(folder_path, entry)
        if not os.path.isfile(full_path):
            continue
        fmt = detect_format(full_path)
        if fmt != "unknown":
            result = import_file(
                full_path, account_id,
                format_hint=fmt, dry_run=dry_run, keep_original=keep_original,
            )
            results.append(result)

    return {
        "folder": folder_path,
        "files_found": len(results),
        "results": results,
        "dry_run": dry_run,
    }
