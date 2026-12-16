from datetime import datetime

from sqlalchemy import Column, DateTime, Float, Integer, String

from app.db.database import Base


class Alert(Base):
    """
    Something an operator should look at: a poor-quality call, one-way audio, or the
    capture service going down. dedupe_key keeps the same problem from alerting twice
    (one per call and kind, or one open "capture down" at a time).
    """
    __tablename__ = "alerts"

    id = Column(Integer, primary_key=True, index=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)
    kind = Column(String, nullable=False, index=True)        # poor_quality | one_way_audio | capture_down
    severity = Column(String, nullable=False)                # warning | critical
    title = Column(String, nullable=False)
    detail = Column(String, nullable=True)
    call_id = Column(Integer, nullable=True, index=True)
    mos = Column(Float, nullable=True)
    dedupe_key = Column(String, nullable=False, unique=True, index=True)
    acknowledged_at = Column(DateTime, nullable=True)
    acknowledged_by = Column(String, nullable=True)
    resolved_at = Column(DateTime, nullable=True)            # set when the problem clears (capture back up)
