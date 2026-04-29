from __future__ import annotations

import sqlite3
import threading
import time
from typing import Any, Callable

from .db import (
    audit_reply_system,
    complete_operation,
    connect,
    create_operation,
    fetch_operation,
    init_db,
    recover_stale_operations,
    touch_operation,
    update_operation_progress,
)
from .discovery import auto_review_discovery_candidates, discover_targets, run_daily_discovery_refill
from .draft_generator import generate_drafts
from .draft_stager import cleanup_ineligible_active_drafts, draft_stage_preflight, stage_drafts
from .export import export_drafts
from .inbox_sync import sync_inbox
from .review import review_prospects
from .sent_sync import sync_sent_mail
from .actions import approve_drafts, auto_submit_contact_form_draft
from .utils import utc_now_iso

OPERATION_LOCK = threading.Lock()
OPERATION_TIMEOUTS = {
    "sync_workspace": 1800,
    "sync_sent": 900,
    "sync_inbox": 900,
    "review": 900,
    "rebuild_drafts": 1800,
    "stage_drafts": 900,
    "restage_current_drafts": 1200,
    "discover": 1800,
    "daily_discovery_refill": 1800,
    "auto_review_discovery": 1800,
    "manual_admin_repair": 1800,
    "audit_reply_system": 1200,
    "submit_contact_forms": 3600,
}

SYNC_STEP_LABELS = {
    "sync_sent": "Syncing sent mail",
    "sync_inbox": "Syncing inbox",
    "review": "Refreshing review state",
}


def _touch_operation_with_retry(
    conn,
    operation_id: int,
    *,
    attempts: int = 3,
    delay_seconds: float = 0.25,
) -> bool:
    for attempt in range(attempts):
        try:
            touch_operation(conn, operation_id)
            return True
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower():
                raise
            if attempt >= attempts - 1:
                return False
            time.sleep(delay_seconds)
    return False


def _sync_step_summary(step: str, result: dict[str, Any]) -> str:
    if step == "sync_sent":
        return f"Sent sync completed: {int(result.get('recipients_stored') or 0)} recipients stored across {int(result.get('messages_read') or 0)} messages."
    if step == "sync_inbox":
        return (
            f"Inbox sync completed: {int(result.get('messages_stored') or 0)} messages stored, "
            f"{int(result.get('responses_matched') or 0)} matched, "
            f"{int(result.get('responses_review_queued') or 0)} queued for review, "
            f"{int(result.get('responses_ignored_noise') or 0)} ignored as noise."
        )
    if step == "review":
        counts = result.get("counts") or {}
        send_count = int(counts.get("SEND") or 0)
        review_count = int(counts.get("REVIEW") or 0)
        hold_count = int(counts.get("HOLD") or 0)
        return f"Review completed: {send_count} send, {review_count} review, {hold_count} hold."
    return f"{step} completed."


def _push_sync_workspace_progress(
    conn,
    operation_id: int,
    started_at: str,
    steps: list[dict[str, Any]],
    *,
    current_step: str | None,
    overall_status: str,
    error_code: str | None = None,
    error_message: str | None = None,
    result: dict[str, Any] | None = None,
) -> None:
    summary = {
        "operation_type": "sync_workspace",
        "result": {
            "overall_status": overall_status,
            "started_at": started_at,
            "completed_at": utc_now_iso() if overall_status in {"completed", "partial_failure", "failed"} else None,
            "current_step": current_step,
            "steps": steps,
            **(result or {}),
        },
    }
    update_operation_progress(
        conn,
        operation_id,
        summary,
        status="running" if overall_status == "running" else overall_status,
        error_code=error_code,
        error_message=error_message,
    )


def _runner_sync_sent(conn, config, payload: dict[str, Any]) -> dict[str, Any]:
    return sync_sent_mail(conn, config, full_resync=bool(payload.get("full_resync")), since=payload.get("since") or None)


def _runner_sync_inbox(conn, config, payload: dict[str, Any]) -> dict[str, Any]:
    return sync_inbox(conn, config, full_resync=bool(payload.get("full_resync")), since=payload.get("since") or None)


def _runner_review(conn, config, payload: dict[str, Any]) -> dict[str, Any]:
    return review_prospects(conn, config)


def _runner_auto_review_discovery(conn, config, payload: dict[str, Any]) -> dict[str, Any]:
    operation_id = int(payload.get("__operation_id") or 0) or None
    started_at = str(payload.get("__operation_started_at") or utc_now_iso())

    def _progress(summary: dict[str, Any], *, status: str = "running") -> None:
        if not operation_id:
            return
        result = dict(summary)
        update_operation_progress(
            conn,
            operation_id,
            result,
            status=status,
        )

    return auto_review_discovery_candidates(
        conn,
        config,
        candidate_ids=[int(item) for item in payload.get("candidate_ids") or []],
        source_type=str(payload.get("source_type") or "").strip() or None,
        limit=int(payload.get("limit") or 20),
        run_deeper=bool(payload.get("run_deeper")),
        operation_id=operation_id,
        operation_started_at=started_at,
        progress_callback=_progress,
    )


def _runner_sync_workspace(conn, config, payload: dict[str, Any]) -> dict[str, Any]:
    operation_id = int(payload.get("__operation_id") or 0)
    started_at = str(payload.get("__operation_started_at") or utc_now_iso())
    steps: list[dict[str, Any]] = []
    final_result: dict[str, Any] = {}
    chain = [
        ("sync_sent", _runner_sync_sent),
        ("sync_inbox", _runner_sync_inbox),
        ("review", _runner_review),
    ]
    if operation_id:
        _push_sync_workspace_progress(conn, operation_id, started_at, steps, current_step="sync_sent", overall_status="running")
    for step_name, runner in chain:
        step_started_at = utc_now_iso()
        step_row = {
            "step": step_name,
            "label": SYNC_STEP_LABELS.get(step_name, step_name),
            "status": "running",
            "started_at": step_started_at,
            "completed_at": None,
            "summary": "",
            "error": None,
        }
        steps.append(step_row)
        if operation_id:
            _push_sync_workspace_progress(conn, operation_id, started_at, steps, current_step=step_name, overall_status="running")
        try:
            result = runner(conn, config, payload)
            step_row["status"] = "completed"
            step_row["completed_at"] = utc_now_iso()
            step_row["summary"] = _sync_step_summary(step_name, result)
            final_result[step_name] = result
            if operation_id:
                next_step = None
                if step_name != chain[-1][0]:
                    next_index = [item[0] for item in chain].index(step_name) + 1
                    next_step = chain[next_index][0]
                _push_sync_workspace_progress(conn, operation_id, started_at, steps, current_step=next_step, overall_status="running", result=final_result)
        except Exception as exc:
            step_row["status"] = "failed"
            step_row["completed_at"] = utc_now_iso()
            step_row["error"] = str(exc)
            step_row["summary"] = f"{SYNC_STEP_LABELS.get(step_name, step_name)} failed."
            final_result[step_name] = {}
            if step_name == "sync_sent":
                if operation_id:
                    _push_sync_workspace_progress(
                        conn,
                        operation_id,
                        started_at,
                        steps,
                        current_step=None,
                        overall_status="failed",
                        error_code="sync_workspace",
                        error_message=str(exc),
                        result=final_result,
                    )
                raise
            if operation_id:
                _push_sync_workspace_progress(
                    conn,
                    operation_id,
                    started_at,
                    steps,
                    current_step=None,
                    overall_status="partial_failure",
                    error_code="sync_workspace",
                    error_message=str(exc),
                    result=final_result,
                )
            return {
                "steps": steps,
                "overall_status": "partial_failure",
                "started_at": started_at,
                "completed_at": utc_now_iso(),
                "current_step": None,
                "error": str(exc),
                **final_result,
            }
    completed_at = utc_now_iso()
    if operation_id:
        _push_sync_workspace_progress(
            conn,
            operation_id,
            started_at,
            steps,
            current_step=None,
            overall_status="completed",
            result=final_result,
        )
    return {
        "steps": steps,
        "overall_status": "completed",
        "started_at": started_at,
        "completed_at": completed_at,
        "current_step": None,
        **final_result,
    }


def _runner_rebuild_drafts(conn, config, payload: dict[str, Any]) -> dict[str, Any]:
    campaign_type = payload.get("category") or None
    mode = str(payload.get("mode") or "").strip().lower()
    contact_ids = [int(item) for item in payload.get("contact_ids") or [] if str(item).strip()]
    thread_ids = [int(item) for item in payload.get("thread_ids") or [] if str(item).strip()]
    review_counts: dict[str, Any] | None

    if mode == "promoted_no_draft":
        review_counts = None
        generated = generate_drafts(
            conn,
            config,
            category=campaign_type,
            dry_run=False,
            contact_ids=contact_ids or None,
            thread_ids=thread_ids or None,
            only_missing_drafts=True,
            archive_ineligible=False,
        )
    else:
        review_result = review_prospects(conn, config)
        review_counts = review_result["counts"]
        generated = generate_drafts(conn, config, category=campaign_type, dry_run=False)
    exported = export_drafts(conn, config)
    return {
        "mode": mode or "full",
        "review": review_counts,
        "drafts": generated,
        "export": exported,
    }


def _runner_stage_drafts(conn, config, payload: dict[str, Any]) -> dict[str, Any]:
    draft_ids = payload.get("draft_ids") or []
    return stage_drafts(
        conn,
        config,
        dry_run=bool(payload.get("dry_run")),
        draft_ids=[int(item) for item in draft_ids],
        scope=str(payload.get("scope") or "selected"),
        clear_imap_folder=bool(payload.get("clear_imap_folder")),
    )


def _runner_restage_current_drafts(conn, config, payload: dict[str, Any]) -> dict[str, Any]:
    preflight_before = draft_stage_preflight(conn)
    cleanup = cleanup_ineligible_active_drafts(conn)
    rows = conn.execute(
        """
        SELECT id
        FROM drafts
        WHERE imap_draft_saved = 0
          AND status IN ('queued', 'edited', 'approved')
        ORDER BY id
        """
    ).fetchall()
    draft_ids = [int(row["id"]) for row in rows]
    approved = approve_drafts(conn, draft_ids) if draft_ids else 0
    preflight_after_approval = draft_stage_preflight(conn)
    staged = stage_drafts(
        conn,
        config,
        dry_run=bool(payload.get("dry_run")),
        scope="restage_active",
        clear_imap_folder=bool(payload.get("clear_imap_folder", True)),
    )
    return {
        "preflight_before": preflight_before,
        "cleanup": cleanup,
        "approved_draft_ids": draft_ids,
        "approved": approved,
        "preflight_after_approval": preflight_after_approval,
        "staged": staged,
    }


def _runner_discovery(conn, config, payload: dict[str, Any]) -> dict[str, Any]:
    keywords = payload.get("keywords") or []
    seed_text = str(payload.get("seed_input") or "")
    seed_lines = [line.strip() for line in seed_text.splitlines() if line.strip()]
    result = discover_targets(
        conn,
        config,
        keywords,
        source_type=str(payload.get("source_type") or "").strip() or None,
        source_name=str(payload.get("source_name") or "").strip() or None,
        seed_lines=seed_lines,
        run_deeper=bool(payload.get("run_deeper")),
    )
    review_result = review_prospects(conn, config)
    return {"discovery": result, "review": review_result["counts"]}


def _runner_daily_discovery_refill(conn, config, payload: dict[str, Any]) -> dict[str, Any]:
    return run_daily_discovery_refill(conn, config)


def _runner_manual_admin_repair(conn, config, payload: dict[str, Any]) -> dict[str, Any]:
    recovered = recover_stale_operations(conn)
    from .db import sync_outreach_threads, dedupe_active_drafts
    sync_outreach_threads(conn)
    deduped = dedupe_active_drafts(conn)
    return {"recovered_operations": recovered, "deduped_drafts": deduped, "status": "repaired"}


def _runner_audit_reply_system(conn, config, payload: dict[str, Any]) -> dict[str, Any]:
    from .db import sync_outreach_threads

    audit = audit_reply_system(conn)
    sync_outreach_threads(conn)
    return {"audit": audit, "status": "completed"}


def _contact_form_draft_ids(conn, payload: dict[str, Any]) -> list[int]:
    explicit = [int(item) for item in payload.get("draft_ids") or [] if str(item).strip()]
    if explicit:
        return explicit
    limit = max(1, int(payload.get("limit") or 10))
    rows = conn.execute(
        """
        SELECT d.id
        FROM drafts d
        JOIN outreach_threads ot ON ot.id = d.thread_id
        JOIN contacts c ON c.id = d.contact_id
        WHERE ot.source_contact_method = 'contact_form'
          AND d.status IN ('queued', 'edited', 'approved')
          AND COALESCE(c.source_url, '') != ''
        ORDER BY d.updated_at DESC, d.id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    return [int(row["id"]) for row in rows]


def _runner_submit_contact_forms(conn, config, payload: dict[str, Any]) -> dict[str, Any]:
    draft_ids = _contact_form_draft_ids(conn, payload)
    dry_run = bool(payload.get("dry_run"))
    results: list[dict[str, Any]] = []
    for draft_id in draft_ids:
        try:
            result = auto_submit_contact_form_draft(conn, config, draft_id, dry_run=dry_run)
        except Exception as exc:
            result = {
                "draft_id": draft_id,
                "status": "failed",
                "auto_submit_status": "failed",
                "reason": str(exc),
                "requires_user_assistance": True,
            }
        results.append(result)
    submitted = sum(1 for item in results if item.get("auto_submit_status") == "submitted")
    user_assistance = sum(1 for item in results if item.get("requires_user_assistance"))
    failed = sum(1 for item in results if item.get("auto_submit_status") == "failed")
    dry_run_passed = sum(1 for item in results if item.get("auto_submit_status") == "dry_run_passed")
    return {
        "status": "completed",
        "dry_run": dry_run,
        "draft_ids": draft_ids,
        "attempted": len(results),
        "submitted": submitted,
        "dry_run_passed": dry_run_passed,
        "needs_user_assistance": user_assistance,
        "failed": failed,
        "results": results,
        "summary": (
            f"Contact-form automation completed: {submitted} submitted, "
            f"{user_assistance} need user assistance, {failed} failed."
        ),
    }


RUNNERS: dict[str, Callable[[Any, Any, dict[str, Any]], dict[str, Any]]] = {
    "sync_workspace": _runner_sync_workspace,
    "sync_sent": _runner_sync_sent,
    "sync_inbox": _runner_sync_inbox,
    "review": _runner_review,
    "rebuild_drafts": _runner_rebuild_drafts,
    "stage_drafts": _runner_stage_drafts,
    "restage_current_drafts": _runner_restage_current_drafts,
    "discover": _runner_discovery,
    "daily_discovery_refill": _runner_daily_discovery_refill,
    "auto_review_discovery": _runner_auto_review_discovery,
    "manual_admin_repair": _runner_manual_admin_repair,
    "audit_reply_system": _runner_audit_reply_system,
    "submit_contact_forms": _runner_submit_contact_forms,
}


def _existing_running_discovery_operation(conn) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT id
        FROM operations
        WHERE operation_type IN ('discover', 'daily_discovery_refill', 'auto_review_discovery')
          AND status = 'running'
        ORDER BY id DESC
        LIMIT 1
        """
    ).fetchone()
    if row is None:
        return None
    return fetch_operation(conn, int(row["id"]))


def start_operation(config, operation_type: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    payload = payload or {}
    if operation_type not in RUNNERS:
        raise KeyError(f"Unsupported operation_type={operation_type}")

    seed_conn = connect(config.db_path)
    try:
        init_db(seed_conn)
        recover_stale_operations(seed_conn)
        if operation_type in {"discover", "daily_discovery_refill", "auto_review_discovery"}:
            existing = _existing_running_discovery_operation(seed_conn)
            if existing:
                return existing
        operation_id = create_operation(
            seed_conn,
            operation_type,
            payload,
            timeout_seconds=OPERATION_TIMEOUTS.get(operation_type, 900),
        )
        operation = fetch_operation(seed_conn, operation_id)
    finally:
        seed_conn.close()

    def _target() -> None:
        heartbeat_stop = threading.Event()

        def _heartbeat() -> None:
            while not heartbeat_stop.wait(10):
                heartbeat_conn = connect(config.db_path)
                try:
                    init_db(heartbeat_conn)
                    _touch_operation_with_retry(heartbeat_conn, operation_id)
                finally:
                    heartbeat_conn.close()

        heartbeat_thread = threading.Thread(target=_heartbeat, daemon=True, name=f"operation-heartbeat-{operation_id}")
        heartbeat_thread.start()
        with OPERATION_LOCK:
            conn = connect(config.db_path)
            try:
                init_db(conn)
                _touch_operation_with_retry(conn, operation_id)
                runner_payload = {**payload, "__operation_id": operation_id, "__operation_started_at": operation["started_at"]}
                result = RUNNERS[operation_type](conn, config, runner_payload)
                final_status = str(result.get("overall_status") or "completed") if operation_type == "sync_workspace" else "completed"
                complete_operation(conn, operation_id, {"operation_type": operation_type, "result": result}, status=final_status)
            except Exception as exc:
                failure_summary = {"operation_type": operation_type, "result": {}, "payload": payload}
                if operation_type == "sync_workspace":
                    try:
                        existing = fetch_operation(conn, operation_id)
                        existing_summary = existing.get("summary") or {}
                        if existing_summary:
                            failure_summary = existing_summary if "result" in existing_summary else {"operation_type": operation_type, "result": existing_summary}
                    except Exception:
                        pass
                complete_operation(
                    conn,
                    operation_id,
                    failure_summary,
                    status="failed",
                    error_code=operation_type,
                    error_message=str(exc),
                )
            finally:
                heartbeat_stop.set()
                conn.close()

    thread = threading.Thread(target=_target, daemon=True, name=f"operation-{operation_type}-{operation_id}")
    thread.start()

    fetch_conn = connect(config.db_path)
    try:
        init_db(fetch_conn)
        return fetch_operation(fetch_conn, operation_id)
    finally:
        fetch_conn.close()


def get_operation(config, operation_id: int) -> dict[str, Any]:
    conn = connect(config.db_path)
    try:
        init_db(conn)
        recover_stale_operations(conn)
        return fetch_operation(conn, operation_id)
    finally:
        conn.close()


def recent_operations(config, limit: int = 20) -> list[dict[str, Any]]:
    conn = connect(config.db_path)
    try:
        init_db(conn)
        recover_stale_operations(conn)
        rows = conn.execute("SELECT id FROM operations ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [fetch_operation(conn, row["id"]) for row in rows]
    finally:
        conn.close()


def startup_reconcile(config) -> dict[str, int]:
    conn = connect(config.db_path)
    try:
        init_db(conn)
        recovered = recover_stale_operations(conn)
        return {"recovered_operations": recovered}
    finally:
        conn.close()
