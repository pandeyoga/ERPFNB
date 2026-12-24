"""Satu tempat untuk validasi unggahan publik & penyajian berkas yang aman (P0-1, audit data 2026-12-12).

Temuan: S-05 / R3-03 — lima endpoint unggah "gambar" publik mengambil ekstensi dari nama berkas klien, sehingga `.html`/
`.svg` tersimpan lalu tersaji `text/html` di origin aplikasi (stored XSS). S-01 / R3-05 — lampiran privat tersaji tanpa
login lewat mount statis `/uploads`.

Aturan:
- Tipe berkas ditentukan dari ISI (magic bytes + header terbaca Pillow untuk gambar), bukan nama berkas atau `Content-Type` klien.
  Ekstensi diturunkan dari MIME hasil deteksi. SVG/HTML/apa pun yang bukan raster/PDF ditolak.
- Saat menyajikan: tipe juga dideteksi ulang dari isi. Hanya gambar raster & PDF yang tampil `inline`; selain itu
  diunduh (`Content-Disposition: attachment`, `application/octet-stream` kecuali tipe dokumen yang aman sebagai unduhan).
  Selalu `X-Content-Type-Options: nosniff`; selain PDF diberi CSP `sandbox` (skrip tidak jalan walau dibuka langsung).
"""
from __future__ import annotations

import io
from urllib.parse import quote

from fastapi.responses import Response

from core.exceptions import ValidationError

PUBLIC_IMAGE_MIME: dict[str, str] = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/gif": ".gif"}
PDF_MIME: dict[str, str] = {"application/pdf": ".pdf"}
_EXT_BY_MIME = {**PUBLIC_IMAGE_MIME, **PDF_MIME}
SAFE_PUBLIC_EXT = frozenset(_EXT_BY_MIME.values())
SAFE_PUBLIC_MIME = frozenset(_EXT_BY_MIME)
_INLINE_MIME = SAFE_PUBLIC_MIME
# Tipe dokumen yang boleh tetap diberi Content-Type aslinya saat DIUNDUH (lampiran privat: CSV/Excel/teks/HEIC).
_DOWNLOAD_MIME = frozenset({
    "text/csv", "application/csv", "text/plain", "application/vnd.ms-excel",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "image/heic", "image/heif",
})
_PIL_FORMAT = {"JPEG": "image/jpeg", "PNG": "image/png", "GIF": "image/gif", "WEBP": "image/webp"}
FILE_CSP = "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; sandbox"


def sniff_mime(data: bytes) -> str | None:
    """MIME dari magic bytes untuk tipe yang aman disajikan inline; None bila bukan salah satunya."""
    if not data:
        return None
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"%PDF-"):
        return "application/pdf"
    return None


def _label(allowed) -> str:
    return "/".join(sorted({_EXT_BY_MIME[m].lstrip(".").upper() for m in allowed if m in _EXT_BY_MIME}))


def validate_public_file(data: bytes, *, allowed=PUBLIC_IMAGE_MIME, max_bytes: int | None = None,
                         field: str = "file") -> tuple[str, str]:
    """Validasi berkas untuk penyimpanan PUBLIK (gambar menu/CMS/loyalty, PDF menu). Kembalikan (mime, ext).

    `allowed` = kumpulan MIME yang diterima endpoint (default gambar raster). Tipe & ekstensi berasal dari isi berkas.
    """
    allowed = frozenset(allowed) & SAFE_PUBLIC_MIME
    if not data:
        raise ValidationError("File kosong / tidak terbaca", field=field)
    if max_bytes and len(data) > max_bytes:
        raise ValidationError(f"Ukuran file melebihi batas {max_bytes // 1024 // 1024}MB", field=field)
    mime = sniff_mime(data)
    if mime is None or mime not in allowed:
        raise ValidationError(f"Isi file bukan {_label(allowed)} yang valid (SVG/HTML tidak diterima)", field=field)
    if mime in PUBLIC_IMAGE_MIME:
        try:
            from PIL import Image
        except ImportError:  # pragma: no cover — Pillow ada di requirements; magic bytes tetap berlaku
            Image = None
        if Image is not None:
            try:   # header gambar harus terbaca Pillow (polyglot "magic + HTML" gagal di sini); tanpa decode penuh
                with Image.open(io.BytesIO(data)) as im:
                    fmt = im.format
            except Exception as e:  # noqa: BLE001 — berkas rusak/polyglot
                raise ValidationError("File gambar rusak atau tidak valid", field=field) from e
            if _PIL_FORMAT.get(fmt or "") != mime:
                raise ValidationError("Isi file tidak cocok dengan format gambarnya", field=field)
    return mime, _EXT_BY_MIME[mime]


def assert_safe_public(ext: str, content_type: str) -> None:
    """Pertahanan berlapis untuk `object_storage.store_public`: hanya ekstensi & tipe raster/PDF yang konsisten."""
    ct = (content_type or "").split(";")[0].strip().lower()
    if ext not in SAFE_PUBLIC_EXT or ct not in SAFE_PUBLIC_MIME or _EXT_BY_MIME[ct] != ext:
        raise ValueError(f"Aset publik hanya gambar raster/PDF (ext={ext!r}, content_type={ct!r})")


_THUMB_MAX_PIXELS = 40_000_000     # batas dekode: gambar kecil di disk bisa mengembang sangat besar di memori


def thumbnail(data: bytes, *, max_px: int = 240) -> bytes:
    """Gambar kecil (JPEG, sisi terpanjang `max_px`) untuk daftar. Bukan gambar atau gagal dibaca → isi asli."""
    if sniff_mime(data) not in PUBLIC_IMAGE_MIME:
        return data
    try:
        from PIL import Image, ImageOps
        with Image.open(io.BytesIO(data)) as im:
            im.draft("RGB", (max_px * 2, max_px * 2))          # JPEG besar didekode sudah diperkecil
            if im.width * im.height > _THUMB_MAX_PIXELS:
                return data
            small = ImageOps.exif_transpose(im).convert("RGB")
            small.thumbnail((max_px, max_px))
            buf = io.BytesIO()
            small.save(buf, "JPEG", quality=75)
            return buf.getvalue()
    except Exception:  # noqa: BLE001 — berkas rusak/terlalu besar: tampilkan aslinya
        return data


def safe_file_response(data: bytes, *, content_type: str | None = None, filename: str | None = None,
                       cache_control: str | None = None) -> Response:
    """Response berkas dengan tipe dari isi + header aman (nosniff, attachment untuk non-gambar/PDF, CSP sandbox)."""
    sniffed = sniff_mime(data)
    headers = {"X-Content-Type-Options": "nosniff"}
    if sniffed in _INLINE_MIME:
        media_type, disposition = sniffed, "inline"
    else:
        declared = (content_type or "").split(";")[0].strip().lower()
        media_type, disposition = (declared if declared in _DOWNLOAD_MIME else "application/octet-stream"), "attachment"
    if filename:
        headers["Content-Disposition"] = f"{disposition}; filename*=UTF-8''{quote(filename)}"
    else:
        headers["Content-Disposition"] = disposition
    if media_type != "application/pdf":   # sandbox memblokir penampil PDF peramban; PDF tidak menjalankan skrip origin
        headers["Content-Security-Policy"] = FILE_CSP
    if cache_control:
        headers["Cache-Control"] = cache_control
    return Response(content=data, media_type=media_type, headers=headers)
