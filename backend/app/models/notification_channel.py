from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text, text

from app.db.database import Base


class NotificationChannel(Base):
    """
    One way of telling people about alerts and the scheduled summary: an email account, a Slack
    or Teams channel, or a generic webhook. An admin can add as many as needed. Secret parts of
    the configuration (webhook address, mail password) are stored encrypted.
    """
    __tablename__ = "notification_channels"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False, unique=True)
    type = Column(String, nullable=False)                      # email | slack | teams | webhook
    enabled = Column(Boolean, nullable=False, default=True, server_default=text("1"))
    for_alerts = Column(Boolean, nullable=False, default=True, server_default=text("1"))
    for_summary = Column(Boolean, nullable=False, default=True, server_default=text("1"))
    min_severity = Column(String, nullable=False, default="warning", server_default="warning")
    config = Column(Text, nullable=False, default="{}")        # JSON; secret fields hold "enc:..." text
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    updated_by = Column(String, nullable=True)
