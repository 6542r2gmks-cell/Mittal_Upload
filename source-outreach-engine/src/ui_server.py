from __future__ import annotations

import csv
import json
import logging
import threading
import webbrowser
from dataclasses import asdict, dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .actions import (
    archive_draft,
    approve_drafts,
    classify_thread_reply,
    close_thread,
    clear_decision_override,
    hold_draft,
    log_manual_outreach,
    merge_contacts,
    move_draft_to_review,
    mark_contact_bounced,
    mark_discovery_candidate_contact_form,
    promote_discovery_candidate,
    queue_followup_touch,
    reject_response_review,
    remap_response_review,
    confirm_response_review,
    regenerate_draft,
    reject_discovery_candidate,
    remove_draft_from_queue,
    review_discovery_organization,
    reopen_thread,
    return_contact_to_queue,
    return_draft_to_queue,
    save_draft,
    add_discovery_org_contact,
    set_decision_override,
    start_contact_form_assist,
    submit_contact_form_draft,
    suppress_discovery_organization,
    suppress_contact,
    unsuppress_contact,
    update_contact_fields,
    update_deal_tracker,
    swap_contact_email_and_requeue,
    update_discovery_candidate_fields,
    update_discovery_candidate_notes,
    update_discovery_candidate_state,
    update_reply_outcome,
)
from .config import load_config
from .db import connect, fetch_draft, init_db
from .draft_generator import generate_draft_content
from .llm import LLMCooldownError, LLMConfigurationError, LLMError
from .operations import get_operation, recent_operations, start_operation, startup_reconcile
from .ui_queries import (
    ModuleDescriptor,
    campaign_rows,
    discovery_candidate_detail,
    discovery_candidate_rows,
    discovery_run_rows,
    discovery_status_payload,
    discovery_source_rows,
    draft_rows,
    fetch_contact_detail,
    fetch_response_review_detail,
    fetch_thread_detail,
    form_queue_rows,
    module_descriptors,
    pipeline_rows,
    raw_csv_rows,
    raw_mail_rows,
    response_rows,
    summary_payload as query_summary_payload,
    suppression_rows,
    thread_touch_rows,
    ai_call_rows,
    today_queue_rows,
    workspace_rows,
)

LOGGER = logging.getLogger(__name__)


@dataclass(slots=True)
class DatasetDescriptor:
    name: str
    title: str
    kind: str
    source: str
    description: str
    group: str = "workspace"


def _static_dir() -> Path:
    return Path(__file__).resolve().parent / "static"


def _module_to_dataset(module: ModuleDescriptor) -> DatasetDescriptor:
    return DatasetDescriptor(module.name, module.title, "db", module.source, module.description, module.group)


def csv_file_descriptors(config) -> list[DatasetDescriptor]:
    descriptors: list[DatasetDescriptor] = []
    candidate_dirs = [config.data_dir, config.project_root.parent]
    seen_paths: set[Path] = set()
    for directory in candidate_dirs:
        if not directory.exists():
            continue
        for path in sorted(directory.glob("*.csv")):
            resolved = path.resolve()
            if resolved in seen_paths:
                continue
            seen_paths.add(resolved)
            relative = str(path.relative_to(config.project_root)) if path.is_relative_to(config.project_root) else path.name
            descriptors.append(
                DatasetDescriptor(
                    name=f"csv-{path.stem}",
                    title=path.stem.replace("_", " ").title(),
                    kind="csv",
                    source=relative,
                    description=f"CSV file: {relative}",
                    group="admin",
                )
            )
    return descriptors


def dataset_descriptors(config) -> list[DatasetDescriptor]:
    base = [_module_to_dataset(module) for module in module_descriptors()]
    base.append(
        DatasetDescriptor(
            "command-center",
            "Command Center",
            "db",
            "outreach_threads + contacts",
            "Legacy alias for the thread-first pipeline dataset.",
            "workspace",
        )
    )
    base.extend(
        [
            DatasetDescriptor("raw-sent", "Recent Sent Mail", "db", "sent_messages", "Recent synced sent mail rows.", "admin"),
            DatasetDescriptor("raw-inbox", "Recent Inbox Mail", "db", "inbox_messages", "Recent synced inbox mail rows.", "admin"),
        ]
    )
    return base + csv_file_descriptors(config)


def load_csv_rows(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(line for line in handle if line.strip())
        return [dict(row) for row in reader]


def dataset_payload(config, name: str) -> dict[str, Any]:
    conn = connect(config.db_path)
    try:
        init_db(conn)
        mapping = {
            "today-queue": today_queue_rows(conn, config=config),
            "pipeline": pipeline_rows(conn),
            "command-center": pipeline_rows(conn),
            "draft-studio": draft_rows(conn),
            "response-monitor": response_rows(conn),
            "form-queue": form_queue_rows(conn),
            "discovery-lab": discovery_candidate_rows(conn, config=config),
            "suppression-manager": suppression_rows(conn),
            "raw-sent": raw_mail_rows(conn, "sent"),
            "raw-inbox": raw_mail_rows(conn, "inbox"),
        }
    finally:
        conn.close()

    for descriptor in dataset_descriptors(config):
        if descriptor.name == name:
            if descriptor.kind == "csv":
                path = config.project_root / descriptor.source
                if not path.exists():
                    path = config.project_root.parent / descriptor.source
                rows = load_csv_rows(path)
            else:
                rows = mapping.get(name, [])
                if name == "command-center":
                    rows = [row for row in rows if row.get("decision") != "HOLD"]
                    for row in rows:
                        if row.get("workflow_stage") == "replied":
                            row["workflow_stage"] = "responded"
            return {
                "name": descriptor.name,
                "title": descriptor.title,
                "kind": descriptor.kind,
                "source": descriptor.source,
                "description": descriptor.description,
                "group": descriptor.group,
                "rows": rows,
            }
    raise KeyError(name)


def summary_payload(config) -> dict[str, Any]:
    return query_summary_payload(config)


def _json_ok(data: Any, status: int = HTTPStatus.OK) -> tuple[int, bytes]:
    return status, json.dumps({"ok": True, "data": data}, ensure_ascii=False).encode("utf-8")


def _json_error(code: str, message: str, details: Any = None, status: int = HTTPStatus.BAD_REQUEST) -> tuple[int, bytes]:
    return status, json.dumps({"ok": False, "error": {"code": code, "message": message, "details": details}}, ensure_ascii=False).encode("utf-8")


def _parse_json(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    length = int(handler.headers.get("Content-Length", "0") or "0")
    raw = handler.rfile.read(length) if length else b"{}"
    return json.loads(raw.decode("utf-8")) if raw else {}


def _send_response(handler: BaseHTTPRequestHandler, status: int, body: bytes, content_type: str = "application/json; charset=utf-8") -> None:
    handler.send_response(status)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _send_static(handler: BaseHTTPRequestHandler, filename: str, content_type: str) -> None:
    path = _static_dir() / filename
    if not path.exists():
        status, body = _json_error("not_found", f"Missing static asset: {filename}", status=HTTPStatus.NOT_FOUND)
        _send_response(handler, status, body)
        return
    _send_response(handler, HTTPStatus.OK, path.read_bytes(), content_type)


def create_handler(config):
    class Handler(BaseHTTPRequestHandler):
        server_version = "OutreachEngineUI/3.0"

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                if path == "/":
                    return _send_static(self, "index.html", "text/html; charset=utf-8")
                if path == "/favicon.ico":
                    return _send_response(self, HTTPStatus.NO_CONTENT, b"", "image/x-icon")
                if path == "/static/app.css":
                    return _send_static(self, "app.css", "text/css; charset=utf-8")
                if path == "/static/app.js":
                    return _send_static(self, "app.js", "application/javascript; charset=utf-8")
                if path == "/healthz":
                    status, body = _json_ok({"healthy": True})
                    return _send_response(self, status, body)
                if path == "/api/summary":
                    status, body = _json_ok(summary_payload(config))
                    return _send_response(self, status, body)
                if path == "/api/sync-status":
                    status, body = _json_ok(summary_payload(config).get("latest_sync_operation"))
                    return _send_response(self, status, body)
                if path == "/api/modules":
                    status, body = _json_ok([asdict(item) for item in module_descriptors()])
                    return _send_response(self, status, body)
                if path == "/api/datasets":
                    status, body = _json_ok([asdict(item) for item in dataset_descriptors(config)])
                    return _send_response(self, status, body)
                if path.startswith("/api/dataset/"):
                    payload = dataset_payload(config, path.split("/api/dataset/", 1)[1])
                    status, body = _json_ok(payload)
                    return _send_response(self, status, body)
                if path == "/api/workspace":
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        include_hold = parse_qs(parsed.query).get("include_hold", ["false"])[0].lower() == "true"
                        campaign_id = parse_qs(parsed.query).get("campaign_id", [""])[0]
                        rows = workspace_rows(conn, include_hold=include_hold, campaign_id=int(campaign_id) if campaign_id else None)
                        status, body = _json_ok(rows)
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path == "/api/pipeline":
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        include_hold = parse_qs(parsed.query).get("include_hold", ["false"])[0].lower() == "true"
                        campaign_id = parse_qs(parsed.query).get("campaign_id", [""])[0]
                        rows = pipeline_rows(conn, include_hold=include_hold, campaign_id=int(campaign_id) if campaign_id else None)
                        status, body = _json_ok(rows)
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path == "/api/today-queue":
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        status, body = _json_ok(today_queue_rows(conn, config=config))
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path == "/api/drafts":
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        status, body = _json_ok(draft_rows(conn))
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path == "/api/responses":
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        status, body = _json_ok(response_rows(conn))
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path == "/api/forms":
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        status, body = _json_ok(form_queue_rows(conn))
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path == "/api/suppressions":
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        status, body = _json_ok(suppression_rows(conn))
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path == "/api/discovery/runs":
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        status, body = _json_ok(discovery_run_rows(conn))
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path == "/api/discovery/status":
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        status, body = _json_ok(discovery_status_payload(conn, config))
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path == "/api/discovery/sources":
                    status, body = _json_ok(discovery_source_rows())
                    return _send_response(self, status, body)
                if path == "/api/discovery/candidates":
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        include_discarded = parse_qs(parsed.query).get("include_discarded", ["false"])[0].lower() == "true"
                        state = parse_qs(parsed.query).get("state", [""])[0] or None
                        source_type = parse_qs(parsed.query).get("source_type", [""])[0] or None
                        status, body = _json_ok(
                            discovery_candidate_rows(conn, include_discarded=include_discarded, state=state, source_type=source_type, config=config)
                        )
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/discovery/candidate/"):
                    candidate_id = int(path.rsplit("/", 1)[-1])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        status, body = _json_ok(discovery_candidate_detail(conn, candidate_id))
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path == "/api/campaigns":
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        status, body = _json_ok(campaign_rows(conn))
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path == "/api/operations":
                    status, body = _json_ok(recent_operations(config))
                    return _send_response(self, status, body)
                if path.startswith("/api/operation/"):
                    status, body = _json_ok(get_operation(config, int(path.rsplit("/", 1)[-1])))
                    return _send_response(self, status, body)
                if path.startswith("/api/contact/") and path.endswith("/detail"):
                    contact_id = int(path.split("/api/contact/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        status, body = _json_ok(fetch_contact_detail(conn, contact_id))
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/thread/") and path.endswith("/touches"):
                    thread_id = int(path.split("/api/thread/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        status, body = _json_ok(thread_touch_rows(conn, thread_id))
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/thread/"):
                    thread_id = int(path.rsplit("/", 1)[-1])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        status, body = _json_ok(fetch_thread_detail(conn, thread_id))
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/response-review/"):
                    review_id = int(path.rsplit("/", 1)[-1])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        status, body = _json_ok(fetch_response_review_detail(conn, review_id))
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/draft/"):
                    draft_id = int(path.rsplit("/", 1)[-1])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        status, body = _json_ok(fetch_draft(conn, draft_id))
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/preview-draft/"):
                    contact_id = int(path.split("/api/preview-draft/", 1)[1])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        contact = fetch_contact_detail(conn, contact_id)["contact"]
                        category = parse_qs(parsed.query).get("category", [""])[0] or None
                        existing = conn.execute(
                            """
                            SELECT *
                            FROM drafts
                            WHERE contact_id = ?
                              AND status NOT IN ('archived', 'sent_external', 'cancelled')
                            ORDER BY COALESCE(updated_at, created_at) DESC, id DESC
                            LIMIT 1
                            """,
                            (contact_id,),
                        ).fetchone()
                        if existing:
                            draft = fetch_draft(conn, int(existing["id"]))
                            status, body = _json_ok(
                                {
                                    "contact_id": contact_id,
                                    "draft_id": draft["id"],
                                    "subject": draft["subject"],
                                    "body": draft["body"],
                                    "campaign_type": draft["campaign_type"],
                                    "source_contact_method": draft.get("source_contact_method") or contact.get("source_contact_method") or ("contact_form" if contact.get("missing_email") else "email"),
                                    "prompt_version": draft.get("prompt_version"),
                                    "lint": draft.get("lint", []),
                                    "used_cache": True,
                                    "deterministic_fallback": False,
                                }
                            )
                            return _send_response(self, status, body)
                        content = generate_draft_content(contact, config, category_override=category)
                        status, body = _json_ok({
                            "contact_id": contact_id,
                            "subject": content.subject,
                            "body": content.body,
                            "campaign_type": content.campaign_type,
                            "source_contact_method": "contact_form" if contact.get("missing_email") else "email",
                            "prompt_version": content.prompt_version,
                            "lint": content.lint,
                            "used_cache": False,
                            "deterministic_fallback": bool(getattr(content, "deterministic_fallback", False)),
                        })
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path == "/api/raw/csv":
                    status, body = _json_ok(raw_csv_rows(config))
                    return _send_response(self, status, body)
                if path == "/api/raw/sent":
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        status, body = _json_ok(raw_mail_rows(conn, "sent"))
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path == "/api/raw/inbox":
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        status, body = _json_ok(raw_mail_rows(conn, "inbox"))
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path == "/api/ai-calls":
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        status, body = _json_ok(ai_call_rows(conn))
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
            except Exception as exc:
                if isinstance(exc, (LLMCooldownError, LLMConfigurationError)):
                    details = {}
                    if isinstance(exc, LLMCooldownError):
                        details = {
                            "retry_at": exc.retry_at.isoformat() if exc.retry_at else None,
                            "retry_after_seconds": exc.retry_after_seconds,
                        }
                    status, body = _json_error("llm_unavailable", str(exc), details=details, status=HTTPStatus.TOO_MANY_REQUESTS)
                    return _send_response(self, status, body)
                LOGGER.exception("GET failed for %s", path)
                status, body = _json_error("get_failed", str(exc))
                return _send_response(self, status, body)
            status, body = _json_error("not_found", "Not found", status=HTTPStatus.NOT_FOUND)
            _send_response(self, status, body)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            try:
                payload = _parse_json(self)
                if path == "/api/operations":
                    if "operation_type" not in payload:
                        status, body = _json_ok(recent_operations(config))
                        return _send_response(self, status, body)
                    operation = start_operation(config, str(payload["operation_type"]), dict(payload.get("payload") or {}))
                    status, body = _json_ok(operation, status=HTTPStatus.ACCEPTED)
                    return _send_response(self, status, body)
                if path.startswith("/api/contact/") and path.endswith("/update"):
                    contact_id = int(path.split("/api/contact/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        data = update_contact_fields(conn, contact_id, payload)
                        status, body = _json_ok(data)
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/contact/") and path.endswith("/swap-email-and-queue"):
                    contact_id = int(path.split("/api/contact/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        data = swap_contact_email_and_requeue(
                            conn,
                            config,
                            contact_id,
                            payload,
                            str(payload.get("reason") or "Returned to queue after swapping a bounced email"),
                        )
                        status, body = _json_ok(data)
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/contact/") and path.endswith("/return-to-queue"):
                    contact_id = int(path.split("/api/contact/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        data = return_contact_to_queue(conn, config, contact_id, str(payload.get("reason") or "Returned to queue from UI"))
                        status, body = _json_ok(data)
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/contact/") and path.endswith("/override"):
                    contact_id = int(path.split("/api/contact/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        set_decision_override(conn, contact_id, str(payload["decision"]), str(payload.get("reason") or "manual override"))
                        status, body = _json_ok({"contact_id": contact_id})
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/contact/") and path.endswith("/clear-override"):
                    contact_id = int(path.split("/api/contact/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        clear_decision_override(conn, contact_id)
                        status, body = _json_ok({"contact_id": contact_id})
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/contact/") and path.endswith("/suppress"):
                    contact_id = int(path.split("/api/contact/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        suppress_contact(conn, contact_id, str(payload.get("reason") or "Suppressed from UI"))
                        status, body = _json_ok({"contact_id": contact_id})
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/contact/") and path.endswith("/unsuppress"):
                    contact_id = int(path.split("/api/contact/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        unsuppress_contact(conn, contact_id)
                        status, body = _json_ok({"contact_id": contact_id})
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/contact/") and path.endswith("/manual-outreach"):
                    contact_id = int(path.split("/api/contact/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        log_manual_outreach(
                            conn,
                            contact_id,
                            str(payload.get("channel") or "contact_form"),
                            str(payload.get("subject") or ""),
                            str(payload.get("body") or ""),
                            str(payload.get("contact_url") or ""),
                            str(payload.get("notes") or ""),
                            status=str(payload.get("status") or "submitted"),
                        )
                        status, body = _json_ok({"contact_id": contact_id})
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/draft/") and path.endswith("/start-contact-form-assist"):
                    draft_id = int(path.split("/api/draft/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        data = start_contact_form_assist(
                            conn,
                            draft_id,
                            contact_url=str(payload.get("contact_url") or ""),
                        )
                        status, body = _json_ok(data)
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/contact/") and path.endswith("/deal"):
                    contact_id = int(path.split("/api/contact/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        result = update_deal_tracker(
                            conn,
                            contact_id,
                            stage=str(payload.get("stage") or "new"),
                            next_action=str(payload.get("next_action") or ""),
                            notes=str(payload.get("notes") or ""),
                        )
                        status, body = _json_ok(result)
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/contact/") and path.endswith("/mark-bounced"):
                    contact_id = int(path.split("/api/contact/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        data = mark_contact_bounced(conn, contact_id, str(payload.get("reason") or "Marked bounced from UI"))
                        status, body = _json_ok(data)
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/contact/") and path.endswith("/reply-outcome"):
                    contact_id = int(path.split("/api/contact/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        update_reply_outcome(
                            conn,
                            contact_id,
                            str(payload.get("outcome") or "needs_followup"),
                            notes=str(payload.get("notes") or ""),
                            followup_due_at=str(payload.get("followup_due_at") or ""),
                            next_action=str(payload.get("next_action") or ""),
                        )
                        status, body = _json_ok({"contact_id": contact_id})
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/thread/") and path.endswith("/queue-followup"):
                    thread_id = int(path.split("/api/thread/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        draft_id = queue_followup_touch(conn, thread_id)
                        status, body = _json_ok({"thread_id": thread_id, "draft_id": draft_id})
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/thread/") and path.endswith("/classify-reply"):
                    thread_id = int(path.split("/api/thread/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        classify_thread_reply(
                            conn,
                            thread_id,
                            str(payload.get("outcome") or "needs_followup"),
                            notes=str(payload.get("notes") or ""),
                            followup_due_at=str(payload.get("followup_due_at") or ""),
                            next_action=str(payload.get("next_action") or ""),
                        )
                        status, body = _json_ok({"thread_id": thread_id})
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/response-review/") and path.endswith("/confirm"):
                    review_id = int(path.split("/api/response-review/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        status, body = _json_ok(confirm_response_review(conn, review_id))
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/response-review/") and path.endswith("/remap"):
                    review_id = int(path.split("/api/response-review/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        status, body = _json_ok(
                            remap_response_review(
                                conn,
                                review_id,
                                contact_id=int(payload["contact_id"]) if payload.get("contact_id") else None,
                                thread_id=int(payload["thread_id"]) if payload.get("thread_id") else None,
                            )
                        )
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/response-review/") and path.endswith("/reject"):
                    review_id = int(path.split("/api/response-review/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        status, body = _json_ok(reject_response_review(conn, review_id, notes=str(payload.get("notes") or "")))
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/thread/") and path.endswith("/close"):
                    thread_id = int(path.split("/api/thread/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        close_thread(conn, thread_id)
                        status, body = _json_ok({"thread_id": thread_id})
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/thread/") and path.endswith("/reopen"):
                    thread_id = int(path.split("/api/thread/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        reopen_thread(conn, thread_id)
                        status, body = _json_ok({"thread_id": thread_id})
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path == "/api/contact/merge":
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        merged_id = merge_contacts(conn, int(payload["source_contact_id"]), int(payload["target_contact_id"]), config.plus_address_domains)
                        status, body = _json_ok({"contact_id": merged_id})
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/draft/") and path.endswith("/save"):
                    draft_id = int(path.split("/api/draft/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        data = save_draft(conn, draft_id, str(payload.get("subject") or ""), str(payload.get("body") or ""), status=str(payload.get("status") or "edited"))
                        status, body = _json_ok(data)
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/draft/") and path.endswith("/approve"):
                    draft_id = int(path.split("/api/draft/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        count = approve_drafts(conn, [draft_id])
                        status, body = _json_ok({"approved": count})
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/draft/") and path.endswith("/submit-contact-form"):
                    draft_id = int(path.split("/api/draft/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        data = submit_contact_form_draft(
                            conn,
                            draft_id,
                            subject=str(payload.get("subject") or ""),
                            body=str(payload.get("body") or ""),
                            contact_url=str(payload.get("contact_url") or ""),
                            notes=str(payload.get("notes") or ""),
                            status=str(payload.get("status") or "submitted"),
                        )
                        status, body = _json_ok(data)
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/draft/") and path.endswith("/regenerate"):
                    draft_id = int(path.split("/api/draft/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        data = regenerate_draft(conn, config, draft_id)
                        status, body = _json_ok(data)
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/draft/") and path.endswith("/archive"):
                    draft_id = int(path.split("/api/draft/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        data = archive_draft(conn, draft_id, str(payload.get("reason") or "Archived from Draft Studio"))
                        status, body = _json_ok(data)
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/draft/") and path.endswith("/remove"):
                    draft_id = int(path.split("/api/draft/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        data = remove_draft_from_queue(conn, draft_id, str(payload.get("reason") or "Removed from draft queue"))
                        status, body = _json_ok(data)
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/draft/") and path.endswith("/review"):
                    draft_id = int(path.split("/api/draft/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        data = move_draft_to_review(conn, draft_id, str(payload.get("reason") or "Moved to review from Draft Studio"))
                        status, body = _json_ok(data)
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/draft/") and path.endswith("/hold"):
                    draft_id = int(path.split("/api/draft/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        data = hold_draft(conn, draft_id, str(payload.get("reason") or "Held from Draft Studio"))
                        status, body = _json_ok(data)
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/draft/") and path.endswith("/queue"):
                    draft_id = int(path.split("/api/draft/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        data = return_draft_to_queue(conn, config, draft_id, str(payload.get("reason") or "Returned to queue from Draft Studio"))
                        status, body = _json_ok(data)
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path == "/api/drafts/approve":
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        count = approve_drafts(conn, [int(item) for item in payload.get("draft_ids") or []])
                        status, body = _json_ok({"approved": count})
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path == "/api/drafts/action":
                    action = str(payload.get("action") or "").strip().lower()
                    draft_ids = [int(item) for item in payload.get("draft_ids") or []]
                    reason = str(payload.get("reason") or "")
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        results = []
                        for draft_id in draft_ids:
                            if action == "review":
                                results.append(move_draft_to_review(conn, draft_id, reason or "Moved to review from batch action"))
                            elif action == "hold":
                                results.append(hold_draft(conn, draft_id, reason or "Held from batch action"))
                            elif action in {"archive", "remove"}:
                                results.append(archive_draft(conn, draft_id, reason or "Archived from batch action"))
                            elif action == "queue":
                                results.append(return_draft_to_queue(conn, config, draft_id, reason or "Returned to queue from batch action"))
                            else:
                                raise ValueError(f"Unsupported draft action: {action}")
                        status, body = _json_ok({"action": action, "count": len(results), "results": results})
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path == "/api/drafts/stage":
                    scope = str(payload.get("scope") or "selected")
                    operation = start_operation(
                        config,
                        "stage_drafts",
                        {
                            "draft_ids": [int(item) for item in payload.get("draft_ids") or []],
                            "dry_run": bool(payload.get("dry_run")),
                            "scope": scope,
                            "clear_imap_folder": bool(payload.get("clear_imap_folder")),
                        },
                    )
                    status, body = _json_ok(operation, status=HTTPStatus.ACCEPTED)
                    return _send_response(self, status, body)
                if path == "/api/discovery/run":
                    mode = str(payload.get("mode") or "").strip().lower()
                    operation_type = (
                        "daily_discovery_refill" if mode == "daily_refill"
                        else "auto_review_discovery" if mode == "auto_review"
                        else "discover"
                    )
                    operation = start_operation(
                        config,
                        operation_type,
                        {
                            "mode": mode or "manual",
                            "keywords": list(payload.get("keywords") or []),
                            "source_type": str(payload.get("source_type") or ""),
                            "source_name": str(payload.get("source_name") or ""),
                            "seed_input": str(payload.get("seed_input") or ""),
                            "candidate_ids": [int(item) for item in payload.get("candidate_ids") or []],
                            "limit": int(payload.get("limit") or 20),
                            "run_deeper": bool(payload.get("run_deeper")),
                        },
                    )
                    status, body = _json_ok(operation, status=HTTPStatus.ACCEPTED)
                    return _send_response(self, status, body)
                if path.startswith("/api/discovery/candidate/") and path.endswith("/promote"):
                    candidate_id = int(path.split("/api/discovery/candidate/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        result = promote_discovery_candidate(conn, config, candidate_id)
                        status, body = _json_ok(result)
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/discovery/candidate/") and path.endswith("/state"):
                    candidate_id = int(path.split("/api/discovery/candidate/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        update_discovery_candidate_state(conn, candidate_id, str(payload.get("state") or "pending"), str(payload.get("reason") or ""))
                        status, body = _json_ok({"candidate_id": candidate_id})
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/discovery/candidate/") and path.endswith("/notes"):
                    candidate_id = int(path.split("/api/discovery/candidate/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        update_discovery_candidate_notes(conn, candidate_id, str(payload.get("review_notes") or payload.get("notes") or ""))
                        status, body = _json_ok({"candidate_id": candidate_id})
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/discovery/candidate/") and path.endswith("/update"):
                    candidate_id = int(path.split("/api/discovery/candidate/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        candidate = update_discovery_candidate_fields(
                            conn,
                            candidate_id,
                            {
                                "email": str(payload.get("email") or ""),
                                "contact_name": str(payload.get("contact_name") or ""),
                                "organization": str(payload.get("organization") or ""),
                                "category": str(payload.get("category") or ""),
                                "subcategory": str(payload.get("subcategory") or ""),
                                "source_url": str(payload.get("source_url") or ""),
                                "review_notes": str(payload.get("review_notes") or payload.get("notes") or ""),
                            },
                        )
                        status, body = _json_ok({"candidate": candidate})
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/discovery/candidate/") and path.endswith("/mark-contact-form"):
                    candidate_id = int(path.split("/api/discovery/candidate/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        candidate = mark_discovery_candidate_contact_form(
                            conn,
                            candidate_id,
                            str(payload.get("reason") or "Marked as contact-form-ready from Discovery Lab"),
                        )
                        status, body = _json_ok({"candidate": candidate})
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/discovery/candidate/") and path.endswith("/add-contact"):
                    candidate_id = int(path.split("/api/discovery/candidate/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        candidate = add_discovery_org_contact(
                            conn,
                            candidate_id,
                            {
                                "email": str(payload.get("email") or ""),
                                "contact_name": str(payload.get("contact_name") or ""),
                                "organization": str(payload.get("organization") or ""),
                                "category": str(payload.get("category") or ""),
                                "subcategory": str(payload.get("subcategory") or ""),
                                "source_url": str(payload.get("source_url") or ""),
                                "review_notes": str(payload.get("review_notes") or ""),
                            },
                        )
                        status, body = _json_ok({"candidate": candidate})
                    except ValueError as exc:
                        status, body = _json_error(str(exc), status=HTTPStatus.BAD_REQUEST)
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path == "/api/discovery/organization/review":
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        affected = review_discovery_organization(
                            conn,
                            str(payload.get("organization") or ""),
                            str(payload.get("domain") or ""),
                            str(payload.get("reason") or "Organization reviewed and removed from the active Discovery Lab queue"),
                        )
                        status, body = _json_ok({"affected_candidates": affected})
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path == "/api/discovery/organization/suppress":
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        affected = suppress_discovery_organization(
                            conn,
                            str(payload.get("organization") or ""),
                            str(payload.get("domain") or ""),
                            str(payload.get("reason") or "Organization suppressed from Discovery Lab"),
                        )
                        status, body = _json_ok({"affected_candidates": affected})
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
                if path.startswith("/api/discovery/candidate/") and path.endswith("/reject"):
                    candidate_id = int(path.split("/api/discovery/candidate/", 1)[1].split("/", 1)[0])
                    conn = connect(config.db_path)
                    try:
                        init_db(conn)
                        reject_discovery_candidate(conn, candidate_id, str(payload.get("reason") or "Rejected from candidate inbox"), decision=str(payload.get("decision") or "rejected"))
                        status, body = _json_ok({"candidate_id": candidate_id})
                    finally:
                        conn.close()
                    return _send_response(self, status, body)
            except Exception as exc:
                if isinstance(exc, (LLMCooldownError, LLMConfigurationError)):
                    details = {}
                    if isinstance(exc, LLMCooldownError):
                        details = {
                            "retry_at": exc.retry_at.isoformat() if exc.retry_at else None,
                            "retry_after_seconds": exc.retry_after_seconds,
                        }
                    status, body = _json_error("llm_unavailable", str(exc), details=details, status=HTTPStatus.TOO_MANY_REQUESTS)
                    return _send_response(self, status, body)
                if isinstance(exc, LLMError):
                    status, body = _json_error("llm_generation_failed", str(exc), status=HTTPStatus.UNPROCESSABLE_ENTITY)
                    return _send_response(self, status, body)
                LOGGER.exception("POST failed for %s", path)
                status, body = _json_error("post_failed", str(exc))
                return _send_response(self, status, body)
            status, body = _json_error("not_found", "Not found", status=HTTPStatus.NOT_FOUND)
            _send_response(self, status, body)

        def log_message(self, format: str, *args) -> None:  # noqa: A003
            LOGGER.info("ui %s", format % args)

    return Handler


def serve_ui(config, host: str = "127.0.0.1", port: int = 8765, open_browser: bool = False) -> None:
    startup_reconcile(config)
    server = ThreadingHTTPServer((host, port), create_handler(config))
    url = f"http://{host}:{port}"
    print(f"Outreach Engine UI available at {url}")
    print("Press Ctrl+C to stop the server.")
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping UI server.")
    finally:
        server.server_close()


if __name__ == "__main__":
    serve_ui(load_config())
