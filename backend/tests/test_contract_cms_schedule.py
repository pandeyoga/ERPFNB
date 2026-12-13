"""Tes kontrak: publish terjadwal CMS (offline, mongomock).

Produsen asli (endpoint Page Builder, payload JSON dengan tanggal string ISO seperti
dari frontend) → job `cms_schedule_publish` → konsumen (endpoint publik /pages).
Dulu job memperbarui koleksi hantu `public_pages` dan tanggal disimpan sebagai
string, sehingga halaman terjadwal tidak pernah terbit.
"""
import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from mongomock_motor import AsyncMongoMockClient

from core import db as core_db


@pytest.fixture()
def mdb(monkeypatch):
    db = AsyncMongoMockClient()["t_cms_schedule"]
    monkeypatch.setattr(core_db, "_db", db)
    return db


def _iso(dt):
    return dt.isoformat().replace("+00:00", "Z")


def test_scheduled_custom_page_gets_published(mdb):
    from models.cms_in import CmsPageIn   # P3 / G9: body route = model (dulu dict)
    from routers._cms_advanced.pages import create_page, update_page
    from routers.public_content import get_public_pages
    from services._scheduler.jobs import job_cms_schedule_publish

    user = {"email": "cms@test"}
    past = datetime.now(timezone.utc) - timedelta(minutes=5)
    future = datetime.now(timezone.utc) + timedelta(days=1)

    async def run():
        due = await create_page(payload=CmsPageIn(title="Promo", slug="promo", status="draft",
                                                  publish_at=_iso(past)), user=user)
        later = await create_page(payload=CmsPageIn(title="Nanti", slug="nanti", status="draft",
                                                    publish_at=_iso(future)), user=user)
        # tanggal tersimpan sebagai datetime, bukan string
        stored = await mdb.custom_pages.find_one({"slug": "promo"})
        assert isinstance(stored["publish_at"], datetime)

        out = await job_cms_schedule_publish()
        assert out["custom_pages"]["published"] == 1

        public = await get_public_pages()
        return due, later, public, update_page

    due, later, public, update_page = asyncio.run(run())
    slugs = [p["slug"] for p in public["data"]]
    assert "promo" in slugs and "nanti" not in slugs


def test_update_page_rejects_bad_schedule_date(mdb):
    from core.exceptions import ValidationError
    from models.cms_in import CmsPageIn
    from routers._cms_advanced.pages import create_page, update_page

    async def run():
        res = await create_page(payload=CmsPageIn(title="A", slug="a"), user={"email": "x"})
        pid = res["data"]["id"]
        with pytest.raises(ValidationError):
            await update_page(page_id=pid, payload=CmsPageIn(publish_at="besok pagi"), user={"email": "x"})
        await update_page(page_id=pid, payload=CmsPageIn(unpublish_at="2026-12-01T10:00:00"), user={"email": "x"})
        doc = await mdb.custom_pages.find_one({"id": pid})
        assert doc["unpublish_at"].tzinfo is not None or isinstance(doc["unpublish_at"], datetime)

    asyncio.run(run())
