/** Isi satu entri Audit Log: alasan dan nilai sebelum → sesudah (dulu tabel hanya menyebut aksinya). */

const HIDDEN = new Set(["_id", "id", "updated_at", "updated_by", "created_at", "created_by"]);

/** Cermin sen (`amount_sen`) tidak ditampilkan: nilainya sama dengan `amount`. */
const visible = (key, all) => !HIDDEN.has(key) && !(key.endsWith("_sen") && all.has(key.slice(0, -4)));

const isObj = (v) => v && typeof v === "object" && !Array.isArray(v);

/** Field yang berubah: [{ key, before, after }]. Salah satu sisi kosong = semua isian sisi lain. */
export function auditChanges(before, after) {
  const b = isObj(before) ? before : {};
  const a = isObj(after) ? after : {};
  const keys = new Set([...Object.keys(b), ...Object.keys(a)]);
  // Log lama kadang hanya mencatat field yang diubah di `after`; field yang hanya ada di `before` bukan perubahan.
  const both = isObj(before) && isObj(after);
  return [...keys].filter((k) => visible(k, keys) && (!both || k in a) && JSON.stringify(b[k]) !== JSON.stringify(a[k]))
    .map((key) => ({ key, before: b[key], after: a[key] }));
}

function show(v) {
  if (v === undefined || v === null || v === "") return "kosong";
  if (v === true) return "ya";
  if (v === false) return "tidak";
  if (typeof v === "number") return v.toLocaleString("id-ID");
  const text = typeof v === "string" ? v : JSON.stringify(v);
  return text.length > 300 ? `${text.slice(0, 300)}…` : text;
}

export default function AuditDetail({ entry }) {
  const rows = auditChanges(entry.before, entry.after);
  const plain = [["Sebelum", entry.before], ["Sesudah", entry.after]].filter(([, v]) => v != null && !isObj(v));
  return (
    <div className="space-y-2 text-sm" data-testid={`audit-detail-${entry.id}`}>
      <div className="text-xs text-muted-foreground break-all">{entry.entity_type} · {entry.entity_id || "tanpa ID"}</div>
      {entry.reason && <div><span className="font-medium">Alasan:</span> {entry.reason}</div>}
      {plain.map(([label, v]) => <div key={label}><span className="font-medium">{label}:</span> {show(v)}</div>)}
      {rows.length > 0 && (
        <dl className="divide-y divide-border/50">
          {rows.map((r) => (
            <div key={r.key} className="grid gap-x-4 py-1.5 sm:grid-cols-[12rem_1fr]">
              <dt className="text-muted-foreground">{r.key}</dt>
              <dd className="break-words min-w-0">
                {isObj(entry.before) && <><span className="text-muted-foreground">{show(r.before)}</span> → </>}
                <span className="font-medium">{show(r.after)}</span>
              </dd>
            </div>
          ))}
        </dl>
      )}
      {!rows.length && !plain.length && !entry.reason && <div className="text-muted-foreground">Entri ini tidak mencatat rincian perubahan.</div>}
    </div>
  );
}
