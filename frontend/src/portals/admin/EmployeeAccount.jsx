/** M-339: tautan akun pengguna ↔ karyawan di formulir & tabel Karyawan (MasterData `employees`).
 *  Tanpa tautan, karyawan tidak bisa mengajukan cuti/kasbon/lembur atau melihat slip gaji di Pengajuan Saya.
 *  Satu akun hanya untuk satu karyawan — server menolak ganda; di sini akun yang sudah dipakai tidak bisa dipilih. */
import { useQuery } from "@tanstack/react-query";
import api, { unwrap } from "@/lib/api";
import { Label } from "@/components/ui/label";
import SimpleSelect from "@/components/shared/SimpleSelect";
import StatusPill from "@/components/shared/StatusPill";

export function AccountCell({ summary }) {
  if (summary === undefined) return <span className="text-muted-foreground">—</span>;   // tanpa izin baca data karyawan
  if (!summary) return <StatusPill status="warn" label="Belum tertaut" />;
  return (
    <span>
      {summary.email || summary.name}
      {!summary.active && <span className="text-xs text-amber-800 dark:text-amber-400"> · akun nonaktif</span>}
    </span>
  );
}

export function AccountField({ field, value, employee, onChange }) {
  const { data: accounts = [], isError } = useQuery({
    queryKey: ["master", "employees", "accounts"],
    queryFn: async () => unwrap(await api.get("/hr/employee-accounts", { scope: false })) || [],
    staleTime: 0,
  });
  const usedByOther = (a) => a.employee && a.employee.id !== employee?.id;
  const label = (a) => `${a.name || a.email}${a.name && a.email ? ` · ${a.email}` : ""}`;
  const free = accounts.filter((a) => !usedByOther(a));
  const used = accounts.filter(usedByOther);
  const summary = employee?.account_summary;
  // akun tertaut yang tidak ada di daftar (nonaktif / di luar toko HR) tetap terlihat, bukan tampak kosong
  const missing = value && !accounts.some((a) => a.id === value);
  const help = isError ? "Daftar akun gagal dimuat — muat ulang halaman."
    : !value && summary?.via === "email" ? `Sudah tertaut lewat email ${summary.email}. Pilih akun bila ingin memastikan.`
    : "Dipakai karyawan untuk mengajukan cuti, kasbon, lembur, dan melihat slip gaji. Satu akun hanya untuk satu karyawan. "
      + "Belum ada akunnya? Minta Admin membuat di Admin › Pengguna.";
  return (
    <div className="space-y-1.5">
      <Label className="text-xs md:text-sm font-medium" htmlFor="master-field-user_id">{field.label}</Label>
      <SimpleSelect
        id="master-field-user_id"
        value={value || ""}
        onValueChange={(v) => onChange(v || null)}
        options={[
          { value: "", label: "— belum tertaut —" },
          ...(missing ? [{ value, label: summary?.email || "Akun saat ini" }] : []),
          ...free.map((a) => ({ value: a.id, label: label(a) })),
          ...used.map((a) => ({ value: a.id, disabled: true,
            label: `${label(a)} — dipakai ${[a.employee.code, a.employee.full_name].filter(Boolean).join(" ")}` })),
        ]}
        className="glass-input w-full"
        ariaLabel={field.label}
        testId="master-field-user_id"
      />
      <p className="text-xs text-muted-foreground">{help}</p>
    </div>
  );
}
