import sqlite3
from pathlib import Path


# ==========================================
# DATABASE CONFIGURATION
# ==========================================

BASE_DIR = Path(__file__).parent
DATABASE_NAME = BASE_DIR / "cowcare.db"


# ==========================================
# DATABASE CONNECTION
# ==========================================

def get_db_connection():

    conn = sqlite3.connect(DATABASE_NAME)

    conn.row_factory = sqlite3.Row

    conn.execute("PRAGMA foreign_keys = ON")

    return conn


# ==========================================
# CREATE AND UPDATE DATABASE TABLES
# ==========================================

def create_tables():

    conn = get_db_connection()
    cursor = conn.cursor()

    try:

        # ----------------------------------
        # USER ACCOUNTS
        # ----------------------------------

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL
                CHECK(role IN ('admin', 'owner'))
            )
        """)

        # ----------------------------------
        # REGISTERED COWS
        # ----------------------------------

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS cows (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER,
                cow_name TEXT NOT NULL,
                breed TEXT,
                age INTEGER,
                FOREIGN KEY (owner_id)
                REFERENCES users(id)
            )
        """)

        # ----------------------------------
        # SAFE DATABASE MIGRATION
        # ----------------------------------

        existing_columns = {
            row["name"]
            for row in cursor.execute(
                "PRAGMA table_info(cows)"
            ).fetchall()
        }

        new_columns = {
            "cow_code": "TEXT",
            "date_of_birth": "TEXT",
            "gender": "TEXT",
            "photo_filename": "TEXT",
            "created_at": "TEXT"
        }

        for column_name, column_type in new_columns.items():

            if column_name not in existing_columns:

                cursor.execute(
                    f"ALTER TABLE cows ADD COLUMN {column_name} {column_type}"
                )

        # ----------------------------------
        # UNIQUE COW IDENTIFICATION
        # ----------------------------------

        cursor.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS
            idx_cows_cow_code
            ON cows(cow_code)
            WHERE cow_code IS NOT NULL
        """)

        # ----------------------------------
        # OWNER SEARCH INDEX
        # ----------------------------------

        cursor.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_cows_owner_id
            ON cows(owner_id)
        """)

        # ----------------------------------
        # EMERGENCY REPORTS
        # ----------------------------------

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS emergency_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cow_reference TEXT NOT NULL,
                emergency_type TEXT NOT NULL,
                urgency TEXT NOT NULL
                CHECK(urgency IN ('Critical', 'High', 'Medium')),
                description TEXT NOT NULL,
                reported_by INTEGER,
                status TEXT DEFAULT 'Open',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (reported_by)
                REFERENCES users(id)
            )
        """)

        cursor.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_emergency_reports_reported_by
            ON emergency_reports(reported_by)
        """)

        # ----------------------------------
        # COW HEALTH RECORDS
        # ----------------------------------

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS health_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                cow_id INTEGER NOT NULL,
                record_type TEXT NOT NULL
                CHECK(record_type IN (
                    'health_status',
                    'vaccination',
                    'medical_history',
                    'checkup',
                    'health_observation'
                )),
                status TEXT,
                title TEXT NOT NULL,
                details TEXT,
                record_date TEXT NOT NULL,
                next_date TEXT,
                veterinarian TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (cow_id)
                REFERENCES cows(id)
                ON DELETE CASCADE
            )
        """)

        cursor.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_health_records_cow_id
            ON health_records(cow_id)
        """)

        # ----------------------------------
        # NOTIFICATIONS TABLE
        # ----------------------------------

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                emergency_report_id INTEGER,
                recipient_user_id INTEGER NOT NULL,
                message TEXT NOT NULL,
                priority TEXT NOT NULL,
                is_read INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

                FOREIGN KEY (emergency_report_id)
                    REFERENCES emergency_reports(id)
                    ON DELETE CASCADE,

                FOREIGN KEY (recipient_user_id)
                    REFERENCES users(id)
                    ON DELETE CASCADE
            )
        """)

        # ----------------------------------
        # FEEDBACK TABLE
        # ----------------------------------

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_id INTEGER NOT NULL,
                category TEXT NOT NULL,
                subject TEXT NOT NULL,
                message TEXT NOT NULL,
                status TEXT DEFAULT 'Pending'
                CHECK(status IN ('Pending', 'Reviewed', 'Resolved')),
                admin_reply TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,

                FOREIGN KEY (owner_id)
                REFERENCES users(id)
                ON DELETE CASCADE
            )
        """)

        cursor.execute("""
            CREATE INDEX IF NOT EXISTS
            idx_feedback_owner_id
            ON feedback(owner_id)
        """)

        # ----------------------------------
        # VETERINARY DOCTORS
        # ----------------------------------

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS veterinarians (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                qualification TEXT,
                specialization TEXT,
                phone TEXT NOT NULL,
                clinic_name TEXT,
                address TEXT,
                availability TEXT,
                status TEXT DEFAULT 'Active'
                CHECK(status IN ('Active', 'Inactive')),
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # ----------------------------------
        # BROADCAST MESSAGES TABLE
        # ----------------------------------

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS broadcast_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                sent_by INTEGER NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (sent_by) REFERENCES users(id)
            )
        """)

        # ----------------------------------
        # BROADCAST READ TRACKING
        # ----------------------------------

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS broadcast_reads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                broadcast_id INTEGER NOT NULL,
                owner_id INTEGER NOT NULL,
                read_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,

                UNIQUE (broadcast_id, owner_id),

                FOREIGN KEY (broadcast_id)
                    REFERENCES broadcast_messages(id)
                    ON DELETE CASCADE,

                FOREIGN KEY (owner_id)
                    REFERENCES users(id)
                    ON DELETE CASCADE
            )
        """)

        # ----------------------------------
        # COMMIT DATABASE CHANGES
        # ----------------------------------

        conn.commit()

        print("COWCARE AI database setup completed successfully.")

    except Exception as e:

        conn.rollback()

        print("Database error:", e)

        raise

    finally:

        conn.close()


# ==========================================
# RUN DATABASE SETUP
# ==========================================

if __name__ == "__main__":

    create_tables()
