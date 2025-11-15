from sqlalchemy.orm import Session
import models

def create_file_meta(db: Session, file_name: str, file_format: str):
    obj = models.FileMeta(file_name=file_name, file_format=file_format)
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return obj

def list_files(db: Session):
    return db.query(models.FileMeta).order_by(models.FileMeta.id.desc()).all()

def get_file_meta(db: Session, file_id: int):
    return db.query(models.FileMeta).filter(models.FileMeta.id == file_id).first()
