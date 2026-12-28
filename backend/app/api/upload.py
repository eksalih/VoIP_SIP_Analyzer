import logging
import os
import tempfile
from fastapi import APIRouter, UploadFile, File, Form, Depends
from fastapi import HTTPException
from typing import Optional

from app.db.database import get_db
from app.services.pcap_service import process_pcap, process_pcap_batch
from app.schemas.schemas import UploadResponseSchema, BatchUploadResponseSchema
from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

router = APIRouter()

ALLOWED_EXTENSIONS = {".pcap", ".pcapng", ".cap"}
MAX_FILE_SIZE = 200 * 1024 * 1024  # 200MB per file
MAX_BATCH_FILES = 25
MAX_BATCH_BYTES = 1024 * 1024 * 1024  # 1GB across one batch
_CHUNK = 1024 * 1024


async def save_limited(file: UploadFile, tmp, limit: int, label: str) -> int:
    """Copy an upload to a temp file in chunks and stop as soon as it passes the limit,
    so a huge upload never has to fit in memory."""
    size = 0
    while chunk := await file.read(_CHUNK):
        size += len(chunk)
        if size > limit:
            raise HTTPException(status_code=413, detail=f"File too large (max {limit // (1024 * 1024)}MB): {label}")
        tmp.write(chunk)
    tmp.flush()
    return size


def _validate_extension(filename: str) -> str:
    ext = os.path.splitext(filename)[1].lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type: {ext} ({filename}). Allowed: {', '.join(ALLOWED_EXTENSIONS)}",
        )
    return ext


@router.post("", response_model=UploadResponseSchema)
async def upload_pcap(
    file: UploadFile = File(...),
    expected_status: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db),
):
    """Upload a single PCAP/PCAPNG file for analysis."""
    filename = file.filename or "capture.pcap"
    ext = _validate_extension(filename)

    with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
        tmp_path = tmp.name
        try:
            size = await save_limited(file, tmp, MAX_FILE_SIZE, filename)
        except BaseException:          # too large, client gone, disk full: never leave the temp file behind
            tmp.close()
            os.unlink(tmp_path)
            raise

    try:
        result = await process_pcap(
            file_path=tmp_path,
            filename=filename,
            db=db,
            expected_status=expected_status,
            file_size_bytes=size,
        )
        return result
    except Exception:
        logger.exception("Failed to process uploaded capture %s", filename)
        raise HTTPException(status_code=500, detail="The capture file could not be processed. See the server log for details.")
    finally:
        try:
            os.unlink(tmp_path)
        except Exception:
            pass


@router.post("/batch", response_model=BatchUploadResponseSchema)
async def upload_pcap_batch(
    files: list[UploadFile] = File(...),
    expected_status: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_db),
):
    """
    Upload multiple PCAP/PCAPNG files in one request.
    Each file becomes its own capture file entry; one bad file does not
    block the rest of the batch from processing.
    """
    if len(files) > MAX_BATCH_FILES:
        raise HTTPException(
            status_code=400,
            detail=f"Too many files in one batch (max {MAX_BATCH_FILES}).",
        )

    # Validate extensions up front so we fail fast before writing any temp files
    for f in files:
        _validate_extension(f.filename or "capture.pcap")

    tmp_entries: list[tuple[str, str, int]] = []
    total = 0
    try:
        for f in files:
            filename = f.filename or "capture.pcap"
            ext = os.path.splitext(filename)[1].lower()
            with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
                tmp_entries.append((tmp.name, filename, 0))          # listed first so cleanup also covers a failed copy
                size = await save_limited(f, tmp, MAX_FILE_SIZE, filename)
            total += size
            if total > MAX_BATCH_BYTES:
                raise HTTPException(status_code=413, detail="The files together are too large (max 1GB per upload).")
            tmp_entries[-1] = (tmp_entries[-1][0], filename, size)

        result = await process_pcap_batch(
            files=tmp_entries,
            db=db,
            expected_status=expected_status,
        )
        return result
    finally:
        for tmp_path, _, _ in tmp_entries:
            try:
                os.unlink(tmp_path)
            except Exception:
                pass
