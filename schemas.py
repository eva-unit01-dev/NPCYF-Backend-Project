from pydantic import BaseModel
from typing import List

class FileMetaOut(BaseModel):
    id: int
    file_name: str
    file_format: str

    class Config:
        orm_mode = True

class MergeResponse(BaseModel):
    cache_key: str
    preview: List[dict]
