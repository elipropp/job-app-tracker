import sqlite3
import threading
import time
import webbrowser
from datetime import date, datetime, timedelta
from pathlib import Path
from contextlib import contextmanager

from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
import uvicorn

app = FastAPI()
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

DB_PATH = Path(__file__).parent / "job_tracker.db"

STATUSES = ["Applied", "Screening", "HM Interview", "Technical", "Final Round", "Offer", "Rejected", "Ghosted"]
TRACKS = ["Cybersecurity", "IoT/Embedded", "General SWE"]
SOURCES = ["LinkedIn", "Referral", "Company Site", "Cold"]
RESUME_VERSIONS = ["1-page", "1.5-page", "Custom"]
RELATIONSHIPS = ["Co-op Colleague", "Classmate", "UWaterloo Alumni", "Professor", "LinkedIn", "Other"]
GOALS = ["Referral", "Advice", "Info Chat", "Introduction"]
OUTCOMES = ["Pending", "Referred", "Advice Given", "No Response", "Not Helpful"]


def add_business_days(start_date: str, days: int) -> str:
    """Add business days (skipping weekends) to a date string."""
    d = date.fromisoformat(start_date)
    added = 0
    while added < days:
        d += timedelta(days=1)
        if d.weekday() < 5:  # Mon-Fri
            added += 1
    return d.isoformat()


def add_days(start_date: str, days: int) -> str:
    d = date.fromisoformat(start_date)
    return (d + timedelta(days=days)).isoformat()


@contextmanager
def get_db():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db():
    with get_db() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS applications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company TEXT NOT NULL,
                role_title TEXT NOT NULL,
                track TEXT NOT NULL,
                date_applied TEXT NOT NULL,
                source TEXT NOT NULL,
                referred_by TEXT,
                resume_version TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'Applied',
                last_status_date TEXT NOT NULL,
                follow_up_date TEXT NOT NULL,
                job_url TEXT,
                notes TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS contacts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                company TEXT NOT NULL,
                role TEXT,
                relationship TEXT NOT NULL,
                date_reached_out TEXT NOT NULL,
                goal TEXT NOT NULL,
                outcome TEXT NOT NULL DEFAULT 'Pending',
                follow_up_date TEXT NOT NULL,
                linked_application_id INTEGER,
                notes TEXT,
                FOREIGN KEY (linked_application_id) REFERENCES applications(id) ON DELETE SET NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS status_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                application_id INTEGER NOT NULL,
                status TEXT NOT NULL,
                changed_date TEXT NOT NULL,
                FOREIGN KEY (application_id) REFERENCES applications(id) ON DELETE CASCADE
            )
        """)


# ── Template routes ──────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    today = date.today().isoformat()
    with get_db() as conn:
        total_apps = conn.execute("SELECT COUNT(*) c FROM applications").fetchone()["c"]
        active_pipeline = conn.execute(
            "SELECT COUNT(*) c FROM applications WHERE status NOT IN ('Rejected','Ghosted')"
        ).fetchone()["c"]
        total_contacts = conn.execute("SELECT COUNT(*) c FROM contacts").fetchone()["c"]

        app_followups = conn.execute(
            "SELECT COUNT(*) c FROM applications WHERE follow_up_date <= ? AND status NOT IN ('Rejected','Ghosted','Offer')",
            (today,)
        ).fetchone()["c"]
        contact_followups = conn.execute(
            "SELECT COUNT(*) c FROM contacts WHERE follow_up_date <= ? AND outcome = 'Pending'",
            (today,)
        ).fetchone()["c"]
        pending_followups = app_followups + contact_followups

        pipeline = []
        for s in STATUSES:
            cnt = conn.execute("SELECT COUNT(*) c FROM applications WHERE status=?", (s,)).fetchone()["c"]
            pipeline.append({"status": s, "count": cnt})

        tracks = []
        for t in TRACKS:
            cnt = conn.execute("SELECT COUNT(*) c FROM applications WHERE track=?", (t,)).fetchone()["c"]
            tracks.append({"track": t, "count": cnt})

        responded = conn.execute(
            "SELECT COUNT(*) c FROM applications WHERE status NOT IN ('Applied')"
        ).fetchone()["c"]
        response_rate = round((responded / total_apps * 100), 1) if total_apps > 0 else 0

        due_apps = conn.execute(
            "SELECT id, company, role_title, follow_up_date, status FROM applications WHERE follow_up_date <= ? AND status NOT IN ('Rejected','Ghosted','Offer') ORDER BY follow_up_date",
            (today,)
        ).fetchall()

        due_contacts = conn.execute(
            "SELECT id, name, company, follow_up_date, outcome FROM contacts WHERE follow_up_date <= ? AND outcome = 'Pending' ORDER BY follow_up_date",
            (today,)
        ).fetchall()

    return templates.TemplateResponse("dashboard.html", {
        "request": request,
        "page": "dashboard",
        "total_apps": total_apps,
        "active_pipeline": active_pipeline,
        "total_contacts": total_contacts,
        "pending_followups": pending_followups,
        "pipeline": pipeline,
        "tracks": tracks,
        "response_rate": response_rate,
        "due_apps": [dict(r) for r in due_apps],
        "due_contacts": [dict(r) for r in due_contacts],
        "today": today,
    })


@app.get("/applications", response_class=HTMLResponse)
async def applications_page(request: Request):
    today = date.today().isoformat()
    with get_db() as conn:
        apps = conn.execute("SELECT * FROM applications ORDER BY date_applied DESC").fetchall()
        pending_followups = _count_followups(conn, today)
    return templates.TemplateResponse("applications.html", {
        "request": request,
        "page": "applications",
        "applications": [dict(r) for r in apps],
        "statuses": STATUSES,
        "tracks": TRACKS,
        "sources": SOURCES,
        "resume_versions": RESUME_VERSIONS,
        "today": today,
        "pending_followups": pending_followups,
    })


@app.get("/applications/{app_id}", response_class=HTMLResponse)
async def application_detail(request: Request, app_id: int):
    today = date.today().isoformat()
    with get_db() as conn:
        row = conn.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Application not found")
        history = conn.execute(
            "SELECT * FROM status_history WHERE application_id=? ORDER BY changed_date DESC", (app_id,)
        ).fetchall()
        contacts = conn.execute(
            "SELECT * FROM contacts WHERE linked_application_id=?", (app_id,)
        ).fetchall()
        pending_followups = _count_followups(conn, today)
    return templates.TemplateResponse("application_detail.html", {
        "request": request,
        "page": "applications",
        "app": dict(row),
        "history": [dict(r) for r in history],
        "contacts": [dict(r) for r in contacts],
        "statuses": STATUSES,
        "tracks": TRACKS,
        "sources": SOURCES,
        "resume_versions": RESUME_VERSIONS,
        "today": today,
        "pending_followups": pending_followups,
    })


@app.get("/contacts", response_class=HTMLResponse)
async def contacts_page(request: Request):
    today = date.today().isoformat()
    with get_db() as conn:
        rows = conn.execute("""
            SELECT c.*, a.company as app_company, a.role_title as app_role
            FROM contacts c
            LEFT JOIN applications a ON c.linked_application_id = a.id
            ORDER BY c.date_reached_out DESC
        """).fetchall()
        all_apps = conn.execute("SELECT id, company, role_title FROM applications ORDER BY company").fetchall()
        pending_followups = _count_followups(conn, today)
    return templates.TemplateResponse("contacts.html", {
        "request": request,
        "page": "contacts",
        "contacts": [dict(r) for r in rows],
        "relationships": RELATIONSHIPS,
        "goals": GOALS,
        "outcomes": OUTCOMES,
        "all_apps": [dict(r) for r in all_apps],
        "today": today,
        "pending_followups": pending_followups,
    })


def _count_followups(conn, today):
    a = conn.execute(
        "SELECT COUNT(*) c FROM applications WHERE follow_up_date <= ? AND status NOT IN ('Rejected','Ghosted','Offer')", (today,)
    ).fetchone()["c"]
    c = conn.execute(
        "SELECT COUNT(*) c FROM contacts WHERE follow_up_date <= ? AND outcome = 'Pending'", (today,)
    ).fetchone()["c"]
    return a + c


# ── API routes ───────────────────────────────────────────────────────────────

@app.post("/api/applications")
async def create_application(request: Request):
    data = await request.json()
    today = date.today().isoformat()
    date_applied = data.get("date_applied", today)
    follow_up = add_business_days(date_applied, 7)
    with get_db() as conn:
        cur = conn.execute("""
            INSERT INTO applications (company, role_title, track, date_applied, source, referred_by,
                resume_version, status, last_status_date, follow_up_date, job_url, notes)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        """, (
            data["company"], data["role_title"], data["track"], date_applied,
            data["source"], data.get("referred_by") or None,
            data["resume_version"], "Applied", today, follow_up,
            data.get("job_url") or None, data.get("notes") or None,
        ))
        app_id = cur.lastrowid
        conn.execute(
            "INSERT INTO status_history (application_id, status, changed_date) VALUES (?,?,?)",
            (app_id, "Applied", today)
        )
    return JSONResponse({"id": app_id}, status_code=201)


@app.put("/api/applications/{app_id}")
async def update_application(request: Request, app_id: int):
    data = await request.json()
    today = date.today().isoformat()
    with get_db() as conn:
        old = conn.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone()
        if not old:
            raise HTTPException(404, "Not found")

        new_status = data.get("status", old["status"])
        last_status_date = today if new_status != old["status"] else old["last_status_date"]

        # Recalculate follow_up if date_applied changed
        date_applied = data.get("date_applied", old["date_applied"])
        follow_up = data.get("follow_up_date") or add_business_days(date_applied, 7)

        conn.execute("""
            UPDATE applications SET company=?, role_title=?, track=?, date_applied=?, source=?,
                referred_by=?, resume_version=?, status=?, last_status_date=?, follow_up_date=?,
                job_url=?, notes=?
            WHERE id=?
        """, (
            data.get("company", old["company"]),
            data.get("role_title", old["role_title"]),
            data.get("track", old["track"]),
            date_applied,
            data.get("source", old["source"]),
            data.get("referred_by") or None,
            data.get("resume_version", old["resume_version"]),
            new_status, last_status_date, follow_up,
            data.get("job_url") or None,
            data.get("notes") or None,
            app_id,
        ))

        if new_status != old["status"]:
            conn.execute(
                "INSERT INTO status_history (application_id, status, changed_date) VALUES (?,?,?)",
                (app_id, new_status, today)
            )
    return JSONResponse({"ok": True})


@app.delete("/api/applications/{app_id}")
async def delete_application(app_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM applications WHERE id=?", (app_id,))
    return JSONResponse({"ok": True})


@app.get("/api/applications/{app_id}")
async def get_application(app_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM applications WHERE id=?", (app_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Not found")
    return JSONResponse(dict(row))


@app.post("/api/contacts")
async def create_contact(request: Request):
    data = await request.json()
    date_reached_out = data.get("date_reached_out", date.today().isoformat())
    follow_up = add_days(date_reached_out, 7)
    linked = data.get("linked_application_id") or None
    if linked == "":
        linked = None
    with get_db() as conn:
        cur = conn.execute("""
            INSERT INTO contacts (name, company, role, relationship, date_reached_out, goal,
                outcome, follow_up_date, linked_application_id, notes)
            VALUES (?,?,?,?,?,?,?,?,?,?)
        """, (
            data["name"], data["company"], data.get("role") or None,
            data["relationship"], date_reached_out,
            ",".join(data["goal"]) if isinstance(data.get("goal"), list) else data["goal"],
            "Pending", follow_up, linked, data.get("notes") or None,
        ))
    return JSONResponse({"id": cur.lastrowid}, status_code=201)


@app.put("/api/contacts/{contact_id}")
async def update_contact(request: Request, contact_id: int):
    data = await request.json()
    with get_db() as conn:
        old = conn.execute("SELECT * FROM contacts WHERE id=?", (contact_id,)).fetchone()
        if not old:
            raise HTTPException(404, "Not found")

        date_reached_out = data.get("date_reached_out", old["date_reached_out"])
        follow_up = data.get("follow_up_date") or add_days(date_reached_out, 7)
        linked = data.get("linked_application_id") or None
        if linked == "":
            linked = None

        conn.execute("""
            UPDATE contacts SET name=?, company=?, role=?, relationship=?, date_reached_out=?,
                goal=?, outcome=?, follow_up_date=?, linked_application_id=?, notes=?
            WHERE id=?
        """, (
            data.get("name", old["name"]),
            data.get("company", old["company"]),
            data.get("role") or None,
            data.get("relationship", old["relationship"]),
            date_reached_out,
            ",".join(data["goal"]) if isinstance(data.get("goal"), list) else data.get("goal", old["goal"]),
            data.get("outcome", old["outcome"]),
            follow_up, linked,
            data.get("notes") or None,
            contact_id,
        ))
    return JSONResponse({"ok": True})


@app.delete("/api/contacts/{contact_id}")
async def delete_contact(contact_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM contacts WHERE id=?", (contact_id,))
    return JSONResponse({"ok": True})


@app.get("/api/contacts/{contact_id}")
async def get_contact(contact_id: int):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM contacts WHERE id=?", (contact_id,)).fetchone()
        if not row:
            raise HTTPException(404, "Not found")
    return JSONResponse(dict(row))


# ── Startup ──────────────────────────────────────────────────────────────────

@app.on_event("startup")
async def startup():
    init_db()


def open_browser():
    time.sleep(1.5)
    webbrowser.open("http://localhost:8000")


if __name__ == "__main__":
    threading.Thread(target=open_browser, daemon=True).start()
    uvicorn.run(app, host="127.0.0.1", port=8000)
