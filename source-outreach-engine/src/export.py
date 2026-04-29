from __future__ import annotations

import html
import re
import sqlite3
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import format_datetime

from .utils import ensure_directory, slugify, write_csv

URL_PATTERN = re.compile(r"(https?://[^\s<]+)")


def _linkify_html(text: str) -> str:
    escaped = html.escape(text, quote=True)
    return URL_PATTERN.sub(
        lambda match: f'<a href="{match.group(1)}">{match.group(1)}</a>',
        escaped,
    )


def build_email_message(draft: dict, from_name: str, from_email: str) -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = draft["subject"]
    message["To"] = draft["email"]
    message["From"] = f"{from_name} <{from_email}>"
    message["Date"] = format_datetime(datetime.now(UTC))
    if draft.get("reply_target_message_id"):
        message["In-Reply-To"] = draft["reply_target_message_id"]
        message["References"] = draft["reply_target_message_id"]

    text_body = draft["body"]
    message.set_content(text_body)

    # Convert simple text to HTML
    html_paragraphs = []
    for para in text_body.split("\n\n"):
        para = para.strip()
        if not para:
            continue
        bullet_lines = [line.strip() for line in para.split("\n") if line.strip().startswith(("• ", "* "))]
        non_bullet_lines = [line.strip() for line in para.split("\n") if line.strip() and not line.strip().startswith(("• ", "* "))]
        if bullet_lines:
            if non_bullet_lines:
                intro_html = _linkify_html("\n".join(non_bullet_lines)).replace("\n", "<br>")
                html_paragraphs.append(f"<p>{intro_html}</p>")
            items = [item.lstrip("• *").strip() for item in bullet_lines]
            list_html = "<ul>" + "".join(f"<li>{_linkify_html(item)}</li>" for item in items) + "</ul>"
            html_paragraphs.append(list_html)
        else:
            # Standard paragraph with internal linebreaks preserved
            para_html = _linkify_html(para).replace("\n", "<br>")
            html_paragraphs.append(f"<p>{para_html}</p>")
            
    html_body = f"""<html>
  <body>
    {"".join(html_paragraphs)}
  </body>
</html>"""

    message.add_alternative(html_body, subtype='html')
    return message


def queued_drafts(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """
        SELECT d.*, c.email, c.contact_name, c.organization, camp.name AS campaign_name
        , ot.thread_status
        FROM drafts d
        JOIN contacts c ON c.id = d.contact_id
        LEFT JOIN outreach_threads ot ON ot.id = d.thread_id
        LEFT JOIN campaigns camp ON camp.id = d.campaign_id
        WHERE d.status IN ('queued', 'edited', 'approved', 'staged')
          AND d.status != 'archived'
        ORDER BY d.id ASC
        """
    ).fetchall()
    return [dict(row) for row in rows]


def export_drafts(conn: sqlite3.Connection, config) -> dict:
    drafts = queued_drafts(conn)
    csv_path = config.data_dir / "draft_queue.csv"
    eml_dir = ensure_directory(config.draft_output_dir)
    rows = []
    for draft in drafts:
        filename = f"{draft['id']:04d}-{slugify(draft.get('organization') or draft.get('email') or 'draft')}.eml"
        message = build_email_message(draft, config.default_from_name, config.default_from_email)
        (eml_dir / filename).write_bytes(message.as_bytes())
        rows.append(
            {
                "draft_id": draft["id"],
                "contact_id": draft["contact_id"],
                "campaign_type": draft["campaign_type"],
                "campaign_name": draft.get("campaign_name", ""),
                "thread_id": draft.get("thread_id"),
                "touch_type": draft.get("touch_type", ""),
                "thread_status": draft.get("thread_status", ""),
                "decision": draft["decision"],
                "status": draft["status"],
                "organization": draft.get("organization", ""),
                "contact_name": draft.get("contact_name", ""),
                "email": draft.get("email", ""),
                "subject": draft["subject"],
                "reason": draft.get("reason", ""),
                "eml_file": str(eml_dir / filename),
            }
        )
    write_csv(
        csv_path,
        rows,
        [
            "draft_id",
            "contact_id",
            "campaign_type",
            "campaign_name",
            "thread_id",
            "touch_type",
            "thread_status",
            "decision",
            "status",
            "organization",
            "contact_name",
            "email",
            "subject",
            "reason",
            "eml_file",
        ],
    )
    return {"count": len(rows), "csv_path": str(csv_path), "eml_dir": str(eml_dir)}
