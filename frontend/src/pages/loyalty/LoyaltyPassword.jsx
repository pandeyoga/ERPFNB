/** Sandi member lewat tautan WhatsApp (M-289). Tanpa tautan: minta tautan ("Lupa sandi"). Dengan tautan: buat sandi. */
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import axios from "axios";
import { Loader2 } from "lucide-react";
import { toast } from "sonner";
import { errMsg } from "@/lib/api";
import { PASSWORD_HINT, passwordProblem } from "@/lib/passwordRules";

const API_URL = process.env.REACT_APP_BACKEND_URL || "";
const muted = { color: "rgba(240,234,224,0.6)" };

function Field({ label, id, ...props }) {
  return (
    <div className="space-y-1.5">
      <label htmlFor={id} className="text-xs font-medium tracking-wide uppercase" style={muted}>{label}</label>
      <input id={id} data-testid={id} className="loyalty-input w-full h-11 px-4 text-sm" required {...props} />
    </div>
  );
}

function Submit({ loading, children }) {
  return (
    <button type="submit" disabled={loading} className="loyalty-btn-gold w-full h-12 text-sm" data-testid="loyalty-password-submit">
      {loading ? <Loader2 className="h-4 w-4 animate-spin mx-auto" aria-label="Memproses" /> : children}
    </button>
  );
}

export default function LoyaltyPassword() {
  // Rahasia di belakang tanda # tidak ikut terkirim ke log server; dibaca sekali lalu dihapus dari alamat & riwayat browser.
  const [link, setLink] = useState(() => window.location.hash.slice(1));
  const [phone, setPhone] = useState("");
  const [pw, setPw] = useState("");
  const [again, setAgain] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [answer, setAnswer] = useState(null);

  useEffect(() => {
    if (window.location.hash) window.history.replaceState(window.history.state, "", window.location.pathname);
    const prev = document.body.style.background;
    document.body.style.background = "#0D0B07";
    return () => { document.body.style.background = prev; };
  }, []);

  const send = async (url, body, onOk) => {
    setError(""); setLoading(true);
    try { onOk((await axios.post(`${API_URL}/api/loyalty/password/${url}`, body, { withCredentials: true })).data); }
    catch (e) { setError(errMsg(e, "Belum berhasil")); }
    finally { setLoading(false); }
  };

  const askLink = (e) => {
    e.preventDefault();
    send("forgot", { phone: phone.trim() }, (d) => setAnswer(d.data));
  };
  const savePassword = (e) => {
    e.preventDefault();
    const problem = passwordProblem(pw) || (pw !== again ? "Kedua sandi belum sama" : "");
    if (problem) { setError(problem); return; }
    // muat penuh: sesi baru dibaca ulang dari cookie
    send("set", { link, new_password: pw }, () => { toast.success("Sandi tersimpan. Selamat datang!"); window.location.assign("/loyalty"); });
  };

  return (
    <div className="loyalty-theme min-h-screen flex items-center justify-center p-6" style={{ background: "#0D0B07", color: "#F0EAE0" }}>
      <div className="w-full max-w-md loyalty-glass rounded-2xl p-6 sm:p-8 space-y-5" data-testid="loyalty-password-page">
        <div>
          <h1 className="font-['Cormorant_Garamond'] text-3xl font-semibold">{link ? "Buat Sandi" : "Lupa Sandi"}</h1>
          <p className="text-sm mt-1" style={muted}>
            {link ? "Sandi ini dipakai untuk masuk dengan nomor HP Anda." : "Masukkan nomor HP yang terdaftar sebagai member. Tautannya kami kirim ke WhatsApp nomor itu."}
          </p>
        </div>
        {error && (
          <p className="p-3 rounded-xl text-sm" role="alert" data-testid="loyalty-password-error"
            style={{ background: "rgba(224,107,90,0.12)", border: "1px solid rgba(224,107,90,0.25)", color: "#E88A7A" }}>{error}</p>
        )}
        {link ? (
          <form onSubmit={savePassword} className="space-y-4">
            <Field label="Sandi baru" id="loyalty-new-password" type="password" autoComplete="new-password" value={pw} onChange={(e) => setPw(e.target.value)} />
            <p className="text-xs" style={muted}>{PASSWORD_HINT}</p>
            <Field label="Ketik ulang sandi" id="loyalty-new-password-again" type="password" autoComplete="new-password" value={again} onChange={(e) => setAgain(e.target.value)} />
            <Submit loading={loading}>Simpan sandi</Submit>
            <button type="button" className="text-sm underline" style={{ color: "#C9A876" }} onClick={() => { setLink(""); setError(""); }}>Minta tautan baru</button>
          </form>
        ) : answer ? (
          <p className="text-sm" role="status" data-testid="loyalty-forgot-answer">{answer.message}</p>
        ) : (
          <form onSubmit={askLink} className="space-y-4">
            <Field label="Nomor HP" id="loyalty-forgot-phone" type="tel" autoComplete="tel" placeholder="081234567890" value={phone} onChange={(e) => setPhone(e.target.value)} />
            <Submit loading={loading}>Kirim tautan ke WhatsApp</Submit>
          </form>
        )}
        <Link to="/loyalty/login" className="block text-sm underline" style={{ color: "#C9A876" }}>Kembali ke halaman masuk</Link>
      </div>
    </div>
  );
}
