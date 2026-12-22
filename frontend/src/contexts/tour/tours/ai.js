/** Halaman Asisten AI & Data (Admin › Asisten AI & Data, route /ai/*). Chat ada di Beranda (tour `ai-assistant`). */

// ─── Impor Cerdas (/ai/import) ───────────────────────────────────────
const aiImportTour = {
  name: "Impor Cerdas",
  description: "Unggah ekspor POS, delivery, rekap Excel, atau mutasi bank — AI memetakan & mengecek sebelum disimpan.",
  steps: [
    { target: "[data-testid='import-page']", title: "Impor Cerdas", content: "Unggah file apa adanya (POS, GoFood/GrabFood/ShopeeFood, rekap Excel, mutasi bank, master data, saldo awal). AI **memetakan kolom menurut nama & isi**, membersihkan, dan mengecek duplikasi.", placement: "center", disableBeacon: true, variant: "hero" },
    { target: "[data-testid='import-upload-card']", title: "Unggah file", content: "Pilih **jenis data**, lalu tarik file ke sini. Belum ada data yang disimpan sampai Anda menekan **Impor** di pratinjau.", placement: "bottom" },
    { target: "[data-testid='import-history']", title: "Riwayat & rollback", content: "Batch impor sebelumnya — buka untuk melihat hasil, atau **rollback** bila ada yang salah.", placement: "top", variant: "tip" },
  ],
};

// ─── Monitor & Otomasi (/ai/automations) ─────────────────────────────
const aiAutomationsTour = {
  name: "Monitor & Otomasi",
  description: "Laporan terjadwal & pemantauan kondisi oleh Asisten AI.",
  steps: [
    { target: "[data-testid='ai-automations-page']", title: "Monitor & Otomasi", content: "Minta AI mengirim **laporan terjadwal** atau **memantau kondisi** (mis. food cost > 35%). Otomasi berjalan dengan izin Anda sebagai pembuat.", placement: "center", disableBeacon: true, variant: "hero" },
    { target: "[data-testid='automation-add']", title: "Buat otomasi", content: "Tulis instruksi dengan bahasa biasa dan atur jadwal & saluran kirim. Jenis **Kondisi** mengecek data tanpa biaya AI.", placement: "left" },
    { target: "[data-testid='automation-table-card']", title: "Daftar otomasi", content: "Status run terakhir & jadwal berikutnya. **Jalankan** sekarang, matikan lewat sakelar Aktif, atau buka ⋯ untuk riwayat & ubah.", placement: "top" },
    { target: "[data-testid='automation-quiet-hours']", title: "Jam tenang", content: "Tahan notifikasi non-kritis di luar jam kerja.", placement: "left", variant: "tip" },
  ],
};

// ─── Memori & Pengetahuan (/ai/knowledge) ────────────────────────────
const aiKnowledgeTour = {
  name: "Memori & Pengetahuan",
  description: "Yang diingat & dirujuk Asisten AI: memori, dokumen SOP/kontrak, catatan riset, dan privasi.",
  steps: [
    { target: "[data-testid='ai-knowledge-page']", title: "Memori & Pengetahuan", content: "Hal yang **diingat** Asisten AI dan **dokumen** yang dirujuknya saat menjawab.", placement: "center", disableBeacon: true, variant: "hero" },
    { target: "[data-testid='kb-tabs']", title: "Bagian", content: "**Memori** (preferensi, aturan, target), **Dokumen** (SOP, kontrak, kebijakan), **Catatan riset**, dan **Privasi** (unduh/hapus data AI Anda).", placement: "bottom" },
    { target: "[data-testid='mem-add']", title: "Tambah memori", content: "Atau cukup katakan \"ingat bahwa…\" di percakapan. Memori perusahaan berlaku untuk semua pengguna.", placement: "left", variant: "tip" },
  ],
};

// ─── WhatsApp (/ai/whatsapp) ─────────────────────────────────────────
const aiWhatsAppTour = {
  name: "WhatsApp",
  description: "Pakai Asisten AI dari HP: tanya data, kirim foto, terima laporan, setujui usulan dengan PIN.",
  steps: [
    { target: "[data-testid='wa-page']", title: "Asisten AI di WhatsApp", content: "Tanya data, kirim foto struk/file, terima laporan, dan setujui usulan aksi dari HP.", placement: "center", disableBeacon: true, variant: "hero" },
    { target: "[data-testid='wa-link']", title: "Hubungkan nomor", content: "Dapatkan kode **LINK**, lalu kirim dari WhatsApp Anda ke nomor bot.", placement: "left" },
    { target: "[data-testid='wa-security-card']", title: "PIN & notifikasi", content: "**PIN 6 digit** wajib untuk menyetujui aksi lewat WhatsApp; aksi bernilai besar tetap lewat aplikasi.", placement: "top" },
    { target: "[data-testid='wa-commands']", title: "Perintah", content: "Daftar perintah yang bisa dikirim ke bot.", placement: "top", variant: "tip" },
  ],
};

// ─── Kualitas Data (/ai/data-quality) ────────────────────────────────
const aiDataQualityTour = {
  name: "Kualitas Data",
  description: "Item & supplier ganda dan data master yang belum lengkap — dicek AI Data Steward.",
  steps: [
    { target: "[data-testid='ai-data-quality-page']", title: "Kualitas Data", content: "AI Data Steward mencari **data ganda** (nama, NPWP, rekening, telepon) dan data master yang **belum lengkap**.", placement: "center", disableBeacon: true, variant: "hero" },
    { target: "[data-testid='dq-entity']", title: "Jenis data", content: "Periksa **Item** atau **Supplier**.", placement: "bottom" },
    { target: "[data-testid='dq-duplicates']", title: "Data ganda", content: "Tiap kelompok berisi record kembar (yang tebal dipertahankan) beserta pemakaiannya, alasan, dan saran tindak lanjut.", placement: "top" },
    { target: "[data-testid='dq-incomplete-card']", title: "Belum lengkap", content: "Field yang belum diisi — lengkapi lewat **Buka master data**.", placement: "top", variant: "tip" },
  ],
};

// ─── Pemakaian & Pengaturan AI (/ai/settings) ────────────────────────
const aiSettingsTour = {
  name: "Pemakaian & Pengaturan AI",
  description: "Tombol darurat, anggaran & batas biaya, override per peran, suara, dan kesehatan AI.",
  steps: [
    { target: "[data-testid='ai-settings-page']", title: "Pengaturan AI", content: "Kendali Asisten AI untuk seluruh perusahaan: biaya, kebijakan, dan kesehatan layanan.", placement: "center", disableBeacon: true, variant: "hero" },
    { target: "[data-testid='ai-usage-kpi']", title: "Pemakaian bulan ini", content: "Biaya, jumlah panggilan, dan token — dibandingkan dengan anggaran bulanan.", placement: "bottom" },
    { target: "[data-testid='ai-health-card']", title: "Kesehatan", content: "Status AI, run gagal 24 jam, latensi model, dan koneksi WhatsApp.", placement: "top" },
    { target: "[data-testid='ai-policy-card']", title: "Kebijakan", content: "**Tombol darurat** (matikan AI), izinkan usulan aksi tulis, anggaran, mode latihan, penyamaran data pribadi, dan retensi.", placement: "top" },
    { target: "[data-testid='ai-voice-card']", title: "Suara", content: "Mesin dikte & pembaca jawaban (server bila diisi, selain itu browser). Persetujuan aksi tetap lewat klik.", placement: "top" },
    { target: "[data-testid='ai-policy-save']", title: "Simpan", content: "Perubahan berlaku untuk semua pengguna dan tersimpan sebagai **versi baru** kebijakan.", placement: "top", variant: "tip" },
  ],
};

export { aiImportTour, aiAutomationsTour, aiKnowledgeTour, aiWhatsAppTour, aiDataQualityTour, aiSettingsTour };
