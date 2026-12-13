"""Allowlist field respons PUBLIK (tanpa login) konten CMS & E-Menu.

Dulu bacaan publik memakai projection `{"_id": 0}` → seluruh dokumen tersaji, termasuk field alur kerja internal yang
ditulis admin: `submitted_by`/`reviewed_by`/`published_by` (email admin), `review_comment`, `created_by`/`updated_by`
(email/id pengguna), `workflow_status`, `erp_outlet_id` (tautan outlet ERP). Sekarang setiap bacaan publik memakai
`projection(<koleksi>)`: HANYA field di bawah ini yang keluar; field lain (termasuk field baru) tersembunyi sampai
sengaja ditambahkan di sini. Admin CMS (`/api/admin/cms/...`) tetap membaca dokumen utuh.

Daftar disusun dari model tulis admin (`models/public_content.py`, `models/menu.py`, `models.cms_in.CmsPageIn`),
dokumen seed (`seed/seed_public_content.py`, `seed/seed_cms_content.py`, `seed/seed_emenu.py`) dan field yang dibaca
halaman publik (`frontend/src/pages/public/*`). Tes `tests/test_p3_cms_public_content.py` memastikan setiap field model
tulis admin ada di allowlist ATAU di `INTERNAL_FIELDS`.
"""

_STAMPS = ("created_at", "updated_at")
_SCHEDULE = ("publish_at", "unpublish_at")
_SEO = ("seo_title", "seo_description", "seo_og_image", "seo_slug")

PUBLIC_FIELDS: dict[str, tuple[str, ...]] = {
    "public_brands": (
        "id", "code", "name", "tagline", "short_desc", "story", "color", "accent_color", "tags", "hero_image",
        "card_image", "signature_dishes", "established", "status", "active",
        "instagram", "instagram_username", "website", "whatsapp", "awards", "atmosphere", "price_range",
        "seating_capacity", "dress_code", "reservation_required",
        *_SEO, *_SCHEDULE, *_STAMPS,
    ),
    "public_outlets": (
        "id", "brand_id", "brand_name", "brand_code", "code", "name", "address", "area", "phone", "email",
        "whatsapp", "hours_weekday", "hours_weekend", "features", "map_url", "maps_url", "ig_tag", "lat", "lng",
        "image", "status", "active",
        *_SCHEDULE, *_STAMPS,
    ),
    "public_news": (
        "id", "title", "excerpt", "content", "date", "category", "brand_id", "image", "status",
        *_SEO, *_SCHEDULE, *_STAMPS,
    ),
    "public_menu_items": (
        "id", "brand_id", "brand_name", "code", "category", "name", "description", "price", "image", "tags",
        "available", "status",
        *_SCHEDULE, *_STAMPS,
    ),
    "custom_pages": (
        "id", "title", "slug", "description", "status", "blocks", "seo_title", "seo_description", "seo_og_image",
        *_SCHEDULE, *_STAMPS,
    ),
    "brand_menu_items": (
        "id", "brand_id", "name", "description", "price", "category", "dietary_tags", "image_url", "is_featured",
        "is_available", "sort_order", *_STAMPS,
    ),
    "brand_menu_categories": ("id", "brand_id", "name", "description", "sort_order", *_STAMPS),
    "brand_menu_pdfs": ("id", "brand_id", "pdf_url", "filename", "version", "is_active", "created_at"),
}

# Field internal yang TIDAK boleh tampil publik (dokumentasi + dipakai tes; allowlist di atas yang menegakkan).
INTERNAL_FIELDS = frozenset({
    "workflow_status", "submitted_by", "submitted_at", "reviewed_by", "reviewed_at", "review_comment",
    "published_by", "created_by", "updated_by", "uploaded_by", "deleted_at", "erp_outlet_id",
})


def projection(collection: str, *, exclude: tuple[str, ...] = ()) -> dict:
    """Projection Mongo inklusif untuk respons publik `collection` (tanpa `_id`), minus `exclude`."""
    return {"_id": 0, **{f: 1 for f in PUBLIC_FIELDS[collection] if f not in exclude}}
