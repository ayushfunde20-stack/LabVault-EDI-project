from __future__ import annotations

from datetime import datetime, timedelta
from typing import Optional
import sqlite3

from database.db_setup import get_connection


def _normalize_date(date_str: str) -> str:
    """Validate and normalize YYYY-MM-DD (or ISO timestamp) strings."""
    cleaned = date_str.strip()
    try:
        return datetime.fromisoformat(cleaned).date().isoformat()
    except ValueError as exc:
        raise ValueError(f"Invalid date format '{date_str}'. Use YYYY-MM-DD.") from exc


def register_student(
    prn: str,
    name: str,
    branch: Optional[str] = None, 
    division: Optional[str] = None,
    email: Optional[str] = None,
    phone: Optional[str] = None,
    upsert: bool = True,
) -> dict:
    """Register a student (or update details if already present and upsert=True)."""
    prn_clean = prn.strip()
    name_clean = name.strip()
    if not prn_clean or not name_clean:
        raise ValueError("Student PRN and name are required.")

    branch_clean = branch.strip() if branch and branch.strip() else None
    division_clean = division.strip() if division and division.strip() else None

    with get_connection() as conn:
        if upsert:
            conn.execute(
                """
                INSERT INTO students (prn, name, branch, division, email, phone)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(prn) DO UPDATE SET
                    name = excluded.name,
                    branch = COALESCE(excluded.branch, students.branch),
                    division = COALESCE(excluded.division, students.division),
                    email = COALESCE(excluded.email, students.email),
                    phone = COALESCE(excluded.phone, students.phone)
                """,
                (prn_clean, name_clean, branch_clean, division_clean, email, phone),
            )
        else:
            conn.execute(
                """
                INSERT INTO students (prn, name, branch, division, email, phone)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (prn_clean, name_clean, branch_clean, division_clean, email, phone),
            )
        conn.commit()
        row = conn.execute("SELECT * FROM students WHERE prn = ?", (prn_clean,)).fetchone()
    return dict(row)


def add_component(
    component_id: str,
    name: str,
    category: str,
    total_qty: int,
    location: str = "Main Lab",
    qr_path: Optional[str] = None,
) -> dict:
    """Add a new hardware component to inventory."""
    cid = component_id.strip()
    if not cid or not name.strip() or not category.strip():
        raise ValueError("Component ID, name, and category are required.")
    if total_qty < 0:
        raise ValueError("total_qty cannot be negative.")

    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO components (
                component_id, name, category, total_qty, available_qty, location, qr_path
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (cid, name.strip(), category.strip(), total_qty, total_qty, location, qr_path),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM components WHERE component_id = ?", (cid,)
        ).fetchone()
    return dict(row)


def get_component(component_id: str) -> Optional[dict]:
    """Fetch a single component by ID."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM components WHERE component_id = ?", (component_id.strip(),)
        ).fetchone()
    return dict(row) if row else None


def list_components(search: Optional[str] = None, category: Optional[str] = None) -> list[dict]:
    """List components with optional keyword and category filtering."""
    query = "SELECT * FROM components WHERE 1=1"
    params: list[object] = []

    if category and category != "All":
        query += " AND category = ?"
        params.append(category)

    if search and search.strip():
        like = f"%{search.strip()}%"
        query += " AND (component_id LIKE ? OR name LIKE ? OR location LIKE ?)"
        params.extend([like, like, like])

    query += " ORDER BY name ASC"

    with get_connection() as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(r) for r in rows]


def refresh_overdue_logs() -> int:
    """Mark active ISSUED logs past their due_date as OVERDUE. Returns updated count."""
    today = datetime.now().date().isoformat()
    with get_connection() as conn:
        cur = conn.execute(
            """
            UPDATE issue_logs
            SET status = 'OVERDUE'
            WHERE status = 'ISSUED'
              AND return_date IS NULL
              AND date(due_date) < date(?)
            """,
            (today,),
        )
        conn.commit()
        return cur.rowcount


def issue_component(
    component_id: str,
    student_prn: str,
    quantity: int = 1,
    due_date: Optional[str] = None,
    remarks: Optional[str] = None,
) -> dict:
    """Issue hardware to a student and atomically decrement available stock."""
    cid = component_id.strip()
    prn = student_prn.strip()
    if quantity <= 0:
        raise ValueError("Quantity must be greater than 0.")

    due_iso = (
        _normalize_date(due_date)
        if due_date
        else (datetime.now().date() + timedelta(days=7)).isoformat()
    )

    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            comp = conn.execute(
                "SELECT * FROM components WHERE component_id = ?", (cid,)
            ).fetchone()
            if not comp:
                raise LookupError(f"Component '{cid}' not found.")

            student = conn.execute(
                "SELECT * FROM students WHERE prn = ?", (prn,)
            ).fetchone()
            if not student:
                raise LookupError(f"Student with PRN '{prn}' is not registered.")

            updated = conn.execute(
                """
                UPDATE components
                SET available_qty = available_qty - ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE component_id = ?
                  AND available_qty >= ?
                """,
                (quantity, cid, quantity),
            )
            if updated.rowcount == 0:
                raise ValueError(
                    f"Insufficient stock for '{cid}' (available: {comp['available_qty']}, requested: {quantity})."
                )

            cur = conn.execute(
                """
                INSERT INTO issue_logs (
                    component_id, student_prn, quantity, due_date, status, remarks
                ) VALUES (?, ?, ?, ?, 'ISSUED', ?)
                """,
                (cid, prn, quantity, due_iso, remarks),
            )
            log_id = cur.lastrowid
            conn.commit()
        except Exception:
            conn.rollback()
            raise

        log_row = conn.execute(
            "SELECT * FROM issue_logs WHERE log_id = ?", (log_id,)
        ).fetchone()
    return dict(log_row)


def return_component(
    log_id: int,
    status: str = "RETURNED",
    remarks: Optional[str] = None,
) -> dict:
    """Process a return or damage report and restore stock when appropriate."""
    valid_statuses = {"RETURNED", "DAMAGED"}
    target_status = status.strip().upper()
    if target_status not in valid_statuses:
        raise ValueError(f"Status must be one of {sorted(valid_statuses)}.")

    now_iso = datetime.now().isoformat(timespec="seconds")

    with get_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            log = conn.execute(
                "SELECT * FROM issue_logs WHERE log_id = ?", (log_id,)
            ).fetchone()
            if not log:
                raise LookupError(f"Issue log #{log_id} not found.")
            if log["status"] == "RETURNED":
                raise ValueError(f"Issue log #{log_id} has already been returned.")

            combined_remarks = log["remarks"]
            if remarks and remarks.strip():
                combined_remarks = (
                    f"{combined_remarks} | {remarks.strip()}"
                    if combined_remarks
                    else remarks.strip()
                )

            conn.execute(
                """
                UPDATE issue_logs
                SET status = ?,
                    return_date = ?,
                    remarks = ?
                WHERE log_id = ?
                """,
                (target_status, now_iso, combined_remarks, log_id),
            )

            # Restore available stock for normal returns; keep damaged units out of circulation
            # until an admin explicitly updates component totals/repair status.
            if target_status == "RETURNED":
                conn.execute(
                    """
                    UPDATE components
                    SET available_qty = MIN(total_qty, available_qty + ?),
                        updated_at = CURRENT_TIMESTAMP
                    WHERE component_id = ?
                    """,
                    (log["quantity"], log["component_id"]),
                )

            conn.commit()
        except Exception:
            conn.rollback()
            raise

        updated_log = conn.execute(
            "SELECT * FROM issue_logs WHERE log_id = ?", (log_id,)
        ).fetchone()
    return dict(updated_log)


def get_issue_logs(
    active_only: bool = False,
    overdue_only: bool = False,
    student_prn: Optional[str] = None,
) -> list[dict]:
    """Fetch joined issue logs with component and student names for UI/reports."""
    refresh_overdue_logs()

    query = """
        SELECT
            l.log_id,
            l.component_id,
            c.name AS component_name,
            l.student_prn,
            s.name AS student_name,
            s.branch AS student_branch,
            s.division,
            l.quantity,
            l.issue_date,
            l.due_date,
            l.return_date,
            l.status,
            l.remarks
        FROM issue_logs l
        JOIN components c ON c.component_id = l.component_id
        JOIN students s ON s.prn = l.student_prn
        WHERE 1=1
    """
    params: list[object] = []

    if active_only:
        query += " AND l.status IN ('ISSUED', 'OVERDUE')"
    if overdue_only:
        query += " AND l.status = 'OVERDUE'"
    if student_prn and student_prn.strip():
        query += " AND l.student_prn = ?"
        params.append(student_prn.strip())

    query += " ORDER BY l.log_id DESC"

    with get_connection() as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(r) for r in rows]


def get_inventory_summary() -> dict:
    """Return KPI counts for the Streamlit dashboard and EDI evaluation."""
    refresh_overdue_logs()
    with get_connection() as conn:
        totals = conn.execute(
            """
            SELECT
                COUNT(*) AS component_types,
                COALESCE(SUM(total_qty), 0) AS total_units,
                COALESCE(SUM(available_qty), 0) AS available_units
            FROM components
            """
        ).fetchone()
        active = conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN status = 'ISSUED' THEN 1 ELSE 0 END), 0) AS issued_count,
                COALESCE(SUM(CASE WHEN status = 'OVERDUE' THEN 1 ELSE 0 END), 0) AS overdue_count,
                COALESCE(SUM(CASE WHEN status = 'DAMAGED' THEN 1 ELSE 0 END), 0) AS damaged_count
            FROM issue_logs
            """
        ).fetchone()

    return {
        "component_types": totals["component_types"],
        "total_units": totals["total_units"],
        "available_units": totals["available_units"],
        "issued_logs": active["issued_count"],
        "overdue_logs": active["overdue_count"],
        "damaged_logs": active["damaged_count"],
    }


if __name__ == "__main__":
    student = register_student("12610001", "Test Student", division="A")
    print("Registered:", student)

    log = issue_component("CMP-UNO-01", "12610001", quantity=2)
    print("Issued:", log)

    returned = return_component(log["log_id"], status="RETURNED", remarks="OK")
    print("Returned:", returned)

    print("Summary:", get_inventory_summary())