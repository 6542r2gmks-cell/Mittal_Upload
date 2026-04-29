from __future__ import annotations

import io
import py_compile
import unittest
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .db import connect, contact_bounce_status, init_db
from .reply_filters import classify_reply_noise

CORE_TEST_MODULES = [
    "tests.test_smoke",
    "tests.test_discovery",
    "tests.test_operations",
    "tests.test_ui_server",
    "tests.test_validation",
]


@dataclass(slots=True)
class ValidationCheck:
    name: str
    status: str
    severity: str
    summary: str
    details: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "severity": self.severity,
            "summary": self.summary,
            "details": self.details,
        }


def compile_python_sources(project_root: Path, *, include_tests: bool = True) -> dict[str, Any]:
    roots = [project_root / "src"]
    if include_tests:
        roots.append(project_root / "tests")
    files: list[Path] = []
    for root in roots:
        if not root.exists():
            continue
        files.extend(sorted(root.rglob("*.py")))
    failures: list[dict[str, str]] = []
    for path in files:
        try:
            py_compile.compile(str(path), doraise=True)
        except py_compile.PyCompileError as exc:
            failures.append(
                {
                    "path": str(path),
                    "error": str(exc),
                }
            )
    return {
        "status": "passed" if not failures else "failed",
        "files_checked": len(files),
        "failures": failures,
    }


def run_unittest_validation(modules: list[str] | None = None, *, verbosity: int = 1) -> dict[str, Any]:
    module_names = list(modules or CORE_TEST_MODULES)
    loader = unittest.defaultTestLoader
    suite = loader.loadTestsFromNames(module_names)
    stream = io.StringIO()
    runner = unittest.TextTestRunner(stream=stream, verbosity=verbosity)
    result = runner.run(suite)
    return {
        "status": "passed" if result.wasSuccessful() else "failed",
        "modules": module_names,
        "tests_run": result.testsRun,
        "failures": len(result.failures),
        "errors": len(result.errors),
        "output": stream.getvalue(),
    }


def run_database_validation(config) -> dict[str, Any]:
    conn = connect(config.db_path)
    init_db(conn)
    try:
        checks: list[ValidationCheck] = []
        integrity_result = str(conn.execute("PRAGMA integrity_check").fetchone()[0] or "")
        checks.append(
            ValidationCheck(
                name="sqlite_integrity",
                status="passed" if integrity_result.lower() == "ok" else "failed",
                severity="error",
                summary="SQLite integrity check passed." if integrity_result.lower() == "ok" else "SQLite integrity check reported corruption.",
                details={"result": integrity_result},
            )
        )

        foreign_key_rows = conn.execute("PRAGMA foreign_key_check").fetchall()
        checks.append(
            ValidationCheck(
                name="foreign_keys",
                status="passed" if not foreign_key_rows else "failed",
                severity="error",
                summary="Foreign key constraints are clean." if not foreign_key_rows else "Foreign key violations were found.",
                details={"violations": [tuple(row) for row in foreign_key_rows[:25]], "count": len(foreign_key_rows)},
            )
        )

        stale_rows = conn.execute(
            "SELECT id, operation_type, started_at, heartbeat_at, timeout_seconds FROM operations WHERE status = 'running'"
        ).fetchall()
        stale: list[dict[str, Any]] = []
        now = datetime.now(UTC)
        for row in stale_rows:
            timeout_seconds = int(row["timeout_seconds"] or 900)
            heartbeat_raw = row["heartbeat_at"] or row["started_at"] or ""
            try:
                heartbeat = datetime.fromisoformat(str(heartbeat_raw))
            except ValueError:
                heartbeat = None
            if heartbeat is None:
                continue
            if heartbeat.tzinfo is None:
                heartbeat = heartbeat.replace(tzinfo=UTC)
            if (now - heartbeat).total_seconds() >= timeout_seconds:
                stale.append(
                    {
                        "id": int(row["id"]),
                        "operation_type": row["operation_type"],
                        "heartbeat_at": row["heartbeat_at"],
                        "timeout_seconds": timeout_seconds,
                    }
                )
        checks.append(
            ValidationCheck(
                name="stale_running_operations",
                status="passed" if not stale else "failed",
                severity="error",
                summary="No stale running operations were found." if not stale else "At least one running operation appears stale.",
                details={"count": len(stale), "operations": stale[:10]},
            )
        )

        reply_thread_mismatches = int(
            conn.execute(
                """
                SELECT COUNT(*)
                FROM response_matches rm
                JOIN outreach_threads ot ON ot.id = rm.thread_id
                WHERE rm.thread_id IS NOT NULL
                  AND COALESCE(rm.canonical_contact_id, rm.contact_id) != ot.contact_id
                """
            ).fetchone()[0]
            or 0
        )
        checks.append(
            ValidationCheck(
                name="reply_thread_ownership",
                status="passed" if reply_thread_mismatches == 0 else "failed",
                severity="error",
                summary="Reply matches point at the correct canonical thread owner." if reply_thread_mismatches == 0 else "Some reply matches do not agree with canonical thread ownership.",
                details={"mismatch_count": reply_thread_mismatches},
            )
        )

        ready_without_validation = int(
            conn.execute(
                """
                SELECT COUNT(*)
                FROM discovery_candidates
                WHERE state = 'ready_to_promote'
                  AND COALESCE(source_url, website_url, '') = ''
                """
            ).fetchone()[0]
            or 0
        )
        checks.append(
            ValidationCheck(
                name="discovery_validation_urls",
                status="passed" if ready_without_validation == 0 else "failed",
                severity="error",
                summary="Ready-to-promote discovery leads have validation URLs." if ready_without_validation == 0 else "Some ready-to-promote discovery leads are missing validation URLs.",
                details={"count": ready_without_validation},
            )
        )

        pending_noise = 0
        pending_review_rows = conn.execute(
            """
            SELECT irr.id, im.from_email, im.from_name, im.subject, im.body_snippet
            FROM inbound_reply_reviews irr
            JOIN inbox_messages im ON im.id = irr.inbox_message_id
            WHERE irr.review_state = 'pending'
            """
        ).fetchall()
        for row in pending_review_rows:
            noise = classify_reply_noise(
                from_email=row["from_email"],
                from_name=row["from_name"],
                subject=row["subject"],
                body_snippet=row["body_snippet"],
            )
            if noise["is_noise"]:
                pending_noise += 1
        checks.append(
            ValidationCheck(
                name="pending_reply_noise",
                status="passed" if pending_noise == 0 else "warning",
                severity="warning",
                summary="Pending reply review queue is free of obvious system noise." if pending_noise == 0 else "Pending reply review still contains obvious system noise.",
                details={"count": pending_noise},
            )
        )

        active_draft_contacts = conn.execute(
            """
            SELECT DISTINCT contact_id
            FROM drafts
            WHERE status NOT IN ('archived', 'sent_external', 'cancelled')
            """
        ).fetchall()
        bounced_with_active_drafts = 0
        for row in active_draft_contacts:
            if contact_bounce_status(conn, int(row["contact_id"])).get("is_bounced"):
                bounced_with_active_drafts += 1
        checks.append(
            ValidationCheck(
                name="bounced_contacts_with_active_drafts",
                status="passed" if bounced_with_active_drafts == 0 else "failed",
                severity="error",
                summary="No bounced contacts still have active drafts." if bounced_with_active_drafts == 0 else "Some bounced contacts still have active drafts attached.",
                details={"count": bounced_with_active_drafts},
            )
        )
    finally:
        conn.close()

    failed = [check for check in checks if check.status == "failed"]
    warnings = [check for check in checks if check.status == "warning"]
    return {
        "status": "failed" if failed else "warning" if warnings else "passed",
        "checks": [check.as_dict() for check in checks],
        "failed_checks": len(failed),
        "warning_checks": len(warnings),
    }


def run_validation_loop(
    config,
    *,
    include_compile: bool = True,
    include_tests: bool = True,
    include_db: bool = True,
    test_modules: list[str] | None = None,
) -> dict[str, Any]:
    results: dict[str, Any] = {}
    statuses: list[str] = []
    if include_compile:
        compile_result = compile_python_sources(config.project_root)
        results["compile"] = compile_result
        statuses.append(compile_result["status"])
    if include_tests:
        test_result = run_unittest_validation(test_modules)
        results["tests"] = test_result
        statuses.append(test_result["status"])
    if include_db:
        db_result = run_database_validation(config)
        results["database"] = db_result
        statuses.append(db_result["status"])

    overall_status = "passed"
    if any(status == "failed" for status in statuses):
        overall_status = "failed"
    elif any(status == "warning" for status in statuses):
        overall_status = "warning"
    return {
        "status": overall_status,
        "results": results,
    }
