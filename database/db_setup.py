import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "labvault.db"


def get_connection() -> sqlite3.Connection:
    """Return a SQLite connection with foreign keys enabled."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn

def _ensure_student_branch_column(conn: sqlite3.Connection) -> None:
    """Add branch column to existing SQLite DBs without losing data."""
    cols = {
        row["name"]
        for row in conn.execute("PRAGMA table_info(students)").fetchall()
    }
    if "branch" not in cols:
        conn.execute("ALTER TABLE students ADD COLUMN branch TEXT;")

def init_db() -> None:
    """Create tables for components, students, and issue/return logs."""
    schema_sql = """
    CREATE TABLE IF NOT EXISTS components (
        component_id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        category TEXT NOT NULL,
        total_qty INTEGER NOT NULL CHECK (total_qty >= 0),
        available_qty INTEGER NOT NULL CHECK (available_qty >= 0),
        location TEXT DEFAULT 'Main Lab',
        qr_path TEXT,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS students (
        prn TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        branch TEXT,
        division TEXT,
        email TEXT,
        phone TEXT
    );

    CREATE TABLE IF NOT EXISTS issue_logs (
        log_id INTEGER PRIMARY KEY AUTOINCREMENT,
        component_id TEXT NOT NULL,
        student_prn TEXT NOT NULL,
        quantity INTEGER NOT NULL CHECK (quantity > 0),
        issue_date TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        due_date TEXT NOT NULL,
        return_date TEXT,
        status TEXT NOT NULL DEFAULT 'ISSUED'
            CHECK (status IN ('ISSUED', 'RETURNED', 'OVERDUE', 'DAMAGED')),
        remarks TEXT,
        FOREIGN KEY (component_id) REFERENCES components(component_id),
        FOREIGN KEY (student_prn) REFERENCES students(prn)
    );
    """

    with get_connection() as conn:
        conn.executescript(schema_sql)
        _ensure_student_branch_column(conn)
        conn.commit()


def seed_sample_data() -> None:
    """Insert a few starter items if the components table is empty."""
    with get_connection() as conn:
        count = conn.execute("SELECT COUNT(*) FROM components").fetchone()[0]
        if count > 0:
            return

        sample_components = [
            ("CMP-UNO-01", "Arduino Uno R3", "Microcontroller", 15, 15, "Rack A1", None),
            ("CMP-ESP-01", "ESP32 DevKit", "Microcontroller", 10, 10, "Rack A2", None),
            ("CMP-SEN-01", "Ultrasonic Sensor HC-SR04", "Sensor", 25, 25, "Drawer B1", None),
            ("CMP-MM-01", "Digital Multimeter", "Instrument", 8, 8, "Cabinet C1", None),
        ]
        conn.executemany(
            """
            INSERT INTO components (
                component_id, name, category, total_qty, available_qty, location, qr_path
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            sample_components,
        )
        conn.commit()


if __name__ == "__main__":
    init_db()
    seed_sample_data()
    print(f"Database initialized at: {DB_PATH}")