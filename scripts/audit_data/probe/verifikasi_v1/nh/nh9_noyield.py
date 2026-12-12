"""R4 kelompok 9 — pembanding yield_ops=False: eksperimen konkurensi yang sama dengan nh1 (K05, K07, K08, K09, K10, K12),
tetapi operasi DB mongomock TIDAK menyerahkan kendali (tiap await DB selesai tanpa berganti coroutine). Tujuan: menunjukkan
bahwa race yang terbukti di nh1 tersembunyi bila uji memakai mock sinkron — dan bahwa sebagian tetap terjadi karena ada
await non-DB di antara baca→tulis (mis. hashing, httpx, asyncio.sleep, to_thread).

Pemakaian: AUDIT_WORKDIR=$AUDIT_WORK_DIR/work_ny python nh9_noyield.py   (hasil → out/nh9_noyield.json)
Fungsi eksperimen diambil apa adanya dari nh1_konkurensi.py (tanpa menjalankan main-nya).
"""
import asyncio
import json
import os

os.environ.setdefault("AUDIT_WORKDIR", os.path.join(os.environ.get("AUDIT_WORK_DIR") or os.path.join(__import__("tempfile").gettempdir(), "erp_audit"), "work_ny"))
from nhlib import *  # noqa

HERE = os.path.dirname(os.path.abspath(__file__))
_src = open(os.path.join(HERE, "nh1_konkurensi.py")).read().replace("\nasyncio.run(main())", "\n")
NH1 = {"__name__": "nh1_lib", "__file__": os.path.join(HERE, "nh1_konkurensi.py")}
exec(compile(_src, "nh1_konkurensi.py", "exec"), NH1)

R = Rec("nh9_noyield")
CASES = (("K05_reimburse_bayar_ganda", "k05_reimburse_double_pay"), ("K07_credit_note_n5", "k07_credit_note_n5"),
         ("K08_urgent_purchase_n5", "k08_urgent_purchase_n5"), ("K09_kas_kecil_overdraw", "k09_petty_overdraw"),
         ("K10_voucher_redeem_n10", "k10_voucher_redeem_n10"), ("K12_service_charge_n5", "k12_service_charge_n5"))


async def main():
    async with boot.App(db_name="audit_verifikasi_1", seed="snapshot", yield_ops=False, env=ENV) as app:
        quiet()
        C = await clients(app)
        C["anon"] = await app.client()
        X = await ctx(app, C)
        for eid, fn in CASES:
            await R.run(eid, NH1[fn], C, X)
    # pembanding: hasil yield_ops=True dari nh1
    try:
        y = json.load(open(f"{OUT}/nh1_konkurensi.json"))
        R.add("_pembanding_yield_true", **{eid: {k: v for k, v in (y.get(eid) or {}).items() if k not in ("hipotesis", "tb")} for eid, _ in CASES})
    except Exception as e:  # noqa: BLE001
        R.add("_pembanding_yield_true", err=str(e))
    R.dump()

asyncio.run(main())
