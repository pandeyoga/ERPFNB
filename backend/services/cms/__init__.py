"""Domain CMS website publik — pemilik data koleksi `web/cms` (registri `core/collections.py`).

P3 / G8 (audit data 2026-12-12, De3): router CMS & konten publik (`routers/_admin_cms/`, `routers/_cms_advanced/`,
`routers/public_content.py`, `routers/seo.py`, `routers/public_menu.py`) tidak lagi mengakses MongoDB langsung —
router hanya validasi, izin, memanggil fungsi di sini, dan membentuk respons. G6: job terbit/tarik terjadwal memanggil
`schedule.publish_due` (pemilik koleksi), bukan menulis status sendiri.

Modul:
- `_common`    — peta content_type → koleksi, status, `parse_schedule_dt`.
- `content`    — brand/outlet/news/menu CMS (admin: daftar, buat, ubah, hapus, clone) + operasi per content_type
                 (cari item, aksi massal, pulihkan versi, antrean review, judul untuk analitik).
- `versions`   — snapshot versi (`content_versions`) & riwayat workflow (`cms_workflow_history`).
- `pages`      — Page Builder (`custom_pages`), admin & publik.
- `media`      — Media Library (`media_library`).
- `analytics`  — tayangan halaman (`content_analytics_daily`).
- `instagram`  — postingan Instagram per brand (`brand_instagram_posts`).
- `public`     — bacaan publik brand/outlet/news/menu: HANYA konten terbit & dalam jadwal tayang.
- `public_menu`— E-Menu publik per brand (bacaan `brand_menu_*`; koleksi milik `routers/admin_menu.py`).
- `seo`        — override SEO per path (`seo_settings`).
- `schedule`   — terbit/tarik terjadwal (`publish_at`/`unpublish_at`), dipanggil job `cms_schedule_publish`.
"""
