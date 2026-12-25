"""KP-23 (S-20; audit data 2026-12-12): ledger persetujuan & hapus data subjek — UU 27/2022 Pelindungan Data Pribadi.

Sumber resmi: UU 27/2022 (JDIH Kemenkeu, `consent_service.UU_PDP_URL`) — Pasal 20 ayat (2) huruf a (persetujuan sah
sebagai dasar pemrosesan), Pasal 22 (persetujuan tertulis/terekam, dapat dibedakan jelas), Pasal 24 (pengendali wajib
menunjukkan bukti persetujuan), Pasal 9 & 40 (penarikan persetujuan → pemrosesan dihentikan), Pasal 8 & 43
(penghapusan atas permintaan) dan Pasal 16 ayat (2) huruf g (kecuali ditentukan lain oleh peraturan perundang-undangan
— dokumen uang/pajak 10 tahun, UU 28/2007 KUP Pasal 28 ayat (11)).

Dulu: tidak ada catatan persetujuan; WA/email promosi tidak punya gerbang; kasir & web membuat member tanpa persetujuan;
tidak ada cara menghapus PII pelanggan/pelamar tanpa merusak dokumen uang.

Tes kontrak — data dibuat lewat produsen asli (`/api/loyalty/register`, kasir `/api/outlet/loyalty/cashier/add-points`,
`create_reservation` dengan DP berjurnal, `create_application`, `consent_service.record`), konsumen = gerbang kirim
(`whatsapp_service.send_message`, `email_service.send_email`), buku besar, reservasi, audit log. Tanpa jaringan
(mongomock; penyedia WA/email dipalsukan sebelum panggilan jaringan).
"""
import json
import uuid
from datetime import date, timedelta

import pytest

from core import db as core_db
from tests.inprocess_api import client, fresh_db, make_user, run

PHONE = "0812 3456 7890"            # nomor fiktif; format lain di bawah = orang yang sama (phone_key)
PHONE_INTL = "+6281234567890"
PHONE_DIGITS = "81234567890"
FUTURE = (date.today() + timedelta(days=30)).isoformat()
REG_PW = f"Uji-{uuid.uuid4().hex}"   # acak per run, bukan password demo


@pytest.fixture()
def db(monkeypatch):
    mdb = fresh_db(monkeypatch, "p1_consent")
    from core.rate_limiter import limiter
    from services import gl_mapping
    monkeypatch.setitem(limiter.buckets, "public_form", (10_000, 60))   # anti-spam bukan yang diuji di sini
    gl_mapping.invalidate_cache()
    return mdb


@pytest.fixture()
def wa(monkeypatch):
    """Penyedia WA palsu: mencatat nomor tujuan. Gerbang persetujuan harus memutus SEBELUM penyedia dipanggil."""
    from services import whatsapp_service
    calls: list[str] = []

    async def fake_setting(key, default=None):
        return "fonnte" if key == "WHATSAPP_PROVIDER" else default

    async def fake_send(to, text, media_url=None):
        calls.append(to)
        return {"sent": True, "status": "sent", "provider": "fonnte", "to": to}

    monkeypatch.setattr(whatsapp_service, "get_setting", fake_setting)
    monkeypatch.setattr(whatsapp_service, "_send_fonnte", fake_send)
    return calls


def _err(resp) -> str:
    return ((resp.json().get("errors") or [{}])[0]).get("code") or ""


def _register_body(**consent) -> dict:
    return {"email": "budi.contoh@contoh.com", "full_name": "Budi Contoh", "phone": PHONE, "password": REG_PW,
            **consent}


async def _ledger(db) -> list:
    return await db.consent_ledger.find({}, {"_id": 0}).sort("seq", 1).to_list(None)


# ───────────────────────────────────────────────────────────── registri

def test_consent_ledger_registered_append_only_with_retention_and_hold():
    """KP-23: `consent_ledger` terdaftar (domain crm), legal hold (bukti Pasal 24 tidak bisa dihapus/impor lewat Data
    Management), retensi 5 thn dari `recorded_at`; kode tidak pernah mengubah/menghapus baris ledger (append-only)."""
    import pathlib
    import re
    from core import collections as reg
    assert reg.is_registered("consent_ledger")
    assert "consent_ledger" in reg.LEGAL_HOLD
    pol = reg.RETENTION["consent_ledger"]
    assert (pol.age_field, pol.days, pol.action) == ("recorded_at", 1825, "delete")
    root = pathlib.Path(__file__).resolve().parents[1]
    bad = []
    for p in list((root / "services").rglob("*.py")) + list((root / "routers").rglob("*.py")):
        if re.search(r"consent_ledger\.(update|replace|delete|find_one_and_update|find_one_and_delete|bulk_write)",
                     p.read_text(encoding="utf-8")):
            bad.append(str(p.relative_to(root)))
    assert bad == []


# ───────────────────────────────────────────────────────────── gerbang pemasaran

def test_marketing_wa_needs_consent_and_withdrawal_stops_it(db, wa):
    """KP-23 (Pasal 20 ayat (2) huruf a, Pasal 9 & 40): tanpa persetujuan → promosi WA tidak terkirim (penyedia tidak
    dipanggil); setelah grant → terkirim (format nomor lain = orang yang sama); setelah withdraw → berhenti.
    Pesan transaksional tidak diblokir. Ledger tidak memuat nomor polos."""
    from services.whatsapp_service import send_message

    async def go():
        hdr = await make_user(db, ["crm.consent.manage", "crm.consent.read"])
        blocked = await send_message(PHONE, "Promo akhir pekan", purpose="marketing")
        assert blocked["status"] == "no_consent" and not blocked["sent"] and wa == []
        trx = await send_message(PHONE, "Reservasi Anda dikonfirmasi")             # transaksional
        assert trx["sent"] and len(wa) == 1
        body = {"subject_type": "contact", "phone": PHONE, "purpose": "marketing_whatsapp", "channel": "admin"}
        async with client() as c:
            g = await c.post("/api/privacy/consents", headers=hdr,
                             json={**body, "action": "grant",
                                   "evidence": {"method": "formulir_bertanda_tangan", "reference": "F-001"}})
            assert g.status_code == 200, g.text
            assert g.json()["data"]["legal_basis"] == "consent"
        ok = await send_message(PHONE_INTL, "Promo akhir pekan", purpose="marketing")
        assert ok["sent"] and len(wa) == 2
        async with client() as c:
            w = await c.post("/api/privacy/consents", headers=hdr, json={**body, "action": "withdraw"})
            assert w.status_code == 200, w.text
            st = await c.get("/api/privacy/consents", headers=hdr,
                             params={"subject_type": "contact", "phone": PHONE_INTL})
            assert st.status_code == 200
            assert st.json()["data"]["status"]["marketing_whatsapp"]["active"] is False
        again = await send_message(PHONE, "Promo akhir pekan", purpose="marketing")
        assert again["status"] == "no_consent" and len(wa) == 2
        rows = await _ledger(db)
        assert [r["action"] for r in rows] == ["grant", "withdraw"]
        assert rows[0]["evidence"]["method"] == "formulir_bertanda_tangan" and rows[0]["policy_version"]
        assert PHONE_DIGITS not in json.dumps(rows, default=str)                 # kunci HMAC, bukan nomor polos
    run(go())


def test_marketing_email_only_to_consented_recipients(db, monkeypatch):
    """KP-23: email promosi hanya ke alamat dengan persetujuan `marketing_email` aktif; sisanya dibuang. Email
    transaksional tetap terkirim."""
    from services import consent_service, email_service

    async def no_provider():
        return False
    monkeypatch.setattr(email_service, "_has_real_provider", no_provider)    # mode mock (tanpa jaringan)

    async def go():
        await consent_service.record(subject_type="contact", email="Setuju@Contoh.com", purpose="marketing_email",
                                     action="grant", channel="web", recorded_by="uji",
                                     evidence={"method": "centang_form_web"})
        mixed = await email_service.send_email(["setuju@contoh.com", "tolak@contoh.com"], "Promo", "<p>x</p>",
                                               purpose="marketing")
        assert mixed["status"] == "mocked" and mixed["to"] == ["setuju@contoh.com"]
        none = await email_service.send_email(["tolak@contoh.com"], "Promo", "<p>x</p>", purpose="marketing")
        assert none["status"] == "skipped" and none["error"] == "no_consent"
        trx = await email_service.send_email(["tolak@contoh.com"], "Invoice", "<p>x</p>")
        assert trx["status"] == "mocked" and trx["to"] == ["tolak@contoh.com"]
    run(go())


def test_grant_without_evidence_rejected():
    """KP-23 (Pasal 22 & 24): persetujuan berdasar `consent` tanpa bukti (cara/versi teks) ditolak."""
    from core.exceptions import ValidationError
    from services import consent_service

    async def go():
        with pytest.raises(ValidationError):
            await consent_service.record(subject_type="contact", phone=PHONE, purpose="marketing_whatsapp",
                                         action="grant", channel="admin", recorded_by="uji", evidence={})
    run(go())


# ───────────────────────────────────────────────────────────── pendaftaran member

def test_web_registration_requires_membership_consent_and_member_can_withdraw(db, wa):
    """KP-23: daftar member web tanpa centang persetujuan → 400 CONSENT_REQUIRED, tidak ada pelanggan. Dengan
    persetujuan → grant tercatat (bukti centang_form_web); promosi WA opsional terkirim; member menarik persetujuan
    promosi dari akunnya → promosi berhenti, keanggotaan tetap aktif."""
    from services.whatsapp_service import send_message

    async def go():
        async with client() as c:
            r = await c.post("/api/loyalty/register", json=_register_body())
            assert r.status_code == 400 and _err(r) == "CONSENT_REQUIRED"
            assert await db.customers.count_documents({}) == 0
            r = await c.post("/api/loyalty/register",
                             json=_register_body(consent_membership=True, consent_marketing_whatsapp=True,
                                                 consent_text_version="2026-12-12"))
            assert r.status_code == 201, r.text
            token = r.cookies.get("loyalty_at")          # SEC-11: token sesi hanya di cookie httpOnly
            cust_id = r.json()["customer"]["id"]
            rows = await _ledger(db)
            assert {(x["purpose"], x["action"], x["channel"]) for x in rows} == {
                ("loyalty_membership", "grant", "web"), ("marketing_whatsapp", "grant", "web")}
            assert all(x["subject_id"] == cust_id and x["evidence"]["method"] == "centang_form_web" for x in rows)
            assert (await send_message(PHONE, "Promo", purpose="marketing"))["sent"]
            me = {"Authorization": f"Bearer {token}"}
            w = await c.post("/api/loyalty/me/consents", headers=me,
                             json={"purpose": "marketing_whatsapp", "action": "withdraw"})
            assert w.status_code == 200, w.text
            st = (await c.get("/api/loyalty/me/consents", headers=me)).json()["data"]["status"]
            assert st["marketing_whatsapp"]["active"] is False and st["loyalty_membership"]["active"] is True
            assert st["loyalty_membership"]["text"]
        assert (await send_message(PHONE, "Promo", purpose="marketing"))["status"] == "no_consent"
    run(go())


def test_cashier_new_member_needs_consent_existing_member_does_not(db, wa):
    """KP-23: kasir — nomor baru tanpa konfirmasi persetujuan → 409 CONSENT_REQUIRED, tidak ada pelanggan/poin yang
    ditulis. Dengan persetujuan → member dibuat + grant `kasir` (bukti nomor struk). Member lama tetap dapat poin
    tanpa persetujuan baru (dasar: perjanjian keanggotaan). Status persetujuan tampil di detail pelanggan admin."""
    async def go():
        await db.outlets.insert_one({"id": "o-1", "code": "CFS", "name": "Toko Satu", "brand_id": "b-1",
                                     "active": True, "deleted_at": None})
        kasir = await make_user(db, ["loyalty.transaction.create"], outlet_ids=["o-1"])
        admin = await make_user(db, ["admin.loyalty.read"])
        url = "/api/outlet/loyalty/cashier/add-points"
        async with client() as c:
            sale = {"phone": PHONE, "amount_idr": 150_000, "order_ref": "S-1", "outlet_id": "o-1"}
            r = await c.post(url, headers=kasir, json=sale)
            assert r.status_code == 409 and _err(r) == "CONSENT_REQUIRED", r.text
            assert await db.customers.count_documents({}) == 0
            assert await db.loyalty_transactions.count_documents({}) == 0
            r = await c.post(url, headers=kasir, json={**sale, "consent_membership": True,
                                                       "consent_marketing_whatsapp": True})
            assert r.status_code == 200, r.text
            cust = await db.customers.find_one({"deleted_at": None})
            rows = await _ledger(db)
            assert {(x["purpose"], x["channel"], x["outlet_id"]) for x in rows} == {
                ("loyalty_membership", "kasir", "o-1"), ("marketing_whatsapp", "kasir", "o-1")}
            assert rows[0]["evidence"]["reference"] == "o-1:S-1" and rows[0]["subject_id"] == cust["id"]
            r = await c.post(url, headers=kasir, json={"phone": PHONE_INTL, "amount_idr": 200_000,
                                                       "order_ref": "S-2", "outlet_id": "o-1"})
            assert r.status_code == 200, r.text
            assert await db.customers.count_documents({}) == 1
            assert await db.loyalty_transactions.count_documents({"customer_id": cust["id"]}) == 2
            assert len(await _ledger(db)) == 2                                  # tidak ada grant ganda
            d = await c.get(f"/api/admin/loyalty/customers/{cust['id']}", headers=admin)
            assert d.status_code == 200, d.text
            consents = d.json()["consents"]
            assert consents["loyalty_membership"]["active"] and consents["marketing_whatsapp"]["active"]
            assert consents["marketing_email"]["active"] is False
    run(go())


# ───────────────────────────────────────────────────────────── hapus data subjek

async def _seed_finance(db) -> None:
    from seed import seed_production as sp
    from services import gl_mapping
    await sp.init_production(email="owner@contoh.com", password=f"Uji-{uuid.uuid4().hex}")
    await gl_mapping.ensure_default_accounts()
    gl_mapping.invalidate_cache()
    await core_db.ensure_indexes()
    await db.outlets.insert_one({"id": "o-1", "code": "CFS", "name": "Toko Satu", "brand_id": "b-1",
                                 "active": True, "deleted_at": None})


async def _reservation(time: str, **extra) -> dict:
    from services._reservation.crud import create_reservation
    return await create_reservation({"outlet_id": "o-1", "reservation_date": FUTURE, "reservation_time": time,
                                     "pax": 4, "customer_name": "Budi Contoh", "customer_phone": PHONE_INTL,
                                     "customer_email": "budi.contoh@contoh.com", **extra},
                                    created_by="u-1", auto_link_member=True)


def test_erase_customer_removes_pii_but_money_and_tax_documents_stay(db, wa):
    """KP-23 (Pasal 8, 16 ayat (2) huruf g, 43; KUP Pasal 28 ayat (11)): hapus pelanggan →
    PII pelanggan hilang (nomor tak bisa dicari lagi, token lama ditolak), reservasi tanpa uang dianonimkan, reservasi
    ber-DP menyimpan nama + nominal + jurnal utuh (telepon/email dihapus), antrean notifikasi dibersihkan, audit log
    mencatat penghapusan TANPA nilai PII, ledger mencatat `erase` → promosi ke nomor lama diblokir. Ulang → 409."""
    from services.customer_service import get_customer_by_phone
    from services.whatsapp_service import send_message

    async def go():
        await _seed_finance(db)
        hdr = await make_user(db, ["crm.data_subject.erase", "crm.consent.read", "crm.consent.manage"])
        async with client() as c:
            reg = await c.post("/api/loyalty/register",
                               json=_register_body(consent_membership=True, consent_marketing_whatsapp=True))
            assert reg.status_code == 201, reg.text
        cust_id, token = reg.json()["customer"]["id"], reg.cookies.get("loyalty_at")
        paid = await _reservation("19:00", deposit_amount=250_000, deposit_status="paid", dp_payment_method="cash")
        plain = await _reservation("12:00")
        assert paid["member_id"] == cust_id and plain["member_id"] == cust_id
        # baris antrean lama (sebelum M-258 pesan ke tamu masih dicatat di sini) tetap harus ikut dibersihkan
        await db.notification_queue.insert_one({"id": "q-lama", "reservation_id": plain["id"], "recipient": PHONE,
                                                "message": "Halo Budi Contoh, reservasi Anda diterima."})
        assert paid["dp_journal_entry_id"]
        je_before = await db.journal_entries.find_one({"id": paid["dp_journal_entry_id"]}, {"_id": 0})
        n_je = await db.journal_entries.count_documents({})
        assert (await send_message(PHONE, "Promo", purpose="marketing"))["sent"]

        async with client() as c:
            r = await c.post("/api/privacy/subjects/erase", headers=hdr,
                             json={"subject_type": "customer", "subject_id": cust_id,
                                   "reason": "Permintaan tertulis pelanggan", "request_reference": "REQ-1"})
            assert r.status_code == 200, r.text
            out = r.json()["data"]
            assert out["erased"] and out["reservations"] == {"anonymized": 2, "identity_kept_for_money": 1}
            assert any("KUP" in x["dasar"] for x in out["retained"])

            cust = await db.customers.find_one({"id": cust_id}, {"_id": 0})
            for f in ("phone", "phone_key", "hashed_password", "date_of_birth", "first_name", "last_name"):
                assert cust.get(f) is None, f
            assert cust["full_name"] == "Data dihapus" and "budi" not in cust["email"]
            assert cust["is_active"] is False and cust["erased_at"] and cust["deleted_at"]
            assert await get_customer_by_phone(db, PHONE) is None

            rp = await db.reservations.find_one({"id": paid["id"]}, {"_id": 0})
            assert rp["customer_phone"] is None and rp["customer_email"] is None and rp["member_id"] is None
            assert rp["customer_name"] == "Budi Contoh"                         # identitas minimum dokumen uang
            assert (rp["deposit_amount"], rp["deposit_status"], rp["dp_journal_entry_id"]) == \
                (250_000, "paid", paid["dp_journal_entry_id"])
            rn = await db.reservations.find_one({"id": plain["id"]}, {"_id": 0})
            assert rn["customer_name"] == "Data dihapus" and rn["customer_phone"] is None
            assert await db.journal_entries.find_one({"id": paid["dp_journal_entry_id"]}, {"_id": 0}) == je_before
            assert await db.journal_entries.count_documents({}) == n_je
            queue = await db.notification_queue.find({"reservation_id": {"$in": [paid["id"], plain["id"]]}},
                                                     {"_id": 0}).to_list(None)
            assert queue and all(q["recipient"] is None and "Budi" not in q["message"] for q in queue)
            outbox = json.dumps(await db.outbox.find({"source_type": "reservation"}, {"_id": 0}).to_list(None), default=str)
            assert "Budi" not in outbox and PHONE_DIGITS not in outbox              # pesan tamu disusun saat dikirim

            audit = await db.audit_log.find_one({"entity_type": "data_subject", "action": "erase"}, {"_id": 0})
            assert audit and audit["entity_id"] == f"customer:{cust_id}"
            blob = json.dumps(audit, default=str)
            assert "Budi" not in blob and PHONE_DIGITS not in blob and "budi.contoh" not in blob
            rows = await _ledger(db)
            assert rows[-1]["action"] == "erase" and rows[-1]["legal_basis"] == "subject_request"
            ledger_blob = json.dumps(rows, default=str)
            assert PHONE_DIGITS not in ledger_blob and "budi.contoh" not in ledger_blob

            assert (await send_message(PHONE, "Promo", purpose="marketing"))["status"] == "no_consent"
            me = await c.get("/api/loyalty/me", headers={"Authorization": f"Bearer {token}"})
            assert me.status_code == 401
            again = await c.post("/api/privacy/subjects/erase", headers=hdr,
                                 json={"subject_type": "customer", "subject_id": cust_id, "reason": "ulang"})
            assert again.status_code == 409 and _err(again) == "ALREADY_ERASED"
            regrant = await c.post("/api/privacy/consents", headers=hdr,
                                   json={"subject_type": "customer", "subject_id": cust_id,
                                         "purpose": "marketing_whatsapp", "action": "grant",
                                         "evidence": {"method": "formulir"}})
            assert regrant.status_code == 409 and _err(regrant) == "ALREADY_ERASED"
            st = await c.get("/api/privacy/consents", headers=hdr,
                             params={"subject_type": "customer", "subject_id": cust_id})
            assert st.status_code == 200 and st.json()["data"]["erased"] is True
            assert not any(v["active"] for v in st.json()["data"]["status"].values())
            # nomor yang sama boleh mendaftar lagi sebagai orang baru (dengan persetujuan baru)
            re_reg = await c.post("/api/loyalty/register",
                                  json=_register_body(consent_membership=True))
            assert re_reg.status_code == 201, re_reg.text
    run(go())


def test_erase_job_applicant(db):
    """KP-23: lamaran publik mencatat dasar pemrosesan `recruitment` (Pasal 20 ayat (2) huruf b — perlu verifikasi
    konsultan); hapus pelamar → nama/kontak/pesan hilang, status & posisi tetap; ledger `erase`; audit tanpa PII."""
    from services.job_application_service import create_application

    async def go():
        hdr = await make_user(db, ["crm.data_subject.erase", "crm.consent.read"])
        app_doc = await create_application({"name": "Sari Pelamar", "email": "sari.pelamar@contoh.com",
                                            "phone": PHONE, "message": "Saya berminat"})
        rows = await _ledger(db)
        assert [(x["purpose"], x["action"], x["legal_basis"]) for x in rows] == [("recruitment", "grant", "contract")]
        async with client() as c:
            r = await c.post("/api/privacy/subjects/erase", headers=hdr,
                             json={"subject_type": "job_applicant", "subject_id": app_doc["id"],
                                   "reason": "Pelamar meminta penghapusan"})
            assert r.status_code == 200, r.text
        doc = await db.job_applications.find_one({"id": app_doc["id"]}, {"_id": 0})
        assert doc["name"] == "Data dihapus" and doc["email"] is None and doc["phone"] is None
        assert doc["message"] is None and doc["status"] == "new" and doc["job_title"] and doc["erased_at"]
        assert (await _ledger(db))[-1]["action"] == "erase"
        audit = await db.audit_log.find_one({"entity_type": "data_subject"}, {"_id": 0})
        assert audit and "sari" not in json.dumps(audit, default=str).lower()
    run(go())


# ───────────────────────────────────────────────────────────── validasi & izin API

def test_privacy_api_validation_and_permissions(db):
    """KP-23: body kosong/field asing → 4xx (model), id tak dikenal → 404, tanpa izin → 403 (agen AI: tidak boleh 500)."""
    async def go():
        full = await make_user(db, ["crm.consent.read", "crm.consent.manage", "crm.data_subject.erase"])
        none = await make_user(db, ["loyalty.transaction.create"])
        async with client() as c:
            # body kosong ditolak model (P1-10: 422 amplop standar) — bukan 500
            assert (await c.post("/api/privacy/consents", headers=full, json={})).status_code in (400, 422)
            assert (await c.post("/api/privacy/subjects/erase", headers=full, json={})).status_code in (400, 422)
            r = await c.post("/api/privacy/subjects/erase", headers=full,
                             json={"subject_type": "customer", "subject_id": "x", "reason": "uji", "asing": 1})
            assert r.status_code == 422                                          # field asing ditolak
            r = await c.post("/api/privacy/subjects/erase", headers=full,
                             json={"subject_type": "customer", "subject_id": "tidak-ada", "reason": "uji"})
            assert r.status_code == 404
            r = await c.post("/api/privacy/consents", headers=full,
                             json={"subject_type": "customer", "subject_id": "tidak-ada",
                                   "purpose": "marketing_email", "action": "withdraw"})
            assert r.status_code == 404
            r = await c.get("/api/privacy/consents", headers=full,
                            params={"subject_type": "customer", "subject_id": "tidak-ada"})
            assert r.status_code == 404
            r = await c.post("/api/privacy/consents", headers=full,
                             json={"subject_type": "contact", "phone": PHONE, "purpose": "tidak_ada",
                                   "action": "grant", "evidence": {"method": "x"}})
            assert r.status_code == 400
            assert (await c.get("/api/privacy/purposes", headers=full)).json()["data"]["source"].startswith(
                "https://jdih.kemenkeu.go.id/")
            for method, url in (("get", "/api/privacy/purposes"), ("post", "/api/privacy/consents"),
                                ("post", "/api/privacy/subjects/erase")):
                kw = {"json": {}} if method == "post" else {}
                assert (await getattr(c, method)(url, headers=none, **kw)).status_code == 403
        assert await db.consent_ledger.count_documents({}) == 0
    run(go())


def test_new_permissions_in_catalog_and_grants():
    """KP-23: izin baru ada di katalog & diberikan ke peran bawaan (erase hanya OWNER)."""
    from core.perms_catalog import PERMISSIONS_CATALOG
    from services.rbac_sync import GRANTS
    codes = {p["code"] for p in PERMISSIONS_CATALOG}
    assert {"crm.consent.read", "crm.consent.manage", "crm.data_subject.erase"} <= codes
    holders = {role for role, perms in GRANTS.items() if "crm.data_subject.erase" in perms}
    assert holders == {"OWNER"}


def test_web_form_shows_exact_consent_text_of_recorded_version():
    """KP-23 (Pasal 21-22 & 24): teks yang dicentang di form daftar web = teks `PURPOSES` versi `POLICY_VERSION` yang
    dicatat sebagai bukti (`evidence.text_version`) — teks berubah tanpa menaikkan versi = bukti tidak cocok."""
    import pathlib
    from services import consent_service
    root = pathlib.Path(__file__).resolve().parents[2]
    src = (root / "frontend/src/pages/loyalty/LoyaltyRegister.jsx").read_text(encoding="utf-8")
    assert f'CONSENT_TEXT_VERSION = "{consent_service.POLICY_VERSION}"' in src
    for purpose in ("loyalty_membership", "marketing_whatsapp", "marketing_email"):
        assert consent_service.PURPOSES[purpose]["text"] in src, purpose
