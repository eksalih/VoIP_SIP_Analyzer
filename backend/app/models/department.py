from datetime import datetime

from sqlalchemy import Column, DateTime, Float, Integer, String, Text

from app.db.database import Base


class Department(Base):
    """A named group of extensions that can have its own alert thresholds (empty threshold = use the general one)."""
    __tablename__ = "departments"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(60), nullable=False, unique=True)
    extensions = Column(Text, nullable=False, default="")          # comma separated
    mos_warn = Column(Float, nullable=True)
    mos_crit = Column(Float, nullable=True)
    one_way_min_seconds = Column(Integer, nullable=True)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    updated_by = Column(String, nullable=True)

    @property
    def extension_list(self) -> list[str]:
        return [e for e in (self.extensions or "").split(",") if e]
