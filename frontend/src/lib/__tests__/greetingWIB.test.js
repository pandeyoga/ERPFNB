/** Sapaan sama di beranda, /executive, dan server, menurut jam WIB (GKM-14). */
import { greetingWIB } from "../format";

test.each([
  ["2026-12-24T18:10:00Z", "Selamat malam"], // 01.10 WIB: dulu beranda "pagi", /executive "malam"
  ["2026-12-24T21:00:00Z", "Selamat pagi"],  // 04.00
  ["2026-12-25T04:00:00Z", "Selamat siang"], // 11.00
  ["2026-12-25T08:00:00Z", "Selamat sore"],  // 15.00
  ["2026-12-25T11:00:00Z", "Selamat malam"], // 18.00
])("%s → %s", (iso, text) => {
  expect(greetingWIB(new Date(iso))).toBe(text);
});
