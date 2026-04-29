from __future__ import annotations

import argparse
import time
from pathlib import Path

from .config import load_config
from .db import connect, get_stats, init_db
from .discovery import discover_targets
from .draft_generator import generate_drafts
from .draft_stager import stage_drafts
from .export import export_drafts
from .imap_client import IMAPClient
from .inbox_sync import sync_inbox
from .operations import get_operation, start_operation
from .prospect_importer import import_prospects, import_suppression
from .review import review_prospects
from .sent_sync import sync_sent_mail
from .ui_server import serve_ui
from .utils import load_text_lines, setup_logging
from .validation import CORE_TEST_MODULES, run_validation_loop


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="IMAP-based personal outreach assistant")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("init-db", help="Initialize the SQLite database")
    subparsers.add_parser("list-folders", help="List available IMAP folders")

    sync_parser = subparsers.add_parser("sync-sent", help="Sync sent mail from IMAP into SQLite")
    sync_parser.add_argument("--full-resync", action="store_true", help="Clear prior sent sync state and resync from scratch")
    sync_parser.add_argument("--since", help="Fallback since date in YYYY-MM-DD format")

    inbox_parser = subparsers.add_parser("sync-inbox", help="Sync inbox mail from IMAP and match responses")
    inbox_parser.add_argument("--full-resync", action="store_true", help="Clear prior inbox sync state and resync from scratch")
    inbox_parser.add_argument("--since", help="Fallback since date in YYYY-MM-DD format")

    import_parser = subparsers.add_parser("import-prospects", help="Import prospects CSV")
    import_parser.add_argument("path", help="Path to prospects CSV")

    suppression_parser = subparsers.add_parser("import-suppression", help="Import suppression CSV")
    suppression_parser.add_argument("path", help="Path to suppression CSV")

    discover_parser = subparsers.add_parser("discover-targets", help="Discover prospects from curated sources and manual seed URLs")
    discover_parser.add_argument("--keywords", nargs="*", default=[], help="One or more keyword searches")
    discover_parser.add_argument("--keyword-file", help="Path to a newline-delimited keyword file")
    discover_parser.add_argument(
        "--source-type",
        choices=["museums", "publications", "influencers", "educators", "advocacy", "government"],
        help="Curated source type to run",
    )
    discover_parser.add_argument("--source-name", help="Specific curated source name or key")
    discover_parser.add_argument("--seed-file", help="Path to a newline-delimited manual URL seed file")
    auto_review_parser = subparsers.add_parser("auto-review-discovery", help="Auto-check queued discovery candidates and write the result back into Discovery Lab")
    auto_review_parser.add_argument(
        "--source-type",
        choices=["museums", "publications", "influencers", "educators", "advocacy", "government"],
        help="Limit the auto-review pass to one discovery source family",
    )
    auto_review_parser.add_argument("--candidate-id", action="append", dest="candidate_ids", type=int, help="Specific discovery candidate id to auto-review")
    auto_review_parser.add_argument("--limit", type=int, default=20, help="Maximum queued candidates to auto-review")
    auto_review_parser.add_argument("--run-deeper", action="store_true", help="Follow more pages when validating the queued lead")
    subparsers.add_parser("daily-discovery-refill", help="Run the serialized daily discovery refill if the backlog is below target")
    subparsers.add_parser("admin-repair", help="Run explicit CRM repair/reconciliation operations")
    validate_parser = subparsers.add_parser("validate-workspace", help="Run compile, regression, and DB sanity validation checks")
    validate_parser.add_argument("--skip-compile", action="store_true", help="Skip Python source compilation checks")
    validate_parser.add_argument("--skip-tests", action="store_true", help="Skip the curated unittest regression suite")
    validate_parser.add_argument("--skip-db", action="store_true", help="Skip live database sanity checks")
    validate_parser.add_argument(
        "--module",
        action="append",
        dest="modules",
        help="Optional unittest module to run. Can be passed multiple times. Defaults to the core validation suite.",
    )

    subparsers.add_parser("review-prospects", help="Assign SEND/HOLD/REVIEW decisions")

    draft_parser = subparsers.add_parser("generate-drafts", help="Generate drafts from SEND review results")
    draft_parser.add_argument("--category", choices=["museum", "magazine", "influencer"], help="Override template category")
    draft_parser.add_argument("--dry-run", action="store_true", help="Show how many drafts would be created without inserting them")

    stage_parser = subparsers.add_parser("stage-drafts", help="Append queued drafts to the IMAP Drafts folder")
    stage_parser.add_argument("--dry-run", action="store_true", help="Write .eml files without appending drafts to IMAP")
    stage_parser.add_argument("--approved-all", action="store_true", help="Stage only approved, unstaged drafts")
    stage_parser.add_argument("--clear-imap-folder", action="store_true", help="Clear the IMAP Drafts folder before staging")
    subparsers.add_parser("restage-drafts", help="Approve all unstaged local drafts, clear IMAP Drafts, and republish the current batch")
    subparsers.add_parser("export-drafts", help="Export drafts to CSV and .eml files")
    subparsers.add_parser("show-stats", help="Show database statistics")
    ui_parser = subparsers.add_parser("serve-ui", help="Launch a local browser UI for reviews, drafts, CSVs, and lists")
    ui_parser.add_argument("--host", default="127.0.0.1", help="Host interface to bind to")
    ui_parser.add_argument("--port", type=int, default=8765, help="Local port for the UI server")
    ui_parser.add_argument("--open-browser", action="store_true", help="Open the UI in your default browser")
    return parser


def _load_keywords(args, config) -> list[str]:
    keywords = list(args.keywords or [])
    if args.keyword_file:
        keywords.extend(load_text_lines(Path(args.keyword_file)))
    return keywords or list(config.discovery_keywords_default)


def _load_seed_lines(args) -> list[str]:
    if not args.seed_file:
        return []
    return load_text_lines(Path(args.seed_file))


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    config = load_config()
    setup_logging(config.log_file)
    conn = connect(config.db_path)
    init_db(conn)

    if args.command == "init-db":
        print(f"Database initialized at {config.db_path}")
        return

    if args.command == "list-folders":
        with IMAPClient(config.imap_host, config.imap_port, config.imap_username, config.imap_password) as client:
            folders = client.list_folders()
        print("Available IMAP folders:")
        for folder in folders:
            print(f"- {folder}")
        print(f"Summary: {len(folders)} folders found")
        return

    if args.command == "sync-sent":
        result = sync_sent_mail(conn, config, full_resync=args.full_resync, since=args.since)
        print(f"Sent sync complete: messages_read={result['messages_read']} recipients_stored={result['recipients_stored']} last_uid={result['last_uid']}")
        return

    if args.command == "sync-inbox":
        result = sync_inbox(conn, config, full_resync=args.full_resync, since=args.since)
        print(
            "Inbox sync complete: "
            f"messages_read={result['messages_read']} messages_stored={result['messages_stored']} "
            f"responses_matched={result['responses_matched']} last_uid={result['last_uid']}"
        )
        return

    if args.command == "import-prospects":
        result = import_prospects(conn, config, args.path)
        print(f"Prospect import complete: inserted={result['inserted']} updated={result['updated']} path={result['path']}")
        return

    if args.command == "import-suppression":
        result = import_suppression(conn, args.path)
        print(f"Suppression import complete: inserted={result['inserted']} updated={result['updated']} path={result['path']}")
        return

    if args.command == "discover-targets":
        conn.close()
        operation = start_operation(
            config,
            "discover",
            {
                "keywords": _load_keywords(args, config),
                "source_type": args.source_type,
                "source_name": args.source_name,
                "seed_input": "\n".join(_load_seed_lines(args)),
            },
        )
        while operation["status"] == "running":
            time.sleep(1)
            operation = get_operation(config, operation["id"])
        if operation["status"] != "completed":
            error_message = operation.get("error", {}).get("message") or "Discovery failed"
            print(f"Discovery failed: {error_message}")
            return
        result = operation.get("summary", {}).get("result", {}).get("discovery", {})
        category_summary = ", ".join(f"{key}={value}" for key, value in sorted((result.get("categories") or {}).items()))
        print(
            "Discovery complete: "
            f"processed={result.get('processed', 0)} candidates={result.get('candidate_rows', 0)} new_targets={result.get('new_targets', 0)} "
            f"categories=[{category_summary}] "
            f"new_targets_csv={result.get('new_targets_path')} enriched_csv={result.get('enriched_path')}"
        )
        return

    if args.command == "daily-discovery-refill":
        conn.close()
        operation = start_operation(config, "daily_discovery_refill", {"mode": "daily_refill"})
        while operation["status"] == "running":
            time.sleep(1)
            operation = get_operation(config, operation["id"])
        if operation["status"] != "completed":
            error_message = operation.get("error", {}).get("message") or "Daily refill failed"
            print(f"Daily refill failed: {error_message}")
            return
        result = operation.get("summary", {}).get("result", {})
        print(
            "Daily discovery refill complete: "
            f"status={result.get('status', operation['status'])} "
            f"before={result.get('queue_org_count_before', 0)} "
            f"after={result.get('queue_org_count_after', 0)} "
            f"added={result.get('orgs_added', 0)}"
        )
        return

    if args.command == "auto-review-discovery":
        conn.close()
        operation = start_operation(
            config,
            "auto_review_discovery",
            {
                "mode": "auto_review",
                "source_type": args.source_type or "",
                "candidate_ids": list(args.candidate_ids or []),
                "limit": int(args.limit or 20),
                "run_deeper": bool(args.run_deeper),
            },
        )
        while operation["status"] == "running":
            time.sleep(1)
            operation = get_operation(config, operation["id"])
        if operation["status"] != "completed":
            error_message = operation.get("error", {}).get("message") or operation.get("error_message") or "Auto review failed"
            print(f"Auto review failed: {error_message}")
            raise SystemExit(1)
        result = operation.get("summary", {}).get("result", {})
        counts = result.get("counts", {})
        print(
            "Auto review complete: "
            f"processed={result.get('processed', 0)} total={result.get('total_candidates', 0)} "
            f"contact_form_ready={counts.get('contact_form_ready', 0)} "
            f"direct_contacts_added={counts.get('direct_contacts_added', 0)} "
            f"researching={counts.get('researching', 0)} "
            f"retry_later={counts.get('retry_later', 0)}"
        )
        return

    if args.command == "admin-repair":
        conn.close()
        operation = start_operation(config, "manual_admin_repair", {})
        while operation["status"] == "running":
            time.sleep(1)
            operation = get_operation(config, operation["id"])
        if operation["status"] != "completed":
            error_message = operation.get("error", {}).get("message") or "Admin repair failed"
            print(f"Admin repair failed: {error_message}")
            return
        result = operation.get("summary", {}).get("result", {})
        print(
            "Admin repair complete: "
            f"recovered_operations={result.get('recovered_operations', 0)} "
            f"deduped_drafts={result.get('deduped_drafts', 0)}"
        )
        return

    if args.command == "validate-workspace":
        modules = list(args.modules or CORE_TEST_MODULES)
        result = run_validation_loop(
            config,
            include_compile=not args.skip_compile,
            include_tests=not args.skip_tests,
            include_db=not args.skip_db,
            test_modules=modules,
        )
        print(f"Workspace validation: status={result['status']}")
        if "compile" in result["results"]:
            compile_result = result["results"]["compile"]
            print(
                "Compile checks: "
                f"status={compile_result['status']} files_checked={compile_result['files_checked']} "
                f"failures={len(compile_result['failures'])}"
            )
            for failure in compile_result["failures"][:10]:
                print(f"- {failure['path']}: {failure['error']}")
        if "tests" in result["results"]:
            test_result = result["results"]["tests"]
            print(
                "Regression suite: "
                f"status={test_result['status']} tests_run={test_result['tests_run']} "
                f"failures={test_result['failures']} errors={test_result['errors']}"
            )
            if test_result["status"] != "passed":
                print(test_result["output"])
        if "database" in result["results"]:
            db_result = result["results"]["database"]
            print(
                "Database checks: "
                f"status={db_result['status']} failed_checks={db_result['failed_checks']} "
                f"warning_checks={db_result['warning_checks']}"
            )
            for check in db_result["checks"]:
                prefix = "!" if check["status"] in {"failed", "warning"} else "-"
                print(f"{prefix} {check['name']}: {check['status']} | {check['summary']}")
        if result["status"] == "failed":
            raise SystemExit(1)
        return

    if args.command == "review-prospects":
        result = review_prospects(conn, config)
        counts = result["counts"]
        print("Review results preview:")
        for row in result["rows"][:10]:
            print(
                f"- {row['decision']:6} | {row['organization'] or row['email'] or 'unknown':40.40} | "
                f"{row['reason']}"
            )
        print(f"Summary: SEND={counts['SEND']} HOLD={counts['HOLD']} REVIEW={counts['REVIEW']} csv={result['output_path']}")
        return

    if args.command == "generate-drafts":
        result = generate_drafts(conn, config, category=args.category, dry_run=args.dry_run)
        print(
            f"Draft generation complete: created={result['created']} updated_existing={result['updated_existing']} archived={result.get('archived', 0)} dry_run={result['dry_run']}"
        )
        return

    if args.command == "stage-drafts":
        result = stage_drafts(
            conn,
            config,
            dry_run=args.dry_run,
            scope="approved_all" if args.approved_all else "selected",
            clear_imap_folder=args.clear_imap_folder,
        )
        print(
            f"Draft staging complete: success={result['success']} failure={result['failure']} "
            f"folder={result['folder']} dry_run={result['dry_run']} cleared={result['cleared']} scope={result['scope']}"
        )
        return

    if args.command == "restage-drafts":
        conn.close()
        operation = start_operation(config, "restage_current_drafts", {"clear_imap_folder": True})
        while operation["status"] == "running":
            time.sleep(1)
            operation = get_operation(config, operation["id"])
        summary = operation.get("summary", {}).get("result", {})
        staged = summary.get("staged", {})
        print(
            "Draft restage complete: "
            f"status={operation['status']} approved={summary.get('approved', 0)} "
            f"success={staged.get('success', 0)} failure={staged.get('failure', 0)} "
            f"cleared={staged.get('cleared', 0)} folder={staged.get('folder', config.drafts_folder)}"
        )
        return

    if args.command == "export-drafts":
        result = export_drafts(conn, config)
        print(f"Draft export complete: count={result['count']} csv={result['csv_path']} eml_dir={result['eml_dir']}")
        return

    if args.command == "show-stats":
        stats = get_stats(conn)
        prospect_count = conn.execute("SELECT COUNT(*) FROM contacts WHERE source != 'sent_sync'").fetchone()[0]
        print("Database stats:")
        print(f"- contacts: {stats['contacts']}")
        print(f"- sent_messages: {stats['sent_messages']}")
        print(f"- inbox_messages: {stats['inbox_messages']}")
        print(f"- response_matches: {stats['response_matches']}")
        print(f"- manual_outreach: {stats['manual_outreach']}")
        print(f"- prospects_imported: {prospect_count}")
        print(f"- suppression_entries: {stats['suppression_entries']}")
        print(f"- review_decisions: {stats['review_results']}")
        print(f"- drafts: {stats['drafts']}")
        print(f"- staged_drafts: {stats['staged_drafts']}")
        print(f"- discovery_runs: {stats['discovery_runs']}")
        return

    if args.command == "serve-ui":
        conn.close()
        serve_ui(config, host=args.host, port=args.port, open_browser=args.open_browser)
        return


if __name__ == "__main__":
    main()
