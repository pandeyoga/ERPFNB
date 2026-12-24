/** auditLabels — label Indonesia aksi Audit Log (2FA, kebijakan AI, alarm ops) + kelas warna tint DS. */
import { AUDIT_ACTION_CODES, AUDIT_TONE_CLASS, auditActionClass, auditActionLabel, auditActorLabel } from "../auditLabels";

describe("auditActionLabel", () => {
  test("aksi 2FA (W1) berlabel Indonesia", () => {
    expect(auditActionLabel("mfa_setup")).toBe("Aktivasi 2FA dimulai");
    expect(auditActionLabel("mfa_enable")).toBe("2FA diaktifkan");
    expect(auditActionLabel("mfa_disable")).toBe("2FA dinonaktifkan");
    expect(auditActionLabel("mfa_verify_failed")).toBe("Kode 2FA salah");
    expect(auditActionLabel("mfa_recovery_used")).toBe("Kode pemulihan 2FA dipakai");
    expect(auditActionLabel("mfa_recovery_regenerated")).toBe("Kode pemulihan 2FA dibuat ulang");
    expect(auditActionLabel("mfa_reset")).toBe("2FA direset admin");
  });

  test("CRUD/umum & istilah teknis EN tetap EN (§10.5)", () => {
    expect(auditActionLabel("create")).toBe("Dibuat");
    expect(auditActionLabel("update")).toBe("Diedit");      // kebijakan AI berversi: entity ai_policy, action update
    expect(auditActionLabel("login")).toBe("Login");
    expect(auditActionLabel("post")).toBe("Posted");
    expect(auditActionLabel("write_off")).toBe("Written Off");
    expect(auditActionLabel("outbox.dead")).toBe("Outbox gagal permanen");
    expect(auditActionLabel("claim_sweep.alert")).toBe("Alarm klaim macet");
  });

  test("kode asing di-humanize, kosong → tanda pisah", () => {
    expect(auditActionLabel("foo_bar.baz")).toBe("Foo bar baz");
    expect(auditActionLabel("")).toBe("—");
    expect(auditActionLabel(null)).toBe("—");
  });
});

describe("auditActionClass", () => {
  test("aksi keamanan berisiko → merah tint -800 + dark -400; asing → netral", () => {
    expect(auditActionClass("mfa_disable")).toBe(AUDIT_TONE_CLASS.danger);
    expect(auditActionClass("login_failed")).toMatch(/text-red-800 dark:text-red-400/);
    expect(auditActionClass("mfa_enable")).toBe(AUDIT_TONE_CLASS.success);
    expect(auditActionClass("tidak_dikenal")).toBe(AUDIT_TONE_CLASS.neutral);
  });

  test("semua tone memakai pola tint DESIGN_SYSTEM §7 (tanpa -700 di atas tint)", () => {
    Object.values(AUDIT_TONE_CLASS).forEach((cls) => {
      expect(cls).not.toMatch(/text-\w+-(?:500|600|700)\b/);
    });
  });

  test("daftar kode saran filter terurut & memuat aksi 2FA", () => {
    expect(AUDIT_ACTION_CODES).toEqual([...AUDIT_ACTION_CODES].sort());
    expect(AUDIT_ACTION_CODES).toEqual(expect.arrayContaining(["mfa_enable", "mfa_reset", "login_failed"]));
  });

  test("pelaku yang bukan pengguna ERP diberi nama, bukan potongan kode", () => {
    expect(auditActorLabel("customer:9cde2a2f-019c")).toBe("Member");
    expect([null, "system", "system-seed", "seed"].map(auditActorLabel)).toEqual(Array(4).fill("Sistem"));
    expect(auditActorLabel("9cde2a2f-019c-49c4")).toBe("9cde2a2f…");
  });
});
