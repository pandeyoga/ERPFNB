/** errMsg — sebab penolakan dari server tampil apa adanya (UAT M-483: dulu selalu "Gagal menyimpan" di 10 layar kas,
 * refund, COA & pengajuan karena `.message` dibaca dari teks). */
jest.mock("axios", () => {
  const inst = { interceptors: { request: { use: () => {} }, response: { use: () => {} } }, get: () => {}, post: () => {} };
  return { __esModule: true, default: { create: () => inst, ...inst } };
});
jest.mock("react-router-dom", () => ({ Navigate: () => null }), { virtual: true });

import { errMsg } from "../api";
import { errMsg as cashErrMsg } from "@/portals/finance/cashBankShared";

const rejected = (message, status = 400) => ({ message: `Request failed with status code ${status}`,
  response: { status, data: { success: false, errors: [{ code: "X", message }] } } });

test("pesan server tampil apa adanya, termasuk di layar kas & bank", () => {
  const e = rejected("Period 2026-10 sudah closed", 409);
  expect(errMsg(e, "Gagal memproses")).toBe("Period 2026-10 sudah closed");
  expect(cashErrMsg(e, "Gagal memproses voucher")).toBe("Period 2026-10 sudah closed");
});

test("tanpa pesan server: kalimat layar, bukan teks teknis axios; putus koneksi disebut", () => {
  expect(errMsg({ message: "Request failed with status code 502", response: { status: 502, data: "<html>" } }, "Gagal memuat"))
    .toBe("Gagal memuat");
  expect(errMsg({ message: "Network Error", code: "ERR_NETWORK", request: {} }, "Gagal menyimpan"))
    .toBe("Gagal menyimpan — tidak terhubung ke server, periksa koneksi lalu coba lagi");
  expect(errMsg(undefined, "Gagal")).toBe("Gagal");
});

test("tidak ada layar yang membaca .message dari unwrapError (teks) lagi", () => {
  const fs = require("fs");
  const path = require("path");
  const bad = [];
  const walk = (dir) => fs.readdirSync(dir, { withFileTypes: true }).forEach((f) => {
    const p = path.join(dir, f.name);
    if (f.isDirectory()) { if (f.name !== "__tests__") walk(p); }
    else if (/\.jsx?$/.test(f.name) && /unwrapError\([^()]*\)\??\.message/.test(fs.readFileSync(p, "utf8"))) bad.push(p);
  });
  walk(path.join(__dirname, "../.."));
  expect(bad).toEqual([]);
});
