import csv
import io
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Literal

from fastapi import (
    Depends,
    FastAPI,
    File,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session, joinedload

from app.csv_import import import_csv_text
from app.db import AuditEntry, Technician, WorkOrder, get_session, init_db, utc_now

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("workorders")

SAMPLE_CSV_PATH = Path(os.environ.get("SAMPLE_CSV_PATH", "data/sample_work_orders.csv"))
STATIC_DIR = Path(__file__).parent / "static"
MAX_CSV_BYTES = 1_048_576  # 1 MB cap

Priority = Literal["Low", "Medium", "High"]
Status = Literal["New", "Scheduled", "In Progress", "Completed", "Cancelled"]

ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "New": {"Scheduled", "Cancelled"},
    "Scheduled": {"In Progress", "Cancelled"},
    "In Progress": {"Completed", "Cancelled"},
    "Completed": {"Cancelled"},
    "Cancelled": set(),
}

_app_state: dict[str, dict | None] = {"last_import_report": None}


def _today() -> date:
    return datetime.now(UTC).date()


def seed_if_empty() -> dict | None:
    init_db()
    with get_session() as session:
        count = session.scalar(select(func.count(WorkOrder.id))) or 0
        if count == 0 and SAMPLE_CSV_PATH.exists():
            text = SAMPLE_CSV_PATH.read_text(encoding="utf-8")
            _app_state["last_import_report"] = import_csv_text(
                session, text, actor_id=None
            )
            logger.info(f"Seeded database from {SAMPLE_CSV_PATH}")
    return _app_state["last_import_report"]


@asynccontextmanager
async def lifespan(_app: FastAPI):
    seed_if_empty()
    yield


app = FastAPI(title="Field Operations Work Orders", lifespan=lifespan)


@app.middleware("http")
async def log_requests(request: Request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        logger.info(f"{request.method} {request.url.path} -> {response.status_code}")
    return response


class WorkOrderCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    customer: str = Field(min_length=1, max_length=120)
    town: str = Field(min_length=1, max_length=80)
    issue: str = Field(min_length=1, max_length=300)
    priority: Priority
    status: Status = "New"
    technician_id: int | None = None
    due_on: date
    created_on: date | None = None


class WorkOrderUpdate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    customer: str = Field(min_length=1, max_length=120)
    town: str = Field(min_length=1, max_length=80)
    issue: str = Field(min_length=1, max_length=300)
    priority: Priority
    status: Status
    technician_id: int | None = None
    due_on: date


def get_current_user(x_user_id: Annotated[int | None, Header()] = None) -> dict:
    if x_user_id is None:
        raise HTTPException(status_code=401, detail="Select a user to continue")
    with get_session() as session:
        user = session.scalar(
            select(Technician).where(Technician.id == x_user_id, Technician.active == 1)
        )
    if not user:
        raise HTTPException(status_code=401, detail="Invalid user")
    return {"id": user.id, "name": user.name, "role": user.role}


CurrentUser = Annotated[dict, Depends(get_current_user)]


def _serialize_order(wo: WorkOrder, today: str) -> dict:
    return {
        "id": wo.id,
        "customer": wo.customer,
        "town": wo.town,
        "issue": wo.issue,
        "priority": wo.priority,
        "status": wo.status,
        "technician_id": wo.technician_id,
        "assigned_to": wo.technician.name if wo.technician else None,
        "created_on": wo.created_on,
        "due_on": wo.due_on,
        "completed_on": wo.completed_on,
        "past_due": wo.status not in ("Completed", "Cancelled") and wo.due_on < today,
    }


def _next_work_order_id(session: Session) -> str:
    max_num = 1000
    for wo_id in session.scalars(select(WorkOrder.id)):
        m = re.match(r"^WO-(\d+)$", wo_id)
        if m:
            max_num = max(max_num, int(m.group(1)))
    return f"WO-{max_num + 1}"


SORT_COLUMNS = {
    "id": WorkOrder.id,
    "customer": WorkOrder.customer,
    "town": WorkOrder.town,
    "issue": WorkOrder.issue,
    # Sort priority by severity (High -> Medium -> Low) rather than alphabetically.
    "priority": case(
        (WorkOrder.priority == "High", 1),
        (WorkOrder.priority == "Medium", 2),
        else_=3,
    ),
    "status": WorkOrder.status,
    "assigned_to": func.coalesce(Technician.name, ""),
    "created_on": WorkOrder.created_on,
    "due_on": WorkOrder.due_on,
}


def _csv_safe(val: str) -> str:
    """Prefix spreadsheet formula triggers so exported CSV cells cannot execute."""
    if val and val[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{val}"
    return val


def _build_filters(
    user: dict,
    search: str | None = None,
    status: str | None = None,
    town: str | None = None,
    priority: str | None = None,
) -> list:
    filters = []
    if user["role"] == "technician":
        filters.append(WorkOrder.technician_id == user["id"])
    if status:
        filters.append(WorkOrder.status == status)
    if town:
        filters.append(WorkOrder.town == town)
    if priority:
        filters.append(WorkOrder.priority == priority)
    if search:
        like = f"%{search.strip()}%"
        filters.append(
            or_(
                WorkOrder.id.ilike(like),
                WorkOrder.customer.ilike(like),
                WorkOrder.town.ilike(like),
                WorkOrder.issue.ilike(like),
                func.coalesce(Technician.name, "").ilike(like),
            )
        )
    return filters


def _query_work_orders(
    session: Session,
    user: dict,
    search: str | None = None,
    status: str | None = None,
    town: str | None = None,
    priority: str | None = None,
    sort_by: str | None = None,
    sort_dir: str = "asc",
) -> list[dict]:
    stmt = (
        select(WorkOrder)
        .outerjoin(Technician)
        .options(joinedload(WorkOrder.technician))
        .where(*_build_filters(user, search, status, town, priority))
    )

    col = SORT_COLUMNS.get(sort_by or "due_on", WorkOrder.due_on)
    if sort_dir == "desc":
        stmt = stmt.order_by(col.desc(), WorkOrder.id.desc())
    else:
        stmt = stmt.order_by(col.asc(), WorkOrder.id.asc())

    today = _today().isoformat()
    return [_serialize_order(wo, today) for wo in session.scalars(stmt).unique()]


@app.get("/api/users")
def list_users() -> list[dict]:
    with get_session() as session:
        role_order = case((Technician.role == "dispatcher", 0), else_=1)
        users = session.scalars(
            select(Technician)
            .where(Technician.active == 1)
            .order_by(role_order, Technician.name)
        ).all()
    return [{"id": u.id, "name": u.name, "role": u.role} for u in users]


@app.get("/api/work-orders")
def list_work_orders(
    user: CurrentUser,
    search: Annotated[str | None, Query()] = None,
    status: Annotated[str | None, Query()] = None,
    town: Annotated[str | None, Query()] = None,
    priority: Annotated[str | None, Query()] = None,
    sort_by: Annotated[str | None, Query()] = None,
    sort_dir: Annotated[Literal["asc", "desc"], Query()] = "asc",
) -> list[dict]:
    with get_session() as session:
        return _query_work_orders(
            session, user, search, status, town, priority, sort_by, sort_dir
        )


@app.get("/api/work-orders/export")
def export_work_orders(
    user: CurrentUser,
    search: Annotated[str | None, Query()] = None,
    status: Annotated[str | None, Query()] = None,
    town: Annotated[str | None, Query()] = None,
    priority: Annotated[str | None, Query()] = None,
    sort_by: Annotated[str | None, Query()] = None,
    sort_dir: Annotated[Literal["asc", "desc"], Query()] = "asc",
) -> StreamingResponse:
    with get_session() as session:
        items = _query_work_orders(
            session, user, search, status, town, priority, sort_by, sort_dir
        )

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "id",
            "customer",
            "town",
            "issue",
            "priority",
            "status",
            "assigned_to",
            "created",
            "due",
        ]
    )
    for item in items:
        writer.writerow(
            [
                _csv_safe(item["id"]),
                _csv_safe(item["customer"]),
                _csv_safe(item["town"]),
                _csv_safe(item["issue"]),
                _csv_safe(item["priority"]),
                _csv_safe(item["status"]),
                _csv_safe(item["assigned_to"] or ""),
                item["created_on"],
                item["due_on"],
            ]
        )
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="work_orders.csv"'},
    )


ALLOWED_CSV_TYPES = {
    "",
    "text/csv",
    "application/csv",
    "application/vnd.ms-excel",
    "text/plain",
    "application/octet-stream",
}


@app.post("/api/work-orders/import")
async def import_work_orders(
    user: CurrentUser,
    file: Annotated[UploadFile, File()],
) -> dict:
    if user["role"] != "dispatcher":
        raise HTTPException(
            status_code=403, detail="Only dispatchers can import CSV files"
        )

    ext = Path(file.filename or "").suffix.lower()
    content_type = (file.content_type or "").split(";")[0].strip().lower()
    if ext != ".csv" or content_type not in ALLOWED_CSV_TYPES:
        raise HTTPException(status_code=400, detail="Only .csv files are allowed")

    raw = await file.read(MAX_CSV_BYTES + 1)
    if len(raw) > MAX_CSV_BYTES:
        logger.warning(f"Rejected oversized CSV upload (>1MB) by user={user['name']}")
        raise HTTPException(status_code=413, detail="CSV file exceeds 1 MB limit")

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(
            status_code=400, detail="CSV file must be valid UTF-8 text"
        ) from exc

    with get_session(immediate=True) as session:
        report = import_csv_text(session, text, actor_id=user["id"])
    _app_state["last_import_report"] = report
    return report


@app.get("/api/work-orders/{wo_id}")
def get_work_order(wo_id: str, user: CurrentUser) -> dict:
    with get_session() as session:
        wo = session.scalar(
            select(WorkOrder)
            .options(joinedload(WorkOrder.technician))
            .where(WorkOrder.id == wo_id)
        )
        if not wo:
            raise HTTPException(status_code=404, detail="Work order not found")
        if user["role"] == "technician" and wo.technician_id != user["id"]:
            raise HTTPException(status_code=403, detail="Access denied")

        audit_rows = session.scalars(
            select(AuditEntry)
            .options(joinedload(AuditEntry.actor))
            .where(AuditEntry.work_order_id == wo_id)
            .order_by(AuditEntry.changed_at.desc(), AuditEntry.id.desc())
        ).all()

    item = _serialize_order(wo, _today().isoformat())
    item["audit_log"] = [
        {
            "id": a.id,
            "field": a.field,
            "old_value": a.old_value,
            "new_value": a.new_value,
            "changed_at": a.changed_at,
            "actor": a.actor.name if a.actor else "System",
        }
        for a in audit_rows
    ]
    return item


@app.post("/api/work-orders", status_code=201)
def create_work_order(payload: WorkOrderCreate, user: CurrentUser) -> dict:
    created_on = payload.created_on or _today()
    if payload.due_on < created_on:
        raise HTTPException(
            status_code=400, detail="Due date cannot be before created date"
        )

    tech_id = user["id"] if user["role"] == "technician" else payload.technician_id
    if payload.status == "Completed" and not tech_id:
        raise HTTPException(
            status_code=400, detail="Assign a technician before marking Completed"
        )

    with get_session(immediate=True) as session:
        if tech_id is not None:
            tech = session.scalar(
                select(Technician).where(
                    Technician.id == tech_id,
                    Technician.role == "technician",
                    Technician.active == 1,
                )
            )
            if not tech:
                raise HTTPException(status_code=400, detail="Invalid technician")

        wo_id = _next_work_order_id(session)
        now = utc_now()
        completed_on = _today().isoformat() if payload.status == "Completed" else None
        session.add(
            WorkOrder(
                id=wo_id,
                customer=payload.customer,
                town=payload.town,
                issue=payload.issue,
                priority=payload.priority,
                status=payload.status,
                technician_id=tech_id,
                created_on=created_on.isoformat(),
                due_on=payload.due_on.isoformat(),
                completed_on=completed_on,
            )
        )
        session.flush()
        session.add(
            AuditEntry(
                work_order_id=wo_id,
                actor_id=user["id"],
                field="created",
                old_value=None,
                new_value=f"Created ({payload.status})",
                changed_at=now,
            )
        )
        if payload.status == "Completed":
            session.add(
                AuditEntry(
                    work_order_id=wo_id,
                    actor_id=user["id"],
                    field="status",
                    old_value=None,
                    new_value="Completed",
                    changed_at=now,
                )
            )

    logger.info(f"Work order created id={wo_id} by user={user['name']}")
    return get_work_order(wo_id, user)


@app.put("/api/work-orders/{wo_id}")
def update_work_order(wo_id: str, payload: WorkOrderUpdate, user: CurrentUser) -> dict:
    with get_session(immediate=True) as session:
        existing = session.get(WorkOrder, wo_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Work order not found")
        if user["role"] == "technician" and existing.technician_id != user["id"]:
            raise HTTPException(status_code=403, detail="Access denied")

        if payload.due_on.isoformat() < existing.created_on:
            raise HTTPException(
                status_code=400, detail="Due date cannot be before created date"
            )

        if payload.status != existing.status and payload.status not in (
            ALLOWED_TRANSITIONS.get(existing.status, set())
        ):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Cannot move status from {existing.status} to {payload.status}"
                ),
            )

        new_tech_id = (
            existing.technician_id
            if user["role"] == "technician"
            else payload.technician_id
        )
        if payload.status == "Completed" and not new_tech_id:
            raise HTTPException(
                status_code=400, detail="Assign a technician before marking Completed"
            )

        if new_tech_id is not None:
            tech = session.scalar(
                select(Technician).where(
                    Technician.id == new_tech_id,
                    Technician.role == "technician",
                    Technician.active == 1,
                )
            )
            if not tech:
                raise HTTPException(status_code=400, detail="Invalid technician")

        tech_names = {t.id: t.name for t in session.scalars(select(Technician))}
        updates = {
            "customer": payload.customer,
            "town": payload.town,
            "issue": payload.issue,
            "priority": payload.priority,
            "status": payload.status,
            "technician_id": new_tech_id,
            "due_on": payload.due_on.isoformat(),
        }

        now = utc_now()
        changes = []
        for field, new_val in updates.items():
            old_val = getattr(existing, field)
            if old_val != new_val:
                if field == "technician_id":
                    old_disp = (
                        tech_names.get(old_val, "Unassigned")
                        if old_val
                        else "Unassigned"
                    )
                    new_disp = (
                        tech_names.get(new_val, "Unassigned")
                        if new_val
                        else "Unassigned"
                    )
                    changes.append(("assigned_to", old_disp, new_disp))
                else:
                    changes.append(
                        (
                            field,
                            str(old_val) if old_val is not None else "",
                            str(new_val),
                        )
                    )

        if changes:
            if payload.status == "Completed" and existing.status != "Completed":
                existing.completed_on = _today().isoformat()
            for field, new_val in updates.items():
                setattr(existing, field, new_val)
            for field, old_disp, new_disp in changes:
                session.add(
                    AuditEntry(
                        work_order_id=wo_id,
                        actor_id=user["id"],
                        field=field,
                        old_value=old_disp,
                        new_value=new_disp,
                        changed_at=now,
                    )
                )
            changed_fields = [c[0] for c in changes]
            logger.info(
                f"Work order updated id={wo_id} fields={changed_fields} "
                f"by user={user['name']}"
            )

    return get_work_order(wo_id, user)


@app.get("/api/summary")
def get_summary(
    user: CurrentUser,
    search: Annotated[str | None, Query()] = None,
    status: Annotated[str | None, Query()] = None,
    town: Annotated[str | None, Query()] = None,
    priority: Annotated[str | None, Query()] = None,
) -> dict:
    today = _today().isoformat()
    is_tech = user["role"] == "technician"
    filters = _build_filters(user, search, status, town, priority)

    with get_session() as session:
        status_stmt = (
            select(WorkOrder.status, func.count(WorkOrder.id))
            .outerjoin(Technician)
            .where(*filters)
            .group_by(WorkOrder.status)
        )
        past_due_stmt = (
            select(func.count(WorkOrder.id))
            .outerjoin(Technician)
            .where(
                *filters,
                WorkOrder.status.notin_(("Completed", "Cancelled")),
                WorkOrder.due_on < today,
            )
        )
        towns_stmt = select(WorkOrder.town).distinct().order_by(WorkOrder.town)
        if is_tech:
            towns_stmt = towns_stmt.where(WorkOrder.technician_id == user["id"])

        # Use latest completion audit date so reopened orders aren't double-counted;
        # fall back to due_on when no completion audit entry exists.
        latest_completion = (
            select(
                AuditEntry.work_order_id.label("work_order_id"),
                func.substr(func.max(AuditEntry.changed_at), 1, 10).label(
                    "completed_at"
                ),
            )
            .where(AuditEntry.field == "status", AuditEntry.new_value == "Completed")
            .group_by(AuditEntry.work_order_id)
            .subquery()
        )
        end_date = func.coalesce(latest_completion.c.completed_at, WorkOrder.due_on)
        avg_stmt = (
            select(
                func.round(
                    func.avg(
                        func.julianday(end_date) - func.julianday(WorkOrder.created_on)
                    ),
                    2,
                )
            )
            .select_from(WorkOrder)
            .outerjoin(Technician)
            .outerjoin(
                latest_completion, latest_completion.c.work_order_id == WorkOrder.id
            )
            .where(*filters, WorkOrder.status == "Completed")
        )

        by_status = dict.fromkeys(
            ("New", "Scheduled", "In Progress", "Completed", "Cancelled"), 0
        )
        by_status.update(dict(session.execute(status_stmt).all()))

        past_due = session.scalar(past_due_stmt) or 0
        avg_days = session.scalar(avg_stmt)
        towns = list(session.scalars(towns_stmt))

    return {
        "by_status": by_status,
        "past_due": past_due,
        "avg_days_open": avg_days,
        "towns": towns,
        # Hide global import report from technicians to avoid leaking other rows.
        "last_import": None if is_tech else _app_state["last_import_report"],
    }


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
def serve_index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")
