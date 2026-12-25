import streamlit as st
import streamlit.components.v1 as components
import pandas as pd
import psycopg2
import datetime
import io
import os
import base64
import random
import uuid
from pathlib import Path
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image, HRFlowable
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib import colors
from reportlab.lib.units import cm
from reportlab.lib.enums import TA_CENTER

BOOKS_DIR = Path("school_books_storage")
BOOKS_DIR.mkdir(parents=True, exist_ok=True)

# ====================== CONFIG ======================
CLASS_LEVELS = ["P1A", "P1B", "P2A", "P2B", "P3A", "P3B", "P4A", "P4B", "P5", "P6"]
SUBJECT_LIST = ["English", "Kinyarwanda", "Mathematics", "SET", "SST"]
ASSESSMENT_TYPES = ["Homework", "Exercise", "Quiz", "Exam", "Midterm"]

PAYMENT_MONTHS = []
for year in range(2026, 2031):
    start = 11 if year == 2026 else 1
    for m in range(start, 13):
        PAYMENT_MONTHS.append(f"{year}-{m:02d}")

PAYMENT_STATUS = ["Paid", "Not paid", "Late 5 days", "Late 5-10 days", "Late 15 days", "Bonus", "Drop out"]
MONTHLY_FEE = 5000


# ====================== DATABASE (NEON POSTGRESQL) ======================
def get_db_url():
    url = st.secrets.get("DATABASE_URL") or os.getenv("DATABASE_URL")
    if not url:
        st.error("Missing DATABASE_URL in Streamlit Secrets or Environment Variables.")
        st.stop()
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)
    if "&channel_binding=require" in url:
        url = url.replace("&channel_binding=require", "")
    return url


@st.cache_resource
def _open_fresh_pg_conn():
    return psycopg2.connect(
        get_db_url(),
        keepalives=1,
        keepalives_idle=30,
        keepalives_interval=10,
        keepalives_count=5,
        connect_timeout=10
    )


@st.cache_resource
def _get_shared_pg_conn():
    """Keeps one persistent SSL connection to Neon alive across clicks."""
    return _open_fresh_pg_conn()


def _ensure_alive_conn():
    """Verifies the cached connection is truly alive on the server; reconnects if Neon dropped it."""
    conn = _get_shared_pg_conn()
    try:
        if conn.closed:
            raise psycopg2.OperationalError("closed")
        with conn.cursor() as test_cur:
            test_cur.execute("SELECT 1")
        return conn
    except Exception:
        try:
            conn.close()
        except Exception:
            pass
        st.cache_resource.clear()
        return _get_shared_pg_conn()


class NeonConnWrapper:
    """Reuses a verified persistent psycopg2 connection and auto-refreshes cache on commit."""
    def __init__(self):
        self.raw = _ensure_alive_conn()

    def cursor(self):
        self.raw = _ensure_alive_conn()
        return self.raw.cursor()

    def execute(self, sql, params=None):
        cur = self.cursor()
        sql_pg = sql.replace("?", "%s")
        try:
            if params is not None:
                cur.execute(sql_pg, params)
            else:
                cur.execute(sql_pg)
        except Exception:
            if not self.raw.closed:
                self.raw.rollback()
            raise
        return cur

    def commit(self):
        if not self.raw.closed:
            self.raw.commit()
        st.cache_data.clear()

    def close(self):
        pass


def get_conn():
    return NeonConnWrapper()


@st.cache_data(ttl=120, show_spinner=False)
def read_sql(query, params=None):
    """Caches SELECT results in RAM for 2 minutes; auto-clears immediately on any Save/commit."""
    sql_pg = query.replace("?", "%s")
    for attempt in range(2):
        conn = _ensure_alive_conn()
        try:
            return pd.read_sql_query(sql_pg, conn, params=params)
        except Exception:
            try:
                if not conn.closed:
                    conn.rollback()
            except Exception:
                pass
            st.cache_resource.clear()
            if attempt == 1:
                raise


def init_db():
    conn = get_conn()
    c = conn.cursor()

    c.execute("""
        CREATE TABLE IF NOT EXISTS staff (
            staff_id SERIAL PRIMARY KEY,
            full_name TEXT NOT NULL,
            role TEXT NOT NULL,
            username TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL,
            phone TEXT,
            assigned_classes TEXT,
            assigned_subjects TEXT,
            status TEXT DEFAULT 'Active'
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS students (
            student_id SERIAL PRIMARY KEY,
            student_name TEXT NOT NULL,
            gender TEXT,
            dob TEXT,
            grade TEXT NOT NULL,
            parent_name TEXT,
            parent_phone TEXT,
            parent_email TEXT,
            address TEXT,
            enrollment_date TEXT,
            created_at TEXT,
            status TEXT DEFAULT 'Active'
        )
    """)
    c.execute("ALTER TABLE students ADD COLUMN IF NOT EXISTS parent_email TEXT")
    c.execute("ALTER TABLE students ADD COLUMN IF NOT EXISTS created_at TEXT")

    c.execute("""
        CREATE TABLE IF NOT EXISTS grades (
            grade_id SERIAL PRIMARY KEY,
            student_id INTEGER REFERENCES students(student_id),
            subject TEXT,
            term TEXT,
            assessment_type TEXT,
            exam_type TEXT,
            score REAL,
            max_score REAL DEFAULT 100,
            teacher TEXT,
            date TEXT,
            date_recorded TEXT
        )
    """)
    c.execute("ALTER TABLE grades ADD COLUMN IF NOT EXISTS assessment_type TEXT")
    c.execute("ALTER TABLE grades ADD COLUMN IF NOT EXISTS date TEXT")

    c.execute("""
        CREATE TABLE IF NOT EXISTS language_skills (
            skill_id SERIAL PRIMARY KEY,
            student_id INTEGER REFERENCES students(student_id),
            term TEXT NOT NULL,
            language TEXT NOT NULL,
            speaking TEXT,
            reading TEXT,
            writing TEXT,
            teacher TEXT,
            UNIQUE (student_id, term, language)
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS attendance (
            attendance_id SERIAL PRIMARY KEY,
            student_id INTEGER REFERENCES students(student_id),
            date TEXT,
            status TEXT,
            teacher TEXT,
            notes TEXT
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS teacher_attendance (
            attendance_id SERIAL PRIMARY KEY,
            teacher_name VARCHAR(150) NOT NULL,
            date DATE NOT NULL,
            arrival_time TIME,
            departure_time TIME,
            status VARCHAR(30) NOT NULL,
            notes TEXT,
            recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (teacher_name, date)
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS lesson_reports (
            report_id SERIAL PRIMARY KEY,
            teacher_name VARCHAR(150) NOT NULL,
            grade VARCHAR(50) NOT NULL,
            subject VARCHAR(100) NOT NULL,
            lesson_date DATE NOT NULL,
            lesson_topic VARCHAR(255) NOT NULL,
            learning_objectives TEXT NOT NULL,
            lesson_activities TEXT,
            exercises_given TEXT,
            homework TEXT,
            objective_achieved VARCHAR(50) NOT NULL,
            overall_comment TEXT,
            challenges TEXT,
            next_steps TEXT,
            prepared_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (teacher_name, grade, subject, lesson_date)
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS payments (
            payment_id SERIAL PRIMARY KEY,
            student_id INTEGER REFERENCES students(student_id),
            month_year TEXT,
            amount REAL,
            status TEXT DEFAULT 'Paid',
            paid_date TEXT,
            payment_type TEXT,
            term TEXT,
            payment_date TEXT,
            receipt_no TEXT,
            recorded_by TEXT
        )
    """)
    c.execute("ALTER TABLE payments ADD COLUMN IF NOT EXISTS month_year TEXT")
    c.execute("ALTER TABLE payments ADD COLUMN IF NOT EXISTS status TEXT DEFAULT 'Paid'")
    c.execute("ALTER TABLE payments ADD COLUMN IF NOT EXISTS paid_date TEXT")

    c.execute("""
        CREATE TABLE IF NOT EXISTS lesson_plans_v2 (
            plan_id SERIAL PRIMARY KEY,
            teacher_name TEXT,
            grade TEXT,
            lesson_date TEXT,
            status TEXT,
            subject TEXT,
            lesson_topic TEXT,
            curriculum_unit TEXT,
            duration_mins INTEGER,
            time_breakdown TEXT,
            learning_objectives TEXT,
            materials_needed TEXT,
            linked_book TEXT,
            lesson_activities TEXT,
            differentiation TEXT,
            assessment_method TEXT,
            exercises_given TEXT,
            homework TEXT,
            objective_achieved TEXT,
            overall_comment TEXT,
            challenges TEXT,
            next_steps TEXT,
            admin_status TEXT DEFAULT 'Pending Review',
            admin_feedback TEXT DEFAULT '',
            updated_at TEXT
        )
    """)
    c.execute("ALTER TABLE lesson_plans_v2 ADD COLUMN IF NOT EXISTS admin_status TEXT DEFAULT 'Pending Review'")
    c.execute("ALTER TABLE lesson_plans_v2 ADD COLUMN IF NOT EXISTS admin_feedback TEXT DEFAULT ''")

    c.execute("""
        CREATE TABLE IF NOT EXISTS school_resources (
            res_id SERIAL PRIMARY KEY,
            title TEXT NOT NULL,
            subject TEXT NOT NULL,
            grade_level TEXT NOT NULL,
            resource_type TEXT NOT NULL,
            file_name TEXT,
            file_bytes BYTEA,
            url_link TEXT,
            uploaded_by TEXT,
