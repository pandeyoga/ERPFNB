"""Versi konten (`content_versions`) & riwayat workflow review (`cms_workflow_history`) — pemilik kedua koleksi."""
import uuid
from typing import Optional

from core.db import get_db
from services.cms._common import NOW


async def create_version_snapshot(content_type, item_id, data, saved_by):
    """Create a version snapshot of a CMS item before it is updated."""
    db = get_db()
    last = await db.content_versions.find_one(
        {"content_type": content_type, "item_id": item_id},
        sort=[("version_num", -1)],
    )
    version_num = (last["version_num"] + 1) if last else 1
    snapshot = {
        "id": str(uuid.uuid4()),
        "content_type": content_type,
        "item_id": item_id,
        "version_num": version_num,
        "data": data,
        "saved_at": NOW(),
        "saved_by": saved_by,
        "change_summary": f"v{version_num} saved by {saved_by}",
    }
    await db.content_versions.insert_one(snapshot)
    return version_num


async def list_versions(content_type: str, item_id: str, limit: int) -> list[dict]:
    """Riwayat versi terbaru dulu, tanpa isi snapshot (`data`)."""
    return await get_db().content_versions.find(
        {"content_type": content_type, "item_id": item_id},
        {"_id": 0, "data": 0},
        sort=[("version_num", -1)],
        limit=limit,
    ).to_list(length=limit)


async def get_version(content_type: str, item_id: str, version_num: int) -> Optional[dict]:
    """Satu versi lengkap (dengan `data`), tanpa `_id`; None bila tidak ada."""
    return await get_db().content_versions.find_one(
        {"content_type": content_type, "item_id": item_id, "version_num": version_num},
        {"_id": 0},
    )


async def append_workflow_history(content_type, item_id, from_status, to_status, actor, comment=""):
    """Append an entry to cms_workflow_history."""
    await get_db().cms_workflow_history.insert_one({
        "id": str(uuid.uuid4()),
        "content_type": content_type,
        "item_id": item_id,
        "from_status": from_status,
        "to_status": to_status,
        "actor": actor,
        "comment": comment,
        "created_at": NOW(),
    })


async def list_workflow_history(content_type: str, item_id: str) -> list[dict]:
    """50 entri riwayat review terbaru satu item."""
    return await get_db().cms_workflow_history.find(
        {"content_type": content_type, "item_id": item_id},
        {"_id": 0},
        sort=[("created_at", -1)],
    ).to_list(length=50)
