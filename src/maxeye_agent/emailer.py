import html
import logging
import os
import smtplib
import sqlite3
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path

logger = logging.getLogger(__name__)


def send_report(db_path: Path, attachment: Path, *, max_attachment_bytes: int = 20_000_000) -> None:
    sender = os.environ.get("EMAIL_SENDER")
    password = os.environ.get("EMAIL_APP_PASSWORD")
    receiver = os.environ.get("EMAIL_RECEIVER")
    if not sender or not password or not receiver:
        raise RuntimeError("Email configuration is incomplete; set EMAIL_SENDER, EMAIL_APP_PASSWORD, EMAIL_RECEIVER")
    if not attachment.is_file():
        raise FileNotFoundError(f"Report attachment does not exist: {attachment}")
    if attachment.stat().st_size > max_attachment_bytes:
        raise ValueError(f"Report exceeds maximum attachment size ({max_attachment_bytes} bytes)")

    today = datetime.now(UTC).date().isoformat()
    key = f"maxeye-daily-report:{today}"
    with sqlite3.connect(db_path) as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS email_deliveries (
            report_date TEXT PRIMARY KEY, idempotency_key TEXT NOT NULL UNIQUE, status TEXT NOT NULL,
            attempted_at TEXT NOT NULL, delivered_at TEXT, error_summary TEXT)""")
        prior = conn.execute("SELECT status FROM email_deliveries WHERE report_date=?", (today,)).fetchone()
        if prior and prior[0] == "delivered":
            logger.info("Daily report already delivered for %s; skipping duplicate", today)
            return
        conn.execute("""INSERT INTO email_deliveries(report_date,idempotency_key,status,attempted_at)
            VALUES(?,?,?,?) ON CONFLICT(report_date) DO UPDATE SET status='sending',
            attempted_at=excluded.attempted_at,error_summary=NULL""",
            (today, key, "sending", datetime.now(UTC).isoformat()))
        row = conn.execute("SELECT COUNT(*), SUM(CASE WHEN score >= 70 THEN 1 ELSE 0 END) FROM opportunities").fetchone()
        total, high = row[0] or 0, row[1] or 0
        now = datetime.now(UTC)
        deadline_count = 0
        for (value,) in conn.execute("SELECT deadline_at FROM opportunities WHERE deadline_at IS NOT NULL"):
            try:
                deadline = datetime.fromisoformat(value.replace("Z", "+00:00"))
                if now <= deadline <= now + timedelta(days=14):
                    deadline_count += 1
            except (ValueError, AttributeError):
                continue
        new_count = conn.execute("SELECT discovered_count FROM collection_runs ORDER BY started_at DESC LIMIT 1").fetchone()
        new_count = new_count[0] if new_count else 0

    stamp = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    subject = f"MaxEye Tender Intelligence Report — {today}"
    text_body = (f"MaxEye tender report generated {stamp}.\n\nTotal opportunities: {total}\n"
                 f"New tenders: {new_count}\nHigh priority: {high}\nUpcoming deadlines: {deadline_count}\n")
    html_body = ("<html><body><h2>MaxEye Tender Intelligence Report</h2>"
                 f"<p>Generated {html.escape(stamp)}</p><ul><li>Total opportunities: {total}</li>"
                 f"<li>New tenders: {new_count}</li><li>High priority: {high}</li>"
                 f"<li>Upcoming deadlines: {deadline_count}</li></ul></body></html>")
    message = EmailMessage()
    message["Subject"], message["From"], message["To"] = subject, sender, receiver
    message.set_content(text_body)
    message.add_alternative(html_body, subtype="html")
    message.add_attachment(attachment.read_bytes(), maintype="application",
                           subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                           filename=attachment.name)
    try:
        with smtplib.SMTP("smtp.gmail.com", 587, timeout=30) as smtp:
            smtp.starttls()
            smtp.login(sender, password)
            smtp.send_message(message)
        with sqlite3.connect(db_path) as conn:
            conn.execute("UPDATE email_deliveries SET status='delivered',delivered_at=? WHERE report_date=?",
                         (datetime.now(UTC).isoformat(), today))
        logger.info("Daily report email delivered to configured recipient")
    except Exception as exc:
        # Avoid logging exception payloads from SMTP libraries, which may contain server details.
        with sqlite3.connect(db_path) as conn:
            conn.execute("UPDATE email_deliveries SET status='failed',error_summary=? WHERE report_date=?",
                         (type(exc).__name__, today))
        logger.exception("Report email delivery failed (%s)", type(exc).__name__)
        raise
