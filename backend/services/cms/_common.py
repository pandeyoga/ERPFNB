"""Konstanta & pembantu bersama domain CMS (dulu di `routers/_cms_advanced/_common.py`, tetap di-re-export di sana)."""
from datetime import datetime, timezone

from core.db import get_db
from core.exceptions import ValidationError
from core.clock import now_utc as NOW  # noqa: F401 — re-ekspor untuk modul paket ini (CMS = BSON Date)

# content_type (path API) → koleksi konten CMS yang punya workflow/versi/aksi massal
CONTENT_COLLECTION_MAP = {
    "brand": "public_brands",
    "news": "public_news",
    "outlet": "public_outlets",
    "menu": "public_menu_items",
}

WORKFLOW_STATUSES = ["draft", "pending_review", "approved", "rejected", "published"]

PUBLISHED = "published"
DRAFT = "draft"


def content_collection(content_type: str):
    """Koleksi untuk content_type yang sudah divalidasi pemanggil (`content_type in CONTENT_COLLECTION_MAP`)."""
    return getattr(get_db(), CONTENT_COLLECTION_MAP[content_type])


def parse_schedule_dt(value):
    """publish_at/unpublish_at → datetime UTC (atau None).

    Job publish terjadwal membandingkan dengan datetime; string ISO tidak pernah
    cocok di MongoDB (perbandingan beda tipe), jadi simpan selalu sebagai datetime.
    """
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            raise ValidationError(f"Format tanggal tidak valid: {value!r}")
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
