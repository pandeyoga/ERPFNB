/** Owner portal tour definitions — Full coverage.
 * Phase D Hardening: replaced body targets with stable data-testid anchors.
 */

// ─── Owner Home ────────────────────────────────────────────────────
const ownerHomeTour = {
  name: "Owner Cockpit",
  description: "Cash, profit walk, approvals — semua di satu layar.",
  steps: [
    {
      target: "[data-testid='owner-cockpit-page']",
      title: "Owner Cockpit",
      content: "Dashboard khusus pemilik: **cash position, profit walk, period compare, approvals**. Dioptimalkan untuk penggunaan mobile.",
      placement: "top",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='owner-kpi-row']",
      title: "KPI Summary",
      content: "KPI kritis harian: **Saldo kas & bank** (menurut pembukuan), **Revenue MTD**, **AP 7 Hari**, **Anomali**. Klik untuk drill-down.",
      placement: "bottom",
    },
    {
      target: "[data-testid='owner-mid-row']",
      title: "Quick Shortcuts",
      content: "Akses cepat ke modul yang paling sering digunakan owner:\n\n\u2022 **Cash Position** — posisi kas sekarang\n\u2022 **My Approvals** — approve PR/PO/Payment\n\u2022 **AI Assistant** — tanya AI tentang bisnis\n\u2022 **Daily Briefing** — ringkasan otomatis pagi hari",
      placement: "top",
    },
    {
      target: "[data-testid='owner-bottom-row']",
      title: "Sales Analytics",
      content: "Klik **Sales Analytics** untuk analisis lengkap dengan filter periode, brand, dan outlet.",
      placement: "top",
      variant: "tip",
    },
  ],
};

// ─── Owner Cash Position ─────────────────────────────────────────────────
const ownerCashPositionTour = {
  name: "Cash Position",
  description: "Lihat saldo kas group menurut pembukuan dan ramalan ke depan.",
  steps: [
    {
      target: "[data-testid='cash-position-page']",
      title: "Cash Position",
      content: "**Saldo kas group** menurut pembukuan: bank, kas di tangan, dan petty cash semua toko. Uang toko yang terlalu lama belum masuk bank diberi peringatan.",
      placement: "top",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='cash-kpi-strip']",
      title: "Komposisi Kas",
      content: "\u2022 **Bank** — saldo rekening di pembukuan; di bawahnya saldo menurut bank dan selisihnya\n\u2022 **Kas di tangan** — uang tunai toko yang belum disetor\n\u2022 **Petty Cash** — kas kecil di tiap outlet\n\u2022 **E-Wallet** — GoPay/OVO/QRIS business\n\nTotal berubah setiap ada jurnal yang diposting.",
      placement: "bottom",
    },
    {
      target: "[data-testid='cash-kpi-runway']",
      title: "Runway",
      content: "Berapa hari kas cukup untuk beban harian **bila tidak ada penjualan**. Merah = kurang dari 14 hari. Ramalan dengan perkiraan penjualan ada di grafik di bawahnya.",
      placement: "bottom",
      variant: "tip",
    },
  ],
};

// ─── Owner Approvals ─────────────────────────────────────────────────
const ownerApprovalsTour = {
  name: "My Approvals — Setujui dari Mobile",
  description: "Approve PR, PO, dan Payment Request langsung dari perangkat mobile.",
  steps: [
    {
      target: "[data-testid='owner-cockpit-page']",
      title: "My Approvals",
      content: "Semua **request yang menunggu approval** dari Owner. Tersedia di mobile untuk approve kapan saja, dari mana saja.",
      placement: "top",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='owner-kpi-row']",
      title: "Prioritas Approval",
      content: "\u2022 \ud83d\udd34 **Merah** — sudah >2 hari atau nilai >50 juta\n\u2022 \ud83d\udfe1 **Kuning** — >1 hari atau nilai 10–50 juta\n\u2022 \ud83d\udfe2 **Hijau** — baru, nilai normal",
      placement: "bottom",
    },
    {
      target: "[data-testid='owner-mid-row']",
      title: "Approve & Reject",
      content: "Klik **Setujui** atau **Tolak** langsung dari daftar. Bisa tambah catatan jika reject. Owner mendapat notifikasi Telegram otomatis untuk item urgent.",
      placement: "top",
      variant: "tip",
    },
  ],
};



// ─── Owner Digest Settings ────────────────────────────────────────────
const ownerDigestSettingsTour = {
  name: "Pengaturan Daily Briefing",
  description: "Atur pengiriman ringkasan harian via Telegram & kelola langganan.",
  steps: [
    {
      target: "[data-testid='digest-settings-page']",
      title: "Pengaturan Briefing",
      content: "Konfigurasi **AI Daily Briefing** — ringkasan bisnis harian dikirim otomatis ke Anda.",
      placement: "center",
      disableBeacon: true,
      variant: "hero",
    },
    {
      target: "[data-testid='telegram-setup-card']",
      title: "Hubungkan Telegram",
      content: "Sambungkan **Telegram** agar briefing & alert penting masuk langsung ke chat Anda.",
      placement: "bottom",
    },
    {
      target: "[data-testid='digest-subscriptions-card']",
      title: "Kelola Langganan",
      content: "Atur **siapa menerima** briefing dan **jam pengiriman**. Tiap penerima bisa beda preferensi.",
      placement: "top",
    },
    {
      target: "[data-testid='owner-send-now']",
      title: "Kirim Sekarang",
      content: "Uji konfigurasi dengan **kirim briefing sekarang** — pastikan format & target sudah benar.",
      placement: "left",
      variant: "tip",
    },
  ],
};

export {
  ownerHomeTour,
  ownerCashPositionTour,
  ownerApprovalsTour,
  ownerDigestSettingsTour,
};
