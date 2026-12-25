/** PayrollList/pdfHelper.js — PDF payslip generator. */
/**
 * Payroll List — Sprint G Enhanced
 * Tabs: Siklus Payroll | Salary Master
 * Features: BPJS breakdown, PPh21, payslip PDF, salary Excel import
 */
import { jsPDF } from "jspdf";
import { fmtRp } from "@/lib/format";



// ── Payslip PDF generator ──────────────────────────────────────────────────────

/** `cycle` = data slip dari server (`…/payslip/{employee}` atau `/me/payslips/{cycle}`): baris & jumlahnya di
 *  `cycle.slip` (M-368) — PDF tidak menyusun sendiri komponennya, jadi selalu berjumlah sama dengan yang dibayar. */
function generatePayslipPDF(cycle, empData, companyName, outlets) {
  const doc = new jsPDF({ orientation: "p", unit: "mm", format: "a5" });
  const W = 148, ml = 12, mr = W - 12;
  let y = 15;
  const line = () => { doc.setLineWidth(0.2); doc.line(ml, y, mr, y); y += 3; };
  const gap = (n = 4) => { y += n; };
  const txt = (text, x, bold = false, size = 9) => {
    doc.setFont("helvetica", bold ? "bold" : "normal");
    doc.setFontSize(size);
    doc.text(String(text), x, y);
  };
  const row = (label, value) => {
    txt(label, ml);
    doc.text(fmtRp(value), mr, y, { align: "right" });
    y += 5;
  };
  const slip = cycle.slip;
  const total = (label, value) => {
    txt(label, ml, true, 9);
    doc.text(fmtRp(value), mr, y, { align: "right" }); y += 3;
    line();
  };

  // Header
  doc.setFont("helvetica", "bold");
  doc.setFontSize(13);
  doc.text(companyName || "PT. FnB Group", ml, y);
  y += 6;
  doc.setFontSize(9);
  doc.setFont("helvetica", "normal");
  doc.text("Slip Gaji / Payslip", ml, y);
  doc.text(`Periode: ${cycle.period || "-"}`, mr, y, { align: "right" });
  y += 3;
  line();
  if (!["posted", "paid"].includes(slip.status)) { txt("BELUM DIPOSTING: angka masih bisa berubah", ml, true, 8); y += 5; }

  // Employee info
  txt("Karyawan", ml, true, 8);
  doc.setFontSize(8); doc.text(empData.name || "-", ml + 25, y); y += 4;
  txt("NPWP", ml, false, 8);
  doc.setFontSize(8); doc.text(slip.npwp || "-", ml + 25, y); y += 4;
  txt("Status PTKP", ml, false, 8);
  doc.setFontSize(8); doc.text(empData.ptkp_status || "TK/0", ml + 25, y); y += 4;
  const outletName = outlets?.find(o => o.id === empData.outlet_id)?.name || "-";
  txt("Outlet", ml, false, 8);
  doc.setFontSize(8); doc.text(outletName, ml + 25, y); y += 3;
  line();

  // Pendapatan & potongan
  txt("PENDAPATAN", ml, true, 9); y += 5;
  slip.earnings.forEach((r) => row(r.label, r.amount));
  if (slip.note) doc.splitTextToSize(slip.note, mr - ml).forEach((t) => { txt(t, ml, false, 7); y += 4; });
  total("Total Pendapatan", slip.total_earnings);
  txt("POTONGAN", ml, true, 9); y += 5;
  slip.deductions.forEach((r) => row(r.label, r.amount));
  total("Total Potongan", slip.total_deductions);

  // Take home
  doc.setFont("helvetica", "bold"); doc.setFontSize(11);
  doc.text("TAKE HOME PAY", ml, y);
  doc.text(fmtRp(empData.take_home), mr, y, { align: "right" }); y += 3;
  line();

  // Footer
  gap(6);
  txt(`Doc: ${cycle.doc_no || "-"} | Digenerate: ${new Date().toLocaleDateString("id-ID")}`, ml, false, 7);
  y += 4;
  txt("Tanda Tangan HRD", ml, false, 8);
  doc.line(ml + 30, y + 2, ml + 65, y + 2);

  doc.save(`Payslip_${empData.name?.replace(/ /g, "_")}_${cycle.period}.pdf`);
}

// ── Main component ─────────────────────────────────────────────────────────────
export { generatePayslipPDF };
