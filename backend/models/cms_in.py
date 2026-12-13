"""Model body route tulis CMS lanjutan (P3 / G9, audit data 2026-12-12 L-39 / R1-16: body `dict` mentah).

Dulu `routers/_cms_advanced/` menerima `payload: dict` untuk aksi massal, metadata media, Page Builder, dan keputusan
review. Akibatnya nilai objek (operator `{"$ne": null}`) di `ids`/`slug` ikut ke filter Mongo (aksi massal bisa mengenai
SEMUA item), dan tipe sembarang tersimpan. Aturan model di sini:
- Field tak dikenal DIABAIKAN (`extra="ignore"`): Page Builder mengirim ulang seluruh dokumen halaman (id, created_at,
  seo_slug, ...) saat toggle status — perilaku lama juga hanya mengambil field daftar-putih.
- Teks/id ketat (`StrictStr`, panjang dibatasi): objek/array di field teks → 422.
- Pesan galat bisnis lama tetap dari service (mis. "title and slug required", "action and ids required",
  "Format tanggal tidak valid") — karena itu field wajib/enum dicek di service, bukan di sini.
- Router meneruskan `model_dump(exclude_unset=True)`: hanya field yang dikirim klien (default lama `payload.get(k, d)`
  tetap berlaku; null eksplisit tetap null seperti dulu).

Pemanggil yang dicek: `frontend/src/portals/admin/cms/PageBuilderAdmin/index.jsx` (POST/PUT pages, toggle status),
`CMSNews.jsx`/`CMSOutlets.jsx`/`CMSBrands.jsx` (bulk-action `{action, ids}`), `CMSPendingReviews.jsx` (approve/reject
`{comment}`), MediaLibrary (tidak memakai PUT media — hanya Asisten AI lewat katalog). `services/ai/agent/body_hints.py`
dan `services/wa_bot/` tidak memanggil route ini.
"""
from __future__ import annotations

import json
from typing import Annotated, Any, Optional

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictStr

_ID = Annotated[StrictStr, Field(max_length=100)]


class _CmsIn(BaseModel):
    model_config = ConfigDict(extra="ignore")


class CmsBulkActionIn(_CmsIn):
    """POST /api/admin/cms/{content_type}/bulk-action. `action` ∈ publish|unpublish|delete (dicek service)."""
    action: Optional[StrictStr] = Field(None, max_length=20)
    ids: list[_ID] = Field(default_factory=list, max_length=1000)


class CmsReviewDecisionIn(_CmsIn):
    """POST .../approve | .../reject — komentar peninjau (opsional; tanpa field → "Approved"/"Rejected")."""
    comment: Optional[StrictStr] = Field(None, max_length=2000)


class CmsMediaUpdateIn(_CmsIn):
    """PUT /api/admin/cms/media/{id} — hanya metadata yang boleh diubah (URL/berkas tidak)."""
    title: Optional[StrictStr] = Field(None, max_length=300)
    alt_text: Optional[StrictStr] = Field(None, max_length=500)
    tags: Optional[list[Annotated[StrictStr, Field(max_length=60)]]] = Field(None, max_length=50)


# ── Page Builder ─────────────────────────────────────────────────────────────────────────────────────────────────
BLOCK_MAX_KEYS = 60
BLOCK_MAX_DEPTH = 5            # objek/array bersarang (blok → images[] → {url, caption} = 3)
BLOCK_MAX_BYTES = 500_000      # rich_text HTML panjang tetap muat; gambar lewat URL (ImageUpload), bukan base64
PAGE_MAX_BLOCKS = 200


def _check_keys(v: Any, depth: int) -> None:
    if isinstance(v, (dict, list)) and depth > BLOCK_MAX_DEPTH:
        raise ValueError(f"Blok terlalu dalam (maks. {BLOCK_MAX_DEPTH} tingkat objek/array)")
    if isinstance(v, dict):
        for k, x in v.items():
            if not isinstance(k, str) or not k or k.startswith("$") or "." in k or len(k) > 60:
                raise ValueError(f"Nama properti blok tidak valid: {k!r}")
            _check_keys(x, depth + 1)
    elif isinstance(v, list):
        for x in v:
            _check_keys(x, depth + 1)


def _bounded_block(block: dict) -> dict:
    """Satu blok Page Builder = dict terbatas (lihat `CmsPageIn`)."""
    btype = block.get("type")
    if not isinstance(btype, str) or not btype.strip() or len(btype) > 40:
        raise ValueError("Setiap blok wajib punya `type` (teks, maks. 40 karakter)")
    if len(block) > BLOCK_MAX_KEYS:
        raise ValueError(f"Blok punya terlalu banyak properti (maks. {BLOCK_MAX_KEYS})")
    _check_keys(block, 1)
    if len(json.dumps(block, default=str)) > BLOCK_MAX_BYTES:
        raise ValueError(f"Blok terlalu besar (maks. {BLOCK_MAX_BYTES // 1000} KB)")
    return block


PageBlock = Annotated[dict[str, Any], AfterValidator(_bounded_block)]


class CmsPageIn(_CmsIn):
    """POST/PUT /api/admin/cms/pages[/{id}] — halaman Page Builder.

    Field halaman eksplisit; satu-satunya bagian bebas bentuk adalah `blocks`: isi blok berbeda per jenis
    (hero: title/subtitle/cta_*/bg_image/overlay_opacity, rich_text: content, gallery: images[], menu_showcase: items[],
    cta_banner: btn_*/bg_color, divider: style — lihat `PageBuilderAdmin/constants.js` `makeBlock`) dan renderer publik
    (`pages/public/PublicPage.jsx`) mengabaikan jenis yang tidak dikenal. Karena itu blok disimpan apa adanya sebagai
    dict TERBATAS: wajib `type`, maks. 200 blok (`PAGE_MAX_BLOCKS`), 60 properti, 5 tingkat objek/array, 500 KB JSON per blok,
    nama properti tanpa `$`/`.` (tidak bisa menjadi operator/path Mongo).
    HTML rich_text disanitasi di klien publik (DOMPurify, SEC-004).

    `title`/`slug` wajib saat membuat (dicek service: "title and slug required"); `publish_at`/`unpublish_at` teks ISO
    (atau null/"") diurai service (`parse_schedule_dt`, galat "Format tanggal tidak valid").
    """
    title: Optional[StrictStr] = Field(None, max_length=300)
    slug: Optional[StrictStr] = Field(None, max_length=200)
    description: Optional[StrictStr] = Field(None, max_length=2000)
    status: Optional[StrictStr] = Field(None, max_length=40)
    blocks: Optional[list[PageBlock]] = Field(None, max_length=PAGE_MAX_BLOCKS)
    seo_title: Optional[StrictStr] = Field(None, max_length=300)
    seo_description: Optional[StrictStr] = Field(None, max_length=1000)
    seo_og_image: Optional[StrictStr] = Field(None, max_length=1000)
    publish_at: Optional[StrictStr] = Field(None, max_length=40)
    unpublish_at: Optional[StrictStr] = Field(None, max_length=40)
