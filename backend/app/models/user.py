from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text

from app.db.database import Base

ROLES = ("admin", "supervisor", "user")


class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String, unique=True, nullable=False, index=True)
    display_name = Column(String, nullable=True)
    password_hash = Column(String, nullable=False)
    role = Column(String, nullable=False, default="user", server_default="user")
    # Comma-separated extensions a normal user may see (admin/supervisor see everything)
    extensions = Column(Text, nullable=True)
    is_active = Column(Boolean, nullable=False, default=True, server_default="1")
    # Supervisors only: comma-separated department ids they are limited to (empty = every department)
    department_ids = Column(Text, nullable=True)
    # Supervisors only: may listen to live calls (admins always may)
    can_listen = Column(Boolean, nullable=False, default=False, server_default="0")
    created_at = Column(DateTime, default=datetime.utcnow)
    last_login = Column(DateTime, nullable=True)

    @property
    def extension_list(self) -> list[str]:
        return [e.strip() for e in (self.extensions or "").split(",") if e.strip()]

    @property
    def department_id_list(self) -> list[int]:
        return [int(x) for x in (self.department_ids or "").split(",") if x.strip().isdigit()]

    @property
    def is_dept_scoped(self) -> bool:
        """A supervisor limited to some departments."""
        return self.role == "supervisor" and bool(self.department_id_list)

    @property
    def visible_extensions(self) -> list[str]:
        """Extensions whose calls this person may see when they cannot see everything.
        A department supervisor's come from their departments (filled in by attach_scope; empty until then, so it fails closed)."""
        if self.is_dept_scoped:
            return list(getattr(self, "dept_extensions", None) or [])
        return self.extension_list
