from datetime import datetime

from sqlalchemy import Column, DateTime, String, Text

from app.db.database import Base


class AppSetting(Base):
    """One setting an admin changed in the app. The key is the same name the .env file would use.
    Secret values (webhook address, mail password) are stored encrypted."""
    __tablename__ = "app_settings"

    key = Column(String, primary_key=True)
    value = Column(Text, nullable=False, default="")
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    updated_by = Column(String, nullable=True)
