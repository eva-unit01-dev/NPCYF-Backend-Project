import os
import uuid
import pickle
import time
from io import BytesIO
from typing import Optional
from models import FileMeta


import pandas as pd
from fastapi import FastAPI, UploadFile, File as FastAPIFile, HTTPException, Depends, Query, status
from sqlalchemy.orm import Session
from dotenv import load_dotenv
from fastapi_cache import FastAPICache
from fastapi_cache.backends.inmemory import InMemoryBackend
from minio.error import S3Error

from database import SessionLocal, init_db
import crud, minio_client
from schemas import FileMetaOut, MergeResponse

load_dotenv()


MERGED_TTL = int(os.getenv("MERGED_CACHE_TTL", "600"))
MINIO_BUCKET = os.getenv("MINIO_BUCKET", minio_client.MINIO_BUCKET)

app = FastAPI(title="File Upload & Merge Service")


class FallbackCache:
    def __init__(self):
        self._store = {}

    def set(self, key: str, val: bytes, ttl: int):
        self._store[key] = (time.time() + ttl, val)

    def get(self, key: str) -> Optional[bytes]:
        item = self._store.get(key)
        if not item:
            return None
        exp, val = item
        if time.time() > exp:
            del self._store[key]
            return None
        return val

    def delete(self, key: str):
        if key in self._store:
            del self._store[key]

fallback_cache = FallbackCache()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

@app.on_event("startup")
def startup_event():
    
    init_db()
    
    minio_client.ensure_bucket(MINIO_BUCKET)
    
    try:
        FastAPICache.init(InMemoryBackend(), prefix="fastapi-cache")
    except Exception:
        
        pass


async def cache_set(key: str, value: bytes, ttl: int):
    try:
        backend = FastAPICache.get_backend()
        if hasattr(backend, "set"):
            maybe = backend.set(key, value, expire=ttl)
            if hasattr(maybe, "__await__"):
                await maybe
            return
    except Exception:
        pass
    fallback_cache.set(key, value, ttl)

async def cache_get(key: str) -> Optional[bytes]:
    try:
        backend = FastAPICache.get_backend()
        if hasattr(backend, "get"):
            maybe = backend.get(key)
            if hasattr(maybe, "__await__"):
                return await maybe
            return maybe
    except Exception:
        pass
    return fallback_cache.get(key)

async def cache_delete(key: str):
    try:
        backend = FastAPICache.get_backend()
        if hasattr(backend, "delete"):
            maybe = backend.delete(key)
            if hasattr(maybe, "__await__"):
                await maybe
            return
    except Exception:
        pass
    fallback_cache.delete(key)

def _get_extension(filename: str) -> Optional[str]:
    if "." not in filename:
        return None
    return filename.rsplit(".", 1)[1].lower()

@app.post("/upload-file", response_model=FileMetaOut, status_code=status.HTTP_201_CREATED)
async def upload_file(file: UploadFile = FastAPIFile(...), db: Session = Depends(get_db)):
    filename = file.filename
    ext = _get_extension(filename)
    if ext not in ("csv", "xlsx", "xls"):
        raise HTTPException(status_code=400, detail="Only CSV and Excel files are supported (.csv, .xlsx, .xls)")

    contents = await file.read()
    if not contents:
        raise HTTPException(status_code=400, detail="Empty file")

    
    try:
        data_stream = BytesIO(contents)
        data_stream.seek(0)
        minio_client.minio_client.put_object(
            MINIO_BUCKET,
            filename,
            data_stream,
            len(contents)
        )
    except S3Error as e:
        raise HTTPException(status_code=500, detail=f"Failed to upload to MinIO: {e}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to upload to MinIO: {e}")

    file_format = "csv" if ext == "csv" else "xlsx"
    item = crud.create_file_meta(db, filename, file_format)
    return item

@app.get("/files", response_model=list[FileMetaOut])
def list_files(db: Session = Depends(get_db)):
    files = crud.list_files(db)
    return files

# @app.get("/merge", response_model=MergeResponse)
# async def merge_files(
#     file1_id: int = Query(..., description="ID of first file"),
#     file2_id: int = Query(..., description="ID of second file"),
#     on: str = Query(..., description="Column name to merge on"),
#     db: Session = Depends(get_db)
# ):
#     meta1 = crud.get_file_meta(db, file1_id)
#     meta2 = crud.get_file_meta(db, file2_id)
#     if not meta1 or not meta2:
#         raise HTTPException(status_code=404, detail="One or both file IDs not found")

#     def _download_to_bytes(file_name: str) -> bytes:
#         try:
#             response = minio_client.minio_client.get_object(MINIO_BUCKET, file_name)
#             data = response.read()
#             response.close()
#             response.release_conn()
#             return data
#         except S3Error as e:
#             raise RuntimeError(f"MinIO get_object failed: {e}")

    
#     try:
#         # perform downloads in thread executor to avoid blocking event loop for large files
#         import asyncio
#         loop = asyncio.get_event_loop()
#         bytes1 = await loop.run_in_executor(None, _download_to_bytes, meta1.file_name)
#         bytes2 = await loop.run_in_executor(None, _download_to_bytes, meta2.file_name)
#     except RuntimeError as e:
#         raise HTTPException(status_code=500, detail=str(e))
#     except Exception as e:
#         raise HTTPException(status_code=500, detail=f"Failed to download files: {e}")

    
#     try:
#         bio1 = BytesIO(bytes1); bio1.seek(0)
#         bio2 = BytesIO(bytes2); bio2.seek(0)
#         df1 = pd.read_csv(bio1) if meta1.file_format == "csv" else pd.read_excel(bio1)
#         df2 = pd.read_csv(bio2) if meta2.file_format == "csv" else pd.read_excel(bio2)
#     except Exception as e:
#         raise HTTPException(status_code=400, detail=f"Failed to read files into pandas: {e}")

#     if on not in df1.columns or on not in df2.columns:
#         raise HTTPException(status_code=400, detail=f"Column '{on}' not present in both files")

#     try:
#         merged = pd.merge(df1, df2, on=on, how="inner")
#     except Exception as e:
#         raise HTTPException(status_code=400, detail=f"Failed to merge: {e}")

#     merged_bytes = pickle.dumps(merged)
#     cache_key = str(uuid.uuid4())
#     await cache_set(cache_key, merged_bytes, MERGED_TTL)

#     preview = merged.head(10).to_dict(orient="records")
#     return MergeResponse(cache_key=cache_key, preview=preview)

# @app.get("/merge/")
# async def merge_files(
#     file_id_1: int,
#     file_id_2: int,
#     on_column: str = Query(..., description="Column name to merge on"),
#     join_type: str = Query("inner", description="Join type: inner, left, right, outer"),
#     db: Session = Depends(get_db)
# ):
#     """Merge two uploaded files temporarily and cache the merged result."""
#     try:
#         # Validate join type
#         valid_joins = {"inner", "left", "right", "outer"}
#         if join_type not in valid_joins:
#             raise HTTPException(status_code=400, detail=f"Invalid join type. Choose from {valid_joins}")

#         # Fetch file metadata
#         file1 = db.query(FileMeta).filter(FileMeta.id == file_id_1).first()
#         file2 = db.query(FileMeta).filter(FileMeta.id == file_id_2).first()

#         if not file1 or not file2:
#             raise HTTPException(status_code=404, detail="One or both files not found")

#         # Download files from MinIO
#         file1_path = f"/tmp/{file1.file_name}"
#         file2_path = f"/tmp/{file2.file_name}"
#         minio_client.fget_object(MINIO_BUCKET, file1.file_name, file1_path)
#         minio_client.fget_object(MINIO_BUCKET, file2.file_name, file2_path)

#         # Load into DataFrames
#         if file1.file_format == "csv":
#             df1 = pd.read_csv(file1_path)
#         else:
#             df1 = pd.read_excel(file1_path)

#         if file2.file_format == "csv":
#             df2 = pd.read_csv(file2_path)
#         else:
#             df2 = pd.read_excel(file2_path)

#         # Merge the DataFrames
#         if on_column not in df1.columns or on_column not in df2.columns:
#             raise HTTPException(status_code=400, detail=f"Column '{on_column}' not found in one of the files")

#         merged_df = pd.merge(df1, df2, on=on_column, how=join_type)

#         # Cache result temporarily
#         cache_key = str(uuid.uuid4())
#         await FastAPICache.set(cache_key, merged_df.to_json(), expire=MERGED_CACHE_TTL)

#         # Return preview
#         preview = merged_df.head(10).to_dict(orient="records")

#         return {
#             "message": "Files merged successfully",
#             "join_type": join_type,
#             "cache_key": cache_key,
#             "preview": preview,
#         }

#     except Exception as e:
#         raise HTTPException(status_code=500, detail=str(e))


@app.get("/merge", response_model=MergeResponse)
async def merge_files(
    file1_id: int = Query(..., description="ID of first file"),
    file2_id: int = Query(..., description="ID of second file"),
    on: str = Query(..., description="Column name to merge on"),
    how: str = Query("inner", description="Type of join to perform (inner, left, right, outer)"),
    db: Session = Depends(get_db)
):
    """
    Merge two uploaded files based on a common column and join type.
    """
    
    valid_hows = {"inner", "left", "right", "outer"}
    if how.lower() not in valid_hows:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid join type '{how}'. Must be one of {', '.join(valid_hows)}."
        )

    meta1 = crud.get_file_meta(db, file1_id)
    meta2 = crud.get_file_meta(db, file2_id)
    if not meta1 or not meta2:
        raise HTTPException(status_code=404, detail="One or both file IDs not found")

    def _download_to_bytes(file_name: str) -> bytes:
        try:
            response = minio_client.minio_client.get_object(MINIO_BUCKET, file_name)
            data = response.read()
            response.close()
            response.release_conn()
            return data
        except S3Error as e:
            raise RuntimeError(f"MinIO get_object failed: {e}")

    try:
        import asyncio
        loop = asyncio.get_event_loop()
        bytes1 = await loop.run_in_executor(None, _download_to_bytes, meta1.file_name)
        bytes2 = await loop.run_in_executor(None, _download_to_bytes, meta2.file_name)
    except RuntimeError as e:
        raise HTTPException(status_code=500, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to download files: {e}")

    try:
        bio1 = BytesIO(bytes1); bio1.seek(0)
        bio2 = BytesIO(bytes2); bio2.seek(0)
        df1 = pd.read_csv(bio1) if meta1.file_format == "csv" else pd.read_excel(bio1)
        df2 = pd.read_csv(bio2) if meta2.file_format == "csv" else pd.read_excel(bio2)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to read files into pandas: {e}")

    if on not in df1.columns or on not in df2.columns:
        raise HTTPException(status_code=400, detail=f"Column '{on}' not present in both files")

    try:
        merged = pd.merge(df1, df2, on=on, how=how.lower())
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Failed to merge: {e}")

    merged_bytes = pickle.dumps(merged)
    cache_key = str(uuid.uuid4())
    await cache_set(cache_key, merged_bytes, MERGED_TTL)

    preview = merged.head(10).to_dict(orient="records")
    return MergeResponse(cache_key=cache_key, preview=preview)



@app.post("/save-merged", status_code=status.HTTP_201_CREATED)
async def save_merged(cache_key: str, file_name: str, db: Session = Depends(get_db)):
    data = await cache_get(cache_key)
    if data is None:
        raise HTTPException(status_code=404, detail="Merged dataset not found or expired")

    try:
        merged_df = pickle.loads(data)
        if not isinstance(merged_df, pd.DataFrame):
            raise ValueError("Cached object is not a pandas DataFrame")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to deserialize cached object: {e}")

    ext = _get_extension(file_name)
    if ext not in ("csv", "xlsx", "xls"):
        raise HTTPException(status_code=400, detail="file_name must have .csv or .xlsx extension")

    try:
        bio = BytesIO()
        if ext == "csv":
            merged_df.to_csv(bio, index=False)
        else:
            with pd.ExcelWriter(bio, engine="openpyxl") as writer:
                merged_df.to_excel(writer, index=False, sheet_name="merged")
        out_bytes = bio.getvalue()
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to serialize merged dataframe: {e}")

    try:
        data_stream = BytesIO(out_bytes)
        data_stream.seek(0)
        minio_client.minio_client.put_object(MINIO_BUCKET, file_name, data_stream, len(out_bytes))
    except S3Error as e:
        raise HTTPException(status_code=500, detail=f"Failed to upload merged dataset to MinIO: {e}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to upload merged dataset to MinIO: {e}")

    file_format = "csv" if ext == "csv" else "xlsx"
    new_meta = crud.create_file_meta(db, file_name, file_format)

    await cache_delete(cache_key)

    return {"message": "Merged file saved", "file_id": new_meta.id}
