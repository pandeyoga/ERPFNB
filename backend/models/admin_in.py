"""Model body route Admin (aturan bisnis, matriks persetujuan, setelan sistem, preferensi, laporan terjadwal).

P3 / G9 (audit data 2026-12-12, L-39 / R1-16; S-21 mass assignment): route di bawah dulu menerima `payload: dict` mentah.
Aturan di sini:
- Field = yang dikirim klien nyata (frontend/src, body_hints agen AI, tes) — dicek per route; tipe longgar seperlunya
  (angka dari form boleh teks angka), objek/array di field teks ditolak (422).
- `extra="forbid"` bila semua pemanggil dikenal dan service menyalin body ke `$set`/dokumen (aturan bisnis, matriks);
  `extra="ignore"` bila klien lama mengirim ulang seluruh dokumen (form edit laporan terjadwal, langkah/tier workflow
  yang dimuat dari dokumen tersimpan) — field asing dibuang, tidak pernah disimpan.
- Validasi isi & pesan galat 400 yang sudah ada tetap di service/router (urutan & kode galat tidak berubah); model hanya
  menambah batas bentuk. Service menerima `model_dump(exclude_unset=True)` sehingga semantik "field dikirim / tidak"
  (`payload.get(k, default)`, `"k" in payload`) tetap sama.
- Bebas bentuk yang memang bergantung data (`rule_data` per jenis aturan, kunci preferensi) → `models.free_form`.
"""
from __future__ import annotations

import re
from typing import Annotated, Any, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from models.free_form import MAX_STR, FreeDict, check_top_level

Str = Annotated[str, StringConstraints(max_length=200)]
Text = Annotated[str, StringConstraints(max_length=5000)]
Id = Annotated[str, StringConstraints(max_length=100)]
Num = Annotated[Union[int, float], Field(allow_inf_nan=False)]


class _Forbid(BaseModel):
    model_config = ConfigDict(extra="forbid")

    def sent(self) -> dict:
        """Field yang dikirim klien (termasuk null eksplisit) — bentuk dict yang dulu diterima service."""
        return self.model_dump(exclude_unset=True, by_alias=True)

    @classmethod
    def coerce(cls, payload):
        """Pemanggil langsung handler (tes kontrak, servis) boleh memberi dict — divalidasi model yang sama."""
        return payload if isinstance(payload, cls) else cls.model_validate(payload or {})


class _Ignore(_Forbid):
    model_config = ConfigDict(extra="ignore")


# ───────────────────────────── aturan bisnis (/api/admin/business-rules) ─────────────────────────────

class BusinessRuleIn(_Forbid):
    """Buat / ubah / duplikat aturan (RuleEditorShell.jsx, RuleListPage.jsx). `rule_data` bebas bentuk per `rule_type`
    — divalidasi `services/_business_rules/validation._validate_rule_data` (workflow persetujuan: `create_workflow`).
    Dulu PATCH workflow persetujuan meneruskan body utuh ke `$set` (field sistem apa pun tertimpa)."""
    rule_type: Optional[Str] = None
    scope_type: Optional[Str] = None
    scope_id: Optional[Id] = None
    rule_data: Optional[FreeDict] = None
    effective_from: Optional[Str] = None
    effective_to: Optional[Str] = None
    active: Optional[bool] = None
    version: Optional[Annotated[int, Field(ge=1, le=100_000)]] = None
    name: Optional[Str] = None
    description: Optional[Text] = None


class SeedDefaultsIn(_Forbid):
    """`{"rule_type": "config"}` = 4 jenis konfigurasi swalayan; tanpa body = workflow persetujuan bawaan."""
    rule_type: Optional[Str] = None
    overwrite: bool = False


# ───────────────────────────── matriks persetujuan (/api/admin/approval-matrix) ─────────────────────────────

class ApprovalStepIn(_Ignore):
    """Langkah persetujuan (StepEditor.jsx). Field yang dibaca mesin persetujuan (`services/_approval/`)."""
    label: Optional[Str] = None
    match_mode: Optional[Str] = None
    any_of_perms: Optional[list[Str]] = None
    any_of_role_ids: Optional[list[Id]] = None
    any_of_user_ids: Optional[list[Id]] = None
    deadline_hours: Optional[Annotated[Num, Field(ge=0, le=24 * 365)]] = None
    escalate_to_perms: Optional[list[Str]] = None


class ApprovalTierIn(_Ignore):
    """Tier nominal (TierEditor.jsx). Keberadaan `min_amount` & isi langkah dicek `_approval/matrix.validate_workflow`."""
    label: Optional[Str] = None
    min_amount: Optional[Num] = None
    max_amount: Optional[Num] = None
    condition_outlet_ids: Optional[list[Id]] = None
    condition_brand_ids: Optional[list[Id]] = None
    steps: Optional[list[ApprovalStepIn]] = None


class ApprovalWorkflowIn(_Forbid):
    """POST /workflows (ApprovalMatrixBuilder/index.jsx): versi baru workflow untuk `entity_type`."""
    entity_type: Optional[Str] = None
    name: Optional[Str] = None
    description: Optional[Text] = None
    amount_field: Optional[Str] = None
    tiers: Optional[list[ApprovalTierIn]] = Field(None, max_length=50)


class ApprovalPreviewSampleIn(_Ignore):
    amount: Optional[Num] = None
    outlet_id: Optional[Id] = None
    brand_id: Optional[Id] = None


class ApprovalPreviewIn(_Forbid):
    """POST /preview: `{entity_type, sample: {amount, outlet_id?, brand_id?}}` — simulasi, tidak menyimpan."""
    entity_type: Optional[Str] = None
    sample: Optional[ApprovalPreviewSampleIn] = None


# ───────────────────────────── setelan sistem (/api/system-settings) ─────────────────────────────

class SettingSetIn(_Forbid):
    """Kunci/nilai setelan (SystemSettingsCard, IntegrationSettingsList, SystemSettings.jsx). Kunci dari katalog
    `system_settings_service`; nilai disimpan sebagai teks (`str(value)`) — objek/array ditolak. Panjang nilai = batas
    teks bebas (`APP_LOGO_URL` lama bisa berupa data-URI)."""
    key: Optional[Str] = None
    value: Optional[Union[Annotated[str, StringConstraints(max_length=MAX_STR)], bool, int, float]] = None
    description: Optional[Text] = None


class TelegramTestIn(_Forbid):
    token: Optional[Annotated[str, StringConstraints(max_length=500)]] = None


class TelegramWebhookIn(_Forbid):
    url: Optional[Annotated[str, StringConstraints(max_length=1000)]] = None


class ResendTestIn(_Forbid):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)
    api_key: Optional[Annotated[str, StringConstraints(max_length=500)]] = None
    to: Optional[Annotated[str, StringConstraints(max_length=320)]] = None
    from_: Optional[Annotated[str, StringConstraints(max_length=320)]] = Field(None, alias="from")


class LlmTestIn(_Forbid):
    api_key: Optional[Annotated[str, StringConstraints(max_length=500)]] = None
    model: Optional[Str] = None
    prompt: Optional[Annotated[str, StringConstraints(max_length=2000)]] = None


# Kredensial sementara tes WhatsApp ditulis ke os.environ selama tes → hanya nama variabel penyedia WA
# (services/whatsapp_service.py). Dulu nama apa pun diterima (MONGO_URL, JWT_SECRET, ... bisa ditimpa sesaat).
_WA_ENV_KEY = re.compile(r"^(WHATSAPP|EVOLUTION|FONNTE|TWILIO|META)_[A-Z0-9_]{1,60}$")


class WhatsAppTestIn(_Forbid):
    to: Optional[Annotated[str, StringConstraints(max_length=50)]] = None
    message: Optional[Annotated[str, StringConstraints(max_length=4000)]] = None
    ephemeral_provider: Optional[Annotated[str, StringConstraints(max_length=40)]] = None
    ephemeral_creds: Optional[dict[str, Annotated[str, StringConstraints(max_length=2000)]]] = Field(None, max_length=20)

    @field_validator("ephemeral_creds")
    @classmethod
    def _wa_keys(cls, v):
        bad = [k for k in (v or {}) if not _WA_ENV_KEY.match(k)]
        if bad:
            raise ValueError(f"ephemeral_creds hanya untuk variabel penyedia WhatsApp: {', '.join(sorted(bad)[:3])}")
        return v


# ───────────────────────────── preferensi (/api/preferences) ─────────────────────────────

_PREF_KEY = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class PreferencesIn(BaseModel):
    """PUT /me — preferensi pengguna kunci/nilai (CollapsibleSection.jsx `collapsed_widgets`, ScopeContext.jsx
    `work_scope`, `dashboard_preset_<portal>`). Isi divalidasi `user_preferences_service.set_preferences_bulk` (galat
    400 INVALID_PREFERENCE, item `collapsed_widgets` non-teks dibuang) — model tidak menggandakannya. Kunci lain
    diterima demi kompatibilitas ke depan (service), tetapi kunci = path `$set preferences.<kunci>` → hanya
    `snake_case` ≤ 64 karakter, maks. 30 kunci, nilai berbatas (`models.free_form`). Dulu kunci `a.b` menulis path
    bersarang & kunci `$x` → galat MongoDB 500."""
    model_config = ConfigDict(extra="allow")
    collapsed_widgets: Optional[Any] = None   # list id widget (service: wajib list, maks. 100)
    work_scope: Optional[Any] = None          # {level: group|brand|outlet, brand_id?, outlet_id?} (service)

    @model_validator(mode="after")
    def _keys(self):
        data = self.sent()
        if len(data) > 30:
            raise ValueError("Maks. 30 preferensi per simpan")
        bad = [k for k in data if not _PREF_KEY.match(k)]
        if bad:
            raise ValueError(f"Nama preferensi tidak valid: {', '.join(sorted(bad)[:3])}")
        check_top_level(data)
        return self

    def sent(self) -> dict:
        return self.model_dump(exclude_unset=True)


class DashboardPresetIn(_Forbid):
    portal: Optional[Str] = None
    preset_id: Optional[Str] = None


# ───────────────────────────── laporan terjadwal (/api/report-schedules) ─────────────────────────────

class ReportScheduleIn(_Ignore):
    """Buat / ubah jadwal (ReportSchedules.jsx — form edit mengirim ulang seluruh dokumen: `id`, `created_*`,
    `last_*` dibuang). Jam kirim `HH:MM` WIB dibandingkan teks dengan jam scheduler (CTL-05) → format wajib tepat."""
    report_type: Optional[Str] = None
    name: Optional[Str] = None
    frequency: Optional[Annotated[str, StringConstraints(pattern=r"^(daily|weekly)$")]] = None
    run_time: Optional[Annotated[str, StringConstraints(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]] = None
    day_of_week: Optional[Annotated[int, Field(ge=0, le=6)]] = None
    channel: Optional[Annotated[str, StringConstraints(pattern=r"^(email|telegram|whatsapp)$")]] = None
    recipients: Optional[list[Annotated[str, StringConstraints(max_length=320)]]] = Field(None, max_length=100)
    enabled: Optional[bool] = None


