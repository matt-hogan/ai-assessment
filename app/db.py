import os
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Engine, ForeignKey, Integer, String, create_engine, event, select
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    mapped_column,
    relationship,
    sessionmaker,
)

DB_PATH = os.environ.get("DB_PATH", "data/work_orders.db")
SCHEMA_PATH = Path(__file__).parent / "schema.sql"

SEED_USERS = [
    ("Dispatcher", "dispatcher"),
    ("T. Nguyen", "technician"),
    ("D. Ortiz", "technician"),
]


class Base(DeclarativeBase):
    pass


class Technician(Base):
    __tablename__ = "technicians"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String, unique=True, nullable=False)
    role: Mapped[str] = mapped_column(String, nullable=False)
    active: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class WorkOrder(Base):
    __tablename__ = "work_orders"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    customer: Mapped[str] = mapped_column(String, nullable=False)
    town: Mapped[str] = mapped_column(String, nullable=False)
    issue: Mapped[str] = mapped_column(String, nullable=False)
    priority: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String, nullable=False)
    technician_id: Mapped[int | None] = mapped_column(
        ForeignKey("technicians.id"), nullable=True
    )
    created_on: Mapped[str] = mapped_column(String, nullable=False)
    due_on: Mapped[str] = mapped_column(String, nullable=False)
    completed_on: Mapped[str | None] = mapped_column(String, nullable=True)

    technician: Mapped[Technician | None] = relationship()


class AuditEntry(Base):
    __tablename__ = "audit_entries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    work_order_id: Mapped[str] = mapped_column(
        ForeignKey("work_orders.id"), nullable=False
    )
    actor_id: Mapped[int | None] = mapped_column(
        ForeignKey("technicians.id"), nullable=True
    )
    field: Mapped[str] = mapped_column(String, nullable=False)
    old_value: Mapped[str | None] = mapped_column(String, nullable=True)
    new_value: Mapped[str | None] = mapped_column(String, nullable=True)
    changed_at: Mapped[str] = mapped_column(String, nullable=False)

    actor: Mapped[Technician | None] = relationship()
    work_order: Mapped[WorkOrder] = relationship()


class _DBState:
    engine: Engine | None = None
    path: str | None = None
    session_factory: sessionmaker[Session] | None = None


_state = _DBState()


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def get_engine() -> Engine:
    path = DB_PATH
    if _state.engine is None or _state.path != path:
        if _state.engine is not None:
            _state.engine.dispose()
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(
            f"sqlite:///{path}", connect_args={"check_same_thread": False}
        )

        # Disable pysqlite implicit BEGIN so _on_begin can issue BEGIN IMMEDIATE;
        # WAL + busy_timeout lets concurrent writers wait instead of failing.
        @event.listens_for(engine, "connect")
        def _on_connect(dbapi_conn, _record):
            dbapi_conn.isolation_level = None
            dbapi_conn.execute("PRAGMA foreign_keys = ON")
            dbapi_conn.execute("PRAGMA journal_mode = WAL")
            dbapi_conn.execute("PRAGMA busy_timeout = 5000")

        @event.listens_for(engine, "begin")
        def _on_begin(conn):
            stmt = (
                "BEGIN IMMEDIATE"
                if conn.get_execution_options().get("immediate")
                else "BEGIN"
            )
            conn.exec_driver_sql(stmt)

        _state.engine = engine
        _state.path = path
        _state.session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    return _state.engine


@contextmanager
def get_session(*, immediate: bool = False) -> Generator[Session, None, None]:
    get_engine()
    factory = _state.session_factory
    if factory is None:
        raise RuntimeError("Database session factory not initialized")
    session = factory()
    try:
        if immediate:
            session.connection(execution_options={"immediate": True})
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def init_db() -> None:
    """Apply app/schema.sql (tables + partial indexes) and seed default demo users."""
    engine = get_engine()
    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    raw_conn = engine.raw_connection()
    try:
        raw_conn.executescript(schema_sql)
        raw_conn.commit()
    finally:
        raw_conn.close()

    with get_session() as session:
        existing = set(session.scalars(select(Technician.name)))
        for name, role in SEED_USERS:
            if name not in existing:
                session.add(Technician(name=name, role=role, active=1))


def get_or_create_technician(session: Session, name: str) -> int | None:
    """Return technician ID by name (creating if new), or None for non-tech roles."""
    tech = session.scalar(select(Technician).where(Technician.name == name))
    if tech:
        if tech.role != "technician":
            return None
        return tech.id
    tech = Technician(name=name, role="technician", active=1)
    session.add(tech)
    session.flush()
    return tech.id
