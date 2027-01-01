from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text

from app.db.database import Base


class ApiToken(Base):
    """A read-only key for other systems. Only a hash of the key is stored; the key itself is shown once."""
    __tablename__ = "api_tokens"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(60), nullable=False)
    token_hash = Column(String(64), nullable=False, unique=True)
    prefix = Column(String(12), nullable=False)                      # first characters, so people can tell keys apart
    department_ids = Column(Text, nullable=True)                     # limit the key to these departments (empty = all calls)
    allow_recordings = Column(Boolean, nullable=False, default=False, server_default="0")
    expires_at = Column(DateTime, nullable=True)
    created_by = Column(String, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
    last_used_at = Column(DateTime, nullable=True)
