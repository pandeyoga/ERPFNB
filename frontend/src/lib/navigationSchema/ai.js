/** navigationSchema/ai.js — Asisten AI TIDAK lagi punya grup menu sendiri (audit 30 Nov, F1: AI-native).
 *  - Percakapan, Dashboard & Dokumen AI → Beranda (/erp) + panel "Hasil"; /ai/* lama dialihkan.
 *  - Persetujuan AI → Pusat Persetujuan (tab "Usulan AI").
 *  - Pengaturan, Otomasi, Pengetahuan, WhatsApp, Impor Cerdas, Kualitas Data → Admin › "Asisten AI & Data"
 *    (navigationSchema/admin.js) + pintasan di Beranda untuk pengguna non-admin.
 *  Portal "ai" tetap ada di PORTALS untuk routing (/ai/*), tetapi disembunyikan dari sidebar (lib/unifiedNav.js). */

export const aiNav = {
  id: "ai",
  name: "Asisten AI",
  sections: [],
};
