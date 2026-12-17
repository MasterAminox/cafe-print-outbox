"""SQLite print queue for offline checkouts. Use one connection per worker."""
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone


SCHEMA = """
CREATE TABLE IF NOT EXISTS print_jobs (
    id INTEGER PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK(kind IN ('customer','preparation')),
    printer TEXT NOT NULL,
    payload TEXT NOT NULL,
    width INTEGER NOT NULL CHECK(width BETWEEN 24 AND 80),
    state TEXT NOT NULL CHECK(state IN
        ('queued','dispatching','submitted','unknown','unconfigured')),
    attempts INTEGER NOT NULL DEFAULT 0,
    reviewed_retries INTEGER NOT NULL DEFAULT 0,
    driver_id TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
"""


def utcnow():
    return datetime.now(timezone.utc).isoformat()


def connect(path):
    conn = sqlite3.connect(path, isolation_level=None, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def transaction(conn):
    """Roll back statement failures and deferred errors raised at commit."""
    if conn.in_transaction:
        raise RuntimeError("Use the existing transaction instead of nesting")
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def initialize(conn):
    """Create the queue or add the confirmation timestamp to an RC1 queue."""
    with transaction(conn):
        conn.execute(SCHEMA)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(print_jobs)")}
        if "confirmed_at" not in columns:
            conn.execute("ALTER TABLE print_jobs ADD COLUMN confirmed_at TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS print_jobs_claim ON print_jobs(state,id)")


def enqueue(conn, key, kind, printer, payload, width=42):
    """Store a slip inside the checkout transaction. First destination wins."""
    if not conn.in_transaction:
        raise RuntimeError("Enqueue in the same transaction as the related sale")
    if not isinstance(key, str) or not key.strip():
        raise ValueError("Nonempty idempotency key required")
    if kind not in ("customer", "preparation"):
        raise ValueError("Invalid slip kind")
    if not isinstance(payload, str) or not payload.strip():
        raise ValueError("Nonempty receipt payload required")
    if type(width) is not int or not 24 <= width <= 80:
        raise ValueError("Width must be an integer from 24 to 80")
    if not isinstance(printer, str):
        raise ValueError("Printer must be a string (empty means unconfigured)")
    existing = conn.execute(
        "SELECT id,kind,payload,width FROM print_jobs WHERE idempotency_key=?", (key,)
    ).fetchone()
    if existing:
        if tuple(existing)[1:] != (kind, payload, width):
            raise ValueError("Key already used for a different document")
        return existing["id"]
    now = utcnow()
    printer = printer.strip()
    state = "queued" if printer else "unconfigured"
    return conn.execute(
        """INSERT INTO print_jobs
           (idempotency_key,kind,printer,payload,width,state,created_at,updated_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        (key, kind, printer, payload, width, state, now, now),
    ).lastrowid


def _driver_id(value):
    """Accept positive integers or bounded ASCII job tokens only."""
    if type(value) is int and value > 0:
        value = str(value)
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", value):
        if re.fullmatch(r"[0-9]+", value):
            if int(value) > 0:
                return value
        elif re.search(r"[A-Za-z]", value) and not re.fullmatch(
            r"(?:nan|inf|infinity|false|true|none|null|error|failed)", value, re.I
        ):
            return value
    raise ValueError("Driver did not return a valid submission ID")


def process_one(conn, submit):
    """Return the claimed job ID, or None if idle. Check get_job for the outcome."""
    with transaction(conn):
        job = conn.execute(
            "SELECT * FROM print_jobs WHERE state='queued' ORDER BY id LIMIT 1"
        ).fetchone()
        if job is None:
            return None
        attempt = job["attempts"] + 1
        conn.execute(
            """UPDATE print_jobs SET state='dispatching', attempts=?, updated_at=?,
               error=NULL WHERE id=?""",
            (attempt, utcnow(), job["id"]),
        )

    # Never hold the database write lock across a potentially slow printer call.
    payload = job["payload"]
    if job["reviewed_retries"]:
        payload = "DUPLICATE / REVIEWED RETRY\n" + payload
    try:
        driver_id = _driver_id(submit(job["printer"], payload, job["width"]))
    except Exception as exc:
        # Driver messages can include private receipt data.
        state, driver_id, error = "unknown", None, type(exc).__name__
    else:
        state, error = "submitted", None
    with transaction(conn):
        # A late result must never overwrite a newer attempt.
        changed = conn.execute(
            """UPDATE print_jobs SET state=?,driver_id=?,error=?,updated_at=?
               WHERE id=? AND state='dispatching' AND attempts=?""",
            (state, driver_id, error, utcnow(), job["id"], attempt),
        ).rowcount
        if changed != 1:
            raise RuntimeError("Dispatch state changed during submission. Check physical output.")
    return job["id"]


def recover_interrupted(conn):
    """Call at exclusive startup, with every worker stopped."""
    with transaction(conn):
        return conn.execute(
            """UPDATE print_jobs SET state='unknown',error='Interrupted dispatch',
               updated_at=? WHERE state='dispatching'""",
            (utcnow(),),
        ).rowcount


def pending_review(conn):
    """List unresolved jobs without exposing their receipt payloads."""
    rows = conn.execute(
        """SELECT id,kind,printer,state,attempts,error,updated_at FROM print_jobs
           WHERE state IN ('unknown','unconfigured') AND confirmed_at IS NULL
           ORDER BY id"""
    )
    return [dict(row) for row in rows]


def confirm_printed(conn, job_id, *, checked_physical_output=False):
    """Close an uncertain job when an operator has located the printed slip."""
    if checked_physical_output is not True:
        raise ValueError("Operator must verify the printed slip")
    with transaction(conn):
        now = utcnow()
        changed = conn.execute(
            """UPDATE print_jobs SET confirmed_at=?,updated_at=?
               WHERE id=? AND state='unknown' AND confirmed_at IS NULL""",
            (now, now, job_id),
        ).rowcount
        if changed != 1:
            raise ValueError("Only unresolved uncertain jobs can be confirmed")


def review_retry(conn, job_id, printer, *, checked_physical_output=False):
    """Queue one reviewed attempt. The host app enforces operator permissions."""
    if checked_physical_output is not True:
        raise ValueError("Operator must check physical output before retry")
    if not isinstance(printer, str) or not printer.strip():
        raise ValueError("Configure a printer before retry")
    with transaction(conn):
        changed = conn.execute(
            """UPDATE print_jobs SET state='queued',printer=?,error=NULL,updated_at=?,
               reviewed_retries=reviewed_retries + CASE WHEN state='unknown' THEN 1 ELSE 0 END
               WHERE id=? AND state IN ('unknown','unconfigured') AND confirmed_at IS NULL""",
            (printer.strip(), utcnow(), job_id),
        ).rowcount
        if changed != 1:
            raise ValueError("Only unresolved jobs may be retried")


def get_job(conn, job_id):
    """Show operator confirmation separately from the recorded driver state."""
    row = conn.execute("SELECT * FROM print_jobs WHERE id=?", (job_id,)).fetchone()
    if row is None:
        return None
    record = dict(row)
    if record["confirmed_at"] is not None:
        record["state"] = "confirmed"
    return record
