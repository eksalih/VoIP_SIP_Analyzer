from datetime import datetime

from sqlalchemy import BigInteger, Column, DateTime, Integer, String

from app.db.database import Base


class MetricSample(Base):
    """A measurement taken now and then (free disk space), kept for a while so a trend can be worked out."""
    __tablename__ = "metric_samples"

    id = Column(Integer, primary_key=True)
    ts = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    name = Column(String(40), nullable=False, index=True)        # e.g. disk:data
    free = Column(BigInteger, nullable=False)
    total = Column(BigInteger, nullable=False)
