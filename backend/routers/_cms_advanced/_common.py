"""Shared constants and helper functions for cms_advanced sub-routers.

Konstanta domain & akses data pindah ke `services/cms/` (P3 / G8); nama lama tetap di-re-export untuk pemanggil lama
(`from routers.cms_advanced import create_version_snapshot`).
"""
from pathlib import Path

from services.cms._common import (  # noqa: F401 — re-export
    CONTENT_COLLECTION_MAP,
    NOW,
    WORKFLOW_STATUSES,
    parse_schedule_dt,
)
from services.cms.versions import create_version_snapshot  # noqa: F401 — re-export

# Upload dirs
from core.config import settings as _settings  # B6: single upload root
UPLOAD_DIR = Path(_settings.upload_dir)
THUMBS_DIR = UPLOAD_DIR / "thumbs"
MEDIUM_DIR = UPLOAD_DIR / "medium"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
THUMBS_DIR.mkdir(parents=True, exist_ok=True)
MEDIUM_DIR.mkdir(parents=True, exist_ok=True)

ALLOWED_TYPES = {"image/jpeg", "image/jpg", "image/png", "image/webp", "image/gif"}
MAX_SIZE_BYTES = 10 * 1024 * 1024


def _serialize_doc(doc):
    """Recursively convert datetime objects to ISO strings."""
    if isinstance(doc, dict):
        return {k: _serialize_doc(v) for k, v in doc.items()}
    if isinstance(doc, list):
        return [_serialize_doc(i) for i in doc]
    if hasattr(doc, "isoformat"):
        return doc.isoformat()
    return doc
