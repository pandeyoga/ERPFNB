# Frontend React (build statis) + Caddy. Dibangun dari root repo: `docker compose build web`.
# Node 22 (Node 20 sudah EOL Apr 2026; sama dengan CI)
FROM node:22-alpine AS build
WORKDIR /src
# yarn.lock wajib & tidak boleh berubah saat build (--frozen-lockfile; audit data P1-19): build reproduktif
COPY frontend/package.json frontend/yarn.lock ./
RUN yarn install --frozen-lockfile --non-interactive --network-timeout 600000
COPY frontend/ ./
# Kosong = same-origin: browser memanggil /api di domain yang sama, Caddy meneruskannya ke backend.
# (Backend menolak simpan data dari origin lain — CSRF_ORIGIN_MISMATCH.)
ENV REACT_APP_BACKEND_URL="" \
    GENERATE_SOURCEMAP=false \
    NODE_OPTIONS=--max-old-space-size=4096
RUN yarn build

FROM caddy:2.8-alpine
COPY deploy/Caddyfile /etc/caddy/Caddyfile
COPY --from=build /src/build /srv/www
