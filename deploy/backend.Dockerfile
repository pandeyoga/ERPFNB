# Backend FastAPI. Dibangun dari root repo: `docker compose build backend` (lihat docs/DEPLOY.md).
# Python sama dengan versi tes & CI
FROM python:3.13-slim-trixie

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# libmagic1: deteksi tipe file upload (python-magic)
RUN apt-get update \
    && apt-get install -y --no-install-recommends libmagic1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /srv/erp/backend
# Lockfile ber-hash (pip-compile dari requirements.txt; audit data P1-19): versi & isi paket persis sama dengan CI,
# paket yang tidak terdaftar/hash berbeda ditolak (--require-hashes).
COPY backend/requirements.lock ./
RUN pip install --require-hashes -r requirements.lock

COPY backend/ ./
# scripts/ dipakai seed_reset.sh dan skrip pemeliharaan (dijalankan dari /srv/erp)
COPY scripts/ /srv/erp/scripts/

# Data yang harus bertahan antar-deploy ada di /data (volume): upload, kunci enkripsi secret, backup dari UI.
# Folder dibuat di image (milik erp) agar volume baru mewarisi pemiliknya.
ENV UPLOAD_DIR=/data/uploads \
    SECRETS_KEY_FILE=/data/secrets/.app_secret \
    BACKUP_DIR=/data/backups
RUN useradd --system --create-home --uid 10001 erp \
    && mkdir -p /data/uploads /data/secrets /data/backups \
    && chown -R erp:erp /data
USER erp

EXPOSE 8001
# start-period panjang: boot pertama sesudah naik versi menyesuaikan data lama dulu (213 dtk di VPS 2 core); begitu menjawab,
# container langsung "healthy" tanpa menunggu masa ini habis.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30m --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8001/api/health', timeout=4).status == 200 else 1)"

# Satu proses dianjurkan (scheduler & task AI berjalan di proses backend). Bila tetap memakai beberapa
# proses/server, job terjadwal tidak dobel (kunci per tick `scheduler_locks`).
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8001"]
