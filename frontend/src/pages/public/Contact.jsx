import { useEffect, useState } from "react";
import { motion } from "framer-motion";
import { Mail, Phone, MapPin, Send } from "lucide-react";
import PageSEO from "@/components/shared/PageSEO";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Label } from "@/components/ui/label";

const EMPTY = { name: "", phone: "", email: "", outlet_id: "", subject: "", message: "", fax: "" };
const label = "text-[#1C1510]/70 text-xs";
const field = "bg-white border-[#1C1510]/20 text-[#1C1510] placeholder:text-[#1C1510]/40 h-11";

export default function Contact() {
  const [form, setForm] = useState(EMPTY);
  const [outlets, setOutlets] = useState([]);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [sent, setSent] = useState(false);
  const set = (k) => (e) => setForm((f) => ({ ...f, [k]: e.target.value }));

  useEffect(() => {     // gagal dimuat → pilihan toko tidak tampil, pesannya menjadi pesan umum
    fetch("/api/public/outlets").then((r) => r.json()).then((d) => setOutlets(Array.isArray(d.data) ? d.data : [])).catch(() => setOutlets([]));
  }, []);

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!form.phone.trim() && !form.email.trim()) { setError("Isi nomor WhatsApp atau email, supaya kami bisa membalas."); return; }
    setSubmitting(true); setError("");
    try {
      const res = await fetch("/api/public/contact", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(Object.fromEntries(Object.entries(form).filter(([, v]) => v.trim()))) });
      const body = await res.json().catch(() => null);
      if (body?.data?.saved) { setSent(true); setForm(EMPTY); }        // hanya bila server menyimpannya
      else setError(res.status === 429 ? "Terlalu banyak pesan dari jaringan ini. Tunggu satu menit, lalu kirim lagi."
        : body?.errors?.[0]?.message || "Pesan belum terkirim karena ada gangguan di server. Coba lagi sebentar lagi.");
    } catch { setError("Pesan belum terkirim. Periksa koneksi internet Anda, lalu kirim lagi."); }
    finally { setSubmitting(false); }
  };

  return (
    <div className="min-h-screen" data-testid="contact-page">
      <PageSEO
        title="Hubungi Kami — FnB Group Bandung"
        description="Hubungi FnB Group Bandung untuk reservasi, partnership, event corporate, atau pertanyaan umum. Kami siap membantu."
        path="/contact"
        keywords="kontak FnB Group, reservasi restoran Bandung, partnership F&B, event corporate Bandung"
      />
      {/* Header */}
      <div className="pt-32 pb-12 px-6 lg:px-12 border-b border-[#1C1510]/10">
        <motion.div initial={{ opacity: 0, y: 20 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.8, ease: [0.16, 1, 0.3, 1] }}>
          <p className="text-[#1C1510]/40 text-[10px] tracking-[0.3em] uppercase mb-3" style={{ fontFamily: "'Azeret Mono', monospace" }}>Get In Touch</p>
          <h1 className="text-[#1C1510] leading-[0.88] tracking-[-0.03em]" style={{ fontFamily: "'Cormorant Garamond', serif", fontSize: "clamp(52px, 7vw, 96px)", fontWeight: 600 }}>Contact Us</h1>
        </motion.div>
      </div>

      <div className="max-w-screen-xl mx-auto px-6 lg:px-12 py-16 grid lg:grid-cols-2 gap-16">
        {/* Form */}
        {sent ? (
          <div className="space-y-4" role="status" data-testid="contact-form-sent">
            <h2 className="text-[#1C1510] text-2xl font-semibold">Pesan Anda sudah kami terima</h2>
            <p className="text-[#1C1510]/70 text-sm">Tim kami akan membalas lewat nomor WhatsApp atau email yang Anda tulis.</p>
            <button type="button" onClick={() => setSent(false)} className="text-sm underline text-[#1C1510]" data-testid="contact-form-again">Tulis pesan lain</button>
          </div>
        ) : (
        <motion.form onSubmit={handleSubmit} className="space-y-5" initial={{ opacity: 0, y: 20 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.7, delay: 0.1 }} data-testid="contact-form">
          <div className="space-y-1.5">
            <Label htmlFor="contact-name" className={label}>Nama</Label>
            <Input id="contact-name" value={form.name} onChange={set("name")} maxLength={120} autoComplete="name" className={field} required data-testid="contact-form-name-input" />
          </div>
          <div className="grid sm:grid-cols-2 gap-4">
            <div className="space-y-1.5">
              <Label htmlFor="contact-phone" className={label}>Nomor WhatsApp</Label>
              <Input id="contact-phone" type="tel" value={form.phone} onChange={set("phone")} maxLength={40} autoComplete="tel" placeholder="0812 3456 7890" className={field} data-testid="contact-form-phone-input" />
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="contact-email" className={label}>Email</Label>
              <Input id="contact-email" type="email" value={form.email} onChange={set("email")} maxLength={200} autoComplete="email" placeholder="email@anda.com" className={field} data-testid="contact-form-email-input" />
            </div>
          </div>
          <p className="text-[#1C1510]/70 text-xs">Isi salah satu, supaya kami bisa membalas.</p>
          {outlets.length > 0 && (
            <div className="space-y-1.5">
              <Label htmlFor="contact-outlet" className={label}>Toko</Label>
              <select id="contact-outlet" value={form.outlet_id} onChange={set("outlet_id")} className={`${field} w-full rounded-md border px-3 text-sm`} data-testid="contact-form-outlet-select">
                <option value="">Pertanyaan umum, bukan untuk toko tertentu</option>
                {outlets.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
              </select>
            </div>
          )}
          <div className="space-y-1.5">
            <Label htmlFor="contact-subject" className={label}>Perihal</Label>
            <Input id="contact-subject" value={form.subject} onChange={set("subject")} maxLength={150} placeholder="Apa yang ingin Anda sampaikan?" className={field} required data-testid="contact-form-subject-input" />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="contact-message" className={label}>Pesan</Label>
            <Textarea id="contact-message" value={form.message} onChange={set("message")} maxLength={3000} rows={6} className={`${field} h-auto resize-none`} required data-testid="contact-form-message-textarea" />
          </div>
          {/* jebakan robot: tidak terlihat, tidak terbaca pembaca layar, tidak bisa difokus */}
          <input type="text" name="fax" value={form.fax} onChange={set("fax")} tabIndex={-1} autoComplete="off" aria-hidden="true" className="hidden" />
          {error && <p role="alert" className="text-sm text-red-700" data-testid="contact-form-error">{error}</p>}
          <motion.button type="submit" disabled={submitting}
            className="flex items-center gap-2 px-7 py-3.5 bg-[#1C1510] text-white text-sm font-medium rounded-full hover:bg-[#1C1510]/85 disabled:opacity-60 transition-colors"
            whileHover={{ y: -1 }} whileTap={{ scale: 0.98 }}
            data-testid="contact-form-submit-button"
          >
            {submitting ? <><div className="h-4 w-4 rounded-full border-2 border-white/30 border-t-white animate-spin" />Mengirim...</> : <>Kirim pesan<Send className="h-4 w-4" /></>}
          </motion.button>
        </motion.form>
        )}

        {/* Info */}
        <motion.div className="space-y-5" initial={{ opacity: 0, y: 20 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.7, delay: 0.2 }}>
          {[
            { icon: Mail, label: "Email", value: "hello@fnbgroup.id", href: "mailto:hello@fnbgroup.id" },
            { icon: Phone, label: "Phone", value: "+62 21 5798 0000", href: "tel:+622157980000" },
            { icon: MapPin, label: "HQ", value: "Jl. Jend. Sudirman Kav 21, Jakarta Selatan 12920", href: "#" },
          ].map((c, i) => (
            <a key={i} href={c.href} className="flex items-start gap-4 p-5 rounded-xl border border-[#1C1510]/12 bg-white hover:border-[#1C1510]/20 hover:bg-[#F0EAE0] transition-all group block">
              <div className="h-10 w-10 rounded-xl bg-[#F0EAE0] border border-[#1C1510]/10 flex items-center justify-center flex-shrink-0">
                <c.icon className="h-4.5 w-4.5 text-[#C8A96E]" />
              </div>
              <div>
                <p className="text-[#1C1510]/40 text-[9px] tracking-wider uppercase mb-1" style={{ fontFamily: "'Azeret Mono', monospace" }}>{c.label}</p>
                <p className="text-[#1C1510]/70 text-sm group-hover:text-[#1C1510] transition-colors">{c.value}</p>
              </div>
            </a>
          ))}

          {/* Hours */}
          <div className="p-5 rounded-xl border border-[#1C1510]/12 bg-white">
            <p className="text-[#1C1510]/40 text-[9px] tracking-wider uppercase mb-4" style={{ fontFamily: "'Azeret Mono', monospace" }}>Office Hours</p>
            {[{day:"Senin – Jumat",h:"09:00 – 18:00"},{day:"Sabtu",h:"10:00 – 15:00"},{day:"Minggu",h:"Tutup"}].map((row)=>(
              <div key={row.day} className="flex justify-between py-1.5 border-b border-[#1C1510]/5 last:border-0">
                <span className="text-[#1C1510]/50 text-sm">{row.day}</span>
                <span className={`text-sm ${row.h === "Tutup" ? "text-[#1C1510]/30" : "text-[#1C1510]/70"}`}>{row.h}</span>
              </div>
            ))}
          </div>
        </motion.div>
      </div>
    </div>
  );
}
