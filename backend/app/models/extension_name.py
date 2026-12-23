from datetime import datetime

from sqlalchemy import Column, DateTime, String

from app.db.database import Base


class ExtensionName(Base):
    """A friendly name for a phone extension ("1001" -> "Reception"), set by an admin."""
    __tablename__ = "extension_names"

    extension = Column(String(32), primary_key=True)
    name = Column(String(100), nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    updated_by = Column(String, nullable=True)
