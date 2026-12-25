"""Body route Asisten AI, AI Finance/Purchasing/Auditor/Steward, Impor Cerdas & bot WhatsApp (P3 / G9).

Dulu route-route ini menerima `payload: dict` mentah: field apa pun ikut diteruskan ke service (mis. opsi batch impor
sembarang tersimpan di `import_batches.options`, isi `None` membuat `.strip()` galat 500). Kini setiap body punya model
dengan field daftar-putih (`extra="forbid"` lewat `BodyIn`, pesan 422 Bahasa Indonesia dari `core.exceptions`).

Aturan di modul ini (route non-uang, kecuali yang ditandai):
- Tipe longgar sesuai yang dikirim klien hari ini (cek: frontend/src, `services/ai/agent/body_hints.py`, tes): angka
  boleh dikirim sebagai teks angka, teks kosong pada field angka/opsional = tidak diisi (perilaku `payload.get(..) or
  default` lama), id angka diterima sebagai teks.
- Default service tetap berlaku: router meneruskan nilai yang sama seperti `payload.get(...)` dulu.
- Sub-objek informasi/baris data (konteks halaman, baris statement/price list dari AI) memakai `_Ignore`: kolom lain
  dibuang (tidak pernah disimpan), field yang dipakai service tetap divalidasi.
- Field yang memang bebas bentuk dibatasi ke SATU field dengan alasan di docstring modelnya (body usulan aksi yang
  diedit pengguna, spesifikasi grafik/query_data, hasil rekonsiliasi untuk diekspor).
- Route uang (`core/money_routes.py`): `POST /api/ai/finance/recon/{id}/apply`, `POST /api/imports/{id}/commit` —
  tanggal memakai `OptDate` (YYYY-MM-DD yang ada di kalender), id baris wajib teks.
"""
from typing import Annotated, Literal, Optional, Union

from pydantic import BeforeValidator, ConfigDict, Field, StringConstraints

from models.money_in import BodyIn, OptDate


def _blank_none(v):
    """Teks kosong = tidak diisi (dulu `payload.get(k) or default`)."""
    return None if isinstance(v, str) and not v.strip() else v


def _num_str(v):
    """Id/kode/nomor yang dikirim sebagai angka (chat_id, nomor dokumen hasil OCR) → teks."""
    return str(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v


def _s(n: int):
    return Annotated[str, StringConstraints(strip_whitespace=True, max_length=n)]


S20, S50, S100, S200, S500, S1000, S2000 = _s(20), _s(50), _s(100), _s(200), _s(500), _s(1000), _s(2000)
S5000, S20K = _s(5000), _s(20_000)
IdStr = Annotated[str, BeforeValidator(_num_str), StringConstraints(strip_whitespace=True, max_length=100)]
CodeStr = Annotated[str, BeforeValidator(_num_str), StringConstraints(strip_whitespace=True, max_length=200)]


def _f(**kw):
    """Angka opsional (boleh teks angka; teks kosong = tidak diisi), batas `kw` hanya bila diisi."""
    return Annotated[Optional[Annotated[float, Field(allow_inf_nan=False, **kw)]], BeforeValidator(_blank_none)]


def _i(**kw):
    return Annotated[Optional[Annotated[int, Field(**kw)]], BeforeValidator(_blank_none)]


LooseFloat, LooseInt = _f(), _i()
_BASE64_MAX = 20_000_000  # ±15 MB gambar — batas unggah lampiran


class _Ignore(BodyIn):
    """Sub-objek informasi / baris data: field lain dibuang (tidak disimpan), field yang dideklarasikan divalidasi."""
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


# ───────────────────────────── /api/ai (fitur klasik) ─────────────────────────────

class CategorizeIn(BodyIn):
    description: Optional[S2000] = ""
    amount: LooseFloat = None
    outlet_id: Optional[IdStr] = None


class CategorizeLearnIn(BodyIn):
    """Salah satu: `pattern` (disarankan) atau `description` (kata kunci diturunkan) + `gl_account_id`."""
    description: Optional[S2000] = ""
    gl_account_id: Optional[IdStr] = ""
    pattern: Optional[S500] = None


class ReceiptImageIn(BodyIn):
    image_base64: Optional[Annotated[str, StringConstraints(max_length=_BASE64_MAX)]] = None
    mime_type: Optional[S100] = None
    use_cache: Optional[bool] = True


class OcrReceiptIn(ReceiptImageIn):
    file_id: Optional[IdStr] = None


class ExplainVarianceIn(BodyIn):
    top_n: LooseInt = None


class ExecQaIn(BodyIn):
    question: Optional[S5000] = ""
    session_id: Optional[IdStr] = None


class VendorRecommendIn(BodyIn):
    item_id: Optional[IdStr] = None
    pr_id: Optional[IdStr] = None
    top_k: LooseInt = None


class JournalContextIn(_Ignore):
    outlet_id: Optional[IdStr] = None
    brand_id: Optional[IdStr] = None
    date: Optional[S20] = None


class GenerateJournalIn(BodyIn):
    user_input: Optional[S2000] = ""
    context: Optional[JournalContextIn] = None


class AiRoleOverrideIn(BodyIn):
    """Override kebijakan AI untuk satu peran. `budget_mode`: inherit (ikut batas bawaan per pengguna) | unlimited |
    limit (pakai `user_monthly_budget_usd`)."""
    role_id: IdStr
    enabled: Optional[bool] = True
    write_actions_enabled: Optional[bool] = True
    budget_mode: Optional[Literal["inherit", "unlimited", "limit"]] = "inherit"
    user_monthly_budget_usd: _f(ge=0, le=100_000) = None


class AiQuietHoursIn(BodyIn):
    """Jam tenang notifikasi otomasi (kebijakan umum, WIB HH:MM; boleh melewati tengah malam)."""
    enabled: Optional[bool] = None
    start: Optional[S20] = None
    end: Optional[S20] = None


class AiPolicyIn(BodyIn):
    """Kebijakan AI — semua opsional; nilai dinormalkan & dibatasi di `services/ai/client.update_policy`. Kirim hanya field
    yang berubah + `expected_version` (dari GET); versi basi → 409 `AI_POLICY_STALE`, kecuali mematikan AI."""
    expected_version: Optional[Annotated[int, Field(strict=True, ge=0)]] = None
    enabled: Optional[bool] = None
    write_actions_enabled: Optional[bool] = None
    monthly_budget_usd: _f(ge=0) = None
    alert_pct: LooseFloat = None
    agent_effort: Optional[S20] = None
    agent_max_steps: LooseFloat = None
    practice_mode: Optional[bool] = None
    mask_pii: Optional[bool] = None
    retention_days: LooseFloat = None
    user_monthly_budget_usd: _f(ge=0, le=100_000) = None
    feature_budgets_usd: Optional[dict[S50, Annotated[float, Field(ge=0, le=100_000, allow_inf_nan=False)]]] = Field(
        None, max_length=60, description="{fitur: batas USD/bulan}; 0 = hapus batas fitur itu")
    role_overrides: Optional[list[AiRoleOverrideIn]] = Field(None, max_length=100)
    quiet_hours: Optional[AiQuietHoursIn] = None


# ───────────────────────────── /api/ai/agent ─────────────────────────────

class AgentContextIn(_Ignore):
    """Halaman yang sedang dibuka pengguna (hanya informasi untuk prompt). `voice: true` = pesan dari dikte/Mode suara
    (jawaban dibacakan) → agen menjawab ringkas dulu & mengonfirmasi data yang mungkin salah dengar."""
    path: Optional[S1000] = None
    title: Optional[S500] = None
    agent: Optional[S100] = None
    voice: Optional[bool] = None


class AgentScopeIn(_Ignore):
    """Konteks Brand/Toko TopNav (DESIGN_SYSTEM §10.7)."""
    brand_id: Optional[IdStr] = None
    outlet_id: Optional[IdStr] = None
    brand_name: Optional[S200] = None
    outlet_name: Optional[S200] = None


class AgentChatIn(BodyIn):
    message: Optional[S20K] = ""
    session_id: Optional[IdStr] = None
    attachments: Optional[list[IdStr]] = Field(None, max_length=50)
    context: Optional[AgentContextIn] = None
    scope: Optional[AgentScopeIn] = None


VOICE_SPEAK_MAX_CHARS = 1500


class VoiceSpeakIn(BodyIn):
    """Teks yang dibacakan server TTS (POST /api/ai/agent/voice/speak) — dipangkas, 1–1500 karakter."""
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=VOICE_SPEAK_MAX_CHARS)]


class _Decision(BodyIn):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, populate_by_name=True)
    continue_: Optional[bool] = Field(True, alias="continue", description="Lanjutkan percakapan AI setelah keputusan")


class ActionApproveIn(_Decision):
    """`body` = isi usulan yang diedit pengguna: body endpoint TUJUAN apa adanya (bentuknya milik endpoint itu). Tidak
    disimpan sebagai data bisnis di sini — dieksekusi lewat route tujuan yang memvalidasi body-nya sendiri (model/izin)."""
    body: Optional[Union[dict, list]] = None


class ActionRejectIn(_Decision):
    reason: Optional[S1000] = ""


class ActionBatchIn(_Decision):
    ids: list[IdStr] = Field(default_factory=list, max_length=500)
    decision: Literal["approve", "reject"]
    reason: Optional[S1000] = ""


class QuietHoursUserIn(BodyIn):
    """Jam tenang pribadi: ikut (kebijakan umum) | mati (selalu kirim) | atur (jendela sendiri, WIB HH:MM)."""
    mode: Optional[Literal["ikut", "mati", "atur"]] = None
    start: Optional[S20] = None
    end: Optional[S20] = None


class AgentPrefsIn(BodyIn):
    """Hanya field yang dikirim yang diubah (`practice`, `quiet_hours`)."""
    practice: Optional[bool] = None
    quiet_hours: Optional[QuietHoursUserIn] = None


class AgentFeedbackIn(BodyIn):
    run_id: IdStr
    rating: Literal["up", "down"]
    comment: Optional[S2000] = ""


class PinCreateIn(BodyIn):
    """`spec` = spesifikasi grafik dari jawaban AI (boleh berisi `source_query`) — dinormalkan `tools.chart_spec` dan
    `source_query` dijalankan ulang lewat `datasets.run` (izin & field daftar-putih dataset) sebelum disimpan."""
    spec: dict = Field(default_factory=dict)
    title: Optional[S200] = None
    session_id: Optional[IdStr] = None


# ───────────────────────────── /api/ai/finance ─────────────────────────────

class ReceiptsAnalyzeIn(BodyIn):
    attachment_ids: list[IdStr] = Field(default_factory=list, max_length=100)
    payment: Optional[S100] = "cash"
    outlet_id: Optional[IdStr] = None
    creditable_vat: Optional[bool] = None
    with_accounts: Optional[bool] = False      # sertakan pilihan akun belanja (layar)


class ReconAnalyzeIn(BodyIn):
    use_ai: Optional[bool] = True


class ReconApplyIn(BodyIn):
    """Route uang (membukukan jurnal penyesuaian)."""
    row_ids: list[Annotated[str, StringConstraints(strict=True, strip_whitespace=True, min_length=1, max_length=100)]] \
        = Field(default_factory=list, max_length=2000)
    analysis_id: Optional[IdStr] = None
    learn: Optional[bool] = True
    entry_date: OptDate = None


class ReconChooseIn(BodyIn):
    """Pilih satu kemungkinan settlement untuk satu mutasi (M-489) — belum membukukan jurnal."""
    analysis_id: IdStr
    row_id: IdStr
    option_id: IdStr


class ReconRuleIn(BodyIn):
    pattern: S500 = ""
    kind: S50 = ""
    platform: Optional[S50] = None


class StatementRowIn(_Ignore):
    tanggal: Optional[CodeStr] = None
    no_dokumen: Optional[CodeStr] = None
    jenis: Optional[S20] = None
    nominal: LooseFloat = None
    keterangan: Optional[S1000] = None


class VendorStatementIn(BodyIn):
    vendor_id: Optional[IdStr] = ""
    attachment_id: Optional[IdStr] = None
    rows: Optional[list[StatementRowIn]] = Field(None, max_length=5000)
    closing_balance: LooseFloat = None


class SettlementRowIn(_Ignore):
    tanggal: Optional[CodeStr] = None
    kotor: LooseFloat = None
    mdr: LooseFloat = None
    bersih: LooseFloat = None
    jenis: Optional[S20] = None


class NonCashIn(BodyIn):
    attachment_id: Optional[IdStr] = None
    rows: Optional[list[SettlementRowIn]] = Field(None, max_length=10_000)
    outlet_id: Optional[IdStr] = None


class ReconExportIn(BodyIn):
    """`result` = objek hasil rekonsiliasi buatan server (respons endpoint rekonsiliasi lain) yang dikirim balik untuk
    dirender ke PDF/Excel — tidak disimpan, tidak dihitung ulang; isinya dicek `{judul, ringkasan, rows}` di router."""
    format: Optional[S20] = None
    result: Optional[dict] = None


# ───────────────────────────── /api/ai/purchasing · audit · steward ─────────────────────────────

class PricelistRowIn(_Ignore):
    name: Optional[S500] = None
    code: Optional[CodeStr] = None
    pack: Optional[S200] = None
    unit: Optional[S50] = None
    price: LooseFloat = None
    moq: LooseFloat = None


class PricelistAnalyzeIn(BodyIn):
    vendor_id: Optional[IdStr] = ""
    attachment_id: Optional[IdStr] = None
    rows: Optional[list[PricelistRowIn]] = Field(None, max_length=2000)
    outlet_id: Optional[IdStr] = None


class AuditRunIn(BodyIn):
    days: _i(ge=1, le=3650) = None
    split_limit: _f(ge=0) = None


class StewardDeactivateIn(BodyIn):
    entity: Optional[S20] = ""
    id: Optional[IdStr] = ""
    keep_id: Optional[IdStr] = ""


# ───────────────────────────── /api/ai/knowledge · automations · inbox ─────────────────────────────

class MemoryIn(BodyIn):
    content: Optional[S20K] = ""
    kind: Optional[S50] = "fakta"
    scope: Optional[S50] = "pribadi"


class KnowledgeDocIn(BodyIn):
    attachment_id: Optional[IdStr] = ""
    title: Optional[S500] = None
    category: Optional[S50] = "lainnya"


class AutomationScheduleIn(BodyIn):
    freq: Optional[S20] = None
    time: Optional[S20] = None
    weekday: LooseInt = None
    day: LooseInt = None


class AutomationConditionIn(BodyIn):
    """`spec` = spesifikasi query_data (dataset + filter/agregasi) — divalidasi `datasets.run` (izin & field
    daftar-putih dataset) saat otomasi dibuat/diubah."""
    template: Optional[S50] = None
    spec: Optional[dict] = None
    op: Optional[S20] = None
    threshold: LooseFloat = None
    value_key: Optional[S100] = None
    unit: Optional[S20] = None
    label: Optional[S200] = None


class AutomationIn(BodyIn):
    """Buat/ubah otomasi. PATCH hanya `{enabled}` = aktif/nonaktif; field lain = ubah (digabung dengan isi lama).
    Aturan isi (freq, HH:MM, kind, op) tetap divalidasi `services/ai/automations._validate`."""
    name: Optional[S200] = None
    kind: Optional[S20] = None
    schedule: Optional[AutomationScheduleIn] = None
    channels: Optional[list[S20]] = Field(None, max_length=5)
    fallback: Optional[list[S20]] = Field(None, max_length=4, description="Kanal cadangan berurutan bila kanal utama gagal")
    priority: Optional[Literal["normal", "kritis"]] = Field(None, description="kritis = tetap dikirim saat jam tenang")
    enabled: Optional[bool] = None
    scope: Optional[AgentScopeIn] = None
    instruction: Optional[S5000] = None
    monitor: Optional[bool] = None
    condition: Optional[AutomationConditionIn] = None


class InboxStatusIn(BodyIn):
    status: Optional[S20] = ""


# ───────────────────────────── /api/imports (Impor Cerdas) ─────────────────────────────

class ImportOptionsIn(BodyIn):
    """Opsi batch (disimpan di `import_batches.options`, sebagian di resep). Kunci lain dulu ikut tersimpan."""
    outlet_id: Optional[IdStr] = None
    channel: Optional[S50] = None
    bank_account_id: Optional[IdStr] = None
    cutoff_hour: _i(ge=0, le=23) = None
    default_bucket: Optional[S20] = None
    date_order: Optional[S20] = None
    decimal: Optional[S20] = None
    year_hint: _i(ge=1990, le=2100) = None
    day_actions: Optional[dict[str, Optional[S20]]] = None
    allow_duplicate_file: Optional[bool] = None
    opening_date: OptDate = None
    post_gl: Optional[bool] = None
    purchase_mode: Optional[S20] = None
    similar_action: Optional[S20] = None
    period: Optional[S20] = None


class ImportCreateIn(BodyIn):
    attachment_id: Optional[IdStr] = ""
    target: Optional[S50] = None
    options: Optional[ImportOptionsIn] = None


class ImportUpdateIn(BodyIn):
    mapping: Optional[dict[str, Optional[S100]]] = None
    options: Optional[ImportOptionsIn] = None
    value_maps: Optional[dict[S50, dict[str, Optional[IdStr]]]] = None
    sheet: Optional[S200] = None
    header_row: _i(ge=0, le=1000) = None
    target: Optional[S50] = None
    source: Optional[S100] = None


class ImportCommitIn(BodyIn):
    """Route uang (menyimpan transaksi/jurnal saldo awal)."""
    save_recipe: Optional[bool] = True
    recipe_name: Optional[S200] = None


# ───────────────────────────── /api/wa (bot WhatsApp) ─────────────────────────────

class WaPinIn(BodyIn):
    pin: Optional[Annotated[str, BeforeValidator(_num_str), StringConstraints(strip_whitespace=True, max_length=20)]] = ""


class WaMeIn(BodyIn):
    notify: Optional[bool] = None


class WaTestIn(BodyIn):
    to: Optional[Annotated[str, BeforeValidator(_num_str), StringConstraints(strip_whitespace=True, max_length=40)]] = ""
    text: Optional[S2000] = None


def dump_set(m) -> Optional[dict]:
    """Dict field yang DIKIRIM klien (termasuk null eksplisit) — semantik `payload` dict lama untuk service yang
    memeriksa keberadaan kunci (`"x" in patch`, `{**lama, **baru}`)."""
    return None if m is None else m.model_dump(exclude_unset=True, by_alias=False)
