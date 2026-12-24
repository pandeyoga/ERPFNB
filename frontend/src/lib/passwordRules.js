/** Aturan password staf & member loyalty — cermin backend `core/validators.validate_password_strength`. */
export const PASSWORD_RULES = [
  { id: "len", label: "Minimal 8 karakter", test: (v) => v.length >= 8 },
  { id: "upper", label: "1 huruf besar (A-Z)", test: (v) => /[A-Z]/.test(v) },
  { id: "lower", label: "1 huruf kecil (a-z)", test: (v) => /[a-z]/.test(v) },
  { id: "num", label: "1 angka (0-9)", test: (v) => /[0-9]/.test(v) },
  { id: "special", label: "1 karakter spesial (!@#$…)", test: (v) => /[^A-Za-z0-9]/.test(v) },
];

export const PASSWORD_HINT = "Minimal 8 karakter, berisi huruf besar, huruf kecil, angka, dan karakter spesial (mis. ! @ #).";

/** Kalimat galat bila `v` belum memenuhi aturan, "" bila sudah. */
export function passwordProblem(v) {
  const missing = PASSWORD_RULES.filter((r) => !r.test(v || "")).map((r) => r.label.replace(/^M/, "m"));
  return missing.length ? `Password belum memenuhi syarat: ${missing.join(", ")}` : "";
}
