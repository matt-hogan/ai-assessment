CREATE TABLE IF NOT EXISTS technicians (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL,
    role TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS work_orders (
    id TEXT PRIMARY KEY,
    customer TEXT NOT NULL,
    town TEXT NOT NULL,
    issue TEXT NOT NULL,
    priority TEXT NOT NULL,
    status TEXT NOT NULL,
    technician_id INTEGER REFERENCES technicians(id),
    created_on TEXT NOT NULL,
    due_on TEXT NOT NULL,
    completed_on TEXT
);

CREATE TABLE IF NOT EXISTS audit_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    work_order_id TEXT NOT NULL REFERENCES work_orders(id),
    actor_id INTEGER REFERENCES technicians(id),
    field TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT,
    changed_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_work_orders_open_due
    ON work_orders (due_on, technician_id)
    WHERE status NOT IN ('Completed', 'Cancelled');

CREATE INDEX IF NOT EXISTS idx_audit_order
    ON audit_entries (work_order_id, changed_at DESC);
