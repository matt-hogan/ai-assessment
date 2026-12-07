import csv
import io
import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import AuditEntry, WorkOrder, get_or_create_technician, utc_now

logger = logging.getLogger("workorders.import")

VALID_PRIORITIES = {"low": "Low", "medium": "Medium", "high": "High"}
VALID_STATUSES = {
    "new": "New",
    "scheduled": "Scheduled",
    "in progress": "In Progress",
    "completed": "Completed",
    "cancelled": "Cancelled",
}
REQUIRED_COLUMNS = {
    "id",
    "customer",
    "town",
    "issue",
    "priority",
    "status",
    "assigned_to",
    "created",
    "due",
}


def parse_date(raw: str) -> tuple[str | None, bool]:
    val = raw.strip()
    for fmt, normalized in (("%Y-%m-%d", False), ("%m/%d/%Y", True)):
        try:
            return (
                datetime.strptime(val, fmt).replace(tzinfo=UTC).strftime("%Y-%m-%d"),
                normalized,
            )
        except ValueError:
            continue
    return None, False


def _rejoin_wrapped_lines(text: str) -> str:
    """Rejoin lines wrapped mid-row (e.g., PDF copy-paste breaks like 'T.\\nNguyen')."""
    lines = [ln.strip() for ln in text.lstrip("\ufeff").splitlines() if ln.strip()]
    if not lines:
        return ""
    header = lines[0]
    expected_commas = header.count(",")
    rejoined = [header]
    buf = ""
    for line in lines[1:]:
        buf = f"{buf} {line}" if buf else line
        if buf.count(",") >= expected_commas:
            rejoined.append(buf)
            buf = ""
    if buf:
        rejoined.append(buf)
    return "\n".join(rejoined)


def import_csv_text(
    session: Session,
    text: str,
    *,
    actor_id: int | None = None,
) -> dict:
    """Validate, normalize, and import CSV rows."""
    reader = csv.DictReader(io.StringIO(_rejoin_wrapped_lines(text)))
    if not reader.fieldnames or not REQUIRED_COLUMNS.issubset(
        {h.strip() for h in reader.fieldnames}
    ):
        missing = sorted(
            REQUIRED_COLUMNS - {h.strip() for h in (reader.fieldnames or [])}
        )
        return {
            "imported": 0,
            "normalized": [],
            "rejected": [
                {"row": 1, "id": "", "reason": f"Missing columns: {', '.join(missing)}"}
            ],
        }

    existing_ids = set(session.scalars(select(WorkOrder.id)))
    seen_ids: set[str] = set()
    imported = 0
    normalized_notes: list[dict] = []
    rejected: list[dict] = []

    for row_num, raw in enumerate(reader, start=2):
        row = {k.strip(): (v or "").strip() for k, v in raw.items() if k is not None}
        wo_id = row.get("id", "")
        customer = row.get("customer", "")
        town = row.get("town", "")
        issue = row.get("issue", "")
        assigned_to = row.get("assigned_to", "")
        notes: list[str] = []

        if not wo_id:
            rejected.append(
                {"row": row_num, "id": "", "reason": "Missing work order ID"}
            )
            continue
        if wo_id in seen_ids or wo_id in existing_ids:
            rejected.append(
                {"row": row_num, "id": wo_id, "reason": "Duplicate work order ID"}
            )
            continue
        if not customer or not town or not issue:
            rejected.append(
                {
                    "row": row_num,
                    "id": wo_id,
                    "reason": "Missing customer, town, or issue",
                }
            )
            continue

        raw_priority = row.get("priority", "")
        if not raw_priority:
            priority = "Medium"
            notes.append("Blank priority defaulted to Medium")
        else:
            priority = VALID_PRIORITIES.get(raw_priority.lower())
            if not priority:
                rejected.append(
                    {
                        "row": row_num,
                        "id": wo_id,
                        "reason": f"Invalid priority '{raw_priority}'",
                    }
                )
                continue
            if priority != raw_priority:
                notes.append(f"Priority normalized '{raw_priority}' -> '{priority}'")

        raw_status = row.get("status", "")
        status = VALID_STATUSES.get(raw_status.lower())
        if not status:
            rejected.append(
                {
                    "row": row_num,
                    "id": wo_id,
                    "reason": f"Invalid status '{raw_status}'",
                }
            )
            continue
        if status != raw_status:
            notes.append(f"Status normalized '{raw_status}' -> '{status}'")

        if status == "Completed" and not assigned_to:
            rejected.append(
                {
                    "row": row_num,
                    "id": wo_id,
                    "reason": "Completed order requires an assigned technician",
                }
            )
            continue

        created_on, created_norm = parse_date(row.get("created", ""))
        due_on, due_norm = parse_date(row.get("due", ""))
        if not created_on or not due_on:
            rejected.append(
                {"row": row_num, "id": wo_id, "reason": "Invalid created or due date"}
            )
            continue
        if created_norm:
            notes.append(f"Created date normalized to {created_on}")
        if due_norm:
            notes.append(f"Due date normalized to {due_on}")
        if due_on < created_on:
            rejected.append(
                {
                    "row": row_num,
                    "id": wo_id,
                    "reason": (
                        f"Due date ({due_on}) is before created date ({created_on})"
                    ),
                }
            )
            continue

        tech_id = None
        if assigned_to:
            tech_id = get_or_create_technician(session, assigned_to)
            if tech_id is None:
                rejected.append(
                    {
                        "row": row_num,
                        "id": wo_id,
                        "reason": f"'{assigned_to}' is not a technician",
                    }
                )
                continue
        completed_on = due_on if status == "Completed" else None

        session.add(
            WorkOrder(
                id=wo_id,
                customer=customer,
                town=town,
                issue=issue,
                priority=priority,
                status=status,
                technician_id=tech_id,
                created_on=created_on,
                due_on=due_on,
                completed_on=completed_on,
            )
        )
        # Flush work order first so the audit_entries FK constraint sees it.
        session.flush()
        session.add(
            AuditEntry(
                work_order_id=wo_id,
                actor_id=actor_id,
                field="created",
                old_value=None,
                new_value=f"Imported ({status})",
                changed_at=utc_now(),
            )
        )

        seen_ids.add(wo_id)
        existing_ids.add(wo_id)
        imported += 1
        if notes:
            normalized_notes.append(
                {"row": row_num, "id": wo_id, "notes": "; ".join(notes)}
            )

    logger.info(
        f"CSV import complete: imported={imported} "
        f"normalized={len(normalized_notes)} rejected={len(rejected)}"
    )
    return {"imported": imported, "normalized": normalized_notes, "rejected": rejected}
