# AI Software Developer Assessment

Internal work order tracker built with FastAPI, SQLite, and HTML/CSS/JS.

## How to Run

**Docker Compose:**

```bash
docker compose up --build
```

Open `http://localhost:8000`.

**Local Python:**

```bash
pip install -r requirements.txt
uvicorn app.main:app --port 8000
```

**Tests:**

```bash
pytest
```

## Assumptions

- **Dirty CSV data:** Wrapped lines from the brief, inconsistent casing, and `MM/DD/YYYY` dates are normalized automatically. Blank priorities default to `Medium`. Duplicate IDs (`WO-1002`), `Completed` rows without a technician (`WO-1008`), and rows where `due < created` (`WO-1010`) are rejected and shown in the import banner.
- **Demo user picker:** No password is required to switch between Dispatcher and Technician views. Role checks are still enforced on the server via the `X-User-Id` header.
- **Role permissions:** Dispatchers can view, edit, assign all orders, and import CSVs. Technicians can view, create, and edit their own orders, but cannot reassign orders or import CSVs.
- **Average days open:** Uses the latest completion audit date when one exists, and falls back to `due_on` otherwise 
- **Past-due dates:** Evaluated against server UTC (`due_on < today`) for open orders (anything not `Completed` or `Cancelled`).
- **New technicians on import:** Unknown `assigned_to` names in an imported CSV automatically create technician accounts.
- **Unassigned orders:** A work order can remain unassigned in every status except `Completed`.

## What Works & What Does Not

All required features and both optional features work:

- Loads the sample CSV on first boot and shows normalized/rejected rows.
- Create and edit work orders with form and API validation.
- Enforces the `New -> Scheduled -> In Progress -> Completed` flow, allows `Cancelled` from any status, and blocks `Completed` without a technician.
- Search, filter by status/town/priority, click-to-sort columns, and past-due flags.
- Per-order audit log, filtered summary metrics, and CSV export/import.
- Dispatcher (all orders) and Technician (own orders only) views.

Not included: real authentication and an Admin user-management page.

## How I Used AI

Built with Gemini 4 Neon.

I asked it to review the proposed stack, scaffold the FastAPI backend and HTML/JS frontend, write the CSV import and validation logic, and add endpoint tests. I chose SQLite over PostgreSQL to keep the app to one container with no extra database setup, and pushed back on adding React to keep the stack simple. I accepted the server-side status and role checks and the focused test suite, and defaulted blank priorities to `Medium` on CSV imports.

After getting the initial version working, I had it move the raw SQLite queries to SQLAlchemy ORM, keep the Docker image minimal with a non-root user, and add `.csv` and 1 MB upload limits. I also ran a security and bug review on the generated code, which caught whitespace-only inputs bypassing validation and technicians receiving the global import summary.

## Before Real Customer Data

1. **Network & Auth:** Run on the internal network only and replace the user picker with real authentication (SSO or signed sessions) and server-side RBAC.
2. **Database:** Move from SQLite to PostgreSQL with schema migrations, automated backups, and connection pooling.
3. **Deployment & CI/CD:** Add a CI pipeline to run `pytest` and linting, publish versioned container images to a registry, terminate HTTPS behind an internal reverse proxy, and publish logs for monitoring.
4. **Frontend:** Consider moving to React or a similar frontend library if future features require more complex state management or richer views.