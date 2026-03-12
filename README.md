# Job Application Tracker

A local job search tracker with a Python/FastAPI backend and web UI.

## Setup

```bash
pip install -r requirements.txt
python main.py
```

The app will open automatically at `http://localhost:8000`.

## Features

- **Dashboard** — summary stats, pipeline funnel, follow-up reminders
- **Applications** — track job applications with status, track, source, and notes
- **Contacts** — manage networking contacts linked to applications
- All data stored locally in `job_tracker.db` (SQLite)
