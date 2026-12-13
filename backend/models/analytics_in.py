"""Body route analitik & kanal: Anomali, Forecast guard, digest Owner, webhook Telegram (P3 / G9).

Dulu `payload: dict` mentah (field apa pun diteruskan; `days: null` → `int(None)` galat 500). Kini model daftar-putih
(`BodyIn`, `extra="forbid"`) dengan tipe longgar sesuai klien hari ini (cek: frontend/src AnomalyFeed,
ThresholdSettingsDialog, AnomalyDetection, ForecastGuardBanner, DigestSettings; tes `test_threshold_wht_p2.py`,
`test_public_forms_and_bot_channels.py`). Aturan isi tetap di service (`business_rules` validasi ambang, `triage_event`,
`check_expense`, `upsert_subscription`).
"""
from typing import Annotated, Optional

from pydantic import BaseModel, ConfigDict, Field

from models.ai_in import S20, S50, S200, S2000, CodeStr, IdStr, _i
from models.money_in import BodyIn, OptDate

_Num = Optional[Annotated[float, Field(allow_inf_nan=False)]]


# ───────────────────────────── /api/anomalies ─────────────────────────────

class DetectorThresholdIn(BodyIn):
    """Ambang satu detektor (kunci = `DEFAULT_THRESHOLDS` + pedoman numerik `_validate_anomaly_threshold_policy`)."""
    enabled: Optional[bool] = None
    sigma_mild: _Num = None
    sigma_severe: _Num = None
    pct_mild: _Num = None
    pct_severe: _Num = None
    days_mild: _Num = None
    days_severe: _Num = None
    window_days: _Num = None
    min_points: _Num = None
    rolling_window_days: _Num = None


class ThresholdRuleDataIn(BodyIn):
    sales_deviation: Optional[DetectorThresholdIn] = None
    vendor_price_spike: Optional[DetectorThresholdIn] = None
    vendor_leadtime: Optional[DetectorThresholdIn] = None
    ap_cash_spike: Optional[DetectorThresholdIn] = None


class ThresholdUpsertIn(BodyIn):
    scope_type: Optional[S20] = "group"
    scope_id: Optional[IdStr] = "*"
    rule_data: Optional[ThresholdRuleDataIn] = None
    name: Optional[S200] = None


class AnomalyScanIn(BodyIn):
    as_of_date: OptDate = None
    days: _i(ge=1, le=366) = 7
    period: Optional[S20] = None


class AnomalyTriageIn(BodyIn):
    status: Optional[S50] = "acknowledged"
    note: Optional[S2000] = None
    assigned_to: Optional[IdStr] = None


# ───────────────────────────── /api/forecasting ─────────────────────────────

class GuardCheckIn(BodyIn):
    amount: _Num = 0
    outlet_id: Optional[IdStr] = None
    brand_id: Optional[IdStr] = None
    kind: Optional[S20] = "expense"
    period: Optional[S20] = None
    method: Optional[S50] = "hybrid"


# ───────────────────────────── /api/owner ─────────────────────────────

class DigestSubscriptionIn(BodyIn):
    channel: S20
    target: CodeStr   # chat_id Telegram / email / nomor WA (≤ 200 karakter); angka → teks
    enabled: Optional[bool] = True
    schedule_cron: Optional[S50] = "0 6 * * *"


# ───────────────────────────── /api/telegram ─────────────────────────────

class _Provider(BaseModel):
    """Payload milik provider (Telegram Bot API): bentuknya ditentukan Telegram dan bertambah tanpa pemberitahuan, jadi
    hanya field yang DIPAKAI dideklarasikan; sisanya dibuang (`extra="ignore"`), tidak pernah disimpan."""
    model_config = ConfigDict(extra="ignore")


class TelegramMessageIn(_Provider):
    """Message/channel_post — dipakai `telegram_service.parse_webhook_update` (chat.id, text, from)."""
    model_config = ConfigDict(extra="ignore", populate_by_name=True)
    message_id: Optional[int] = None
    chat: Optional[dict] = None
    text: Optional[Annotated[str, Field(max_length=10_000)]] = None
    from_: Optional[dict] = Field(None, alias="from")


class TelegramUpdateIn(_Provider):
    """Update Telegram (POST /api/telegram/webhook). Keaslian TIDAK dari body: header rahasia
    `X-Telegram-Bot-Api-Secret-Token` diverifikasi di router (S-12) sebelum isi diproses."""
    update_id: Optional[int] = None
    message: Optional[TelegramMessageIn] = None
    channel_post: Optional[TelegramMessageIn] = None

    def as_update(self) -> dict:
        """Dict bentuk Telegram (kunci `from`, tanpa field kosong) untuk `parse_webhook_update`."""
        return self.model_dump(by_alias=True, exclude_none=True)
