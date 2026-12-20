from datetime import date, datetime, timedelta
import calendar
from flask import (
    Flask, render_template, request, redirect,
    url_for, session, jsonify, flash, send_file
)
from functools import wraps
from werkzeug.security import (
    check_password_hash, generate_password_hash
)
from database import get_db_connection, create_tables
from pathlib import Path
from PIL import Image
from ultralytics import YOLO
import numpy as np
import json
import base64
import uuid
import sqlite3
import os
import secrets
from io import BytesIO
from openpyxl import load_workbook, Workbook


# ==========================================
# APPLICATION CONFIGURATION
# ==========================================

app = Flask(__name__)

app.secret_key = (
    os.environ.get("COWCARE_SECRET_KEY")
    or secrets.token_hex(32)
)

app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024

create_tables()

BASE_DIR = Path(__file__).parent
YOLO_MODEL_PATH = BASE_DIR / "models" / "best.pt"
UPLOAD_DIR = BASE_DIR / "static" / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)


# ==========================================
# LOAD AI BREED MODEL (YOLO CLASSIFICATION)
# ==========================================

breed_model = YOLO(str(YOLO_MODEL_PATH))
breed_class_names = breed_model.names


def predict_breed_image(image):
    """Return top breed and confidence for a PIL RGB image."""
    result = breed_model.predict(source=image, verbose=False)[0]

    if result.probs is None:
        raise ValueError("The loaded model is not a classification model.")

    class_id = int(result.probs.top1)
    confidence = float(result.probs.top1conf.item()) * 100
    breed = breed_class_names[class_id]

    if confidence < 60:
        breed = "Unknown / Not confidently recognised"

    return breed, round(confidence, 2)
# ==========================================
# LOGIN PROTECTION
# ==========================================

def login_required(function):
    @wraps(function)
    def wrapper(*args, **kwargs):

        if "user_id" not in session:
            return redirect(url_for("login"))

        return function(*args, **kwargs)

    return wrapper

def role_required(required_role):
    def decorator(function):

        @wraps(function)
        @login_required
        def wrapper(*args, **kwargs):

            print("CURRENT SESSION ROLE:", session.get("role"))
            print("REQUIRED ROLE:", required_role)

            if session.get("role") != required_role:
                return "Access denied", 403

            return function(*args, **kwargs)


        return wrapper

    return decorator


# ==========================================
# HOME PAGE
# ==========================================

@app.route("/")
def home():
    if "user_id" in session:
        return redirect(url_for("dashboard"))

    return redirect(url_for("login"))


# ==========================================
# LOGIN
# ==========================================

@app.route("/login", methods=["GET", "POST"])
def login():

    if request.method == "POST":

        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        role = request.form.get("role", "").strip().lower()

        if role not in ("admin", "owner"):
            return render_template(
                "login.html",
                error="Please select a valid role."
            )

        conn = get_db_connection()

        try:
            user = conn.execute(
                "SELECT * FROM users WHERE email = ? AND role = ?",
                (email, role)
            ).fetchone()

        finally:
            conn.close()

        if user and check_password_hash(
            user["password_hash"], password
        ):

            session.clear()
            session["user_id"] = user["id"]
            session["name"] = user["name"]
            session["role"] = user["role"]

            return redirect(url_for("dashboard"))

        return render_template(
            "login.html",
            error="Invalid email, password or role."
        )

    return render_template("login.html")


# ==========================================
# OWNER REGISTRATION
# ==========================================

@app.route("/register", methods=["GET", "POST"])
def register():

    if request.method == "POST":

        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not name or not email or len(password) < 8:
            return render_template(
                "register.html",
                error="Enter all details. Password must be at least 8 characters."
            )

        password_hash = generate_password_hash(password)

        conn = get_db_connection()

        try:
            conn.execute(
                """
                INSERT INTO users
                (name, email, password_hash, role)
                VALUES (?, ?, ?, ?)
                """,
                (name, email, password_hash, "owner")
            )

            conn.commit()

            return render_template(
                "login.html",
                success="Registration successful! Please login."
            )

        except sqlite3.IntegrityError:

            return render_template(
                "register.html",
                error="This email is already registered."
            )

        finally:
            conn.close()

    return render_template("register.html")

# ==========================================
# ONE-TIME ADMIN SETUP
# ==========================================

@app.route("/setup-admin", methods=["GET", "POST"])
def setup_admin():

    setup_key = os.environ.get("COWCARE_ADMIN_SETUP_KEY")

    if not setup_key:
        return "Admin setup is not configured.", 503

    conn = get_db_connection()

    try:
        admin_exists = conn.execute(
            "SELECT id FROM users WHERE role = 'admin' LIMIT 1"
        ).fetchone()

        if admin_exists:
            return "Admin account already exists. Setup is closed.", 403

        if request.method == "POST":

            submitted_key = request.form.get("setup_key", "")

            if not secrets.compare_digest(submitted_key, setup_key):
                return render_template(
                    "admin_setup.html",
                    error="Invalid setup key."
                ), 403

            name = request.form.get("name", "").strip()
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")

            if not name or not email or len(password) < 12:
                return render_template(
                    "admin_setup.html",
                    error="Complete all fields. Password must be at least 12 characters."
                )

            password_hash = generate_password_hash(password)

            conn.execute(
                """
                INSERT INTO users
                (name, email, password_hash, role)
                VALUES (?, ?, ?, 'admin')
                """,
                (name, email, password_hash)
            )

            conn.commit()

            return redirect(url_for("login"))

        return render_template("admin_setup.html")

    finally:
        conn.close()



# ==========================================
# LOGOUT
# ==========================================

@app.route("/logout")
def logout():

    session.clear()

    return redirect(url_for("login"))

# ==========================================
# DASHBOARD
# ==========================================

@app.route("/dashboard")
@login_required
def dashboard():

    conn = get_db_connection()

    try:
        if session.get("role") == "admin":
            reports = conn.execute("""
                SELECT *
                FROM emergency_reports
                ORDER BY created_at DESC
            """).fetchall()
        else:
            reports = conn.execute("""
                SELECT *
                FROM emergency_reports
                WHERE reported_by = ?
                ORDER BY created_at DESC
            """, (session["user_id"],)).fetchall()

        total_emergencies = len(reports)

        unread_messages = 0

        if session.get("role") == "owner":
            unread_messages = conn.execute("""
                SELECT COUNT(*)
                FROM broadcast_messages b
                LEFT JOIN broadcast_reads r
                    ON b.id = r.broadcast_id
                    AND r.owner_id = ?
                WHERE r.id IS NULL
            """, (session["user_id"],)).fetchone()[0]

        critical_cases = sum(
            1 for report in reports
            if report["urgency"] == "Critical"
            and report["status"] != "Resolved"
        )

        open_cases = sum(
            1 for report in reports
            if report["status"] == "Open"
        )

        high_cases = sum(
            1 for report in reports
            if report["urgency"] == "High"
            and report["status"] != "Resolved"
        )

        medium_cases = sum(
            1 for report in reports
            if report["urgency"] == "Medium"
            and report["status"] != "Resolved"
        )

        recent_emergencies = reports[:5]

        return render_template(
            "dashboard.html",
            username=session.get("name"),
            role=session.get("role"),
            unread_messages=unread_messages,
            total_emergencies=total_emergencies,
            critical_cases=critical_cases,
            open_cases=open_cases,
            recent_emergencies=recent_emergencies,
            high_cases=high_cases,
            medium_cases=medium_cases
        )

    finally:
        conn.close()

# ==========================================
# CAMERA DETECTION
# ==========================================

@app.route("/camera")
@login_required
def camera():

    return render_template("camera.html")


# ==========================================
# ALL COWS
# ==========================================

# ==========================================
# INDIVIDUAL COW PROFILE
# ==========================================

@app.route("/cow/<int:cow_id>")
@login_required
def cow_profile(cow_id):

    conn = get_db_connection()

    try:
        if session["role"] == "admin":
            cow = conn.execute(
                """
                SELECT cows.*, users.name AS owner_name
                FROM cows
                LEFT JOIN users ON cows.owner_id = users.id
                WHERE cows.id = ?
                """,
                (cow_id,)
            ).fetchone()

        else:
            cow = conn.execute(
                """
                SELECT *
                FROM cows
                WHERE id = ? AND owner_id = ?
                """,
                (cow_id, session["user_id"])
            ).fetchone()

        if cow is None:
            return "Cow not found or access denied.", 404

        return render_template(
            "cow_profile.html",
            cow=cow,
            role=session["role"]
        )

    finally:
        conn.close()



# ==========================================
# ALL COWS MANAGEMENT
# ==========================================

@app.route("/cows", methods=["GET", "POST"])
@login_required
def cows():

    conn = get_db_connection()

    try:

        if request.method == "POST":

            cow_code = request.form.get("cow_code", "").strip()
            cow_name = request.form.get("cow_name", "").strip()
            breed = request.form.get("breed", "").strip()
            date_of_birth = request.form.get("date_of_birth", "")
            gender = request.form.get("gender", "")

            if not cow_code or not cow_name:
                return render_template(
                    "cows.html",
                    cows=[],
                    role=session["role"],
                    error="Cow ID and cow name are required."
                )

            if gender not in ("Male", "Female"):
                return render_template(
                    "cows.html",
                    cows=[],
                    role=session["role"],
                    error="Please select a valid gender."
                )

            # Calculate age from date of birth
            age = None

            if date_of_birth:
                from datetime import date

                try:
                    birth_date = date.fromisoformat(date_of_birth)

                    if birth_date > date.today():
                        raise ValueError("Birth date cannot be in the future.")

                    today = date.today()
                    age = today.year - birth_date.year - (
                        (today.month, today.day) <
                        (birth_date.month, birth_date.day)
                    )

                except ValueError:
                    return render_template(
                        "cows.html",
                        cows=[],
                        role=session["role"],
                        error="Please enter a valid date of birth."
                    )

            # Validate and save optional photo
            photo_filename = None
            photo = request.files.get("cow_photo")

            if photo and photo.filename:

                from PIL import UnidentifiedImageError

                try:
                    image = Image.open(photo.stream)
                    image.verify()
                    photo.stream.seek(0)

                    image = Image.open(photo.stream).convert("RGB")

                    photo_filename = f"{uuid.uuid4().hex}.jpg"
                    photo_path = UPLOAD_DIR / photo_filename
                    image.save(photo_path, "JPEG")

                except (UnidentifiedImageError, OSError):
                    return render_template(
                        "cows.html",
                        cows=[],
                        role=session["role"],
                        error="Please upload a valid image."
                    )

            try:

                conn.execute(
                    """
                    INSERT INTO cows
                    (
                        owner_id,
                        cow_name,
                        breed,
                        age,
                        cow_code,
                        date_of_birth,
                        gender,
                        photo_filename,
                        created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                    """,
                    (
                        session["user_id"],
                        cow_name,
                        breed,
                        age,
                        cow_code,
                        date_of_birth or None,
                        gender,
                        photo_filename
                    )
                )

                conn.commit()

            except sqlite3.IntegrityError:

                if photo_filename:
                    photo_path = UPLOAD_DIR / photo_filename
                    if photo_path.exists():
                        photo_path.unlink()

                cow_list = conn.execute(
                    """
                    SELECT * FROM cows
                    WHERE owner_id = ?
                    ORDER BY id DESC
                    """,
                    (session["user_id"],)
                ).fetchall()

                return render_template(
                    "cows.html",
                    cows=cow_list,
                    role=session["role"],
                    error="This Cow ID is already registered."
                )

        # Fetch records according to user role
        if session["role"] == "admin":

            cow_list = conn.execute(
                """
                SELECT cows.*, users.name AS owner_name
                FROM cows
                LEFT JOIN users ON cows.owner_id = users.id
                ORDER BY cows.id DESC
                """
            ).fetchall()

        else:

            cow_list = conn.execute(
                """
                SELECT * FROM cows
                WHERE owner_id = ?
                ORDER BY id DESC
                """,
                (session["user_id"],)
            ).fetchall()

        return render_template(
            "cows.html",
            cows=cow_list,
            role=session["role"],
            success=(
                "Cow registered successfully!"
                if request.method == "POST"
                else None
            )
        )

    finally:
        conn.close()
# ==========================================
# HEALTH RECORDS
# ==========================================



@app.route("/health/cow/<int:cow_id>")
@login_required
def cow_health(cow_id):

    conn = get_db_connection()

    try:
        if session.get("role") == "admin":
            cow = conn.execute(
                "SELECT * FROM cows WHERE id = ?",
                (cow_id,)
            ).fetchone()

            cow_rows = conn.execute("""
                SELECT c.*,
                    (
                        SELECT h.status
                        FROM health_records h
                        WHERE h.cow_id = c.id
                        AND h.record_type = 'health_status'
                        ORDER BY h.record_date DESC, h.id DESC
                        LIMIT 1
                    ) AS health_condition
                FROM cows c
                ORDER BY c.cow_name
            """).fetchall()

        else:
            cow = conn.execute("""
                SELECT * FROM cows
                WHERE id = ? AND owner_id = ?
            """, (cow_id, session["user_id"])).fetchone()

            cow_rows = conn.execute("""
                SELECT c.*,
                    (
                        SELECT h.status
                        FROM health_records h
                        WHERE h.cow_id = c.id
                        AND h.record_type = 'health_status'
                        ORDER BY h.record_date DESC, h.id DESC
                        LIMIT 1
                    ) AS health_condition
                FROM cows c
                WHERE c.owner_id = ?
                ORDER BY c.cow_name
            """, (session["user_id"],)).fetchall()

        if cow is None:
            return "Cow not found or access denied.", 404

        rating_map = {
            "Healthy": 5,
            "Under Observation": 3,
            "Needs Veterinary Attention": 1
        }

        cows = []

        for row in cow_rows:
            item = dict(row)
            item["star_rating"] = rating_map.get(
                item["health_condition"], 0
            )
            cows.append(item)

        records = conn.execute("""
            SELECT *
            FROM health_records
            WHERE cow_id = ?
            ORDER BY record_date DESC, id DESC
        """, (cow_id,)).fetchall()

        return render_template(
            "cow_health_details.html",
            selected_cow=cow,
            records=records
        )



    finally:
        conn.close()
    # ==========================================
# ADD NEW COW HEALTH RECORD
# ==========================================

@app.route("/health/cow/<int:cow_id>/add-record", methods=["POST"])
@login_required
def add_health_record(cow_id):

    conn = get_db_connection()

    try:
        if session.get("role") == "admin":
            cow = conn.execute(
                "SELECT * FROM cows WHERE id = ?",
                (cow_id,)
            ).fetchone()
        else:
            cow = conn.execute("""
                SELECT * FROM cows
                WHERE id = ? AND owner_id = ?
            """, (cow_id, session["user_id"])).fetchone()

        if cow is None:
            return "Cow not found or access denied.", 404

        record_type = request.form.get("record_type", "").strip()
        title = request.form.get("title", "").strip()
        details = request.form.get("details", "").strip()
        record_date = request.form.get("record_date", "").strip()
        status = request.form.get("status", "").strip() or None
        next_date = request.form.get("next_date", "").strip() or None
        veterinarian = request.form.get("veterinarian", "").strip() or None

        allowed_types = [
            "health_status",
            "vaccination",
            "medical_history",
            "checkup",
            "health_observation"
        ]

        allowed_statuses = [
            "Healthy",
            "Under Observation",
            "Needs Veterinary Attention"
        ]

        if record_type not in allowed_types:
            flash("Invalid record type.")
            return redirect(url_for("cow_health", cow_id=cow_id))

        if not title or not details or not record_date:
            flash("Please complete all required fields.")
            return redirect(url_for("cow_health", cow_id=cow_id))

        if record_type == "health_status" and status not in allowed_statuses:
            flash("Please select a valid health condition.")
            return redirect(url_for("cow_health", cow_id=cow_id))

        conn.execute("""
            INSERT INTO health_records (
                cow_id, record_type, status, title,
                details, record_date, next_date, veterinarian
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            cow_id, record_type, status, title,
            details, record_date, next_date, veterinarian
        ))

        conn.commit()
        flash("Health record added successfully!")

    except Exception:
        conn.rollback()
        flash("Unable to save the health record.")

    finally:
        conn.close()

    return redirect(url_for("cow_health", cow_id=cow_id))
# ==========================================
# EDIT EXISTING COW HEALTH RECORD
# ==========================================

@app.route(
    "/health/cow/<int:cow_id>/edit-record/<int:record_id>",
    methods=["GET", "POST"]
)
@login_required
def edit_health_record(cow_id, record_id):

    conn = get_db_connection()

    try:
        if session.get("role") == "admin":
            cow = conn.execute(
                "SELECT * FROM cows WHERE id = ?",
                (cow_id,)
            ).fetchone()
        else:
            cow = conn.execute("""
                SELECT * FROM cows
                WHERE id = ? AND owner_id = ?
            """, (cow_id, session["user_id"])).fetchone()

        if cow is None:
            return "Cow not found or access denied.", 404

        record = conn.execute("""
            SELECT * FROM health_records
            WHERE id = ? AND cow_id = ?
        """, (record_id, cow_id)).fetchone()

        if record is None:
            return "Health record not found.", 404

        if request.method == "POST":

            record_type = request.form.get("record_type", "").strip()
            title = request.form.get("title", "").strip()
            details = request.form.get("details", "").strip()
            record_date = request.form.get("record_date", "").strip()
            status = request.form.get("status", "").strip() or None
            next_date = request.form.get("next_date", "").strip() or None
            veterinarian = request.form.get("veterinarian", "").strip() or None

            allowed_types = [
                "health_status",
                "vaccination",
                "medical_history",
                "checkup",
                "health_observation"
            ]

            allowed_statuses = [
                "Healthy",
                "Under Observation",
                "Needs Veterinary Attention"
            ]

            if (
                record_type not in allowed_types
                or not title
                or not details
                or not record_date
                or (
                    record_type == "health_status"
                    and status not in allowed_statuses
                )
            ):
                flash("Please check the health record details.")
                return redirect(url_for(
                    "edit_health_record",
                    cow_id=cow_id,
                    record_id=record_id
                ))

            conn.execute("""
                UPDATE health_records
                SET record_type = ?,
                    status = ?,
                    title = ?,
                    details = ?,
                    record_date = ?,
                    next_date = ?,
                    veterinarian = ?
                WHERE id = ? AND cow_id = ?
            """, (
                record_type,
                status,
                title,
                details,
                record_date,
                next_date,
                veterinarian,
                record_id,
                cow_id
            ))

            conn.commit()
            flash("Health record updated successfully!")

            return redirect(url_for("cow_health", cow_id=cow_id))

        return render_template(
            "edit_health_record.html",
            selected_cow=cow,
            record=record
        )

    finally:
        conn.close()
        # ==========================================
# DELETE HEALTH RECORD
# ==========================================

@app.route(
    "/health/cow/<int:cow_id>/delete-record/<int:record_id>",
    methods=["POST"]
)
@login_required
def delete_health_record(cow_id, record_id):

    conn = get_db_connection()

    try:
        if session.get("role") == "admin":
            cow = conn.execute(
                "SELECT id FROM cows WHERE id = ?",
                (cow_id,)
            ).fetchone()
        else:
            cow = conn.execute("""
                SELECT id FROM cows
                WHERE id = ? AND owner_id = ?
            """, (cow_id, session["user_id"])).fetchone()

        if cow is None:
            return "Cow not found or access denied.", 404

        record = conn.execute("""
            SELECT id FROM health_records
            WHERE id = ? AND cow_id = ?
        """, (record_id, cow_id)).fetchone()

        if record is None:
            return "Health record not found.", 404

        conn.execute("""
            DELETE FROM health_records
            WHERE id = ? AND cow_id = ?
        """, (record_id, cow_id))

        conn.commit()

        flash("Health record deleted successfully!")

        return redirect(url_for("cow_health", cow_id=cow_id))

    finally:
        conn.close()



# ==========================================
# SELECTED COW HEALTH CENTRE
# ==========================================


# ==========================================
# INDIVIDUAL HEALTH FEATURE PAGES
# ==========================================

HEALTH_FEATURES = {
    "status": {
        "title": "Health Status",
        "record_type": "health_status"
    },
    "vaccinations": {
        "title": "Vaccination Records",
        "record_type": "vaccination"
    },
    "medical": {
        "title": "Medical History",
        "record_type": "medical_history"
    },
    "checkups": {
        "title": "Veterinary Checkups",
        "record_type": "checkup"
    },
    "observations": {
        "title": "AI Health Observations",
        "record_type": "health_observation"
    },
    "reports": {
        "title": "Health Reports",
        "record_type": None
    }
}


@app.route(
    "/health/<int:cow_id>/<feature>",
    methods=["GET", "POST"]
)
@login_required
def health_feature(cow_id, feature):

    if feature not in HEALTH_FEATURES:
        return "Health feature not found.", 404

    config = HEALTH_FEATURES[feature]
    conn = get_db_connection()

    try:
        # Verify cow ownership
        if session.get("role") == "admin":
            cow = conn.execute(
                "SELECT * FROM cows WHERE id = ?",
                (cow_id,)
            ).fetchone()
        else:
            cow = conn.execute(
                """
                SELECT *
                FROM cows
                WHERE id = ? AND owner_id = ?
                """,
                (cow_id, session["user_id"])
            ).fetchone()

        if cow is None:
            return "Cow not found or access denied.", 404

        # AI observations and reports are view-only
        if request.method == "POST":

            if feature in ("observations", "reports"):
                return "This feature is view-only for now.", 403

            title = request.form.get("title", "").strip()
            details = request.form.get("details", "").strip()
            record_date = request.form.get("record_date", "")
            next_date = request.form.get("next_date", "")
            veterinarian = request.form.get("veterinarian", "").strip()
            status = request.form.get("status", "").strip()

            if not title or not record_date:
                return "Title and record date are required.", 400

            if feature == "status" and status not in (
                "Healthy",
                "Under Observation",
                "Needs Veterinary Attention"
            ):
                return "Please select a valid health status.", 400

            conn.execute(
                """
                INSERT INTO health_records (
                    cow_id,
                    record_type,
                    status,
                    title,
                    details,
                    record_date,
                    next_date,
                    veterinarian
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cow_id,
                    config["record_type"],
                    status or None,
                    title,
                    details,
                    record_date,
                    next_date or None,
                    veterinarian or None
                )
            )

            conn.commit()

            return redirect(
                url_for(
                    "health_feature",
                    cow_id=cow_id,
                    feature=feature
                )
            )

        # Load saved records
        if feature == "reports":
            records = conn.execute(
                """
                SELECT *
                FROM health_records
                WHERE cow_id = ?
                ORDER BY record_date DESC, id DESC
                """,
                (cow_id,)
            ).fetchall()
        else:
            records = conn.execute(
                """
                SELECT *
                FROM health_records
                WHERE cow_id = ? AND record_type = ?
                ORDER BY record_date DESC, id DESC
                """,
                (cow_id, config["record_type"])
            ).fetchall()

        return render_template(
            "health_feature.html",
            cow=cow,
            records=records,
            page_title=config["title"],
            record_type=config["record_type"]
        )

    finally:
        conn.close()
   
@app.route("/health")
@login_required
def health():

    conn = get_db_connection()

    try:
        if session.get("role") == "admin":
            cow_rows = conn.execute("""
                SELECT
                    c.*,
                    (
                        SELECT h.status
                        FROM health_records h
                        WHERE h.cow_id = c.id
                        AND h.record_type = 'health_status'
                        ORDER BY h.record_date DESC, h.id DESC
                        LIMIT 1
                    ) AS health_condition
                FROM cows c
                ORDER BY c.cow_name
            """).fetchall()

        else:
            cow_rows = conn.execute("""
                SELECT
                    c.*,
                    (
                        SELECT h.status
                        FROM health_records h
                        WHERE h.cow_id = c.id
                        AND h.record_type = 'health_status'
                        ORDER BY h.record_date DESC, h.id DESC
                        LIMIT 1
                    ) AS health_condition
                FROM cows c
                WHERE c.owner_id = ?
                ORDER BY c.cow_name
            """, (session["user_id"],)).fetchall()

        rating_map = {
            "Healthy": 5,
            "Under Observation": 3,
            "Needs Veterinary Attention": 1
        }
        
        cows = []


        for row in cow_rows:
            item = dict(row)
            item["star_rating"] = rating_map.get(
                item["health_condition"], 0
            )
            cows.append(item)
                    # HEALTH CENTRE STATISTICS
        total_cows = len(cows)

        healthy_cows = sum(
            1 for cow in cows
            if cow["health_condition"] == "Healthy"
        )

        observation_cows = sum(
            1 for cow in cows
            if cow["health_condition"] == "Under Observation"
        )

        attention_cows = sum(
            1 for cow in cows
            if cow["health_condition"] == "Needs Veterinary Attention"
        )
        # BREED DISTRIBUTION
        breed_counts = {}

        for cow in cows:
            breed = cow["breed"] or "Unknown"
            breed_counts[breed] = breed_counts.get(breed, 0) + 1

        breed_labels = list(breed_counts.keys())
        breed_values = list(breed_counts.values())

        return render_template(
            "health_records.html",
            cows=cows,
            selected_cow=None,
            records=[],
            total_cows=total_cows,
            healthy_cows=healthy_cows,
            observation_cows=observation_cows,
            attention_cows=attention_cows,
            breed_labels=breed_labels,
            breed_values=breed_values
        )        

    finally:
        conn.close()
     
  
@app.route("/import-cows", methods=["POST"])
@login_required
def import_cows():

    file = request.files.get("excel_file")

    if not file or not file.filename:
        flash("Please select an Excel file.")
        return redirect(url_for("health"))

    if not file.filename.lower().endswith(".xlsx"):
        flash("Please upload an .xlsx Excel file.")
        return redirect(url_for("health"))

    try:
        workbook = load_workbook(
            filename=BytesIO(file.read()),
            read_only=True,
            data_only=True
        )

        sheet = workbook.active
        rows = list(sheet.iter_rows(values_only=True))

        if not rows:
            flash("The Excel file is empty.")
            return redirect(url_for("health"))

        headers = [
            str(value).strip().lower() if value is not None else ""
            for value in rows[0]
        ]

        required_headers = [
            "cow id",
            "cow name",
            "breed",
            "age",
            "date of birth",
            "gender",
            "owner email",
            "health condition",
            "health assessment date",
            "health assessment notes",
            "vaccination details",
            "vaccination date",
            "medical history",
            "medical history date",
            "veterinary checkup",
            "checkup date",
            "next checkup date",
            "veterinarian"
        ]

        missing = [
            heading for heading in required_headers
            if heading not in headers
        ]

        if missing:
            flash("Missing Excel columns: " + ", ".join(missing))
            return redirect(url_for("health"))

        def get_value(row, heading):
            index = headers.index(heading)
            return row[index] if index < len(row) else None

        def clean(value):
            if value is None:
                return ""
            return str(value).strip()

        def date_value(value):
            if value is None or value == "":
                return None

            if hasattr(value, "strftime"):
                return value.strftime("%Y-%m-%d")

            return str(value).strip()

        conn = get_db_connection()

        try:
            imported = 0

            for row_number, row in enumerate(rows[1:], start=2):

                if not any(value is not None for value in row):
                    continue

                cow_code = clean(get_value(row, "cow id"))
                cow_name = clean(get_value(row, "cow name"))
                breed = clean(get_value(row, "breed"))
                age_value = get_value(row, "age")
                dob = date_value(get_value(row, "date of birth"))
                gender = clean(get_value(row, "gender"))
                owner_email = clean(get_value(row, "owner email"))

                if not cow_code or not cow_name:
                    raise ValueError(
                        f"Row {row_number}: Cow ID and Cow Name are required."
                    )

                if age_value is None or clean(age_value) == "":
                    age = None
                else:
                    try:
                        age = int(age_value)
                        if age < 0:
                            raise ValueError()
                    except (ValueError, TypeError):
                        raise ValueError(
                            f"Row {row_number}: Age must be a non-negative whole number."
                        )

                existing = conn.execute(
                    "SELECT id FROM cows WHERE cow_code = ?",
                    (cow_code,)
                ).fetchone()

                if existing:
                    raise ValueError(
                        f"Row {row_number}: Cow ID {cow_code} already exists."
                    )

                if session.get("role") == "admin":

                    if not owner_email:
                        raise ValueError(
                            f"Row {row_number}: Owner Email is required for admin imports."
                        )

                    owner = conn.execute(
                        """SELECT id FROM users
                        WHERE email = ? AND role = 'owner'""",
                        (owner_email,)
                    ).fetchone()

                    if owner is None:
                        raise ValueError(
                            f"Row {row_number}: Owner account {owner_email} was not found."
                        )

                    owner_id = owner["id"]

                else:
                    owner_id = session["user_id"]

                health_status = clean(
                    get_value(row, "health condition")
                )

                assessment_date = date_value(
                    get_value(row, "health assessment date")
                )

                assessment_notes = clean(
                    get_value(row, "health assessment notes")
                )

                vaccination = clean(
                    get_value(row, "vaccination details")
                )

                vaccination_date = date_value(
                    get_value(row, "vaccination date")
                )

                medical = clean(
                    get_value(row, "medical history")
                )

                medical_date = date_value(
                    get_value(row, "medical history date")
                )

                checkup = clean(
                    get_value(row, "veterinary checkup")
                )

                checkup_date = date_value(
                    get_value(row, "checkup date")
                )

                next_checkup = date_value(
                    get_value(row, "next checkup date")
                )

                veterinarian = clean(
                    get_value(row, "veterinarian")
                )

                allowed_statuses = (
                    "Healthy",
                    "Under Observation",
                    "Needs Veterinary Attention"
                )

                if health_status:
                    if health_status not in allowed_statuses:
                        raise ValueError(
                            f"Row {row_number}: Invalid health condition."
                        )

                    if not assessment_date:
                        raise ValueError(
                            f"Row {row_number}: Health Assessment Date is required."
                        )

                if vaccination and not vaccination_date:
                    raise ValueError(
                        f"Row {row_number}: Vaccination Date is required."
                    )

                if medical and not medical_date:
                    raise ValueError(
                        f"Row {row_number}: Medical History Date is required."
                    )

                if checkup and not checkup_date:
                    raise ValueError(
                        f"Row {row_number}: Checkup Date is required."
                    )

                cursor = conn.execute("""
                    INSERT INTO cows (
                        owner_id,
                        cow_name,
                        breed,
                        age,
                        cow_code,
                        date_of_birth,
                        gender,
                        photo_filename,
                        created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, NULL, datetime('now'))
                """, (
                    owner_id,
                    cow_name,
                    breed or None,
                    age,
                    cow_code,
                    dob,
                    gender or None
                ))

                cow_id = cursor.lastrowid

                health_entries = []

                if health_status:
                    health_entries.append((
                        "health_status",
                        health_status,
                        "Health Assessment",
                        assessment_notes,
                        assessment_date,
                        None,
                        veterinarian or None
                    ))

                if vaccination:
                    health_entries.append((
                        "vaccination",
                        None,
                        "Vaccination",
                        vaccination,
                        vaccination_date,
                        None,
                        veterinarian or None
                    ))

                if medical:
                    health_entries.append((
                        "medical_history",
                        None,
                        "Medical History",
                        medical,
                        medical_date,
                        None,
                        veterinarian or None
                    ))

                if checkup:
                    health_entries.append((
                        "checkup",
                        None,
                        "Veterinary Checkup",
                        checkup,
                        checkup_date,
                        next_checkup,
                        veterinarian or None
                    ))

                for entry in health_entries:
                    conn.execute("""
                        INSERT INTO health_records (
                            cow_id,
                            record_type,
                            status,
                            title,
                            details,
                            record_date,
                            next_date,
                            veterinarian
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """, (cow_id, *entry))

                imported += 1

            conn.commit()

            flash(f"Successfully imported {imported} cows.")

        except Exception:
            conn.rollback()
            raise

        finally:
            conn.close()
            workbook.close()

    except Exception as error:
        flash(f"Excel import failed: {error}")

    return redirect(url_for("health"))
      

@app.route("/download-cow-template")
@login_required
def download_cow_template():

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Cow Health Details"

    headers = [
        "Cow ID",
        "Cow Name",
        "Breed",
        "Age",
        "Date of Birth",
        "Gender",
        "Owner Email",
        "Health Condition",
        "Health Assessment Date",
        "Health Assessment Notes",
        "Vaccination Details",
        "Vaccination Date",
        "Medical History",
        "Medical History Date",
        "Veterinary Checkup",
        "Checkup Date",
        "Next Checkup Date",
        "Veterinarian"
    ]

    sheet.append(headers)

    sheet.append([
        "COW-101",
        "Lakshmi",
        "Gir",
        4,
        "2022-05-10",
        "Female",
        "owner@example.com",
        "Healthy",
        "2026-11-01",
        "Assessment recorded by veterinarian",
        "FMD vaccination",
        "2026-10-15",
        "Previous treatment details",
        "2026-09-10",
        "Routine veterinary checkup",
        "2026-11-01",
        "2027-05-01",
        "Dr. Kumar"
    ])

    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions

    for column in sheet.columns:
        column_letter = column[0].column_letter
        sheet.column_dimensions[column_letter].width = 24

    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    workbook.close()

    return send_file(
        output,
        as_attachment=True,
        download_name="COWCARE_AI_Cow_Template.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

# ==========================================
# EXPORT COW AND HEALTH RECORDS TO EXCEL
# ==========================================

@app.route("/export-cows")
@login_required
def export_cows():

    conn = get_db_connection()

    try:
        if session.get("role") == "admin":
            cow_filter = ""
            params = ()
        else:
            cow_filter = "WHERE c.owner_id = ?"
            params = (session["user_id"],)

        cow_rows = conn.execute(f"""
            SELECT
                c.cow_code,
                c.cow_name,
                c.breed,
                c.age,
                c.date_of_birth,
                c.gender,
                u.email AS owner_email
            FROM cows c
            LEFT JOIN users u ON c.owner_id = u.id
            {cow_filter}
            ORDER BY c.cow_name
        """, params).fetchall()

        health_rows = conn.execute(f"""
            SELECT
                c.cow_code,
                c.cow_name,
                h.record_type,
                h.status,
                h.title,
                h.details,
                h.record_date,
                h.next_date,
                h.veterinarian
            FROM health_records h
            JOIN cows c ON h.cow_id = c.id
            {cow_filter}
            ORDER BY c.cow_name, h.record_date
        """, params).fetchall()

        workbook = Workbook()

        cow_sheet = workbook.active
        cow_sheet.title = "Cow Details"

        cow_sheet.append([
            "Cow ID", "Cow Name", "Breed", "Age",
            "Date of Birth", "Gender", "Owner Email"
        ])

        for cow in cow_rows:
            cow_sheet.append(list(cow))

        health_sheet = workbook.create_sheet("Health Records")

        health_sheet.append([
            "Cow ID", "Cow Name", "Record Type", "Status",
            "Title", "Details", "Record Date", "Next Date",
            "Veterinarian"
        ])

        for record in health_rows:
            health_sheet.append(list(record))

        for sheet in workbook.worksheets:
            sheet.freeze_panes = "A2"
            sheet.auto_filter.ref = sheet.dimensions

            for column in sheet.columns:
                max_length = max(
                    len(str(cell.value or ""))
                    for cell in column
                )
                sheet.column_dimensions[
                    column[0].column_letter
                ].width = min(max_length + 3, 35)

        output = BytesIO()
        workbook.save(output)
        output.seek(0)
        workbook.close()

    finally:
        conn.close()

    return send_file(
        output,
        as_attachment=True,
        download_name="COWCARE_AI_Health_Report.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

# ==========================================

# ==========================================
# ADMIN NOTIFICATIONS
# ==========================================

@app.route("/notifications")
@login_required
def notifications():

    if session.get("role") != "admin":
        flash("Access denied.", "error")
        return redirect(url_for("dashboard"))

    conn = get_db_connection()

    try:
        notification_list = conn.execute("""
            SELECT
                n.id,
                n.emergency_report_id,
                n.message,
                n.priority,
                n.is_read,
                n.created_at
            FROM notifications n
            WHERE n.recipient_user_id = ?
            ORDER BY n.created_at DESC
        """, (session["user_id"],)).fetchall()

        unread_count = conn.execute("""
            SELECT COUNT(*)
            FROM notifications
            WHERE recipient_user_id = ?
            AND is_read = 0
        """, (session["user_id"],)).fetchone()[0]

        return render_template(
            "notifications.html",
            notifications=notification_list,
            unread_count=unread_count
        )

    finally:
        conn.close()


# OPEN NOTIFICATION AND MARK AS READ

@app.route("/notifications/open/<int:notification_id>")
@login_required
def open_notification(notification_id):

    if session.get("role") != "admin":
        flash("Access denied.", "error")
        return redirect(url_for("dashboard"))

    conn = get_db_connection()

    try:
        notification = conn.execute("""
            SELECT emergency_report_id
            FROM notifications
            WHERE id = ?
            AND recipient_user_id = ?
        """, (
            notification_id,
            session["user_id"]
        )).fetchone()

        if notification is None:
            flash("Notification not found.", "error")
            return redirect(url_for("notifications"))

        conn.execute("""
            UPDATE notifications
            SET is_read = 1
            WHERE id = ?
            AND recipient_user_id = ?
        """, (
            notification_id,
            session["user_id"]
        ))
        conn.commit()
        print("Notification marked as read:", notification_id)

        return redirect(url_for(
            "emergency_details",
            report_id=notification["emergency_report_id"]
        ))
      

    finally:
        conn.close()

# ==========================================
# EMERGENCY
# ==========================================

@app.route("/emergency", methods=["GET", "POST"])
@login_required
def emergency():

    conn = get_db_connection()

    try:

        # ----------------------------------
        # SUBMIT EMERGENCY REPORT
        # ----------------------------------

        if request.method == "POST":

            cow_reference = request.form.get("cow_name", "").strip()
            emergency_type = request.form.get("emergency_type", "").strip()
            urgency = request.form.get("urgency", "").strip()
            description = request.form.get("description", "").strip()

            if not all([cow_reference, emergency_type, urgency, description]):
                flash("Please fill in all emergency details.", "error")
                return redirect(url_for("emergency"))

            if urgency not in ["Critical", "High", "Medium"]:
                flash("Please select a valid urgency.", "error")
                return redirect(url_for("emergency"))

            # ----------------------------------
            # FIND REGISTERED COW
            # ----------------------------------

            if session.get("role") == "admin":

                cow = conn.execute("""
                    SELECT id, cow_name
                    FROM cows
                    WHERE LOWER(TRIM(cow_name)) = LOWER(TRIM(?))
                    OR LOWER(TRIM(COALESCE(cow_code, ''))) = LOWER(TRIM(?))
                    OR CAST(id AS TEXT) = TRIM(?)
                    LIMIT 1
                """, (
                    cow_reference,
                    cow_reference,
                    cow_reference
                )).fetchone()

            else:

                cow = conn.execute("""
                    SELECT id, cow_name
                    FROM cows
                    WHERE owner_id = ?
                    AND (
                        LOWER(TRIM(cow_name)) = LOWER(TRIM(?))
                        OR LOWER(TRIM(COALESCE(cow_code, ''))) = LOWER(TRIM(?))
                        OR CAST(id AS TEXT) = TRIM(?)
                    )
                    LIMIT 1
                """, (
                    session["user_id"],
                    cow_reference,
                    cow_reference,
                    cow_reference
                )).fetchone()

            if cow is None:
                flash(
                    "Cow not found. Please enter a registered cow name, ID or code.",
                    "error"
                )
                return redirect(url_for("emergency"))

        
            # ----------------------------------
            # SAVE EMERGENCY REPORT
            # ----------------------------------

            report_cursor = conn.execute("""
                INSERT INTO emergency_reports
                (
                    cow_reference,
                    emergency_type,
                    urgency,
                    description,
                    reported_by
                )
                VALUES (?, ?, ?, ?, ?)
            """, (
                f"{cow['cow_name']} (ID: {cow['id']})",
                emergency_type,
                urgency,
                description,
                session["user_id"]
            ))

            report_id = report_cursor.lastrowid

            # ----------------------------------
            # CREATE ADMIN NOTIFICATIONS
            # ----------------------------------

            admins = conn.execute("""
                SELECT id FROM users
                WHERE role = 'admin'
                AND id != ?
            """, (session["user_id"],)).fetchall()

            for admin in admins:
                conn.execute("""
                    INSERT INTO notifications
                    (
                        emergency_report_id,
                        recipient_user_id,
                        message,
                        priority
                    )
                    VALUES (?, ?, ?, ?)
                """, (
                    report_id,
                    admin["id"],
                    f"{urgency} emergency: {cow['cow_name']} - {emergency_type}",
                    urgency
                ))

            conn.commit()
    

        # ----------------------------------
        # FETCH EMERGENCY HISTORY
        # ----------------------------------

        if session.get("role") == "admin":

            reports = conn.execute("""
                SELECT *
                FROM emergency_reports
                ORDER BY created_at DESC
            """).fetchall()

        else:

            reports = conn.execute("""
                SELECT *
                FROM emergency_reports
                WHERE reported_by = ?
                ORDER BY created_at DESC
            """, (session["user_id"],)).fetchall()

        
        # ----------------------------------
        # EMERGENCY DASHBOARD STATISTICS
        # ----------------------------------

        total_emergencies = len(reports)

        critical_cases = sum(
            1 for report in reports
            if report["urgency"] == "Critical"
            and report["status"] != "Resolved"
        )

        open_cases = sum(
            1 for report in reports
            if report["status"] == "Open"
        )

        in_progress_cases = sum(
            1 for report in reports
            if report["status"] == "In Progress"
        )

        resolved_cases = sum(
            1 for report in reports
            if report["status"] == "Resolved"
        )

        return render_template(
            "emergency.html",
            reports=reports,
            total_emergencies=total_emergencies,
            critical_cases=critical_cases,
            open_cases=open_cases,
            in_progress_cases=in_progress_cases,
            resolved_cases=resolved_cases
        )

    finally:
        conn.close()
        
# ==========================================
# UPDATE EMERGENCY STATUS

# ==============================
# VIEW EMERGENCY REPORT DETAILS
# ==============================


@app.route("/emergency/<int:report_id>")
@login_required
def emergency_details(report_id):

    conn = get_db_connection()

    try:
        if session.get("role") == "admin":
            report = conn.execute("""
                SELECT
                    er.*,
                    u.name AS reporter_name
                FROM emergency_reports er
                LEFT JOIN users u
                    ON er.reported_by = u.id
                WHERE er.id = ?
            """, (report_id,)).fetchone()

        else:
            report = conn.execute("""
                SELECT
                    er.*,
                    u.name AS reporter_name
                FROM emergency_reports er
                LEFT JOIN users u
                    ON er.reported_by = u.id
                WHERE er.id = ?
                AND er.reported_by = ?
            """, (
                report_id,
                session["user_id"]
            )).fetchone()

        if report is None:
            flash("Emergency report not found or access denied.", "error")
            return redirect(url_for("emergency"))

        return render_template(
            "emergency_details.html",
            report=report
        )

    finally:
        conn.close()


# =================================
# EDIT EMERGENCY REPORT
# =================================

@app.route("/emergency/<int:report_id>/edit", methods=["GET", "POST"])
@login_required
def edit_emergency(report_id):

    conn = get_db_connection()

    try:
        if session.get("role") == "admin":
            report = conn.execute("""
                SELECT * FROM emergency_reports
                WHERE id = ?
            """, (report_id,)).fetchone()
        else:
            report = conn.execute("""
                SELECT * FROM emergency_reports
                WHERE id = ? AND reported_by = ?
            """, (report_id, session["user_id"])).fetchone()

        if report is None:
            flash("Emergency report not found or access denied.", "error")
            return redirect(url_for("emergency"))

        if request.method == "POST":
            emergency_type = request.form.get("emergency_type", "").strip()
            urgency = request.form.get("urgency", "").strip()
            description = request.form.get("description", "").strip()

            allowed_types = [
                "Injury",
                "Sudden illness",
                "Difficulty standing",
                "Pregnancy-related concern",
                "Other"
            ]

            allowed_urgencies = ["Critical", "High", "Medium"]

            if (emergency_type not in allowed_types
                    or urgency not in allowed_urgencies
                    or not description):
                flash("Please enter valid emergency details.", "error")
                return redirect(url_for("edit_emergency", report_id=report_id))

            conn.execute("""
                UPDATE emergency_reports
                SET emergency_type = ?, urgency = ?, description = ?
                WHERE id = ?
            """, (emergency_type, urgency, description, report_id))

            conn.commit()

            flash("Emergency report updated successfully!", "success")
            return redirect(url_for("emergency_details", report_id=report_id))

        return render_template(
            "edit_emergency.html",
            report=report
        )

    finally:
        conn.close()
 
# =================================
# DELETE EMERGENCY REPORT
# =================================

@app.route("/emergency/<int:report_id>/delete", methods=["POST"])
@login_required
def delete_emergency(report_id):

    conn = get_db_connection()

    try:
        if session.get("role") == "admin":
            report = conn.execute("""
                SELECT id FROM emergency_reports
                WHERE id = ?
            """, (report_id,)).fetchone()

        else:
            report = conn.execute("""
                SELECT id FROM emergency_reports
                WHERE id = ? AND reported_by = ?
            """, (report_id, session["user_id"])).fetchone()

        if report is None:
            flash("Emergency report not found or access denied.", "error")
            return redirect(url_for("emergency"))

        conn.execute("""
            DELETE FROM emergency_reports
            WHERE id = ?
        """, (report_id,))

        conn.commit()

        flash("Emergency report deleted successfully!", "success")
        return redirect(url_for("emergency"))

    finally:
        conn.close()
      


@app.route(
    "/emergency/update-status/<int:report_id>",
    methods=["POST"]
)
@login_required
def update_emergency_status(report_id):

    new_status = request.form.get("status", "").strip()

    allowed_statuses = [
        "Open",
        "In Progress",
        "Resolved"
    ]

    if new_status not in allowed_statuses:
        flash("Invalid emergency status.", "error")
        return redirect(url_for("emergency"))

    conn = get_db_connection()

    try:

        if session.get("role") == "admin":

            report = conn.execute("""
                SELECT id
                FROM emergency_reports
                WHERE id = ?
            """, (report_id,)).fetchone()

        else:

            report = conn.execute("""
                SELECT id
                FROM emergency_reports
                WHERE id = ? AND reported_by = ?
            """, (
                report_id,
                session["user_id"]
            )).fetchone()

        if report is None:
            flash("Emergency report not found or access denied.", "error")
            return redirect(url_for("emergency"))

        conn.execute("""
            UPDATE emergency_reports
            SET status = ?
            WHERE id = ?
        """, (new_status, report_id))

        conn.commit()

        flash("Emergency status updated successfully!", "success")

    finally:
        conn.close()

    return redirect(url_for("emergency"))

# ==========================================
# EXPORT EMERGENCY REPORTS TO EXCEL
# ==========================================

@app.route("/export-emergencies")
@login_required
def export_emergencies():

    conn = get_db_connection()

    try:

        if session.get("role") == "admin":

            reports = conn.execute("""
                SELECT *
                FROM emergency_reports
                ORDER BY created_at DESC
            """).fetchall()

        else:

            reports = conn.execute("""
                SELECT *
                FROM emergency_reports
                WHERE reported_by = ?
                ORDER BY created_at DESC
            """, (session["user_id"],)).fetchall()

        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Emergency Reports"

        sheet.append([
            "Cow",
            "Emergency Type",
            "Urgency",
            "Description",
            "Date",
            "Status"
        ])

        for report in reports:
            sheet.append([
                report["cow_reference"],
                report["emergency_type"],
                report["urgency"],
                report["description"],
                report["created_at"],
                report["status"]
            ])

        output = BytesIO()
        workbook.save(output)
        output.seek(0)

        return send_file(
            output,
            as_attachment=True,
            download_name="COWCARE_Emergency_Reports.xlsx",
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )

    finally:
        conn.close()
 
# ==========================================
# DOWNLOAD BULK EMERGENCY TEMPLATE
# ==========================================

@app.route("/download-emergency-template")
@login_required
def download_emergency_template():

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Emergency Upload"

    sheet.append([
        "Cow Name / ID",
        "Emergency Type",
        "Urgency",
        "Description"
    ])

    sheet.append([
        "Bhavya",
        "Sudden illness",
        "High",
        "Cow requires veterinary assessment"
    ])

    output = BytesIO()
    workbook.save(output)
    output.seek(0)

    return send_file(
        output,
        as_attachment=True,
        download_name="COWCARE_Emergency_Template.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
      

# =================================
# BULK EMERGENCY EXCEL UPLOAD
# =================================

@app.route("/emergency/bulk-upload", methods=["POST"])
@login_required
def bulk_emergency_upload():

    file = request.files.get("emergency_file")

    if not file or file.filename == "":
        flash("Please select an Excel file.", "error")
        return redirect(url_for("emergency"))

    if not file.filename.lower().endswith(".xlsx"):
        flash("Please upload an .xlsx Excel file.", "error")
        return redirect(url_for("emergency"))

    try:
        workbook = load_workbook(file, data_only=True)
        sheet = workbook.active

        headers = [
            str(cell.value).strip() if cell.value is not None else ""
            for cell in sheet[1]
        ]

        expected_headers = [
            "Cow Name / ID",
            "Emergency Type",
            "Urgency",
            "Description"
        ]

        if headers[:4] != expected_headers:
            flash("Invalid Excel template. Please use the downloaded template.", "error")
            return redirect(url_for("emergency"))

        allowed_types = [
            "Injury",
            "Sudden illness",
            "Difficulty standing",
            "Pregnancy-related concern",
            "Other"
        ]

        allowed_urgencies = ["Critical", "High", "Medium"]

        conn = get_db_connection()

        try:
            success_count = 0
            rejected_rows = []

            for row_number, row in enumerate(
                sheet.iter_rows(min_row=2, max_col=4, values_only=True),
                start=2
            ):
                cow_reference, emergency_type, urgency, description = row

                if not any(value is not None for value in row):
                    continue

                cow_reference = str(cow_reference).strip() if cow_reference is not None else ""
                emergency_type = str(emergency_type).strip() if emergency_type is not None else ""
                urgency = str(urgency).strip() if urgency is not None else ""
                description = str(description).strip() if description is not None else ""

                if not all([cow_reference, emergency_type, urgency, description]):
                    rejected_rows.append(row_number)
                    continue

                if emergency_type not in allowed_types or urgency not in allowed_urgencies:
                    rejected_rows.append(row_number)
                    continue

                if session.get("role") == "admin":
                    cow = conn.execute("""
                        SELECT id FROM cows
                        WHERE LOWER(TRIM(cow_name)) = LOWER(TRIM(?))
                           OR CAST(id AS TEXT) = ?
                           OR LOWER(TRIM(cow_code)) = LOWER(TRIM(?))
                        LIMIT 1
                    """, (cow_reference, cow_reference, cow_reference)).fetchone()
                else:
                    cow = conn.execute("""
                        SELECT id FROM cows
                        WHERE owner_id = ?
                          AND (
                              LOWER(TRIM(cow_name)) = LOWER(TRIM(?))
                              OR CAST(id AS TEXT) = ?
                              OR LOWER(TRIM(cow_code)) = LOWER(TRIM(?))
                          )
                        LIMIT 1
                    """, (
                        session["user_id"],
                        cow_reference,
                        cow_reference,
                        cow_reference
                    )).fetchone()

                if cow is None:
                    rejected_rows.append(row_number)
                    continue

                conn.execute("""
                    INSERT INTO emergency_reports
                    (cow_reference, emergency_type, urgency,
                     description, reported_by)
                    VALUES (?, ?, ?, ?, ?)
                """, (
                    f"{cow_reference} (ID: {cow['id']})",
                    emergency_type,
                    urgency,
                    description,
                    session["user_id"]
                ))

                success_count += 1

            conn.commit()

            message = f"{success_count} emergency reports uploaded successfully."
            if rejected_rows:
                message += f" Rejected Excel rows: {', '.join(map(str, rejected_rows))}."

            flash(message, "success" if success_count else "error")

        finally:
            conn.close()

        workbook.close()

    except Exception as e:
        flash("Unable to process the Excel file. Please check the template.", "error")
        print("Bulk emergency upload error:", e)

    return redirect(url_for("emergency"))



# AI BREED DETECTION
# ==========================================

@app.route("/predict", methods=["GET", "POST"])
@login_required
def predict():

    if request.method == "GET":
        return render_template("predict.html")

    try:

        image_file = request.files.get("cow_image")
        camera_image = request.form.get("camera_image")

        # Uploaded image
        if image_file and image_file.filename:

            image = Image.open(
                image_file.stream
            ).convert("RGB")

        # Webcam captured image
        elif camera_image and camera_image.startswith("data:image/"):

            header, encoded = camera_image.split(",", 1)

            image_bytes = base64.b64decode(
                encoded,
                validate=True
            )

            image = Image.open(
                BytesIO(image_bytes)
            ).convert("RGB")

        else:

            return render_template(
                "predict.html",
                error="Please upload or capture a cow image."
            )

        # Prepare image
        image = image.resize((224, 224))

        image_array = np.array(
            image,
            dtype=np.float32
        )

        image_array = np.expand_dims(
            image_array,
            axis=0
        )

        # AI prediction
        breed, confidence = predict_breed_image(image)

        # Save image
        filename = f"{uuid.uuid4().hex}.jpg"

        save_path = UPLOAD_DIR / filename

        image.save(
            save_path,
            format="JPEG"
        )

        return render_template(
            "predict.html",
            breed=breed,
            confidence=round(confidence, 2),
            image_path=f"uploads/{filename}"
        )

    except Exception:

        return render_template(
            "predict.html",
            error="Image processing failed. Please try another image."
        )


# ==========================================
# RUN APPLICATION
# ==========================================


@app.route("/live_predict", methods=["POST"])
@login_required
def live_predict():
    try:
        data = request.get_json(silent=True) or {}
        camera_image = data.get("camera_image", "")

        if not camera_image.startswith("data:image/"):
            return jsonify({"error": "No camera image received"}), 400

        header, encoded = camera_image.split(",", 1)
        image_bytes = base64.b64decode(encoded, validate=True)

        image = Image.open(BytesIO(image_bytes)).convert("RGB")
        image = image.resize((224, 224))

        image_array = np.array(image, dtype=np.float32)
        image_array = np.expand_dims(image_array, axis=0)

        breed, confidence = predict_breed_image(image)

        return jsonify({
            "breed": breed,
            "confidence": round(confidence, 2)
        })

    except Exception as e:
        print("Live prediction error:", e)
        return jsonify({"error": "Live prediction failed"}), 500

# All Farm Analytics functions and routes above

# =====================================================
# FARM ANALYTICS - ADMIN ONLY
# =====================================================

def get_farm_analytics_data(start_date, end_date):

    conn = get_db_connection()

    try:
        # ---------------------------------------------
        # OVERVIEW STATISTICS
        # ---------------------------------------------

        total_cows = conn.execute("""
            SELECT COUNT(*) FROM cows
        """).fetchone()[0]

        total_owners = conn.execute("""
            SELECT COUNT(*)
            FROM users
            WHERE role = 'owner'
        """).fetchone()[0]

        emergency_cases = conn.execute("""
            SELECT COUNT(*)
            FROM emergency_reports
            WHERE date(created_at) BETWEEN ? AND ?
        """, (start_date, end_date)).fetchone()[0]

        health_records = conn.execute("""
            SELECT COUNT(*)
            FROM health_records
            WHERE date(record_date) BETWEEN ? AND ?
        """, (start_date, end_date)).fetchone()[0]

        # ---------------------------------------------
        # BREED DISTRIBUTION
        # ---------------------------------------------

        breed_rows = conn.execute("""
            SELECT
                COALESCE(NULLIF(TRIM(breed), ''), 'Unknown') AS breed,
                COUNT(*) AS total
            FROM cows
            GROUP BY COALESCE(NULLIF(TRIM(breed), ''), 'Unknown')
            ORDER BY total DESC
        """).fetchall()

        breed_labels = [row["breed"] for row in breed_rows]
        breed_values = [row["total"] for row in breed_rows]

        # ---------------------------------------------
        # MONTHLY COW REGISTRATION TREND
        # ---------------------------------------------

        registration_rows = conn.execute("""
            SELECT
                strftime('%Y-%m', date(created_at)) AS month,
                COUNT(*) AS total
            FROM cows
            WHERE created_at IS NOT NULL
              AND date(created_at) BETWEEN ? AND ?
            GROUP BY strftime('%Y-%m', date(created_at))
            ORDER BY month
        """, (start_date, end_date)).fetchall()

        registration_months = [
            datetime.strptime(row["month"], "%Y-%m").strftime("%b %Y")
            for row in registration_rows
        ]

        registration_values = [
            row["total"] for row in registration_rows
        ]

        # ---------------------------------------------
        # EMERGENCY PRIORITY ANALYTICS
        # ---------------------------------------------

        urgency_rows = conn.execute("""
            SELECT urgency, COUNT(*) AS total
            FROM emergency_reports
            WHERE date(created_at) BETWEEN ? AND ?
            GROUP BY urgency
        """, (start_date, end_date)).fetchall()

        urgency_data = {
            "Critical": 0,
            "High": 0,
            "Medium": 0
        }

        for row in urgency_rows:
            urgency_data[row["urgency"]] = row["total"]

        # ---------------------------------------------
        # EMERGENCY STATUS ANALYTICS
        # ---------------------------------------------

        status_rows = conn.execute("""
            SELECT status, COUNT(*) AS total
            FROM emergency_reports
            WHERE date(created_at) BETWEEN ? AND ?
            GROUP BY status
        """, (start_date, end_date)).fetchall()

        status_data = {
            row["status"]: row["total"]
            for row in status_rows
        }

        # ---------------------------------------------
        # HEALTH RECORD ACTIVITIES
        # ---------------------------------------------

        health_rows = conn.execute("""
            SELECT record_type, COUNT(*) AS total
            FROM health_records
            WHERE date(record_date) BETWEEN ? AND ?
            GROUP BY record_type
        """, (start_date, end_date)).fetchall()

        health_labels = [
            row["record_type"].replace("_", " ").title()
            for row in health_rows
        ]

        health_values = [
            row["total"] for row in health_rows
        ]

        # ---------------------------------------------
        # UPCOMING HEALTH RECORD REMINDERS
        # ---------------------------------------------

        upcoming_records = conn.execute("""
            SELECT COUNT(*)
            FROM health_records
            WHERE next_date IS NOT NULL
              AND date(next_date) >= date('now')
        """).fetchone()[0]

        # ---------------------------------------------
        # KEY INSIGHTS
        # ---------------------------------------------

        insights = []

        if breed_rows:
            top_breed = breed_rows[0]

            insights.append(
                f"Most registered breed: {top_breed['breed']} "
                f"({top_breed['total']} cows)."
            )
        else:
            insights.append("No registered cows are available yet.")

        total_emergencies = sum(urgency_data.values())

        if total_emergencies > 0:
            highest_priority = max(
                urgency_data,
                key=urgency_data.get
            )

            insights.append(
                f"Most frequent emergency priority: "
                f"{highest_priority}."
            )
        else:
            insights.append(
                "No emergency reports were recorded in this period."
            )

        insights.append(
            f"{upcoming_records} health records have an upcoming "
            "or current follow-up date."
        )

        if registration_rows:
            insights.append(
                f"{sum(registration_values)} cow registrations "
                "were recorded during the selected period."
            )
        else:
            insights.append(
                "No dated cow registrations were found in this period."
            )

        # ---------------------------------------------
        # MANAGEMENT SUGGESTIONS
        # ---------------------------------------------

        suggestions = []

        if urgency_data["Critical"] > 0:
            suggestions.append(
                "Review critical emergency reports and their current status."
            )

        if upcoming_records > 0:
            suggestions.append(
                "Review upcoming health checkups and vaccination dates."
            )

        if not registration_rows:
            suggestions.append(
                "Check cow registration dates to improve historical trend reporting."
            )

        if not suggestions:
            suggestions.append(
                "Continue maintaining accurate cow and health records."
            )

        return {
            "total_cows": total_cows,
            "total_owners": total_owners,
            "emergency_cases": emergency_cases,
            "health_records": health_records,

            "breed_labels": breed_labels,
            "breed_values": breed_values,

            "registration_months": registration_months,
            "registration_values": registration_values,

            "urgency_data": urgency_data,
            "status_data": status_data,

            "health_labels": health_labels,
            "health_values": health_values,

            "insights": insights,
            "suggestions": suggestions,

            "start_date": start_date,
            "end_date": end_date
        }

    finally:
        conn.close()

       # ========================================
# ADMIN BROADCAST MESSAGES
# ========================================

@app.route("/broadcast-messages", methods=["GET", "POST"])
@login_required
@role_required("admin")
def broadcast_messages():

    conn = get_db_connection()

    try:

        if request.method == "POST":

            title = request.form.get("title", "").strip()
            message = request.form.get("message", "").strip()

            if not title or not message:
                flash("Please enter both title and message.")
                return redirect(url_for("broadcast_messages"))

            # SAVE BROADCAST MESSAGE
            conn.execute("""
                INSERT INTO broadcast_messages
                (title, message, sent_by)
                VALUES (?, ?, ?)
            """, (
                title,
                message,
                session["user_id"]
            ))

            conn.commit()

            flash("Message sent successfully to all cow owners!")
            return redirect(url_for("broadcast_messages"))

        # FETCH PREVIOUS BROADCASTS
        broadcasts = conn.execute("""
            SELECT *
            FROM broadcast_messages
            ORDER BY created_at DESC
        """).fetchall()

        return render_template(
            "broadcast_messages.html",
            broadcasts=broadcasts,
            role=session.get("role")
        )

    except Exception as e:

        print("BROADCAST MESSAGE ERROR:", e)

        flash("Unable to process broadcast message.")

        return redirect(url_for("dashboard"))

    finally:

        conn.close() 

# ========================================
# COW OWNER MESSAGES
# ========================================

@app.route("/owner-messages")
@login_required
@role_required("owner")
def owner_messages():

    conn = get_db_connection()

    try:
        # Mark announcements as read for this owner
        conn.execute("""
            INSERT OR IGNORE INTO broadcast_reads (broadcast_id, owner_id)
            SELECT id, ?
            FROM broadcast_messages
        """, (session["user_id"],))

        conn.commit()

        # Fetch all announcements
        broadcasts = conn.execute("""
            SELECT *
            FROM broadcast_messages
            ORDER BY created_at DESC
        """).fetchall()

        return render_template(
            "owner_messages.html",
            broadcasts=broadcasts,
            role=session.get("role")
        )

    except Exception as e:
        print("OWNER MESSAGES ERROR:", e)
        flash("Unable to load announcements.")
        return redirect(url_for("dashboard"))

    finally:
        conn.close()
# =====================================================
# FARM ANALYTICS PAGE
# =====================================================

@app.route("/farm-analytics")
@login_required
def farm_analytics():

    if session.get("role") != "admin":
        flash("Access denied. Admin only.", "error")
        return redirect(url_for("dashboard"))

    today = date.today()
    default_start = today - timedelta(days=364)

    start_date = request.args.get(
        "start_date",
        default_start.isoformat()
    )

    end_date = request.args.get(
        "end_date",
        today.isoformat()
    )

    try:
        start_obj = datetime.strptime(
            start_date, "%Y-%m-%d"
        ).date()

        end_obj = datetime.strptime(
            end_date, "%Y-%m-%d"
        ).date()

        if start_obj > end_obj:
            raise ValueError("Invalid date range.")

        if end_obj > today:
            raise ValueError("Future dates are not allowed.")

    except ValueError:
        flash("Please select a valid date range.", "error")
        return redirect(url_for("farm_analytics"))

    analytics = get_farm_analytics_data(
        start_date,
        end_date
    )

    return render_template(
        "farm_analytics.html",
        analytics=analytics
    )


# =====================================================
# FARM ANALYTICS - EXCEL EXPORT
# =====================================================

@app.route("/farm-analytics/export")
@login_required
def export_farm_analytics():

    if session.get("role") != "admin":
        flash("Access denied. Admin only.", "error")
        return redirect(url_for("dashboard"))

    today = date.today()

    start_date = request.args.get(
        "start_date",
        (today - timedelta(days=364)).isoformat()
    )

    end_date = request.args.get(
        "end_date",
        today.isoformat()
    )

    try:
        start_obj = datetime.strptime(
            start_date, "%Y-%m-%d"
        ).date()

        end_obj = datetime.strptime(
            end_date, "%Y-%m-%d"
        ).date()

        if start_obj > end_obj or end_obj > today:
            raise ValueError("Invalid date range.")

    except ValueError:
        flash("Invalid export date range.", "error")
        return redirect(url_for("farm_analytics"))

    data = get_farm_analytics_data(
        start_date,
        end_date
    )

    workbook = Workbook()

    # ---------------------------------------------
    # SUMMARY SHEET
    # ---------------------------------------------

    summary = workbook.active
    summary.title = "Farm Overview"

    summary.append(["COWCARE AI - FARM ANALYTICS"])
    summary.append(["Selected Period", start_date, "to", end_date])
    summary.append([])
    summary.append(["Metric", "Value"])

    summary.append(["Total Cows", data["total_cows"]])
    summary.append(["Total Owners", data["total_owners"]])
    summary.append(["Emergency Cases", data["emergency_cases"]])
    summary.append(["Health Records", data["health_records"]])

    # ---------------------------------------------
    # BREED DISTRIBUTION SHEET
    # ---------------------------------------------

    breeds = workbook.create_sheet("Breed Distribution")
    breeds.append(["Breed", "Number of Cows"])

    for label, value in zip(
        data["breed_labels"],
        data["breed_values"]
    ):
        breeds.append([label, value])

    # ---------------------------------------------
    # REGISTRATION TREND SHEET
    # ---------------------------------------------

    trends = workbook.create_sheet("Registration Trends")
    trends.append(["Month", "Registrations"])

    for label, value in zip(
        data["registration_months"],
        data["registration_values"]
    ):
        trends.append([label, value])

    # ---------------------------------------------
    # EMERGENCY SHEET
    # ---------------------------------------------

    emergencies = workbook.create_sheet("Emergency Analytics")
    emergencies.append(["Priority", "Number of Reports"])

    for label, value in data["urgency_data"].items():
        emergencies.append([label, value])

    emergencies.append([])
    emergencies.append(["Status", "Number of Reports"])

    for label, value in data["status_data"].items():
        emergencies.append([label, value])

    # ---------------------------------------------
    # HEALTH SHEET
    # ---------------------------------------------

    health = workbook.create_sheet("Health Activities")
    health.append(["Record Type", "Number of Records"])

    for label, value in zip(
        data["health_labels"],
        data["health_values"]
    ):
        health.append([label, value])

    # ---------------------------------------------
    # FORMAT WORKSHEETS
    # ---------------------------------------------

    for sheet in workbook.worksheets:
        sheet.freeze_panes = "A2"

        for column in sheet.columns:
            max_length = max(
                len(str(cell.value or ""))
                for cell in column
            )

            sheet.column_dimensions[
                column[0].column_letter
            ].width = min(max_length + 4, 40)

    output = BytesIO()
    workbook.save(output)
    output.seek(0)

    return send_file(
        output,
        as_attachment=True,
        download_name="COWCARE_Farm_Analytics.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
  # ==========================================
# VETERINARY MANAGEMENT
# ==========================================

@app.route("/veterinarians", methods=["GET", "POST"])
@login_required
@role_required("admin")
def veterinarians():

    conn = get_db_connection()

    try:

        if request.method == "POST":

            name = request.form.get("name", "").strip()
            qualification = request.form.get("qualification", "").strip()
            specialization = request.form.get("specialization", "").strip()
            phone = request.form.get("phone", "").strip()
            clinic_name = request.form.get("clinic_name", "").strip()
            address = request.form.get("address", "").strip()
            availability = request.form.get("availability", "").strip()
            status = request.form.get("status", "Active")

            if not name or not phone:
                flash("Doctor name and phone number are required.", "error")
                return redirect(url_for("veterinarians"))

            conn.execute("""
                INSERT INTO veterinarians (
                    name,
                    qualification,
                    specialization,
                    phone,
                    clinic_name,
                    address,
                    availability,
                    status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                name,
                qualification,
                specialization,
                phone,
                clinic_name,
                address,
                availability,
                status
            ))

            conn.commit()

            flash("Veterinary doctor added successfully!", "success")
            return redirect(url_for("veterinarians"))

        veterinarians_list = conn.execute("""
            SELECT *
            FROM veterinarians
            ORDER BY id DESC
        """).fetchall()

        return render_template(
            "veterinarians.html",
            veterinarians=veterinarians_list,
            role=session.get("role")
        )

    except Exception as e:

        print("VETERINARIAN ERROR:", e)
        flash("Something went wrong while loading Veterinary Management.", "error")
        return redirect(url_for("dashboard"))

    finally:
        conn.close()
    # ==========================================
# VETERINARY DIRECTORY - COW OWNER
# ==========================================

@app.route("/veterinary-directory")
@login_required
@role_required("owner")
def veterinary_directory():

    conn = get_db_connection()

    try:

        doctors = conn.execute("""
            SELECT *
            FROM veterinarians
            WHERE status = 'Active'
            ORDER BY name ASC
        """).fetchall()

        return render_template(
            "veterinary_directory.html",
            doctors=doctors,
            role=session.get("role")
        )

    except Exception as e:

        print("VETERINARY DIRECTORY ERROR:", e)
        flash("Unable to load veterinary directory.", "error")
        return redirect(url_for("dashboard"))

    finally:
        conn.close()
# ==========================================
# REGISTER FARM ANALYTICS ROUTES
# ==========================================

print("REGISTERED FARM ANALYTICS ROUTES:")

for rule in app.url_map.iter_rules():
    if "farm" in rule.endpoint:
        print(rule.endpoint, rule.rule)


# ==========================================
# START COWCARE AI
# ==========================================
print("REGISTERED FEEDBACK ROUTES:")

for rule in app.url_map.iter_rules():
    if "feedback" in rule.rule:
        print(rule.endpoint, rule.rule)
if __name__ == "__main__":
    print("Starting COWCARE AI server...")
    app.run(
        host="127.0.0.1",
        port=5000,
        debug=True,
        use_reloader=False
    )


