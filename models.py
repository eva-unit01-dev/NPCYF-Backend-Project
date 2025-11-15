from sqlalchemy import Column, Integer, String, DateTime, func
from database import Base

class FileMeta(Base):
    __tablename__ = "file_meta"

    id = Column(Integer, primary_key=True, index=True)
    file_name = Column(String, nullable=False)
    file_format = Column(String, nullable=False)
    uploaded_at = Column(DateTime(timezone=True), server_default=func.now())
