from datetime import datetime

from sqlalchemy import Column, DateTime, String

from app.db.database import Base


class FollowupDone(Base):
    """A missed call somebody has dealt with. Keyed by the SIP Call-ID, which survives database id reuse."""
    __tablename__ = "followups_done"

    call_id = Column(String(255), primary_key=True)
    done_by = Column(String, nullable=True)
    done_at = Column(DateTime, default=datetime.utcnow)
