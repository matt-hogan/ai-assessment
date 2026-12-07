import pytest
from fastapi.testclient import TestClient

import app.db as db_mod
import app.main as main_mod


@pytest.fixture
def client(tmp_path, monkeypatch):
    db_file = str(tmp_path / "test.db")
    monkeypatch.setattr(db_mod, "DB_PATH", db_file)
    main_mod._app_state["last_import_report"] = None
    with TestClient(main_mod.app) as c:
        yield c


def _headers(client, name="Dispatcher"):
    users = client.get("/api/users").json()
    uid = next(u["id"] for u in users if u["name"] == name)
    return {"X-User-Id": str(uid)}


def test_seed_handles_dirty_csv(client):
    h = _headers(client, "Dispatcher")
    orders = client.get("/api/work-orders", headers=h).json()
    ids = {o["id"] for o in orders}
    # 7 valid/normalized rows imported; 3 rejected (dup WO-1002, WO-1008, WO-1010)
    assert ids == {
        "WO-1001",
        "WO-1002",
        "WO-1003",
        "WO-1004",
        "WO-1005",
        "WO-1006",
        "WO-1009",
    }

    by_id = {o["id"]: o for o in orders}
    assert by_id["WO-1002"]["priority"] == "Medium"
    assert by_id["WO-1002"]["status"] == "New"
    assert by_id["WO-1005"]["priority"] == "Medium"
    assert by_id["WO-1006"]["status"] == "In Progress"
    assert by_id["WO-1006"]["due_on"] == "2026-11-08"
    assert by_id["WO-1001"]["past_due"] is True
    assert by_id["WO-1004"]["past_due"] is False  # Completed
    assert by_id["WO-1009"]["past_due"] is False  # Cancelled

    summary = client.get("/api/summary", headers=h).json()
    rejected_ids = {r["id"] for r in summary["last_import"]["rejected"]}
    assert rejected_ids == {"WO-1002", "WO-1008", "WO-1010"}
    assert summary["past_due"] == 5
    assert summary["avg_days_open"] == 2.0  # WO-1004: 2026-10-30 - 2026-10-28


def test_create_edit_status_flow_and_audit_log(client):
    h = _headers(client, "Dispatcher")
    tech_id = next(
        u["id"] for u in client.get("/api/users").json() if u["name"] == "T. Nguyen"
    )

    # Whitespace-only required fields rejected
    blank = client.post(
        "/api/work-orders",
        headers=h,
        json={
            "customer": "   ",
            "town": "Buhler",
            "issue": "Drop",
            "priority": "Low",
            "due_on": "2026-12-20",
        },
    )
    assert blank.status_code == 422

    # Create
    res = client.post(
        "/api/work-orders",
        headers=h,
        json={
            "customer": "Acme Fiber",
            "town": "Buhler",
            "issue": "Drop splice",
            "priority": "High",
            "due_on": "2026-12-20",
        },
    )
    assert res.status_code == 201
    wo = res.json()
    assert wo["status"] == "New"

    # Illegal jump New -> Completed blocked
    bad = client.put(
        f"/api/work-orders/{wo['id']}",
        headers=h,
        json={**wo, "status": "Completed", "technician_id": tech_id},
    )
    assert bad.status_code == 400

    # Valid flow: New -> Scheduled -> In Progress
    r1 = client.put(
        f"/api/work-orders/{wo['id']}", headers=h, json={**wo, "status": "Scheduled"}
    )
    assert r1.status_code == 200
    r2 = client.put(
        f"/api/work-orders/{wo['id']}",
        headers=h,
        json={**r1.json(), "status": "In Progress"},
    )
    assert r2.status_code == 200

    # Completed without technician blocked
    no_tech = client.put(
        f"/api/work-orders/{wo['id']}",
        headers=h,
        json={**r2.json(), "status": "Completed", "technician_id": None},
    )
    assert no_tech.status_code == 400

    # Assign tech and mark Completed -> succeeds and records audit entries
    done = client.put(
        f"/api/work-orders/{wo['id']}",
        headers=h,
        json={**r2.json(), "status": "Completed", "technician_id": tech_id},
    )
    assert done.status_code == 200
    fields = {a["field"] for a in done.json()["audit_log"]}
    assert {"created", "status", "assigned_to"}.issubset(fields)

    # Cancelled allowed from Completed
    cancelled = client.put(
        f"/api/work-orders/{wo['id']}",
        headers=h,
        json={**done.json(), "status": "Cancelled"},
    )
    assert cancelled.status_code == 200


def test_role_scoping_and_access_control(client):
    tech_h = _headers(client, "T. Nguyen")
    disp_h = _headers(client, "Dispatcher")
    orders = client.get("/api/work-orders", headers=tech_h).json()
    assert orders
    assert all(o["assigned_to"] == "T. Nguyen" for o in orders)

    # WO-1004 belongs to D. Ortiz -> 403 for T. Nguyen on GET and PUT
    wo_1004 = client.get("/api/work-orders/WO-1004", headers=disp_h).json()
    assert client.get("/api/work-orders/WO-1004", headers=tech_h).status_code == 403
    assert (
        client.put("/api/work-orders/WO-1004", headers=tech_h, json=wo_1004).status_code
        == 403
    )

    # Technician cannot import CSV
    imp = client.post(
        "/api/work-orders/import",
        headers=tech_h,
        files={"file": ("x.csv", b"id\n", "text/csv")},
    )
    assert imp.status_code == 403

    # Technician does not receive global import report
    tech_summary = client.get("/api/summary", headers=tech_h).json()
    assert tech_summary["last_import"] is None

    # Missing ID -> 404, missing user header -> 401
    assert client.get("/api/work-orders/WO-9999", headers=disp_h).status_code == 404
    assert client.get("/api/work-orders").status_code == 401


def test_filter_and_csv_export(client):
    h = _headers(client, "Dispatcher")
    res = client.get("/api/work-orders/export?town=Buhler&priority=High", headers=h)
    assert res.status_code == 200
    assert "text/csv" in res.headers["content-type"]
    lines = res.text.strip().splitlines()
    assert len(lines) == 2  # header + WO-1001
    assert "WO-1001" in lines[1]

    # Filtered summary matches active filters
    summary = client.get("/api/summary?town=Buhler&priority=High", headers=h).json()
    assert summary["by_status"]["In Progress"] == 1
    assert summary["by_status"]["New"] == 0

    # Column sort_by + sort_dir (priority asc = High -> Medium -> Low)
    sorted_orders = client.get(
        "/api/work-orders?sort_by=priority&sort_dir=asc", headers=h
    ).json()
    priorities = [o["priority"] for o in sorted_orders]
    assert priorities[0] == "High"
    assert priorities[-1] == "Low"


def test_csv_upload_validation_and_size_cap(client):
    h = _headers(client, "Dispatcher")
    csv_body = (
        "id,customer,town,issue,priority,status,assigned_to,created,due\n"
        "WO-2001,=Good Co,Newton,Install,High,New,,2026-11-10,2026-11-15\n"
        "WO-2002,No Prio Co,Newton,Install,,New,,2026-11-10,2026-11-15\n"
        "WO-2003,Bad Tech Co,Newton,Install,Low,New,Dispatcher,2026-11-10,2026-11-15\n"
    )
    res = client.post(
        "/api/work-orders/import",
        headers=h,
        files={"file": ("upload.csv", csv_body.encode("utf-8"), "text/csv")},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["imported"] == 2
    assert {r["id"] for r in body["rejected"]} == {"WO-2003"}
    assert (
        client.get("/api/work-orders/WO-2002", headers=h).json()["priority"] == "Medium"
    )

    # Formula-prefixed cell escaped on CSV export
    exported = client.get("/api/work-orders/export?search=WO-2001", headers=h).text
    assert "'=Good Co" in exported

    # Non-CSV rejected with 400
    non_csv = client.post(
        "/api/work-orders/import",
        headers=h,
        files={"file": ("notes.txt", b"hello", "text/plain")},
    )
    assert non_csv.status_code == 400

    # >1MB rejected with 413
    oversized = b"x" * (main_mod.MAX_CSV_BYTES + 10)
    big = client.post(
        "/api/work-orders/import",
        headers=h,
        files={"file": ("big.csv", oversized, "text/csv")},
    )
    assert big.status_code == 413
