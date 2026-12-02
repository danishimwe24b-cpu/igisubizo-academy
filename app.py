import streamlit as st
import pandas as pd
import psycopg2

import datetime
import io
import os 
import base64
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image, HRFlowable
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib import colors
from reportlab.lib.units import cm
from reportlab.lib.enums import TA_CENTER, TA_LEFT
import uuid
from pathlib import Path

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
        # Automatically refresh read_sql cache whenever ANY page saves data
        st.cache_data.clear()

    def close(self):
        # Keep the shared connection pooled instead of closing & re-handshaking SSL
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
            address TEXT,
            enrollment_date TEXT,
            status TEXT DEFAULT 'Active'
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS grades (
            grade_id SERIAL PRIMARY KEY,
            student_id INTEGER REFERENCES students(student_id),
            subject TEXT,
            term TEXT,
            exam_type TEXT,
            score REAL,
            max_score REAL DEFAULT 100,
            teacher TEXT,
            date_recorded TEXT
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
            amount REAL,
            payment_type TEXT,
            term TEXT,
            payment_date TEXT,
            receipt_no TEXT,
            recorded_by TEXT
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS conduct (
            conduct_id SERIAL PRIMARY KEY,
            student_id INTEGER REFERENCES students(student_id),
            date TEXT,
            incident_type TEXT,
            description TEXT,
            action_taken TEXT,
            reported_by TEXT
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS permissions (
            perm_id SERIAL PRIMARY KEY,
            student_id INTEGER REFERENCES students(student_id),
            date TEXT,
            type TEXT,
            reason TEXT,
            status TEXT,
            approved_by TEXT
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            msg_id SERIAL PRIMARY KEY,
            sender TEXT,
            recipient TEXT,
            subject TEXT,
            body TEXT,
            sent_at TEXT
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS notifications (
            notif_id SERIAL PRIMARY KEY,
            title TEXT,
            message TEXT,
            created_by TEXT,
            created_at TEXT
       )
   """)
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
            updated_at TEXT
        )
    """)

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
            uploaded_at TEXT
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS class_timetables (
            grade TEXT PRIMARY KEY,
            schedule_json TEXT NOT NULL,
            updated_by TEXT,
            updated_at TEXT
        )
    """)

    # Default Admin
    c.execute("SELECT COUNT(*) FROM staff WHERE username='admin'")
    if c.fetchone()[0] == 0:
        c.execute("""
            INSERT INTO staff (full_name, role, username, password, phone, assigned_classes, assigned_subjects, status)
            VALUES ('Head Administrator', 'Administration', 'admin', 'admin123', '0783043094/0791242928', 'ALL', 'ALL', 'Active')
        """)

    conn.commit()
    conn.close()



import random

def generate_school_master_timetable(classes_list, subjects_list, staff_df, days, periods_per_day):
    """Generates a clash-free master timetable across all classes and assigns teachers automatically."""
    # Map each (class, subject) to an assigned teacher from the staff table
    teacher_map = {}
    if not staff_df.empty:
        teachers = staff_df[staff_df["role"] != "Administration"]
        for cls in classes_list:
            for subj in subjects_list:
                matched_teacher = "Unassigned"
                for _, row in teachers.iterrows():
                    t_classes = str(row.get("assigned_classes", ""))
                    t_subjs = str(row.get("assigned_subjects", ""))
                    cls_ok = ("ALL" in t_classes) or (cls in [c.strip() for c in t_classes.split(",")])
                    subj_ok = ("ALL" in t_subjs) or (subj in [s.strip() for s in t_subjs.split(",")])
                    if cls_ok and subj_ok:
                        matched_teacher = row["full_name"]
                        break
                teacher_map[(cls, subj)] = matched_teacher

    master_rows = []
    # Track busy teachers per (day, period) to avoid double-booking
    busy_teachers = {(d, p): set() for d in days for p in range(1, periods_per_day + 1)}

    for cls in classes_list:
        for p in range(1, periods_per_day + 1):
            row_data = {"Class": cls, "Period": f"Period {p}"}
            for day in days:
                candidates = list(subjects_list)
                random.shuffle(candidates)
                chosen_cell = "Free / Study"
                for subj in candidates:
                    t_name = teacher_map.get((cls, subj), "Unassigned")
                    if t_name == "Unassigned" or t_name not in busy_teachers[(day, p)]:
                        chosen_cell = f"{subj} ({t_name})" if t_name != "Unassigned" else subj
                        if t_name != "Unassigned":
                            busy_teachers[(day, p)].add(t_name)
                        break
                row_data[day] = chosen_cell
            master_rows.append(row_data)

    return pd.DataFrame(master_rows)


def build_lesson_pdf(plan_dict, class_name):
    """Generates an official Igisubizo Academy Lesson Plan PDF using ReportLab."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        rightMargin=1.5*cm,
        leftMargin=1.5*cm,
        topMargin=1.5*cm,
        bottomMargin=1.5*cm
    )
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "TitleStyle",
        parent=styles["Heading1"],
        alignment=TA_CENTER,
        textColor=colors.HexColor("#0B6E4F")
    )
    sub_style = ParagraphStyle(
        "SubStyle",
        parent=styles["Normal"],
        alignment=TA_CENTER,
        fontSize=10,
        textColor=colors.grey
    )
    sec_style = ParagraphStyle(
        "SecStyle",
        parent=styles["Heading3"],
        textColor=colors.HexColor("#0A3D62"),
        spaceBefore=8,
        spaceAfter=4
    )
    body_style = styles["Normal"]

    elements = [
        Paragraph("IGISUBIZO ACADEMY — LESSON PLAN & EVALUATION", title_style),
        Paragraph(
            f"Class: {class_name} | Date: {plan_dict.get('lesson_date', '')} | Status: {plan_dict.get('status', '')}",
            sub_style
        ),
        Spacer(1, 10),
        HRFlowable(width="100%", thickness=1, color=colors.HexColor("#0B6E4F")),
        Spacer(1, 10)
    ]

    meta_data = [
        ["Teacher:", str(plan_dict.get("teacher_name", "")), "Subject:", str(plan_dict.get("subject", ""))],
        ["Topic:", str(plan_dict.get("lesson_topic", "")), "Duration:", f"{plan_dict.get('duration_mins', 40)} mins"],
        ["Curriculum Unit:", str(plan_dict.get("curriculum_unit", "")), "Reference Book:", str(plan_dict.get("linked_book", ""))],
        ["Materials:", str(plan_dict.get("materials_needed", "")), "Assessment:", str(plan_dict.get("assessment_method", ""))],
    ]
    t = Table(meta_data, colWidths=[3.2*cm, 5.8*cm, 3.2*cm, 5.8*cm])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#EEF6F3")),
        ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#EEF6F3")),
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("FONTNAME", (2, 0), (2, -1), "Helvetica-Bold"),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("PADDING", (0, 0), (-1, -1), 5),
    ]))
    elements.extend([t, Spacer(1, 10)])

    sections = [
        ("1. Learning Objectives", plan_dict.get("learning_objectives", "")),
        ("2. Time Breakdown", plan_dict.get("time_breakdown", "")),
        ("3. Teaching & Learning Activities", plan_dict.get("lesson_activities", "")),
        ("4. Differentiation / Special Needs Support", plan_dict.get("differentiation", "")),
        (
            "5. Class Exercises & Homework",
            f"Exercises: {plan_dict.get('exercises_given', '')}<br/>Homework: {plan_dict.get('homework', '')}"
        ),
        (
            f"6. Post-Lesson Evaluation ({plan_dict.get('objective_achieved', '')})",
            f"Comment: {plan_dict.get('overall_comment', '')}<br/>"
            f"Challenges: {plan_dict.get('challenges', '')}<br/>"
            f"Next Steps: {plan_dict.get('next_steps', '')}"
        )
    ]
    for heading, content in sections:
        elements.append(Paragraph(heading, sec_style))
        elements.append(Paragraph(str(content or "N/A").replace("\n", "<br/>"), body_style))

    doc.build(elements)
    buf.seek(0)
    return buf.getvalue()
    
    conn.commit()
    conn.close()
# ====================== PAGE SETUP ======================
st.set_page_config(page_title="Igisubizo Academy", page_icon="🎓", layout="wide")

init_db()

init_db()

# Custom CSS
st.markdown(
    '<style>.main-header { background: linear-gradient(90deg, #0B6E4F 0%, #0A3D62 100%); '
    'padding: 1.2rem; border-radius: 12px; color: white; text-align: center; margin-bottom: 1rem; }</style>',
    unsafe_allow_html=True
)


# ====================== SESSION ======================


# ====================== SESSION ======================
if "logged_in" not in st.session_state:
    st.session_state.logged_in = False
    st.session_state.user_name = ""
    st.session_state.user_role = ""
    st.session_state.username = ""
    st.session_state.assigned_classes = "ALL"
    st.session_state.assigned_subjects = "ALL"

# ====================== LOGIN ======================
if not st.session_state.logged_in:
    col1, col2, col3 = st.columns([1, 2, 1])
    with col2:
        if os.path.exists("logo.png"):
            st.image("logo.png", width=180)
        st.markdown("<h2 style='text-align:center;'>IGISUBIZO ACADEMY</h2>", unsafe_allow_html=True)
        st.markdown("<p style='text-align:center;'>School Management System</p>", unsafe_allow_html=True)

        st.info("Default Admin: username `admin` / password `admin123`")

        with st.form("login_form"):
            role = st.selectbox("Select Role", ["Administration", "Teacher", "Register Officer"])
            uname = st.text_input("Username").strip()
            pwd = st.text_input("Password", type="password").strip()
            if st.form_submit_button("Login", use_container_width=True):
                df = read_sql(
                    "SELECT * FROM staff WHERE LOWER(username)=%s AND password=%s AND role=%s AND status='Active'",
                    params=(uname.lower(), pwd, role)
                )
                if not df.empty:
                    rec = df.iloc[0]
                    st.session_state.logged_in = True
                    st.session_state.user_name = rec["full_name"]
                    st.session_state.user_role = rec["role"]
                    st.session_state.username = rec["username"]
                    st.session_state.assigned_classes = rec["assigned_classes"] or "ALL"
                    st.session_state.assigned_subjects = rec["assigned_subjects"] or "ALL"
                    st.rerun()
                else:
                    st.error("Invalid credentials or role")
    st.stop()


# ====================== HELPERS ======================
def allowed_classes():
    if st.session_state.assigned_classes == "ALL":
        return CLASS_LEVELS
    return [x.strip() for x in st.session_state.assigned_classes.split(",") if x.strip()]


def allowed_subjects():
    if st.session_state.assigned_subjects == "ALL":
        return SUBJECT_LIST
    return [x.strip() for x in st.session_state.assigned_subjects.split(",") if x.strip()]


# ====================== SIDEBAR ======================
with st.sidebar:
    if os.path.exists("logo.png"):
        st.image("logo.png", width=120)
    st.success(f"👤 **{st.session_state.user_name}**\n\n{st.session_state.user_role}")
    if st.session_state.user_role == "Teacher":
        st.caption(f"Classes: {st.session_state.assigned_classes}")
        st.caption(f"Subjects: {st.session_state.assigned_subjects}")

    if st.button("Logout", use_container_width=True):
        for key in list(st.session_state.keys()):
            del st.session_state[key]
        st.rerun()

    st.divider()

    if st.session_state.user_role == "Administration":
        menu = st.radio("Navigation", [
            "Dashboard", "Students", "Staff & Teachers", "Grades",
            "Attendance", "Payments", "Report Cards", 
            "Permission & Emergency", "Notifications", "Messages", "Removed Records"
        ])
    elif st.session_state.user_role == "Teacher":
        menu = st.radio("Navigation", [
            "Grades", "Attendance", "Report Cards", 
            "Permission & Emergency", "Notifications", "Messages"
        ])
    else:
        menu = st.radio("Navigation", [
            "Students", "Payments", "Report Cards", 
            "Permission & Emergency", "Messages"
        ])

if "menu" not in locals():
    menu = "Dashboard"

if menu == "Dashboard":
    st.markdown("<div class='main-header'><h2>📊 Administration Dashboard</h2></div>", unsafe_allow_html=True)

    active_students = read_sql("SELECT COUNT(*) as c FROM students WHERE status='Active'").iloc[0]["c"]
    inactive_students = read_sql("SELECT COUNT(*) as c FROM students WHERE status='Inactive'").iloc[0]["c"]
    total_paid = read_sql("SELECT COALESCE(SUM(amount),0) as t FROM payments WHERE status='Paid'").iloc[0]["t"]
    active_staff = read_sql("SELECT COUNT(*) as c FROM staff WHERE status='Active'").iloc[0]["c"]

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Active Students", active_students)
    c2.metric("Inactive Students", inactive_students)
    c3.metric("Fees Collected", f"{total_paid:,.0f} RWF")
    c4.metric("Active Staff", active_staff)

    st.subheader("Students per Class Level")
    df = read_sql("SELECT grade, COUNT(*) as total FROM students WHERE status='Active' GROUP BY grade")
    if not df.empty:
        st.bar_chart(df.set_index("grade"))
    else:
        st.info("No active students yet")

    st.subheader("Recent Payments")
    st.dataframe(read_sql("""
        SELECT s.student_name, s.grade, p.month_year, p.amount, p.status, p.paid_date
        FROM payments p JOIN students s ON p.student_id = s.student_id
        ORDER BY p.payment_id DESC LIMIT 15
    """), use_container_width=True)

# ====================== STUDENTS ======================
elif menu == "Students":
    st.header("👥 Students Management")
    conn = get_conn()
    tab1, tab2, tab3, tab4 = st.tabs(["Active Students", "Add Student", "Edit Student", "Change Status"])

    with tab1:
        grade = st.selectbox("Filter by Class Level", ["All"] + CLASS_LEVELS, key="stu_filter_grade")
        if grade == "All":
            df = read_sql(
                "SELECT student_id, student_name, grade, gender, parent_name, parent_phone, parent_email, status FROM students WHERE status='Active' ORDER BY grade, student_name"
            )
        else:
            df = read_sql(
                "SELECT student_id, student_name, grade, gender, parent_name, parent_phone, parent_email, status FROM students WHERE grade=%s AND status='Active' ORDER BY student_name",
                params=(grade,)
            )
        st.dataframe(df, use_container_width=True)

    with tab2:
        with st.form("add_student_form", clear_on_submit=True):
            name = st.text_input("Student Full Name *")
            col1, col2 = st.columns(2)
            g = col1.selectbox("Class Level", CLASS_LEVELS)
            gender = col2.selectbox("Gender", ["Male", "Female"])
            pname = st.text_input("Parent / Guardian Name")
            phone = st.text_input("Parent Phone")
            email = st.text_input("Parent Email")
            if st.form_submit_button("💾 Save Student"):
                if name.strip():
                    conn.execute(
                        "INSERT INTO students (student_name, grade, gender, parent_name, parent_phone, parent_email, status, created_at) VALUES (%s,%s,%s,%s,%s,%s,'Active',%s)",
                        (name.strip(), g, gender, pname.strip(), phone.strip(), email.strip(), str(datetime.date.today()))
                    )
                    conn.commit()
                    st.success(f"Student **{name.strip()}** added successfully!")
                    st.rerun()
                else:
                    st.error("Student Full Name is required.")

    with tab3:
        st.subheader("✏️ Edit Student Information")
        all_students = read_sql("SELECT * FROM students ORDER BY grade, student_name")
        if all_students.empty:
            st.info("No students available to edit.")
        else:
            student_ids = all_students["student_id"].tolist()
            student_labels = {
                int(r["student_id"]): f"ID #{r['student_id']} - {r['student_name']} ({r['grade']})"
                for _, r in all_students.iterrows()
            }
            selected_sid = st.selectbox(
                "Select Student to Edit",
                student_ids,
                format_func=lambda x: student_labels[x],
                key="edit_stu_selector"
            )
            stu = all_students[all_students["student_id"] == selected_sid].iloc[0]

            with st.form(key=f"edit_student_form_{selected_sid}"):
                new_name = st.text_input("Student Full Name *", value=str(stu["student_name"] or ""))
                c1, c2 = st.columns(2)
                curr_grade = str(stu["grade"])
                new_grade = c1.selectbox(
                    "Class Level",
                    CLASS_LEVELS,
                    index=CLASS_LEVELS.index(curr_grade) if curr_grade in CLASS_LEVELS else 0
                )
                gender_opts = ["Male", "Female"]
                curr_gender = str(stu["gender"])
                new_gender = c2.selectbox(
                    "Gender",
                    gender_opts,
                    index=gender_opts.index(curr_gender) if curr_gender in gender_opts else 0
                )
                new_pname = st.text_input("Parent / Guardian Name", value=str(stu["parent_name"] or ""))
                new_phone = st.text_input("Parent Phone", value=str(stu["parent_phone"] or ""))
                new_email = st.text_input("Parent Email", value=str(stu["parent_email"] or ""))

                if st.form_submit_button("💾 Update Student Information", use_container_width=True):
                    if new_name.strip():
                        conn.execute("""
                            UPDATE students
                            SET student_name=%s, grade=%s, gender=%s, parent_name=%s, parent_phone=%s, parent_email=%s
                            WHERE student_id=%s
                        """, (
                            new_name.strip(), new_grade, new_gender,
                            new_pname.strip(), new_phone.strip(), new_email.strip(),
                            int(selected_sid)
                        ))
                        conn.commit()
                        st.success(f"Updated **{new_name.strip()}** successfully!")
                        st.rerun()
                    else:
                        st.error("Student Full Name cannot be empty.")

    with tab4:
        df = read_sql("SELECT student_id, student_name, grade, status FROM students ORDER BY grade, student_name")
        st.dataframe(df, use_container_width=True)
        sid = st.number_input("Student ID", min_value=1, step=1, key="status_stu_id")
        new_status = st.selectbox("New Status", ["Active", "Inactive"], key="status_stu_val")
        if st.button("Update Status"):
            conn.execute("UPDATE students SET status=%s WHERE student_id=%s", (new_status, int(sid)))
            conn.commit()
            st.success("Status updated – Inactive students are removed from active lists")
            st.rerun()
    conn.close()

# ====================== STAFF ======================
elif menu == "Staff & Teachers":
    st.header("👨‍🏫 Staff & Teachers")
    conn = get_conn()
    tab1, tab2, tab3, tab4 = st.tabs([
        "Create Account", "Edit Staff / Teacher", "Assign Classes & Subjects", "Manage Accounts"
    ])

    with tab1:
        with st.form("create_staff_form", clear_on_submit=True):
            name = st.text_input("Full Name *")
            role = st.selectbox("Role", ["Teacher", "Register Officer", "Administration"])
            uname = st.text_input("Username *")
            pwd = st.text_input("Temporary Password", value="123456")
            phone = st.text_input("Phone")
            classes = st.multiselect("Assigned Classes (Teachers)", CLASS_LEVELS)
            subjects = st.multiselect("Assigned Subjects (Teachers)", SUBJECT_LIST)
            if st.form_submit_button("Create Account"):
                if name.strip() and uname.strip():
                    cls = ",".join(classes) if classes else "ALL"
                    sub = ",".join(subjects) if subjects else "ALL"
                    try:
                        conn.execute(
                            "INSERT INTO staff (full_name, role, username, password, phone, assigned_classes, assigned_subjects, status) VALUES (%s,%s,%s,%s,%s,%s,%s,'Active')",
                            (name.strip(), role, uname.strip(), pwd.strip(), phone.strip(), cls, sub)
                        )
                        conn.commit()
                        st.success(f"Account created → Username: `{uname.strip()}` | Password: `{pwd.strip()}`")
                        st.rerun()
                    except psycopg2.IntegrityError:
                        conn.raw.rollback()
                        st.error("Username already exists.")
                else:
                    st.error("Full Name and Username are required.")

    with tab2:
        st.subheader("✏️ Edit Staff / Teacher Details")
        staff_df = read_sql("SELECT * FROM staff ORDER BY full_name")
        if staff_df.empty:
            st.info("No staff accounts found.")
        else:
            staff_ids = staff_df["staff_id"].tolist()
            staff_labels = {
                int(r["staff_id"]): f"ID #{r['staff_id']} - {r['full_name']} (@{r['username']} | {r['role']})"
                for _, r in staff_df.iterrows()
            }
            selected_staff_id = st.selectbox(
                "Select Staff Member to Edit",
                staff_ids,
                format_func=lambda x: staff_labels[x],
                key="edit_staff_selector"
            )
            stf = next(iter(staff_df[staff_df["staff_id"] == selected_staff_id].to_dict("records")))

            with st.form(key=f"edit_staff_form_{selected_staff_id}"):
                ed_name = st.text_input("Full Name *", value=str(stf["full_name"] or ""))
                role_opts = ["Teacher", "Register Officer", "Administration"]
                curr_role = str(stf["role"])
                ed_role = st.selectbox(
                    "Role",
                    role_opts,
                    index=role_opts.index(curr_role) if curr_role in role_opts else 0
                )
                ed_uname = st.text_input("Username *", value=str(stf["username"] or ""))
                ed_phone = st.text_input("Phone", value=str(stf["phone"] or ""))

                curr_cls = [c.strip() for c in str(stf["assigned_classes"] or "").split(",") if c.strip() in CLASS_LEVELS]
                curr_sub = [s.strip() for s in str(stf["assigned_subjects"] or "").split(",") if s.strip() in SUBJECT_LIST]

                ed_classes = st.multiselect("Assigned Classes", CLASS_LEVELS, default=curr_cls)
                ed_subjects = st.multiselect("Assigned Subjects", SUBJECT_LIST, default=curr_sub)

                if st.form_submit_button("💾 Update Staff Details", use_container_width=True):
                    if ed_name.strip() and ed_uname.strip():
                        cls_val = ",".join(ed_classes) if ed_classes else "ALL"
                        sub_val = ",".join(ed_subjects) if ed_subjects else "ALL"
                        try:
                            conn.execute("""
                                UPDATE staff
                                SET full_name=%s, role=%s, username=%s, phone=%s, assigned_classes=%s, assigned_subjects=%s
                                WHERE staff_id=%s
                            """, (
                                ed_name.strip(), ed_role, ed_uname.strip(), ed_phone.strip(),
                                cls_val, sub_val, int(selected_staff_id)
                            ))
                            conn.commit()
                            st.success(f"Updated **{ed_name.strip()}** successfully!")
                            st.rerun()
                        except psycopg2.IntegrityError:
                            conn.raw.rollback()
                            st.error("That username is already taken by another account.")
                    else:
                        st.error("Full Name and Username cannot be empty.")

    with tab3:
        tdf = read_sql("SELECT username, full_name, assigned_classes, assigned_subjects FROM staff WHERE role='Teacher' AND status='Active'")
        st.dataframe(tdf, use_container_width=True)
        if not tdf.empty:
            sel = st.selectbox("Select Teacher", tdf["username"].tolist(), key="assign_teacher_sel")
            new_cls = st.multiselect("Classes", CLASS_LEVELS, key="assign_cls")
            new_sub = st.multiselect("Subjects", SUBJECT_LIST, key="assign_sub")
            if st.button("Update Assignment"):
                conn.execute("UPDATE staff SET assigned_classes=%s, assigned_subjects=%s WHERE username=%s",
                             (",".join(new_cls) if new_cls else "NONE", ",".join(new_sub) if new_sub else "NONE", sel))
                conn.commit()
                st.success("Updated")
                st.rerun()

    with tab4:
        sdf = read_sql("SELECT staff_id, full_name, role, username, status FROM staff")
        st.dataframe(sdf, use_container_width=True)
        sid = st.number_input("Staff ID", min_value=1, step=1, key="manage_staff_id")
        new_pwd = st.text_input("New Password", value="123456", key="manage_staff_pwd")
        new_stat = st.selectbox("Status", ["Active", "Inactive"], key="manage_staff_stat")
        c1, c2 = st.columns(2)
        if c1.button("Update Password & Status"):
            conn.execute("UPDATE staff SET password=%s, status=%s WHERE staff_id=%s", (new_pwd, new_stat, int(sid)))
            conn.commit()
            st.success("Updated")
            st.rerun()
        if c2.button("Delete Inactive Staff"):
            conn.execute("DELETE FROM staff WHERE staff_id=%s AND status='Inactive'", (int(sid),))
            conn.commit()
            st.success("Deleted if inactive")
            st.rerun()
    conn.close()

# ====================== GRADES ======================
elif menu == "Grades":
    st.header("📝 Grades, Totals & P1–P3 Language Skills")
    conn = get_conn()
    classes = allowed_classes()
    subjects = allowed_subjects()

    tab1, tab2, tab3 = st.tabs([
        "Record Assessment Scores",
        "P1–P3 Speaking, Reading & Writing",
        "Student Auto-Totals & Progress"
    ])

    with tab1:
        c1, c2, c3, c4 = st.columns(4)
        sel_class = c1.selectbox("Class Level", classes, key="gr_class")
        sel_subj = c2.selectbox("Subject", subjects, key="gr_subj")
        sel_term = c3.selectbox("Term", ["Term 1", "Term 2", "Term 3"], key="gr_term")
        sel_type = c4.selectbox("Assessment Type", ASSESSMENT_TYPES, key="gr_type")

        col_m, col_d = st.columns(2)
        max_score = col_m.number_input("Out Of (Maximum Marks)", min_value=1.0, value=20.0, step=1.0, key="gr_max")
        assess_date = col_d.date_input("Assessment Date", value=datetime.date.today(), key="gr_date")

        students = read_sql(
            "SELECT student_id, student_name FROM students WHERE grade=%s AND status='Active' ORDER BY student_name",
            params=(sel_class,)
        )

        if students.empty:
            st.warning("No active students in this class.")
        else:
            with st.form(key=f"grades_entry_{sel_class}_{sel_subj}_{sel_term}"):
                st.write(f"Enter marks out of **{max_score:.0f}** for **{sel_class} — {sel_subj} ({sel_type})**")
                entries = []
                for _, row in students.iterrows():
                    sid = int(row["student_id"])
                    sc1, sc2 = st.columns([3, 2])
                    sc1.write(f"**{row['student_name']}**")
                    val = sc2.number_input(
                        f"Score / {max_score:.0f}",
                        min_value=0.0,
                        max_value=float(max_score),
                        value=0.0,
                        step=0.5,
                        key=f"sc_{sid}_{sel_subj}_{sel_type}",
                        label_visibility="collapsed"
                    )
                    entries.append((sid, val))

                if st.form_submit_button("💾 Save All Assessment Scores", use_container_width=True):
                    cur = conn.cursor()
                    for sid, val in entries:
                        cur.execute("""
                            INSERT INTO grades (student_id, subject, assessment_type, score, max_score, term, date, teacher)
                            VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                        """, (sid, sel_subj, sel_type, val, max_score, sel_term, str(assess_date), st.session_state.user_name))
                    conn.commit()
                    st.success(f"Saved {len(entries)} scores ({sel_subj} - {sel_type})! Totals updated automatically.")
                    st.rerun()

    with tab2:
        st.subheader("🗣️ P1, P2 & P3 Language Skills (Speaking, Reading & Writing)")
        lower_classes = [c for c in classes if c.startswith(("P1", "P2", "P3"))]
        if not lower_classes:
            st.info("This tab applies to P1, P2, and P3 classes.")
        else:
            lc1, lc2, lc3 = st.columns(3)
            l_class = lc1.selectbox("Select P1–P3 Class", lower_classes, key="lang_cls")
            l_term = lc2.selectbox("Term", ["Term 1", "Term 2", "Term 3"], key="lang_term")
            l_lang = lc3.selectbox("Language", ["English", "Kinyarwanda"], key="lang_choice")

            l_students = read_sql(
                "SELECT student_id, student_name FROM students WHERE grade=%s AND status='Active' ORDER BY student_name",
                params=(l_class,)
            )
            skill_levels = ["Excellent", "Very Good", "Good", "Needs Improvement"]

            if l_students.empty:
                st.warning("No active students in this class.")
            else:
                with st.form(key=f"lang_skills_{l_class}_{l_term}_{l_lang}"):
                    skill_rows = []
                    for _, srow in l_students.iterrows():
                        sid = int(srow["student_id"])
                        c_name, c_sp, c_rd, c_wr = st.columns([2.5, 1.5, 1.5, 1.5])
                        c_name.write(f"**{srow['student_name']}**")
                        sp = c_sp.selectbox("Speaking", skill_levels, key=f"sp_{sid}_{l_lang}_{l_term}")
                        rd = c_rd.selectbox("Reading", skill_levels, key=f"rd_{sid}_{l_lang}_{l_term}")
                        wr = c_wr.selectbox("Writing", skill_levels, key=f"wr_{sid}_{l_lang}_{l_term}")
                        skill_rows.append((sid, sp, rd, wr))

                    if st.form_submit_button("💾 Save Language Skills", use_container_width=True):
                        cur = conn.cursor()
                        for sid, sp, rd, wr in skill_rows:
                            cur.execute("""
                                INSERT INTO language_skills (student_id, term, language, speaking, reading, writing, teacher)
                                VALUES (%s,%s,%s,%s,%s,%s,%s)
                                ON CONFLICT(student_id, term, language)
                                DO UPDATE SET speaking=EXCLUDED.speaking, reading=EXCLUDED.reading, writing=EXCLUDED.writing, teacher=EXCLUDED.teacher
                            """, (sid, l_term, l_lang, sp, rd, wr, st.session_state.user_name))
                        conn.commit()
                        st.success(f"Saved {l_lang} skills for {l_class} ({l_term})!")
                        st.rerun()

    with tab3:
        st.subheader("📊 Automatic Subject Totals & Student Progress")
        p_c1, p_c2 = st.columns(2)
        p_class = p_c1.selectbox("Class", classes, key="tot_cls")
        p_term = p_c2.selectbox("Term", ["Term 1", "Term 2", "Term 3"], key="tot_term")

        p_students = read_sql(
            "SELECT student_id, student_name FROM students WHERE grade=%s AND status='Active' ORDER BY student_name",
            params=(p_class,)
        )
        if not p_students.empty:
            sel_p_stu = st.selectbox("Select Student", p_students["student_name"].tolist(), key="tot_stu")
            psid = int(p_students[p_students["student_name"] == sel_p_stu].iloc[0]["student_id"])

            tot_df = read_sql("""
                SELECT subject AS "Subject",
                       COUNT(*) AS "Assessments",
                       SUM(score) AS "Total_Score",
                       SUM(max_score) AS "Total_Out_Of",
                       ROUND((SUM(score) * 100.0 / SUM(max_score))::numeric, 1) AS "Percentage"
                FROM grades
                WHERE student_id=%s AND term=%s
                GROUP BY subject
            """, params=(psid, p_term))

            if tot_df.empty:
                st.info("No assessments recorded yet for this student in this term.")
            else:
                tot_df["Result"] = tot_df.apply(lambda r: f"{r['Total_Score']:.1f} / {r['Total_Out_Of']:.1f}", axis=1)
                st.dataframe(tot_df[["Subject", "Assessments", "Result", "Percentage"]], use_container_width=True)

                raw_prog = read_sql("""
                    SELECT date, subject, ROUND((score * 100.0 / max_score)::numeric, 1) AS pct
                    FROM grades WHERE student_id=%s AND term=%s ORDER BY date ASC
                """, params=(psid, p_term))
                st.line_chart(raw_prog.pivot_table(index="date", columns="subject", values="pct", aggfunc="mean"))
    conn.close()
    # ====================== ATTENDANCE & LESSON REPORT ======================
elif menu == "Attendance":
    st.header("📅 Daily Attendance & Lesson Preparation")
   
    classes = allowed_classes()
    teacher_name = st.session_state.user_name

    # Shared Class & Date selectors at the top
    col1, col2 = st.columns(2)
    sel_class = col1.selectbox("Select Class", classes, key="att_class")
    att_date = col2.date_input("Date", value=datetime.date.today(), key="att_date")
    date_str = str(att_date)

    # Organize into 3 clean tabs
    tab_students, tab_teacher, tab_lesson = st.tabs([
        "👨‍🎓 Student Attendance",
        "👩‍🏫 Teacher Attendance",
        "📘 Lesson Preparation & Report"
    ])

    # -------------------- TAB 1: STUDENT ATTENDANCE --------------------
    with tab_students:
        students = read_sql(
            "SELECT student_id, student_name FROM students WHERE grade=%s AND status='Active' ORDER BY student_name",
            params=(sel_class,)
        )

        if students.empty:
            st.warning("No active students in this class.")
        else:
            existing_df = read_sql(
                "SELECT student_id, status, notes FROM attendance WHERE date=%s ORDER BY attendance_id ASC",
                params=(date_str,)
            ).drop_duplicates(subset=["student_id"], keep="last")
            existing = existing_df.set_index("student_id").to_dict("index")

            with st.form("attendance_form"):
                st.write(f"Recording student attendance for **{sel_class}** on **{date_str}**")
                records = []
                for _, row in students.iterrows():
                    sid = int(row["student_id"])
                    prev_status = existing.get(sid, {}).get("status", "Present")
                    prev_notes = existing.get(sid, {}).get("notes", "")

                    c1, c2, c3 = st.columns([2, 1.5, 2.5])
                    c1.write(f"**{row['student_name']}**")
                    status_opts = ["Present", "Absent", "Late", "Excused"]
                    status = c2.selectbox(
                        "Status",
                        status_opts,
                        index=status_opts.index(prev_status) if prev_status in status_opts else 0,
                        key=f"att_st_{sid}_{date_str}",
                        label_visibility="collapsed"
                    )
                    notes = c3.text_input(
                        "Notes",
                        value=prev_notes or "",
                        placeholder="Optional note...",
                        key=f"att_nt_{sid}_{date_str}",
                        label_visibility="collapsed"
                    )
                    records.append((sid, status, notes))

                if st.form_submit_button("💾 Save Student Attendance", use_container_width=True):
                    c = conn.cursor()
                    for sid, status, notes in records:
                        c.execute(
                            "SELECT attendance_id FROM attendance WHERE student_id=%s AND date=%s ORDER BY attendance_id ASC",
                            (sid, date_str)
                        )
                        rows = c.fetchall()
                        if rows:
                            keep_id = rows[-1][0]
                            if len(rows) > 1:
                                c.execute(
                                    "DELETE FROM attendance WHERE student_id=%s AND date=%s AND attendance_id != %s",
                                    (sid, date_str, keep_id)
                                )
                            c.execute(
                                "UPDATE attendance SET status=%s, notes=%s, teacher=%s WHERE attendance_id=%s",
                                (status, notes, teacher_name, keep_id)
                            )
                        else:
                            c.execute(
                                "INSERT INTO attendance (student_id, date, status, teacher, notes) VALUES (%s,%s,%s,%s,%s)",
                                (sid, date_str, status, teacher_name, notes)
                            )
                    conn.commit()
                    st.success(f"Attendance saved for {len(records)} students on {date_str}!")
                    st.rerun()

            st.subheader("Student Attendance History")
            hist = read_sql("""
                SELECT a.date, s.student_name, a.status, a.notes, a.teacher
                FROM attendance a
                JOIN students s ON a.student_id = s.student_id
                WHERE s.grade = %s
                ORDER BY a.date DESC, s.student_name
            """, params=(sel_class,))
            st.dataframe(hist, use_container_width=True)

    # -------------------- TAB 2: TEACHER ATTENDANCE --------------------
    with tab_teacher:
        st.subheader(f"Teacher Attendance — {teacher_name}")
        t_existing = read_sql(
            "SELECT arrival_time, departure_time, status, notes FROM teacher_attendance WHERE teacher_name=%s AND date=%s",
            params=(teacher_name, date_str)
        )

        default_status = "Present"
        default_arr = datetime.time(8, 0)
        default_dep = datetime.time(16, 0)
        default_notes = ""

        if not t_existing.empty:
            row_t = t_existing.iloc[0]
            default_status = row_t["status"] or "Present"
            if row_t["arrival_time"]:
                default_arr = row_t["arrival_time"]
            if row_t["departure_time"]:
                default_dep = row_t["departure_time"]
            default_notes = row_t["notes"] or ""

        with st.form("teacher_attendance_form"):
            tc1, tc2, tc3 = st.columns(3)
            t_status_opts = ["Present", "Late", "Absent", "Excused / On Leave"]
            t_status = tc1.selectbox(
                "Attendance Status",
                t_status_opts,
                index=t_status_opts.index(default_status) if default_status in t_status_opts else 0
            )
            arr_time = tc2.time_input("Arrival Time", value=default_arr)
            dep_time = tc3.time_input("Departure Time", value=default_dep)
            t_notes = st.text_area(
                "Remarks / Reason (if late or absent)",
                value=default_notes,
                placeholder="Optional notes..."
            )

            if st.form_submit_button("💾 Save Teacher Attendance", use_container_width=True):
                conn = get_conn()
                c = conn.cursor()
                c.execute("""
                    INSERT INTO teacher_attendance (teacher_name, date, arrival_time, departure_time, status, notes)
                    VALUES (%s, %s, %s, %s, %s, %s)
                """, (t_name, str(date_str), str(arrival_time), str(departure_time), t_status, t_notes))
                conn.commit()
                conn.close()
                st.success(f"Attendance saved for {t_name}!")
                st.rerun()

        st.subheader("My Attendance Log")
        t_hist = read_sql("""
            SELECT date, status, arrival_time, departure_time, notes
            FROM teacher_attendance
            WHERE teacher_name = %s
            ORDER BY date DESC
        """, params=(teacher_name,))
        st.dataframe(t_hist, use_container_width=True)
        # -------------------- TAB 3: LESSON PREP, ADMIN REVIEW, BOOKS & MASTER TIMETABLE -------------------

    with tab_lesson:
        st.subheader(f"Academic & Lesson Management Hub ({sel_class} — {date_str})")

        if not st.session_state.get("_lesson_tables_ready"):

            _init_c = get_conn()
            _init_c.execute("""CREATE TABLE IF NOT EXISTS lesson_plans_v2 (
                plan_id SERIAL PRIMARY KEY, teacher_name TEXT, grade TEXT, lesson_date TEXT, status TEXT,
                subject TEXT, lesson_topic TEXT, curriculum_unit TEXT, duration_mins INTEGER, time_breakdown TEXT,
                learning_objectives TEXT, materials_needed TEXT, linked_book TEXT, lesson_activities TEXT,
                differentiation TEXT, assessment_method TEXT, exercises_given TEXT, homework TEXT,
                objective_achieved TEXT, overall_comment TEXT, challenges TEXT, next_steps TEXT,
                admin_status TEXT DEFAULT 'Pending Review', admin_feedback TEXT DEFAULT '', updated_at TEXT)""")
            _init_c.execute("ALTER TABLE lesson_plans_v2 ADD COLUMN IF NOT EXISTS admin_status TEXT DEFAULT 'Pending Review'")
            _init_c.execute("ALTER TABLE lesson_plans_v2 ADD COLUMN IF NOT EXISTS admin_feedback TEXT DEFAULT ''")
            _init_c.execute("""CREATE TABLE IF NOT EXISTS school_resources (
                res_id SERIAL PRIMARY KEY, title TEXT NOT NULL, subject TEXT NOT NULL, grade_level TEXT NOT NULL,
                resource_type TEXT NOT NULL, file_name TEXT, file_bytes BYTEA, url_link TEXT, uploaded_by TEXT, uploaded_at TEXT)""")
            _init_c.execute("""CREATE TABLE IF NOT EXISTS master_timetable (
                id INTEGER PRIMARY KEY, schedule_json TEXT NOT NULL, updated_by TEXT, updated_at TEXT)""")
            _init_c.commit()
            _init_c.close()
            st.session_state["_lesson_tables_ready"] = True
        current_teacher = st.session_state.get("user_name", "Teacher")
        is_admin_user = (
            st.session_state.get("user_role") == "Administration"
            or st.session_state.get("username") == "admin"
        )
        # Dynamic tabs: Admin gets the Review Inbox tab automatically

        if is_admin_user:
            sub_prep, sub_review, sub_books, sub_timetable = st.tabs([
                "📝 Lesson Prep & Evaluation",
                "📋 Admin Lesson Review",
                "📚 Books & Teaching Materials",
                "🗓️ Master & Staff Timetable"
            ])
        else:
            sub_prep, sub_books, sub_timetable = st.tabs([
                "📝 Lesson Prep & Evaluation",
                "📚 Books & Teaching Materials",
                "🗓️ School & Staff Timetable"
            ])
            sub_review = None

        # =====================================================================
        # SUB-TAB 1: LESSON PREPARATION & POST-LESSON EVALUATION
        # =====================================================================
        with sub_prep:
            past_df = read_sql(
                "SELECT * FROM lesson_plans_v2 WHERE grade = ? ORDER BY plan_id DESC",
                params=(sel_class,)
            )
            books_df = read_sql(
                "SELECT res_id, title, subject, grade_level, resource_type, file_name, url_link "
                "FROM school_resources WHERE grade_level = ? OR grade_level = 'ALL'",
                params=(sel_class,)
            )
            book_options = ["None"] + [f"{r['title']} ({r['subject']})" for _, r in books_df.iterrows()]

            col_load1, col_load2 = st.columns(2)

            
            lesson_choices = ["➕ Create New Lesson"] + [
                f"[{r['status']} | {r.get('admin_status', 'Pending')}] {r['lesson_date']} - {r['subject']}: {r['lesson_topic']}"
                for _, r in past_df.iterrows()
            ]
            selected_record = col_load1.selectbox(
                "Load Saved Draft / Duplicate Past Lesson:",
                lesson_choices,
                key=f"load_lesson_{sel_class}"
            )
            is_duplicate = col_load2.checkbox(
                "Duplicate as New",
                help="Copy a past lesson onto today's date.",
                key=f"dup_lesson_{sel_class}"
            )

            prefill = {}
            edit_id = None
            if selected_record != "➕ Create New Lesson":
                rec_idx = lesson_choices.index(selected_record) - 1
                prefill = past_df.iloc[rec_idx].to_dict()
                if not is_duplicate:
                    edit_id = int(prefill["plan_id"])

            # Show Admin Review Feedback banner if Admin reviewed this lesson
            if prefill and prefill.get("admin_feedback"):
                st.info(f"**👑 Administrator Review ({prefill.get('admin_status', 'Reviewed')}):** {prefill.get('admin_feedback')}")

            # Quick In-App Book Viewer right inside Lesson Prep
            if not books_df.empty:
                with st.expander("📖 Open Reference Books / Teaching Materials While Preparing"):
                    for _, b in books_df.iterrows():
                        rid = int(b["res_id"])
                        bcol1, bcol2, bcol3 = st.columns(3)
                        bcol1.write(f"**📘 {b['title']}** — *{b['subject']}*")

                        if b["resource_type"] == "Offline File":
                            if bcol2.button("📖 Read Here", key=f"prep_read_{sel_class}_{rid}"):
                                st.session_state["prep_active_book"] = rid

                            disk_path = b["url_link"] or ""
                            if disk_path and os.path.exists(disk_path):
                                with open(disk_path, "rb") as f:
                                    bcol3.download_button(
                                        label="📥 Download",
                                        data=f.read(),
                                        file_name=b["file_name"] or "book.pdf",
                                        key=f"prep_dl_{sel_class}_{rid}"
                                    )
                        elif b["url_link"]:
                            bcol2.link_button("🔗 Open Link", b["url_link"])

                    if st.session_state.get("prep_active_book"):
                        b_id = int(st.session_state["prep_active_book"])
                        b_data = read_sql(
                            "SELECT title, file_name, file_bytes, url_link FROM school_resources WHERE res_id = ?",
                            params=(b_id,)
                        )
                        if not b_data.empty:
                            disk_path = b_data.iloc[0]["url_link"] or ""
                            db_bytes = b_data.iloc[0]["file_bytes"]
                            raw_b = None

                            if disk_path and os.path.exists(disk_path):
                                with open(disk_path, "rb") as f:
                                    raw_b = f.read()
                            elif db_bytes is not None:
                                raw_b = bytes(db_bytes)

                            if raw_b is not None:
                                if st.button("❌ Close Reader", key=f"close_prep_reader_{sel_class}"):
                                    st.session_state["prep_active_book"] = None
                                    st.rerun()

                                fname_lower = (b_data.iloc[0]["file_name"] or "").lower()
                                if fname_lower.endswith(".pdf"):
                                    if len(raw_b) > 25 * 1024 * 1024:
                                        st.warning("This PDF is over 25 MB. Use the **Download** button to read it smoothly without browser lag.")
                                    else:
                                        b64 = base64.b64encode(raw_b).decode("utf-8")
                                        st.markdown(
                                            f'<iframe src="data:application/pdf;base64,{b64}" width="100%" height="500"></iframe>',
                                            unsafe_allow_html=True
                                        )
                                else:
                                    st.text_area("Content", raw_b.decode("utf-8", errors="ignore"), height=350)

            with st.form(f"lesson_prep_form_{sel_class}"):
                st.markdown("### 1️⃣ Lesson Plan Details")

                st_col1, st_col2, st_col3 = st.columns(3)

                default_subj_idx = SUBJECT_LIST.index(prefill["subject"]) if prefill.get("subject") in SUBJECT_LIST else 0
                subject = st_col1.selectbox("Subject *", SUBJECT_LIST, index=default_subj_idx)
                lesson_topic = st_col2.text_input(
                    "Lesson Topic *",
                    value=prefill.get("lesson_topic") or "",
                    placeholder="e.g., Linear Equations"
                )
                duration_mins = st_col3.number_input(
                    "Duration (mins)",
                    min_value=15,
                    max_value=240,
                    value=int(prefill.get("duration_mins") or 40),
                    step=5
                )

                cu_col1, cu_col2 = st.columns(2)
                curriculum_unit = cu_col1.text_input(
                    "Curriculum Unit / Competence",
                    value=prefill.get("curriculum_unit") or "",
                    placeholder="e.g., Unit 3: Algebra"
                )
                default_book_idx = book_options.index(prefill["linked_book"]) if prefill.get("linked_book") in book_options else 0
                linked_book = cu_col2.selectbox("Reference Book / Material Used", book_options, index=default_book_idx)

                learning_objectives = st.text_area(
                    "🎯 Learning Objectives *",
                    value=prefill.get("learning_objectives") or "",
                    placeholder="What should students know or be able to do by the end of this lesson?"
                )

                m_col1, m_col2 = st.columns(2)
                materials_needed = m_col1.text_input(
                    "🧰 Teaching Aids & Materials",
                    value=prefill.get("materials_needed") or "",
                    placeholder="e.g., Chalkboard, geometry set, Chapter 4"
                )
                time_breakdown = m_col2.text_input(
                    "⏱️ Time Breakdown",
                    value=prefill.get("time_breakdown") or "",
                    placeholder="e.g., 5m Intro | 20m Main | 10m Practice | 5m Wrap-up"
                )

                lesson_activities = st.text_area(
                    "📝 Teaching & Learning Activities",
                    value=prefill.get("lesson_activities") or "",                     placeholder="Step-by-step introduction, teacher explanation, and student activities..."
                )

                diff_col1, diff_col2 = st.columns(2)
                differentiation = diff_col1.text_area(
                    "🧩 Differentiation / Special Needs Support",
                    value=prefill.get("differentiation") or "",
                    placeholder="Support for struggling learners or extension tasks for fast learners..."
                )
                assess_opts = [
                    "Oral Questioning",
                    "Written Classwork",
                    "Exit Ticket / Quick Quiz",
                    "Group Presentation",
                    "Practical Observation",
                    "Homework Check"
                ]
                default_assess = assess_opts.index(prefill["assessment_method"]) if prefill.get("assessment_method") in assess_opts else 0
                assessment_method = diff_col2.selectbox("📋 Assessment Method", assess_opts, index=default_assess)

                ex1, ex2 = st.columns(2)
                exercises_given = ex1.text_area(
                    "✍️ Class Exercises Given",
                    value=prefill.get("exercises_given") or "",
                    placeholder="Exercises, book page numbers, or questions assigned..."
                )
                homework = ex2.text_area(
                    "🏠 Homework / Take-Home Assignment",
                    value=prefill.get("homework") or "",
                    placeholder="Optional homework or follow-up practice..."
                )

                st.markdown("---")
                st.markdown("### 2️⃣ Post-Lesson Evaluation")

                achieved_opts = [
                    "Pending (Not Taught Yet)",
                    "Yes - Fully Achieved",
                    "Partially Achieved",
                    "No - Needs Reteaching"
                ]
                default_ach = achieved_opts.index(prefill["objective_achieved"]) if prefill.get("objective_achieved") in achieved_opts else 0
                objective_achieved = st.selectbox("Was the learning objective achieved?", achieved_opts, index=default_ach)

                overall_comment = st.text_area(
                    "💬 Overall Comment on Objective Achievement",
                    value=prefill.get("overall_comment") or "",
                    placeholder="Required when sending report to Administrator..."
                )

                ev1, ev2 = st.columns(2)
                challenges = ev1.text_area(
                    "⚠️ Challenges / Students Needing Support",
                    value=prefill.get("challenges") or "",
                    placeholder="Concepts students struggled with or specific students needing help..."
                )
                next_steps = ev2.text_area(
                    "➡️ Next Steps for Next Lesson",
                    value=prefill.get("next_steps") or "",
                    placeholder="Plan for the next class based on today's outcome..."
                )

                btn1, btn2 = st.columns(2)
                save_draft = btn1.form_submit_button("💾 Save as Draft (Before Class)", use_container_width=True)
                save_final = btn2.form_submit_button("📤 Send Report to Administrator", type="primary", use_container_width=True)

                if save_draft or save_final:
                    if not lesson_topic.strip() or not learning_objectives.strip():
                        st.error("⚠️ Please fill in Lesson Topic and Learning Objectives (*).")
                    elif save_final and not overall_comment.strip():
                        st.error("⚠️ Please add an Overall Comment before sending to Administrator.")
                    else:
                        status_val = "Draft" if save_draft else "Submitted"
                        admin_st = "Not Submitted" if save_draft else "Pending Review"
                        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
                        conn = get_conn()
                        if edit_id:
                            conn.execute(
                                """UPDATE lesson_plans_v2 SET
                                teacher_name=?, lesson_date=?, status=?, subject=?, lesson_topic=?, curriculum_unit=?,
                                duration_mins=?, time_breakdown=?, learning_objectives=?, materials_needed=?,
                                linked_book=?, lesson_activities=?, differentiation=?, assessment_method=?,
                                exercises_given=?, homework=?, objective_achieved=?, overall_comment=?,
                                challenges=?, next_steps=?, admin_status=?, updated_at=?
                                WHERE plan_id=?""",
                                (
                                    current_teacher, str(date_str), status_val, subject, lesson_topic, curriculum_unit,
                                    duration_mins, time_breakdown, learning_objectives, materials_needed,
                                    linked_book, lesson_activities, differentiation, assessment_method,
                                    exercises_given, homework, objective_achieved, overall_comment,
                                    challenges, next_steps, admin_st, now_str, edit_id
                                )
                            )
                        else:
                            conn.execute(
                                """INSERT INTO lesson_plans_v2 (
                                teacher_name, grade, lesson_date, status, subject, lesson_topic, curriculum_unit,
                                duration_mins, time_breakdown, learning_objectives, materials_needed,
                                linked_book, lesson_activities, differentiation, assessment_method,
                                exercises_given, homework, objective_achieved, overall_comment,
                                challenges, next_steps, admin_status, updated_at
                                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                                (
                                    current_teacher, sel_class, str(date_str), status_val, subject, lesson_topic, curriculum_unit,
                                    duration_mins, time_breakdown, learning_objectives, materials_needed,
                                    linked_book, lesson_activities, differentiation, assessment_method,
                                    exercises_given, homework, objective_achieved, overall_comment,
                                    challenges, next_steps, admin_st, now_str
                                )
                            )
                        conn.commit()
                        conn.close()
                        st.success(f"✅ Lesson **{status_val}**! Administrator can now review everything.")
                        st.rerun()

            if prefill:
                pdf_bytes = build_lesson_pdf(prefill, sel_class)
                st.download_button(
                    "📄 Download Official Lesson Plan (PDF)",
                    data=pdf_bytes,
                    file_name=f"Lesson_{sel_class}_{prefill.get('subject')}_{prefill.get('lesson_date')}.pdf",
                    mime="application/pdf",
                    key=f"pdf_dl_{sel_class}_{prefill.get('plan_id')}"
                )

        # =====================================================================
        # SUB-TAB 2 (ADMIN ONLY): ADMINISTRATOR LESSON REVIEW & APPROVAL INBOX
        # =====================================================================
        if is_admin_user and sub_review is not None:
            with sub_review:
                st.markdown("### 📋 Administrator Lesson Plan & Evaluation Review")
                st.caption("View all submitted teacher lesson plans, read full lesson details, and send approval or feedback.")

                rf1, rf2, rf3 = st.columns(3)
                rev_class = rf1.selectbox("Filter Class", ["ALL"] + CLASS_LEVELS, key="rev_filter_cls")
                rev_status = rf2.selectbox("Review Status", ["ALL", "Pending Review", "Approved", "Needs Revision"], key="rev_filter_st")
                rev_only_sub = rf3.checkbox("Show Submitted Only", value=True, key="rev_only_sub")

                all_plans_df = read_sql("SELECT * FROM lesson_plans_v2 ORDER BY plan_id DESC")
                if not all_plans_df.empty:
                    if rev_only_sub:
                        all_plans_df = all_plans_df[all_plans_df["status"] == "Submitted"]
                    if rev_class != "ALL":
                        all_plans_df = all_plans_df[all_plans_df["grade"] == rev_class]
                    if rev_status != "ALL":
                        all_plans_df = all_plans_df[all_plans_df["admin_status"] == rev_status]

                if all_plans_df.empty:
                    st.info("No teacher lesson plans match the selected filter.")
                else:
                    for _, plan in all_plans_df.iterrows():
                        pid = int(plan["plan_id"])
                        header_label = (
                            f"[{plan.get('admin_status', 'Pending Review')}] "
                            f"{plan['lesson_date']} | {plan['grade']} — {plan['subject']}: {plan['lesson_topic']} "
                            f"(Teacher: {plan['teacher_name']})"
                        )
                        with st.expander(header_label, expanded=(plan.get("admin_status") == "Pending Review")):
                            m1, m2, m3 = st.columns(3)
                            m1.markdown(f"**Teacher:** {plan['teacher_name']}  \n**Class:** {plan['grade']}")
                            m2.markdown(f"**Subject:** {plan['subject']}  \n**Duration:** {plan['duration_mins']} mins")
                            m3.markdown(f"**Unit:** {plan.get('curriculum_unit') or 'N/A'}  \n**Book:** {plan.get('linked_book') or 'None'}")

                            st.markdown(f"**🎯 Learning Objectives:**\n{plan.get('learning_objectives') or 'N/A'}")
                            st.markdown(f"**⏱️ Time Breakdown:** {plan.get('time_breakdown') or 'N/A'} | **🧰 Materials:** {plan.get('materials_needed') or 'N/A'}")
                            st.markdown(f"**📝 Teaching & Learning Activities:**\n{plan.get('lesson_activities') or 'N/A'}")
                            st.markdown(f"**🧩 Differentiation:** {plan.get('differentiation') or 'N/A'} | **📋 Assessment:** {plan.get('assessment_method') or 'N/A'}")
                            st.markdown(f"**✍️ Exercises:** {plan.get('exercises_given') or 'N/A'}  \n**🏠 Homework:** {plan.get('homework') or 'N/A'}")
                            st.markdown("---")
                            st.markdown(f"**📊 Objective Achieved:** `{plan.get('objective_achieved')}`")
                            st.markdown(f"**💬 Teacher Evaluation Comment:** {plan.get('overall_comment') or 'N/A'}")
                            st.markdown(f"**⚠️ Challenges:** {plan.get('challenges') or 'N/A'}  \n**➡️ Next Steps:** {plan.get('next_steps') or 'N/A'}")

                            with st.form(f"admin_rev_form_{pid}"):
                                ac1, ac2 = st.columns(2)
                                new_adm_status = ac1.selectbox(
                                    "Decision",
                                    ["Approved", "Needs Revision", "Pending Review"],
                                    index=["Approved", "Needs Revision", "Pending Review"].index(
                                        plan.get("admin_status") if plan.get("admin_status") in ["Approved", "Needs Revision", "Pending Review"] else "Pending Review"
                                    )
                                )
                                adm_comment = ac2.text_input(
                                    "Administrator Feedback to Teacher",
                                    value=plan.get("admin_feedback") or "",
                                    placeholder="Write remarks or approval note..."
                                )
                                if st.form_submit_button("✅ Save Review & Notify Teacher"):
                                    conn = get_conn()
                                    conn.execute(
                                        "UPDATE lesson_plans_v2 SET admin_status=?, admin_feedback=? WHERE plan_id=?",
                                        (new_adm_status, adm_comment, pid)
                                    )
                                    conn.commit()
                                    conn.close()
                                    st.success("Review saved!")
                                    st.rerun()

                            rev_pdf = build_lesson_pdf(plan.to_dict(), plan["grade"])
                            st.download_button(
                                "📄 Download Lesson Report (PDF)",
                                data=rev_pdf,
                                file_name=f"Review_{plan['grade']}_{plan['subject']}_{plan['lesson_date']}.pdf",
                                mime="application/pdf",
                                key=f"rev_pdf_{pid}"
                            )

                # =====================================================================
        # SUB-TAB 3: BULK BOOK & TEACHING MATERIAL UPLOADER + IN-APP READER
        # =====================================================================
        with sub_books:
            st.markdown("### 📚 School Books, Teaching Guides & Learning Materials")

            # Show current disk storage usage toward the 200 GB quota
            used_bytes = sum(f.stat().st_size for f in BOOKS_DIR.glob("*") if f.is_file())
            used_gb = used_bytes / (1024 ** 3)
            st.caption(f"📦 Library Storage Used: **{used_gb:.2f} GB / 200.00 GB Max**")

            if is_admin_user:
                st.info("👑 **Administrator Mode:** Upload multiple large books/documents at once (up to 200 GB total) or add online links for teachers.")
                with st.expander("➕ Upload Books, Documents or Links (Admin)", expanded=True):
                    with st.form("bulk_upload_books_form", clear_on_submit=True):
                        b1, b2, b3 = st.columns(3)
                        res_title_prefix = b1.text_input(
                            "Title (or Category Prefix for Multiple Files) *",
                            placeholder="e.g., P4 Mathematics Term 1"
                        )
                        res_subj = b2.selectbox("Subject *", ["ALL"] + SUBJECT_LIST)
                        res_class = b3.selectbox("Target Class", ["ALL"] + CLASS_LEVELS)

                        uploaded_files = st.file_uploader(
                            "Upload One or Many Books/Documents (PDF, DOCX, PPTX, TXT, EPUB — Max 200 GB)",
                            type=["pdf", "docx", "pptx", "txt", "epub"],
                            accept_multiple_files=True
                        )
                        url_link = st.text_input(
                            "And/Or Paste Online Resource URL Link (e.g., REB e-Learning / Google Drive)",
                            placeholder="https://..."
                        )

                        if st.form_submit_button("📤 Upload & Publish to All Teachers", type="primary"):
                            if not uploaded_files and not url_link.strip():
                                st.error("Please upload at least one book/document OR paste a web link.")
                            elif url_link.strip() and not uploaded_files and not res_title_prefix.strip():
                                st.error("Please provide a Title for the online link.")
                            else:
                                conn = get_conn()
                                now_d = datetime.datetime.now().strftime("%Y-%m-%d")
                                count_added = 0

                                if uploaded_files:
                                    for uf in uploaded_files:
                                        clean_name = uf.name
                                        safe_disk_name = f"{uuid.uuid4().hex}_{clean_name}"
                                        saved_path = BOOKS_DIR / safe_disk_name

                                        # Stream file to disk in chunks so multi-GB files don't exhaust RAM
                                        with open(saved_path, "wb") as out_f:
                                            while True:
                                                chunk = uf.read(8 * 1024 * 1024)  # 8 MB chunks
                                                if not chunk:
                                                    break
                                                out_f.write(chunk)

                                        full_title = (
                                            f"{res_title_prefix.strip()} - {clean_name}"
                                            if res_title_prefix.strip()
                                            else clean_name
                                        )
                                        conn.execute(
                                            """INSERT INTO school_resources
                                            (title, subject, grade_level, resource_type, file_name, file_bytes, url_link, uploaded_by, uploaded_at)
                                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                                            (
                                                full_title, res_subj, res_class, "Offline File", clean_name,
                                                None, str(saved_path), current_teacher, now_d
                                            )
                                        )
                                        count_added += 1

                                if url_link.strip():
                                    link_title = res_title_prefix.strip() or f"{res_subj} Online Resource"
                                    conn.execute(
                                        """INSERT INTO school_resources
                                        (title, subject, grade_level, resource_type, file_name, file_bytes, url_link, uploaded_by, uploaded_at)
                                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                                        (
                                            link_title, res_subj, res_class, "Online Link", "", None,
                                            url_link.strip(), current_teacher, now_d
                                        )
                                    )
                                    count_added += 1

                                conn.commit()
                                conn.close()
                                st.success(f"✅ Successfully published **{count_added}** teaching/learning material(s)!")
                                st.rerun()

            if st.session_state.get("active_book_id") is not None:
                active_id = int(st.session_state["active_book_id"])
                book_row = read_sql(
                    "SELECT title, subject, grade_level, file_name, file_bytes, url_link FROM school_resources WHERE res_id = ?",
                    params=(active_id,)
                )
                if not book_row.empty:
                    disk_path = book_row.iloc[0]["url_link"] or ""
                    db_bytes = book_row.iloc[0]["file_bytes"]
                    raw_bytes = None

                    if disk_path and os.path.exists(disk_path):
                        with open(disk_path, "rb") as f:
                            raw_bytes = f.read()
                    elif db_bytes is not None:
                        raw_bytes = bytes(db_bytes)

                    if raw_bytes is not None:
                        with st.container(border=True):
                            hc1, hc2 = st.columns(2)
                            hc1.markdown(f"### 📖 Reading in App: {book_row.iloc[0]['title']}")
                            if hc2.button("❌ Close Book", key="close_lib_reader", use_container_width=True):
                                st.session_state["active_book_id"] = None
                                st.rerun()

                            fname = (book_row.iloc[0]["file_name"] or "").lower()

                            if fname.endswith(".pdf"):
                                if len(raw_bytes) > 25 * 1024 * 1024:
                                    st.warning("⚠️ Large PDF (>25 MB): Download below to open smoothly in your PDF reader.")
                                    st.download_button(
                                        "📥 Download Large PDF",
                                        data=raw_bytes,
                                        file_name=book_row.iloc[0]["file_name"] or "book.pdf",
                                        key="reader_large_pdf_dl"
                                    )
                                else:
                                    b64_pdf = base64.b64encode(raw_bytes).decode("utf-8")
                                    st.markdown(
                                        f'<iframe src="data:application/pdf;base64,{b64_pdf}" width="100%" height="700" type="application/pdf"></iframe>',
                                        unsafe_allow_html=True
                                    )
                            elif fname.endswith(".txt"):
                                st.text_area("Book Text", value=raw_bytes.decode("utf-8", errors="ignore"), height=550)
                            else:
                                st.info("Click below to open this document on your device:")
                                st.download_button(
                                    "📥 Open / Download Document",
                                    data=raw_bytes,
                                    file_name=book_row.iloc[0]["file_name"] or "document",
                                    key="reader_doc_dl"
                                )

            st.markdown("#### 📖 Available Books & Teaching Materials")
            fc1, fc2 = st.columns(2)
            f_subj = fc1.selectbox("Filter Subject", ["ALL"] + SUBJECT_LIST, key="lib_f_subj")
            f_cls = fc2.selectbox("Filter Class", ["ALL"] + CLASS_LEVELS, key="lib_f_cls")

            lib_df = read_sql(
                "SELECT res_id, title, subject, grade_level, resource_type, file_name, url_link, uploaded_at "
                "FROM school_resources ORDER BY res_id DESC"
            )
            if not lib_df.empty:
                if f_subj != "ALL":
                    lib_df = lib_df[(lib_df["subject"] == f_subj) | (lib_df["subject"] == "ALL")]
                if f_cls != "ALL":
                    lib_df = lib_df[(lib_df["grade_level"] == f_cls) | (lib_df["grade_level"] == "ALL")]

            if lib_df.empty:
                st.info("No books or teaching materials uploaded yet.")
            else:
                for _, item in lib_df.iterrows():
                    rid = int(item["res_id"])
                    with st.container(border=True):
                        r1, r2, r3, r4 = st.columns([3, 1.3, 1.3, 0.7])
                        r1.markdown(
                            f"**📘 {item['title']}**  \n"
                            f"Subject: `{item['subject']}` | Class: `{item['grade_level']}` | Added: `{item['uploaded_at']}`"
                        )
                        if item["resource_type"] == "Offline File":
                            if r2.button("📖 Open in App", key=f"open_app_{rid}", type="primary", use_container_width=True):
                                st.session_state["active_book_id"] = rid
                                st.rerun()

                            d_path = item["url_link"] or ""
                            if d_path and os.path.exists(d_path):
                                with open(d_path, "rb") as f:
                                    r3.download_button(
                                        "📥 Download",
                                        data=f.read(),
                                        file_name=item["file_name"] or "book.pdf",
                                        key=f"dl_lib_{rid}",
                                        use_container_width=True
                                    )
                        elif item["url_link"]:
                            r2.link_button("🔗 Open Link", item["url_link"], use_container_width=True)

                        if is_admin_user:
                            if r4.button("🗑️", key=f"del_lib_{rid}", help="Remove material"):
                                if st.session_state.get("active_book_id") == rid:
                                    st.session_state["active_book_id"] = None
                                conn = get_conn()
                                conn.execute("DELETE FROM school_resources WHERE res_id = ?", (rid,))
                                conn.commit()
                                conn.close()
                                st.rerun()

        # =====================================================================
        # SUB-TAB 4: MASTER SCHOOL TIMETABLE GENERATOR FOR ALL STAFF
        # =====================================================================
        with sub_timetable:
            st.markdown("### 🗓️ School Master Timetable (All Classes & Staff)")

            tt_db = read_sql("SELECT schedule_json, updated_by, updated_at FROM master_timetable WHERE id = 1")

            if is_admin_user:
                with st.expander("⚙️ Admin: Auto-Generate Clash-Free Timetable for All Staff & Classes", expanded=tt_db.empty):
                    st.caption("Generates a school-wide timetable across all classes and assigns teachers without double-booking.")
                    tc1, tc2, tc3 = st.columns(3)
                    sel_tt_classes = tc1.multiselect("Classes to Schedule", CLASS_LEVELS, default=CLASS_LEVELS)
                    sel_tt_days = tc2.multiselect(
                        "School Days",
                        ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"],
                        default=["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
                    )
                    num_periods = tc3.number_input("Periods per Day", min_value=4, max_value=12, value=7, key="master_periods")

                    if st.button("⚡ Generate Master Timetable for All Staff", type="primary", key="gen_master_tt_btn"):
                        if not sel_tt_classes or not sel_tt_days:
                            st.error("Please select at least one class and one school day.")
                        else:
                            staff_all = read_sql(
                                "SELECT full_name, role, assigned_classes, assigned_subjects FROM staff WHERE status = 'Active'"
                            )
                            gen_master = generate_school_master_timetable(
                                sel_tt_classes, SUBJECT_LIST, staff_all, sel_tt_days, int(num_periods)
                            )
                            st.session_state["master_tt_df"] = gen_master
                            st.success("✅ Master timetable generated! Edit any cell below if needed, then click **Save & Publish**.")

            if "master_tt_df" in st.session_state:
                active_tt_df = st.session_state["master_tt_df"]
            elif not tt_db.empty:
                active_tt_df = pd.read_json(io.StringIO(tt_db.iloc[0]["schedule_json"]))
            else:
                active_tt_df = None

            if active_tt_df is None:
                st.info("No master school timetable has been published yet.")
            else:
                view_mode = st.radio(
                    "View Timetable By:",
                    [
                        f"🏫 Selected Class ({sel_class})",
                        f"👨‍🏫 My Teaching Schedule ({current_teacher})",
                        "🌐 Full School Master Timetable"
                    ],
                    horizontal=True,
                    key="tt_view_mode"
                )

                if is_admin_user:
                    st.markdown("#### ✏️ Admin Live Editor (Click any cell to update subject or teacher)")
                    edited_master = st.data_editor(
                        active_tt_df,
                        use_container_width=True,
                        num_rows="dynamic",
                        key="master_tt_editor"
                    )

                    sc1, sc2 = st.columns(2)
                    if sc1.button("💾 Save & Publish Master Timetable", type="primary", key="save_master_tt_btn"):
                        j_str = edited_master.to_json()
                        now_s = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
                        conn = get_conn()
                        conn.execute(
                            """INSERT INTO master_timetable (id, schedule_json, updated_by, updated_at)
                            VALUES (1, ?, ?, ?)
                            ON CONFLICT (id) DO UPDATE SET
                                schedule_json = EXCLUDED.schedule_json,
                                updated_by = EXCLUDED.updated_by,
                                updated_at = EXCLUDED.updated_at""",
                            (j_str, current_teacher, now_s)
                        )
                        conn.commit()
                        conn.close()
                        st.session_state["master_tt_df"] = edited_master
                        st.success("✅ Master timetable saved and visible to all staff!")

                    if not tt_db.empty:
                        sc2.caption(f"Last updated by **{tt_db.iloc[0]['updated_by']}** on {tt_db.iloc[0]['updated_at']}")
                    display_df = edited_master
                else:
                    display_df = active_tt_df
                    if not tt_db.empty:
                        st.caption(f"Published by **{tt_db.iloc[0]['updated_by']}** on {tt_db.iloc[0]['updated_at']}")

                if view_mode.startswith("🏫"):
                    filtered_tt = display_df[display_df["Class"] == sel_class]
                    st.dataframe(filtered_tt, use_container_width=True, hide_index=True)
                elif view_mode.startswith("👨‍🏫"):
                    mask = display_df.apply(lambda row: row.astype(str).str.contains(current_teacher, case=False).any(), axis=1)
                    my_tt = display_df[mask]
                    if my_tt.empty:
                        st.info(f"No periods currently assigned to **{current_teacher}** in the master timetable.")
                    else:
                        st.dataframe(my_tt, use_container_width=True, hide_index=True)
                elif not is_admin_user:
                    st.dataframe(display_df, use_container_width=True, hide_index=True)

                st.download_button(
                    "📥 Download Master Timetable (CSV)",
                    data=display_df.to_csv(index=False).encode("utf-8"),
                    file_name="Igisubizo_Master_Timetable.csv",
                    mime="text/csv",
                    key="dl_master_tt_csv"
                )



    # ====================== PAYMENTS ======================
elif menu == "Payments":
    st.header("💳 School Fees, Petty Cash Expenses & Monthly Budget")
    conn = get_conn()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS expenses (
            expense_id SERIAL PRIMARY KEY,
            month_year TEXT NOT NULL,
            budget_line TEXT NOT NULL,
            amount REAL NOT NULL,
            description TEXT,
            expense_date TEXT,
            recorded_by TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS monthly_budgets (
            budget_id SERIAL PRIMARY KEY,
            month_year TEXT NOT NULL,
            budget_line TEXT NOT NULL,
            planned_amount REAL NOT NULL DEFAULT 0,
            notes TEXT,
            updated_by TEXT,
            UNIQUE(month_year, budget_line)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS payment_bonus_requests (
            bonus_id SERIAL PRIMARY KEY,
            student_id INTEGER REFERENCES students(student_id),
            month_year TEXT NOT NULL,
            extra_days INTEGER NOT NULL DEFAULT 1,
            promised_pay_date TEXT,
            reason TEXT,
            status TEXT DEFAULT 'Active',
            recorded_by TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(student_id, month_year)
        )
    """)
    conn.commit()

    BUDGET_LINES = [
        "001. Graduation",
        "002. Students rewards",
        "003. Students motivation",
        "004. Printer ink",
        "005. Ream of paper",
        "006. Salary for safe walker",
        "007. Salaries for the teacher",
        "008. Salaries for the cleaner & security",
        "009. Savings",
        "010. Books",
        "011. Printing",
        "012. Cost of service",
        "013. Electricity",
        "014. Internet",
        "015. Transport",
        "016. Founders Share",
        "017. Withdrawal Cost",
        "018. Purchase of materials",
        "019. Chalks",
        "020. Rent",
        "021. Professional cost",
        "022. Connections",
        "023. Bulbs",
        "024. Cleaning materials",
        "025. Renovations"
    ]

    tab1, tab2, tab3, tab4, tab5, tab6 = st.tabs([
        "1. Record Payment",
        "2. Class Monthly Lists (Paid / Pending / Bonus)",
        "3. Payment Records",
        "4. Petty Cash",
        "5. Monthly Budget",
        "6. Update Payment Status"
    ])

    # -------------------- ROOM 1: RECORD PAYMENT --------------------
    with tab1:
        st.subheader("💵 Record Student Fee Payment")
        sel_class = st.selectbox("Select Class", CLASS_LEVELS, key="pay_class")
        students = read_sql(
            "SELECT student_id, student_name FROM students WHERE TRIM(grade)=TRIM(%s) AND status='Active' ORDER BY student_name",
            params=(sel_class,)
        )

        if students.empty:
            st.warning(f"No active students found in {sel_class}.")
        else:
            student_dict = {
                f"{row['student_name']} (ID #{row['student_id']})": int(row["student_id"])
                for _, row in students.iterrows()
            }
            sel_student_label = st.selectbox("Select Student", list(student_dict.keys()), key="pay_student")
            sid = student_dict[sel_student_label]

            paid_months_df = read_sql(
                "SELECT month_year, amount, status, paid_date FROM payments WHERE student_id=%s ORDER BY payment_id ASC",
                params=(sid,)
            )
            if not paid_months_df.empty:
                recorded_list = [
                    f"{r['month_year']} ({r['status']})" for _, r in paid_months_df.iterrows()
                ]
                st.info(f"**Already recorded for {sel_student_label}:** " + ", ".join(recorded_list))

            with st.form("payment_form"):
                col1, col2 = st.columns(2)
                month_year = col1.selectbox("Select Month", PAYMENT_MONTHS)
                amount = col2.number_input("Amount (RWF)", min_value=0, value=MONTHLY_FEE, step=500)

                col3, col4 = st.columns(2)
                status = col3.selectbox("Payment Status", PAYMENT_STATUS)
                paid_date = col4.date_input("Payment Date", value=datetime.date.today())

                if st.form_submit_button("💾 Record Payment", use_container_width=True):
                    cur = conn.cursor()
                    cur.execute(
                        "SELECT payment_id, status FROM payments WHERE student_id=%s AND TRIM(month_year)=TRIM(%s)",
                        (sid, month_year)
                    )
                    existing_pay = cur.fetchone()

                    if existing_pay:
                        st.error(
                            f"⚠️ **{sel_student_label}** is already recorded for **{month_year}** "
                            f"(Status: **{existing_pay[1]}**). Use Room 6 to update an existing payment."
                        )
                    else:
                        try:
                            cur.execute("""
                                INSERT INTO payments (student_id, month_year, amount, status, paid_date, recorded_by)
                                VALUES (%s,%s,%s,%s,%s,%s)
                            """, (sid, month_year.strip(), amount, status, str(paid_date), st.session_state.user_name))
                            conn.commit()
                            st.success(f"✅ Payment recorded for **{sel_student_label}** ({sel_class}) for **{month_year}**!")
                            st.rerun()
                        except Exception as e:
                            conn.raw.rollback()
                            st.error(f"Could not save payment: {e}")

     # -------------------- ROOM 2: CLASS MONTHLY LISTS (PAID / PENDING / BONUS) --------------------
    with tab2:
        st.subheader("📋 Class Monthly Lists: Paid, Pending & Bonus / Extra Days")

        f1, f2, f3 = st.columns(3)
        view_class = f1.selectbox("Select Class", CLASS_LEVELS, key="status_view_class")
        view_month = f2.selectbox("Select Month", PAYMENT_MONTHS, key="status_view_month")
        list_choice = f3.selectbox(
            "Select List to View",
            [
                "All Lists (Paid + Pending + Bonus)",
                "✅ Paid Payment List",
                "⏳ Pending Payment List (Not Paid)",
                "🎁 Bonus / Extra Days List"
            ],
            key="status_list_choice"
        )

        # 1. All active students in this class
        all_class_students = read_sql(
            "SELECT student_id, student_name, parent_name, parent_phone FROM students WHERE TRIM(grade)=TRIM(%s) AND status='Active' ORDER BY student_name",
            params=(view_class,)
        )

        # 2. Paid payment list for this class & month
        paid_students_df = read_sql("""
            SELECT s.student_id AS "ID",
                   s.student_name AS "Student Name",
                   p.amount AS "Amount Paid (RWF)",
                   p.status AS "Status",
                   p.paid_date AS "Date Paid",
                   p.recorded_by AS "Recorded By"
            FROM payments p
            JOIN students s ON p.student_id = s.student_id
            WHERE TRIM(s.grade) = TRIM(%s)
              AND TRIM(p.month_year) = TRIM(%s)
              AND LOWER(TRIM(p.status)) = 'paid'
            ORDER BY s.student_name
        """, params=(view_class, view_month))

        # 3. Pending payment list (students who have NOT paid for this class & month)
        pending_students_df = read_sql("""
            SELECT s.student_id AS "ID",
                   s.student_name AS "Student Name",
                   COALESCE(s.parent_name, '-') AS "Parent Name",
                   COALESCE(s.parent_phone, '-') AS "Parent Phone",
                   COALESCE(p.status, 'Pending (Not Paid)') AS "Payment Status",
                   CASE WHEN b.bonus_id IS NOT NULL THEN 'Yes (' || b.extra_days || ' extra days)' ELSE 'No' END AS "Bonus / Extra Days"
            FROM students s
            LEFT JOIN payments p
              ON s.student_id = p.student_id AND TRIM(p.month_year) = TRIM(%s)
            LEFT JOIN payment_bonus_requests b
              ON s.student_id = b.student_id AND TRIM(b.month_year) = TRIM(%s)
            WHERE TRIM(s.grade) = TRIM(%s)
              AND s.status = 'Active'
              AND (p.status IS NULL OR LOWER(TRIM(p.status)) != 'paid')
            ORDER BY s.student_name
        """, params=(view_month, view_month, view_class))

        # 4. Bonus / Extra Days list for this class & month
        bonus_students_df = read_sql("""
            SELECT b.bonus_id AS "Bonus ID",
                   s.student_name AS "Student Name",
                   b.extra_days AS "Extra Days",
                   b.promised_pay_date AS "Promised Pay Date",
                   COALESCE(b.reason, '-') AS "Reason",
                   COALESCE(p.status, 'Pending Payment') AS "Current Fee Status",
                   b.recorded_by AS "Recorded By"
            FROM payment_bonus_requests b
            JOIN students s ON b.student_id = s.student_id
            LEFT JOIN payments p
              ON s.student_id = p.student_id AND TRIM(p.month_year) = TRIM(%s)
            WHERE TRIM(s.grade) = TRIM(%s)
              AND TRIM(b.month_year) = TRIM(%s)
            ORDER BY b.bonus_id DESC
        """, params=(view_month, view_class, view_month))

        if all_class_students.empty:
            st.warning(f"No active students found in {view_class}.")
        else:
            m1, m2, m3, m4 = st.columns(4)
            m1.metric("Total Students", len(all_class_students))
            m2.metric("✅ Paid List", len(paid_students_df))
            m3.metric("⏳ Pending List", len(pending_students_df))
            m4.metric("🎁 Bonus / Extra Days", len(bonus_students_df))

            st.divider()

            # Show Paid Payment List
            if list_choice in ["All Lists (Paid + Pending + Bonus)", "✅ Paid Payment List"]:
                st.markdown(f"### ✅ Paid Payment List — {view_class} ({view_month})")
                if paid_students_df.empty:
                    st.info(f"No students have paid yet in {view_class} for {view_month}.")
                else:
                    st.dataframe(paid_students_df, use_container_width=True)

            # Show Pending Payment List (Not Paid)
            if list_choice in ["All Lists (Paid + Pending + Bonus)", "⏳ Pending Payment List (Not Paid)"]:
                st.markdown(f"### ⏳ Pending Payment List (Not Paid) — {view_class} ({view_month})")
                if pending_students_df.empty:
                    st.success(f"🎉 All students in {view_class} have paid for {view_month}!")
                else:
                    st.dataframe(pending_students_df, use_container_width=True)

            # Show Bonus / Extra Days List
            if list_choice in ["All Lists (Paid + Pending + Bonus)", "🎁 Bonus / Extra Days List"]:
                st.markdown(f"### 🎁 Bonus / Extra Days Requested — {view_class} ({view_month})")
                if bonus_students_df.empty:
                    st.info(f"No bonus or extra days requests recorded for {view_class} in {view_month}.")
                else:
                    st.dataframe(bonus_students_df, use_container_width=True)

            # Record Bonus / Extra Days Form
            with st.expander(f"➕ Record Bonus / Extra Days Request for {view_class} ({view_month})"):
                if pending_students_df.empty:
                    st.info("All students in this class have already paid for this month.")
                else:
                    bonus_student_map = {
                        f"{r['Student Name']} (ID #{r['ID']})": int(r["ID"])
                        for _, r in pending_students_df.iterrows()
                    }
                    with st.form("bonus_request_form"):
                        b_student_label = st.selectbox("Select Pending Student", list(bonus_student_map.keys()))
                        bc1, bc2 = st.columns(2)
                        extra_days = bc1.number_input("Extra Days Requested", min_value=1, max_value=60, value=7, step=1)
                        promised_date = bc2.date_input("Promised Payment Date", value=datetime.date.today() + datetime.timedelta(days=7))
                        bonus_reason = st.text_input("Reason / Parent Request Note", placeholder="e.g., Parent requested 7 extra days...")

                        if st.form_submit_button("💾 Save Bonus / Extra Days Request", use_container_width=True):
                            b_sid = bonus_student_map[b_student_label]
                            cur = conn.cursor()
                            cur.execute("""
                                INSERT INTO payment_bonus_requests (student_id, month_year, extra_days, promised_pay_date, reason, status, recorded_by)
                                VALUES (%s, %s, %s, %s, %s, 'Active', %s)
                                ON CONFLICT (student_id, month_year)
                                DO UPDATE SET
                                    extra_days = EXCLUDED.extra_days,
                                    promised_pay_date = EXCLUDED.promised_pay_date,
                                    reason = EXCLUDED.reason,
                                    status = 'Active',
                                    recorded_by = EXCLUDED.recorded_by
                            """, (b_sid, view_month.strip(), int(extra_days), str(promised_date), bonus_reason.strip(), st.session_state.user_name))
                            conn.commit()
                            st.success(f"✅ Bonus / extra days saved for **{b_student_label}** ({view_month})!")
                            st.rerun()
                          # -------------------- ROOM 3: PAYMENT RECORDS --------------------
    with tab3:
        st.subheader("📑 Payment Records: Total Paid & Total Pending (Not Paid / Bonus / Extra Days)")

        c1, c2 = st.columns(2)
        rec_class = c1.selectbox("Filter by Class", ["All Classes"] + CLASS_LEVELS, key="rec_pay_class")
        rec_month = c2.selectbox("Select Month", PAYMENT_MONTHS, key="rec_pay_month")

        # 1. Total Paid List (for selected month and optional class)
        paid_query = """
            SELECT p.payment_id AS "Receipt #",
                   s.student_name AS "Student Name",
                   s.grade AS "Class",
                   p.month_year AS "Month",
                   p.amount AS "Amount Paid (RWF)",
                   p.paid_date AS "Payment Date",
                   p.recorded_by AS "Recorded By"
            FROM payments p
            JOIN students s ON p.student_id = s.student_id
            WHERE TRIM(p.month_year) = TRIM(%s)
              AND LOWER(TRIM(p.status)) = 'paid'
        """
        paid_params = [rec_month]
        if rec_class != "All Classes":
            paid_query += " AND TRIM(s.grade) = TRIM(%s)"
            paid_params.append(rec_class)
        paid_query += " ORDER BY s.grade, s.student_name"

        total_paid_df = read_sql(paid_query, params=tuple(paid_params))

        # 2. Total Pending List (Not Paid + Bonus + Extra Days)
        pending_query = """
            SELECT s.student_id AS "Student ID",
                   s.student_name AS "Student Name",
                   s.grade AS "Class",
                   COALESCE(s.parent_name, '-') AS "Parent Name",
                   COALESCE(s.parent_phone, '-') AS "Parent Phone",
                   CASE
                       WHEN b.bonus_id IS NOT NULL THEN 'Bonus / Extra Days (' || b.extra_days || ' days)'
                       WHEN p.status IS NOT NULL THEN p.status
                       ELSE 'Not Paid (Pending)'
                   END AS "Pending Category",
                   COALESCE(b.extra_days, 0) AS "Extra Days",
                   COALESCE(b.promised_pay_date, '-') AS "Promised Pay Date",
                   COALESCE(b.reason, '-') AS "Bonus Reason"
            FROM students s
            LEFT JOIN payments p
              ON s.student_id = p.student_id AND TRIM(p.month_year) = TRIM(%s)
            LEFT JOIN payment_bonus_requests b
              ON s.student_id = b.student_id AND TRIM(b.month_year) = TRIM(%s)
            WHERE s.status = 'Active'
              AND (p.status IS NULL OR LOWER(TRIM(p.status)) != 'paid')
        """
        pending_params = [rec_month, rec_month]
        if rec_class != "All Classes":
            pending_query += " AND TRIM(s.grade) = TRIM(%s)"
            pending_params.append(rec_class)
        pending_query += " ORDER BY s.grade, s.student_name"

        total_pending_df = read_sql(pending_query, params=tuple(pending_params))

        # Calculate summary metrics
        total_paid_amount = float(total_paid_df["Amount Paid (RWF)"].sum()) if not total_paid_df.empty else 0.0
        paid_count = len(total_paid_df)
        pending_count = len(total_pending_df)
        bonus_count = int((total_pending_df["Extra Days"] > 0).sum()) if not total_pending_df.empty else 0

        m1, m2, m3, m4 = st.columns(4)
        m1.metric("💰 Total Collected", f"{total_paid_amount:,.0f} RWF")
        m2.metric("✅ Total Paid Students", paid_count)
        m3.metric("⏳ Total Pending (All)", pending_count)
        m4.metric("🎁 With Bonus / Extra Days", bonus_count)

        st.divider()

        # Table 1: Total Paid List
        st.markdown(f"### ✅ Total Paid List — {rec_class} ({rec_month})")
        if total_paid_df.empty:
            st.info(f"No paid records found for {rec_class} in {rec_month}.")
        else:
            st.dataframe(total_paid_df, use_container_width=True)

        # Table 2: Total Pending List (Not Paid, Bonus, and Extra Days combined)
        st.markdown(f"### ⏳ Total Pending List (Not Paid, Bonus & Extra Days) — {rec_class} ({rec_month})")
        if total_pending_df.empty:
            st.success(f"🎉 All active students in {rec_class} have paid for {rec_month}!")
        else:
            st.dataframe(total_pending_df, use_container_width=True)
      
    # -------------------- ROOM 4: PETTY CASH & MONTHLY EXPENSES --------------------
    with tab4:
        st.subheader("💸 Petty Cash & Monthly Expenses Room")
        exp_month = st.selectbox("Select Month", PAYMENT_MONTHS, key="petty_cash_month")

        collected_df = read_sql(
            "SELECT COALESCE(SUM(amount), 0) AS total FROM payments WHERE TRIM(month_year)=TRIM(%s) AND LOWER(TRIM(status))='paid'",
            params=(exp_month,)
        )
        month_collected = float(collected_df["total"].sum())

        expenses_sum_df = read_sql(
            "SELECT COALESCE(SUM(amount), 0) AS total FROM expenses WHERE TRIM(month_year)=TRIM(%s)",
            params=(exp_month,)
        )
        month_expenses = float(expenses_sum_df["total"].sum())
        net_remaining = month_collected - month_expenses

        m1, m2, m3 = st.columns(3)
        m1.metric(f"Total Collected ({exp_month})", f"{month_collected:,.0f} RWF")
        m2.metric(f"Total Expenses Deducted ({exp_month})", f"- {month_expenses:,.0f} RWF")
        m3.metric(
            f"Net Balance After Expenses ({exp_month})",
            f"{net_remaining:,.0f} RWF",
            delta=f"{net_remaining:,.0f} RWF"
        )

        if net_remaining < 0:
            st.warning(f"⚠️ Expenses for **{exp_month}** exceed collected fees by **{abs(net_remaining):,.0f} RWF**.")

        st.divider()
        st.write(f"### Record Petty Cash Expense for **{exp_month}**")
        with st.form("record_expense_form", clear_on_submit=True):
            ec1, ec2 = st.columns(2)
            sel_budget_line = ec1.selectbox("Select Budget Line *", BUDGET_LINES)
            exp_amount = ec2.number_input("Expense Amount (RWF) *", min_value=0.0, value=0.0, step=500.0)

            ec3, ec4 = st.columns(2)
            exp_date = ec3.date_input("Expense Date", value=datetime.date.today())
            exp_desc = ec4.text_input("Details / Receipt Note", placeholder="e.g., Bought 5 boxes of white chalk...")

            if st.form_submit_button("💾 Deduct & Save Expense", use_container_width=True):
                if exp_amount > 0:
                    conn.execute("""
                        INSERT INTO expenses (month_year, budget_line, amount, description, expense_date, recorded_by)
                        VALUES (%s, %s, %s, %s, %s, %s)
                    """, (
                        exp_month.strip(),
                        sel_budget_line,
                        float(exp_amount),
                        exp_desc.strip(),
                        str(exp_date),
                        st.session_state.user_name
                    ))
                    conn.commit()
                    st.success(
                        f"Deducted **{exp_amount:,.0f} RWF** under **{sel_budget_line}** "
                        f"from **{exp_month}** collected funds!"
                    )
                    st.rerun()
                else:
                    st.error("Please enter an expense amount greater than 0 RWF.")

        st.subheader(f"Recorded Petty Cash Expenses — {exp_month}")
        month_exp_df = read_sql("""
            SELECT expense_id, budget_line, amount, description, expense_date, recorded_by
            FROM expenses
            WHERE TRIM(month_year)=TRIM(%s)
            ORDER BY expense_id DESC
        """, params=(exp_month,))

        if month_exp_df.empty:
            st.info(f"No petty cash expenses recorded for {exp_month} yet.")
        else:
            st.dataframe(month_exp_df, use_container_width=True)

            if st.session_state.user_role == "Administration":
                with st.expander("🗑️ Delete an Expense Entry"):
                    del_exp_id = st.number_input("Enter Expense ID to Delete", min_value=1, step=1, key="del_exp_id")
                    if st.button("Delete Expense", key="btn_del_exp"):
                        conn.execute("DELETE FROM expenses WHERE expense_id=%s AND TRIM(month_year)=TRIM(%s)", (int(del_exp_id), exp_month))
                        conn.commit()
                        st.success(f"Expense #{int(del_exp_id)} deleted and balance restored.")
                        st.rerun()

    # -------------------- ROOM 5: MONTHLY BUDGET & FINANCIAL SUMMARY --------------------
    with tab5:
        st.subheader("📊 Monthly Budget Planning & Financial Summary")
        bud_month = st.selectbox("Select Month to Plan / Review", PAYMENT_MONTHS, key="budget_plan_month")

        b_coll_df = read_sql(
            "SELECT COALESCE(SUM(amount), 0) AS total FROM payments WHERE TRIM(month_year)=TRIM(%s) AND LOWER(TRIM(status))='paid'",
            params=(bud_month,)
        )
        b_collected = float(b_coll_df["total"].sum())

        b_exp_df = read_sql(
            "SELECT COALESCE(SUM(amount), 0) AS total FROM expenses WHERE TRIM(month_year)=TRIM(%s)",
            params=(bud_month,)
        )
        b_spent = float(b_exp_df["total"].sum())

        b_plan_df = read_sql(
            "SELECT COALESCE(SUM(planned_amount), 0) AS total FROM monthly_budgets WHERE TRIM(month_year)=TRIM(%s)",
            params=(bud_month,)
        )
        b_planned_total = float(b_plan_df["total"].sum())
        b_net_cash = b_collected - b_spent

        k1, k2, k3, k4 = st.columns(4)
        k1.metric("Fees Collected", f"{b_collected:,.0f} RWF")
        k2.metric("Planned Budget", f"{b_planned_total:,.0f} RWF")
        k3.metric("Actual Expenses", f"{b_spent:,.0f} RWF")
        k4.metric("Net Balance", f"{b_net_cash:,.0f} RWF")

        st.divider()
        st.write(f"### Set / Update Planned Budget Line for **{bud_month}**")
        with st.form("monthly_budget_form", clear_on_submit=True):
            bc1, bc2 = st.columns(2)
            plan_line = bc1.selectbox("Budget Line *", BUDGET_LINES, key="plan_budget_line")
            plan_amt = bc2.number_input("Planned Budget Amount (RWF) *", min_value=0.0, value=0.0, step=1000.0)
            plan_note = st.text_input("Budget Planning Note (Optional)", placeholder="e.g., Monthly allocation based on expected expenses...")

            if st.form_submit_button("💾 Save Monthly Budget Allocation", use_container_width=True):
                conn.execute("""
                    INSERT INTO monthly_budgets (month_year, budget_line, planned_amount, notes, updated_by)
                    VALUES (%s, %s, %s, %s, %s)
                    ON CONFLICT (month_year, budget_line)
                    DO UPDATE SET
                        planned_amount = EXCLUDED.planned_amount,
                        notes = EXCLUDED.notes,
                        updated_by = EXCLUDED.updated_by
                """, (bud_month.strip(), plan_line, float(plan_amt), plan_note.strip(), st.session_state.user_name))
                conn.commit()
                st.success(f"Saved budget plan of **{plan_amt:,.0f} RWF** for **{plan_line}** ({bud_month})!")
                st.rerun()

        st.subheader(f"Budget vs. Actual Expenses Breakdown — {bud_month}")
        planned_rows = read_sql(
            "SELECT budget_line, planned_amount, notes FROM monthly_budgets WHERE TRIM(month_year)=TRIM(%s)",
            params=(bud_month,)
        )
        actual_rows = read_sql(
            "SELECT budget_line, COALESCE(SUM(amount), 0) AS actual_spent FROM expenses WHERE TRIM(month_year)=TRIM(%s) GROUP BY budget_line",
            params=(bud_month,)
        )

        planned_map = dict(zip(planned_rows["budget_line"], planned_rows["planned_amount"])) if not planned_rows.empty else {}
        notes_map = dict(zip(planned_rows["budget_line"], planned_rows["notes"])) if not planned_rows.empty else {}
        actual_map = dict(zip(actual_rows["budget_line"], actual_rows["actual_spent"])) if not actual_rows.empty else {}

        summary_data = []
        for line in BUDGET_LINES:
            p_val = float(planned_map.get(line, 0.0))
            a_val = float(actual_map.get(line, 0.0))
            rem_val = p_val - a_val
            summary_data.append({
                "Budget Line": line,
                "Planned Budget (RWF)": p_val,
                "Actual Expenses (RWF)": a_val,
                "Remaining Budget (RWF)": rem_val,
                "Notes": notes_map.get(line, "")
            })

        summary_df = pd.DataFrame(summary_data)
        st.dataframe(summary_df, use_container_width=True)

        st.subheader("All-Months Financial Overview (Collected vs. Expenses)")
        all_months_overview = read_sql("""
            WITH months AS (
                SELECT DISTINCT TRIM(month_year) AS month_year FROM payments
                UNION
                SELECT DISTINCT TRIM(month_year) AS month_year FROM expenses
                UNION
                SELECT DISTINCT TRIM(month_year) AS month_year FROM monthly_budgets
            ),
            p_tot AS (
                SELECT TRIM(month_year) AS month_year, COALESCE(SUM(amount), 0) AS collected
                FROM payments
                WHERE LOWER(TRIM(status)) = 'paid'
                GROUP BY TRIM(month_year)
            ),
            e_tot AS (
                SELECT TRIM(month_year) AS month_year, COALESCE(SUM(amount), 0) AS expenses
                FROM expenses
                GROUP BY TRIM(month_year)
            ),
            b_tot AS (
                SELECT TRIM(month_year) AS month_year, COALESCE(SUM(planned_amount), 0) AS budgeted
                FROM monthly_budgets
                GROUP BY TRIM(month_year)
            )
                        SELECT
                m.month_year AS "Month",
                COALESCE(p.collected, 0) AS "Collected (RWF)",
                COALESCE(b.budgeted, 0) AS "Planned Budget (RWF)",
                COALESCE(e.expenses, 0) AS "Total Expenses (RWF)",
                (COALESCE(p.collected, 0) - COALESCE(e.expenses, 0)) AS "Net Balance (RWF)"
            FROM months m
            LEFT JOIN p_tot p ON m.month_year = p.month_year
            LEFT JOIN e_tot e ON m.month_year = e.month_year
            LEFT JOIN b_tot b ON m.month_year = b.month_year
            ORDER BY m.month_year DESC
        """)
        if all_months_overview.empty:
            st.info("No financial records across months yet.")
        else:
            st.dataframe(all_months_overview, use_container_width=True)
    # -------------------- ROOM 6: UPDATE PAYMENT STATUS --------------------
    with tab6:
        st.subheader("✏️ Update Existing Payment Record")
        all_pays = read_sql("""
            SELECT p.payment_id, s.student_name, s.grade, p.month_year, p.amount, p.status, p.paid_date
            FROM payments p
            JOIN students s ON p.student_id = s.student_id
            ORDER BY p.payment_id DESC
        """)
        if all_pays.empty:

            st.info("No payment records available to update.")
        else:
            pay_options = {
                f"#{r['payment_id']} | {r['student_name']} ({r['grade']}) - {r['month_year']} [{r['status']}]": r
                for _, r in all_pays.iterrows()
            }
            sel_pay_label = st.selectbox("Select Payment Record", list(pay_options.keys()))
            rec = pay_options[sel_pay_label]

            with st.form("edit_payment_form"):
                c1, c2 = st.columns(2)
                upd_amount = c1.number_input("Amount (RWF)", min_value=0, value=int(rec["amount"]), step=500)
                upd_status = c2.selectbox(
                    "New Status",
                    PAYMENT_STATUS,
                    index=PAYMENT_STATUS.index(rec["status"]) if rec["status"] in PAYMENT_STATUS else 0
                )
                upd_date = st.date_input("Payment Date", value=datetime.date.today())

                if st.form_submit_button("💾 Update Payment", use_container_width=True):
                    conn.execute(
                        "UPDATE payments SET amount=%s, status=%s, paid_date=%s, recorded_by=%s WHERE payment_id=%s",
                        (upd_amount, upd_status, str(upd_date), st.session_state.user_name, int(rec["payment_id"]))
                    )
                    conn.commit()
                    st.success("✅ Payment record updated!")
                    st.rerun()

    conn.close()
# ====================== REPORT CARDS ======================
elif menu == "Report Cards":
    st.header("📄 Official Student Report Cards (CAMIS Template)")
    classes = allowed_classes() if st.session_state.user_role == "Teacher" else CLASS_LEVELS

    def _camis_grade(pct):
        if pct >= 80:
            return "A"
        elif pct >= 75:
            return "B"
        elif pct >= 70:
            return "C"
        elif pct >= 65:
            return "D"
        elif pct >= 60:
            return "E"
        elif pct >= 50:
            return "S"
        return "F"

    def _build_camis_report_pdf(student_row, all_class_grades_df, academic_year, school_info):
        """Builds a Rwanda CAMIS-style Student Report Card PDF using ReportLab."""
        buf = io.BytesIO()
        doc = SimpleDocTemplate(
            buf,
            pagesize=A4,
            leftMargin=1.0 * cm,
            rightMargin=1.0 * cm,
            topMargin=0.9 * cm,
            bottomMargin=0.9 * cm
        )
        styles = getSampleStyleSheet()
        s_small = ParagraphStyle("camis_sm", parent=styles["Normal"], fontSize=7.5, leading=9.5)
        s_bold = ParagraphStyle("camis_bd", parent=styles["Normal"], fontSize=8, leading=10, fontName="Helvetica-Bold")
        s_title = ParagraphStyle("camis_tt", parent=styles["Normal"], fontSize=11, leading=13, fontName="Helvetica-Bold", alignment=TA_CENTER)

        story = []
# 1. TOP HEADER (Left: Republic & School Credentials | Center: Title | Right: Logo)
        left_header = Paragraph(
            f"<b>REPUBLIC OF RWANDA</b><br/>"
            f"MINISTRY OF EDUCATION<br/>"
            f"DISTRICT: {school_info['district']}<br/>"
            f"School: <b>{school_info['name']}</b><br/>"
            f"School Code: {school_info['code']}<br/>"
            f"E-mail: {school_info['email']}<br/>"
            f"Phone: {school_info['phone']}",
            s_small
        )
        center_title = Paragraph(
            f"STUDENT REPORT CARD<br/>"
            f"<font size='9'>{school_info['level_label']}</font>",
            s_title
        )
        if os.path.exists("logo.png"):
            logo_cell = Image("logo.png", width=1.8 * cm, height=1.8 * cm)
            logo_cell.hAlign = "RIGHT"
        else:
            logo_cell = Paragraph("", s_small)

        hdr_tbl = Table([[left_header, center_title, logo_cell]], colWidths=[6.8 * cm, 8.2 * cm, 4.0 * cm])
        hdr_tbl.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("BOX", (0, 0), (-1, -1), 0.8, colors.black),
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F4F6F8")),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ]))
        story.append(hdr_tbl)
        story.append(Spacer(1, 4))
         # 2. STUDENT & ACADEMIC YEAR INFO BAR
        sid = int(student_row["student_id"])
        stu_left = Paragraph(
            f"<b>Names:</b> {student_row['student_name'].upper()}<br/>"
            f"<b>Student Unique Identifier:</b> IGI-{sid:06d}",
            s_bold
        )
        stu_right = Paragraph(
            f"<b>Academic Year:</b> {academic_year}<br/>"
            f"<b>Level:</b> {school_info['level_label']}<br/>"
            f"<b>Class:</b> {student_row['grade']}",
            s_small
        )
        info_tbl = Table([[stu_left, stu_right]], colWidths=[12.5 * cm, 6.5 * cm])
        info_tbl.setStyle(TableStyle([
            ("BOX", (0, 0), (-1, -1), 0.8, colors.black),
            ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#E9ECEF")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ]))
        story.append(info_tbl)
        story.append(Spacer(1, 5))

        # 3. PREPARE SUBJECT SCORES ACROSS TERM 1, TERM 2, AND ANNUAL TOTAL
        stu_grades = all_class_grades_df[all_class_grades_df["student_id"] == sid]

        def _term_subject_breakdown(df_sub, term_label):
            t_df = df_sub[df_sub["term"] == term_label]
            if t_df.empty:
                return None
            eu_rows = t_df[t_df["assessment_type"].isin(["Homework", "Exercise", "Quiz"])]
            pa_rows = t_df[t_df["assessment_type"] == "Midterm"]
            et_rows = t_df[t_df["assessment_type"] == "Exam"]

            eu_sc = float(eu_rows["score"].sum()) if not eu_rows.empty else None
            eu_mx = float(eu_rows["max_score"].sum()) if not eu_rows.empty else 0.0
            pa_sc = float(pa_rows["score"].sum()) if not pa_rows.empty else None
            pa_mx = float(pa_rows["max_score"].sum()) if not pa_rows.empty else 0.0
            et_sc = float(et_rows["score"].sum()) if not et_rows.empty else None
            et_mx = float(et_rows["max_score"].sum()) if not et_rows.empty else 0.0

            tot_sc = float(t_df["score"].sum())
            tot_mx = float(t_df["max_score"].sum())
            pct = (tot_sc / tot_mx * 100.0) if tot_mx > 0 else 0.0
            return {
                "eu": eu_sc, "eu_mx": eu_mx,
                "pa": pa_sc, "pa_mx": pa_mx,
                "et": et_sc, "et_mx": et_mx,
                "tot": tot_sc, "max": tot_mx,
                "pct": pct, "gr": _camis_grade(pct)
            }
            # Determine subjects list (all school subjects + any extra recorded)
        recorded_subjs = stu_grades["subject"].dropna().unique().tolist() if not stu_grades.empty else []
        subjects = list(dict.fromkeys(SUBJECT_LIST + recorded_subjs))

        # Build main CAMIS table (21 columns)
        # Col 0: SUBJECT | Cols 1-4: MAXIMUM (EU, PA, ET, TOT)
        # Cols 5-10: Term 1 (EU, PA, ET, TOT, %, GR)
        # Cols 11-16: Term 2 (EU, PA, ET, TOT, %, GR)
        # Cols 17-20: Annual Total (TOT, MAX, %, GR)
        tbl_data = [
            [
                "SUBJECT",
                "MAXIMUM", "", "", "",
                "Term 1", "", "", "", "", "",
                "Term 2", "", "", "", "", "",
                "Annual Total", "", "", ""
            ],
            [
                "",
                "EU", "PA", "ET", "TOT",
                "EU", "PA", "ET", "TOT", "%", "GR",
                "EU", "PA", "ET", "TOT", "%", "GR",
                "TOT", "MAX", "%", "GR"
            ],
            [
                "WEIGHT",
                "25%", "25%", "50%", "100%",
                "25%", "25%", "50%", "100%", "", "",
                "25%", "25%", "50%", "100%", "", "",
                "", "", "", ""
            ],
            [
                "Conduct",
                "", "", "", "40",
                "", "", "", "40/40", "", "",
                "", "", "", "40/40", "", "",
                "80/80", "", "", ""
            ],
            ["All Subjects"] + [""] * 20
        ]

        t1_eu_sum = t1_pa_sum = t1_et_sum = t1_tot_sum = t1_max_sum = 0.0
        t2_eu_sum = t2_pa_sum = t2_et_sum = t2_tot_sum = t2_max_sum = 0.0
        max_eu_sum = max_pa_sum = max_et_sum = max_tot_sum = 0.0
        has_t1 = has_t2 = False

        subject_rows_html = ""
        for subj in subjects:
            s_df = stu_grades[stu_grades["subject"] == subj]
            t_data = {t: _term_breakdown(s_df, t) for t in terms_to_show}
            ref = next((t_data[t] for t in terms_to_show if t_data[t] is not None), None)

            m_eu = f"{ref['eu_mx']:.0f}" if ref and ref["eu_mx"] > 0 else "-"
            m_pa = f"{ref['pa_mx']:.0f}" if ref and ref["pa_mx"] > 0 else "-"
            m_et = f"{ref['et_mx']:.0f}" if ref and ref["et_mx"] > 0 else "-"
            m_tot = f"{ref['max']:.0f}" if ref and ref["max"] > 0 else "-"

            if ref:
                max_eu_sum += ref["eu_mx"]
                max_pa_sum += ref["pa_mx"]
                max_et_sum += ref["et_mx"]
                max_tot_sum += ref["max"]

            if d1:
                has_t1 = True
                t1_cells = [
                    f"{d1['eu']:.0f}" if d1["eu"] is not None else "-",
                    f"{d1['pa']:.0f}" if d1["pa"] is not None else "-",
                    f"{d1['et']:.0f}" if d1["et"] is not None else "-",
                    f"{d1['tot']:.0f}",
                    f"{d1['pct']:.1f}%",
                    d1["gr"]
                ]
                t1_eu_sum += d1["eu"] or 0.0
                t1_pa_sum += d1["pa"] or 0.0
                t1_et_sum += d1["et"] or 0.0
                t1_tot_sum += d1["tot"]
                t1_max_sum += d1["max"]
            else:
                t1_cells = ["-", "-", "-", "-", "-", "-"]

            if d2:
                has_t2 = True
                t2_cells = [
                    f"{d2['eu']:.0f}" if d2["eu"] is not None else "-",
                    f"{d2['pa']:.0f}" if d2["pa"] is not None else "-",
                    f"{d2['et']:.0f}" if d2["et"] is not None else "-",
                    f"{d2['tot']:.0f}",
                    f"{d2['pct']:.1f}%",
                    d2["gr"]
                ]
                t2_eu_sum += d2["eu"] or 0.0
                t2_pa_sum += d2["pa"] or 0.0
                t2_et_sum += d2["et"] or 0.0
                t2_tot_sum += d2["tot"]
                t2_max_sum += d2["max"]
            else:
                t2_cells = ["-", "-", "-", "-", "-", "-"]
 ann_sc = (d1["tot"] if d1 else 0.0) + (d2["tot"] if d2 else 0.0)
            ann_mx = (d1["max"] if d1 else 0.0) + (d2["max"] if d2 else 0.0)
            if ann_mx > 0:
                ann_pct = ann_sc / ann_mx * 100.0
                ann_cells = [f"{ann_sc:.0f}", f"{ann_mx:.0f}", f"{ann_pct:.1f}%", _camis_grade(ann_pct)]
            else:
                ann_cells = ["-", "-", "-", "-"]

            tbl_data.append([subj, m_eu, m_pa, m_et, m_tot] + t1_cells + t2_cells + ann_cells)
 # Summary rows: Total, Percentage, Position, Comment, Signatures
        tot_cells = (
            f'<td class="subj-col"><b>Total</b></td>'
            f'<td><b>{max_eu_sum:.0f}</b></td><td><b>{max_pa_sum:.0f}</b></td><td><b>{max_et_sum:.0f}</b></td><td><b>{max_tot_sum:.0f}</b></td>'
            if max_tot_sum > 0 else
            '<td class="subj-col"><b>Total</b></td><td>-</td><td>-</td><td>-</td><td>-</td>'
        )
        pct_cells = '<td colspan="5" class="subj-col"><b>Percentage</b></td>'
        pos_cells = '<td colspan="5" class="subj-col"><b>Position</b></td>'
        com_cells = '<td colspan="5" class="subj-col"><b>Comment</b></td>'
        tsig_cells = '<td colspan="5" class="subj-col"><b>Class teacher\'s Signature</b></td>'
        psig_cells = '<td colspan="5" class="subj-col"><b>Parent\'s Signature</b></td>'

        grand_sc = grand_mx = 0.0
        for t in terms_to_show:
            ts = term_sums[t]
            if ts["has"] and ts["max"] > 0:
                t_pct = ts["tot"] / ts["max"] * 100.0
                grand_sc += ts["tot"]
                grand_mx += ts["max"]
                tot_cells += (
                    f"<td><b>{ts['eu']:.0f}</b></td><td><b>{ts['pa']:.0f}</b></td><td><b>{ts['et']:.0f}</b></td>"
                    f"<td><b>{ts['tot']:.0f}</b></td><td><b>{t_pct:.1f}%</b></td><td></td>"
                )
                pct_cells += f'<td colspan="6"><b>{t_pct:.1f}%</b></td>'
                pos_cells += f'<td colspan="6"><b>{_calc_rank(t)}</b></td>'
                com_cells += f'<td colspan="6">{_remark(t_pct)}</td>'
                else:
                tot_cells += "<td>-</td><td>-</td><td>-</td><td>-</td><td>-</td><td></td>"
                pct_cells += '<td colspan="6">-</td>'
                pos_cells += '<td colspan="6">-</td>'
                com_cells += '<td colspan="6">-</td>'
            tsig_cells += '<td colspan="6" style="height:20px;"></td>'
            psig_cells += '<td colspan="6" style="height:20px;"></td>'

        if show_annual:
            if grand_mx > 0:
                g_pct = grand_sc / grand_mx * 100.0
                tot_cells += f"<td><b>{grand_sc:.0f}</b></td><td><b>{grand_mx:.0f}</b></td><td><b>{g_pct:.1f}%</b></td><td></td>"
                pct_cells += f'<td colspan="4"><b>{g_pct:.1f}%</b></td>'
                pos_cells += f'<td colspan="4"><b>{_calc_rank(None)}</b></td>'
                com_cells += f'<td colspan="4">{_remark(g_pct)}</td>'
            else:
                tot_cells += "<td>-</td><td>-</td><td>-</td><td></td>"
                pct_cells += '<td colspan="4">-</td>'
                pos_cells += '<td colspan="4">-</td>'
                com_cells += '<td colspan="4">-</td>'
            tsig_cells += '<td colspan="4"></td>'
            psig_cells += '<td colspan="4"></td>'

        logo_html = f'<img src="data:image/png;base64,{logo_b64}" style="height:62px; width:auto;" />' if logo_b64 else ""

        return f"""
        <div class="report-card-page">
            <table class="hdr-box">
                <tr>
                    <td style="width:38%; font-size:10px; line-height:1.35;">
                        <b>REPUBLIC OF RWANDA</b><br/>
                        MINISTRY OF EDUCATION<br/>
                        DISTRICT: {school_info['district']}<br/>
                        School: <b>{school_info['name']}</b><br/>
                        School Code: {school_info['code']}<br/>
                        E-mail: {school_info['email']}<br/>
                        Phone: {school_info['phone']}
                    </td>
                    <td style="width:42%; text-align:center; font-weight:bold; font-size:14px;">
                        STUDENT REPORT CARD<br/>
                        <span style="font-size:11px;">{school_info['level_label']} — {term_choice.upper()}</span>
                    </td>
                    <td style="width:20%; text-align:right;">
                        {logo_html}
                         </td>
                </tr>
            </table>

            <table class="stu-box">
                <tr>
                    <td style="width:62%;">
                        <b>Names:</b> {student_row['student_name'].upper()}<br/>
                        <b>Student Unique Identifier:</b> IGI-{sid:06d}
                    </td>
                    <td style="width:38%;">
                        <b>Academic Year:</b> {academic_year}<br/>
                        <b>Level:</b> {school_info['level_label']}<br/>
                        <b>Class:</b> {student_row['grade']}
                    </td>
                </tr>
            </table>

            <table class="marks-tbl">
                <thead>
                    <tr class="gray-hdr">{hdr_row1}</tr>
                    <tr class="gray-hdr">{hdr_row2}</tr>
                    <tr class="gray-hdr">{weight_row}</tr>
                </thead>
                <tbody>
                    <tr>{conduct_row}</tr>
                    <tr class="sub-banner"><td colspan="{total_cols}" class="subj-col"><b>All Subjects</b></td></tr>
                    {subject_rows_html}
                    <tr class="tot-row">{tot_cells}</tr>
                    <tr>{pct_cells}</tr>
                    <tr>{pos_cells}</tr>
                    <tr>{com_cells}</tr>
                    <tr>{tsig_cells}</tr>
                    <tr>{psig_cells}</tr>
                </tbody>
            </table>
            <table class="scale-tbl">
                <tr>
                    <td rowspan="3" class="gray-hdr" style="width:20%;"><b>Grading scale</b></td>
                    <td style="width:17%;"><b>Final Grade</b></td>
                    <td>100-80</td><td>79-75</td><td>74-70</td><td>69-65</td><td>64-60</td><td>59-50</td><td>49-0</td>
                </tr>
                <tr>
                    <td><b>Letter Grade</b></td>
                    <td><b>A</b></td><td><b>B</b></td><td><b>C</b></td><td><b>D</b></td><td><b>E</b></td><td><b>S</b></td><td><b>F</b></td>
                </tr>
                <tr>
                    <td><b>Grade Value</b></td>
                    <td>6</td><td>5</td><td>4</td><td>3</td><td>2</td><td>1</td><td>0</td>
                </tr>
            </table>

            <table class="foot-box">
                <tr>
                    <td style="width:25%; vertical-align:top;">
                        <b>Final Decision</b><br/><br/>
                        Promoted / Repeat
                    </td>
                    <td style="width:40%; vertical-align:top;">
                        <b>Abbreviations</b><br/>
                        EU: End of Unit Assessment<br/>
                        PA: Practical / Midterm Assessment<br/>
                        ET: End of Term Assessment<br/>
                        GR: Letter grade &nbsp;|&nbsp; TOT: Total &nbsp;|&nbsp; MAX: Maximum
                    </td>
                    <td style="width:35%; vertical-align:top;">
                        <b>HEADTEACHER</b><br/>
                        {school_info['headteacher']}<br/><br/>
                        Signature &amp; Stamp:
                    </td>
                </tr>
            </table>
            <div style="text-align:center; font-size:9px; color:#555; margin-top:4px;">
                Generated by {school_info['name']} Management System • {datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}
            </div>
        </div>
        """
         def _render_printable_widget(cards_html, button_label, height_px=820):
        """Renders the report card(s) in an iframe with a 1-click Print button (no download required)."""
        full_doc = f"""
        <!DOCTYPE html>
        <html>
        <head>
        <meta charset="utf-8" />
        <style>
            body {{
                font-family: Arial, Helvetica, sans-serif;
                margin: 0;
                padding: 8px;
                background: #ffffff;
                color: #000000;
            }}
            .print-bar {{
                position: sticky;
                top: 0;
                background: #0B6E4F;
                padding: 10px 14px;
                border-radius: 6px;
                margin-bottom: 12px;
                display: flex;
                justify-content: space-between;
                align-items: center;
                z-index: 999;
            }}
            .print-btn {{
                background: #ffffff;
                color: #0B6E4F;
                border: none;
                padding: 8px 18px;
                font-size: 14px;
                font-weight: bold;
                border-radius: 5px;
                cursor: pointer;
            }}
            .print-btn:hover {{
                background: #e8f5e9;
            }}
            .report-card-page {{
                width: 100%;
                max-width: 780px;
                margin: 0 auto 20px auto;
                padding: 10px;
                border: 1px solid #ccc;
                box-sizing: border-box;
                background: #fff;
                }}
            table {{
                width: 100%;
                border-collapse: collapse;
                margin-bottom: 6px;
            }}
            .hdr-box td, .stu-box td, .foot-box td {{
                border: 1px solid #000;
                padding: 5px 7px;
                font-size: 10.5px;
            }}
            .hdr-box {{ background: #f4f6f8; }}
            .stu-box {{ background: #e9ecef; }}
            .marks-tbl th, .marks-tbl td, .scale-tbl td {{
                border: 1px solid #000;
                padding: 3px 3px;
                font-size: 9.5px;
                text-align: center;
            }}
            .subj-col {{
                text-align: left !important;
                padding-left: 5px !important;
            }}
            .gray-hdr {{ background: #d9dfe6; font-weight: bold; }}
            .sub-banner {{ background: #eceff3; }}
            .tot-row {{ background: #e4e8ee; }}
 # SCHOOL CREDENTIALS EXPANDER
    with st.expander("🏫 School Header Credentials (Customize for Report Card)", expanded=False):
        sc1, sc2, sc3 = st.columns(3)
        sch_name = sc1.text_input("School Name", value="IGISUBIZO ACADEMY", key="rc_sch_name")
        sch_district = sc2.text_input("District", value="Nyarugenge", key="rc_sch_dist")
        sch_code = sc3.text_input("School Code", value="IGI-001", key="rc_sch_code")

        sc4, sc5, sc6 = st.columns(3)
        sch_email = sc4.text_input("School Email", value="igisubizoacademy@gmail.com", key="rc_sch_email")
        sch_phone = sc5.text_input("School Phone", value="0783043094/0791242928", key="rc_sch_phone")
        sch_head = sc6.text_input("Headteacher / Principal Name", value="HEAD ADMINISTRATOR", key="rc_sch_head")

    school_creds = {
        "name": sch_name.strip(),
        "district": sch_district.strip(),
        "code": sch_code.strip(),
        "email": sch_email.strip(),
        "phone": sch_phone.strip(),
        "headteacher": sch_head.strip(),
        "level_label": "PRIMARY LEVEL"
    }
    logo_b64 = _get_logo_base64()
    tab1, tab2 = st.tabs(["🖨️ Print Single Student Report Card", "🖨️ Print Whole Class Report Cards"])

    with tab1:
        c1, c2, c3 = st.columns(3)
        grade = c1.selectbox("Class Level", classes, key="rc1")
        term_sel1 = c2.selectbox("Term", ["Term 1", "Term 2", "Term 3", "All Terms (Annual)"], key="rc_term1")
        acad_year = c3.text_input("Academic Year", value="2025/2026", key="rc_yr1")

        students = read_sql(
            "SELECT * FROM students WHERE grade=%s AND status='Active' ORDER BY student_name",
            params=(grade,)
        )
        if students.empty:
            st.info(f"No active students found in {grade}.")
        else:
            name = st.selectbox("Select Student", students["student_name"].tolist())
            student = next(iter(students[students["student_name"] == name].to_dict("records")))

            class_grades_df = read_sql(
                """
                SELECT g.student_id, g.term, g.subject, g.assessment_type, g.score, g.max_score
                FROM grades g
                JOIN students s ON g.student_id = s.student_id
                WHERE s.grade = %s AND s.status = 'Active'
                """,
                params=(grade,)
            )

            single_html = _render_single_camis_html(
                student, class_grades_df, acad_year.strip(), term_sel1, school_creds, logo_b64
            )
            _render_printable_widget(single_html, f"Print Report Card ({name} — {term_sel1})", height_px=860)

    with tab2:
        c1, c2, c3 = st.columns(3)
        grade2 = c1.selectbox("Class Level", classes, key="rc2")
        term_sel2 = c2.selectbox("Term", ["Term 1", "Term 2", "Term 3", "All Terms (Annual)"], key="rc_term2")
        acad_year2 = c3.text_input("Academic Year", value="2025/2026", key="rc_yr2")

        class_students = read_sql(
            "SELECT * FROM students WHERE grade=%s AND status='Active' ORDER BY student_name",
            params=(grade2,)
        )
 if class_students.empty:
            st.info(f"No active students found in {grade2}.")
        else:
            all_g2 = read_sql(
                """
                SELECT g.student_id, g.term, g.subject, g.assessment_type, g.score, g.max_score
                FROM grades g
                JOIN students s ON g.student_id = s.student_id
                WHERE s.grade = %s AND s.status = 'Active'
                """,
                params=(grade2,)
            )

            print_scope = st.radio(
                "Choose What to Print:",
                [
                    f"🖨️ All Students in {grade2} ({len(class_students)} Report Cards)",
                    "👤 Select Specific Student(s) in Class"
                ],
                horizontal=True,
                key="rc_print_scope"
            )

            if print_scope.startswith("👤"):
                chosen_names = st.multiselect(
                    "Select Student(s) to Print",
                    class_students["student_name"].tolist(),
                    default=class_students["student_name"].tolist()[:1]
                )
                target_students = class_students[class_students["student_name"].isin(chosen_names)]
            else:
                target_students = class_students

            if target_students.empty:
                st.warning("Select at least one student to preview and print.")
else:
                all_cards_html = "".join(
                    _render_single_camis_html(
                        s_row, all_g2, acad_year2.strip(), term_sel2, school_creds, logo_b64
                    )
                    for _, s_row in target_students.iterrows()
                )
                _render_printable_widget(
                    all_cards_html,
                    f"Print {len(target_students)} Report Card(s) — {grade2} ({term_sel2})",
                    height_px=900
                )
    # ====================== PERMISSION & EMERGENCY ======================
elif menu == "Permission & Emergency":
    st.header("🚨 Permission & Emergency")
    tab1, tab2 = st.tabs(["Request Permission", "Report Emergency"])

    with tab1:
        with st.form("perm_form"):
            st.write("Protocol for requesting permission (student absence / late / outing)")
            student_name = st.text_input("Student Name")
            reason = st.selectbox("Reason", ["Medical", "Family", "Travel", "Other"])
            details = st.text_area("Details")
            if st.form_submit_button("Submit Permission Request"):
                conn = get_conn()
                conn.execute(
                    "INSERT INTO messages (sender_name, sender_role, recipient, subject, message, created_at) VALUES (%s,%s,%s,%s,%s,%s)",
                    (st.session_state.user_name, st.session_state.user_role, "Administration",
                     f"Permission Request - {student_name}", f"Reason: {reason}\n{details}", str(datetime.datetime.now()))
                )
                conn.commit()
                conn.close()
                st.success("Permission request sent to Administration")

    with tab2:
        with st.form("emerg_form"):
            st.write("Report any emergency immediately")
            emerg_type = st.selectbox("Type", ["Medical Emergency", "Safety Issue", "Behavioral Crisis", "Other"])
            details = st.text_area("What happened?")
            if st.form_submit_button("Submit Emergency Report"):
                conn = get_conn()
                conn.execute(
                    "INSERT INTO messages (sender_name, sender_role, recipient, subject, message, created_at) VALUES (%s,%s,%s,%s,%s,%s)",
                    (st.session_state.user_name, st.session_state.user_role, "Administration",
                     f"EMERGENCY - {emerg_type}", details, str(datetime.datetime.now()))
                )
                conn.commit()
                conn.close()
                st.success("Emergency report sent!")

# ====================== NOTIFICATIONS ======================
elif menu == "Notifications":
    st.header("🔔 Notifications")
    conn = get_conn()

    if st.session_state.user_role == "Administration":
        with st.form("notif_form"):
            title = st.text_input("Title")
            msg = st.text_area("Message to Teachers / Staff")
            if st.form_submit_button("Send Notification"):
                conn.execute(
                    "INSERT INTO notifications (title, message, created_by, created_at) VALUES (%s,%s,%s,%s)",
                    (title, msg, st.session_state.user_name, str(datetime.datetime.now()))
                )
                conn.commit()
                st.success("Notification sent")
                st.rerun()

    st.subheader("All Notifications")
    st.dataframe(read_sql("SELECT * FROM notifications ORDER BY notif_id DESC"), use_container_width=True)
    conn.close()
# ====================== MESSAGES ======================
elif menu == "Messages":
    st.header("💬 Messages")
    conn = get_conn()
    with st.form("msg_form"):
        recipient = st.selectbox("Send To", ["Administration", "Teachers", "Register Officer", "All Staff"])
        subject = st.text_input("Subject")
        body = st.text_area("Message")
        if st.form_submit_button("Send") and body.strip():
            conn.execute(
                "INSERT INTO messages (sender_name, sender_role, recipient, subject, message, created_at) VALUES (%s,%s,%s,%s,%s,%s)",
                (st.session_state.user_name, st.session_state.user_role, recipient, subject, body, str(datetime.datetime.now()))
            )
            conn.commit()
            st.success("Message sent")
            st.rerun()
    st.dataframe(read_sql("SELECT * FROM messages ORDER BY msg_id DESC LIMIT 50"), use_container_width=True)
    conn.close()

# ====================== REMOVED RECORDS ======================
elif menu == "Removed Records":
    st.header("🗑️ Removed / Inactive Records")
    st.subheader("Inactive Students")
    st.dataframe(read_sql("SELECT * FROM students WHERE status='Inactive'"), use_container_width=True)
    st.subheader("Inactive Staff")
    st.dataframe(read_sql("SELECT * FROM staff WHERE status='Inactive'"), use_container_width=True)
