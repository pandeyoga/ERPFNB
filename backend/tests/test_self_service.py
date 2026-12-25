"""Pengajuan Saya (self-service): kasbon, reimburse, lembur, slip gaji untuk karyawan yang tertaut ke akun; persetujuan
HR (tidak boleh menyetujui sendiri); akun tanpa data karyawan mendapat pesan jelas. Tanpa jaringan (mongomock)."""
import asyncio

import mongomock_motor
import pytest

from core import db as core_db
from tests.kasbon import no_advance_cap


def run(c):
    return asyncio.run(c)


@pytest.fixture()
def db(monkeypatch):
    mdb = mongomock_motor.AsyncMongoMockClient()["ess"]
    monkeypatch.setattr(core_db, "_db", mdb)
    from core import runtime_config
    runtime_config.invalidate()
    return mdb


EMP_USER = {"id": "u-emp", "email": "Budi@Contoh.com", "permissions": [], "role_ids": [], "outlet_ids": []}
HR_USER = {"id": "u-hr", "email": "hr@contoh.com", "permissions": ["hr.reimburse.approve", "hr.overtime.approve"],
           "role_ids": ["r-hr-test"], "outlet_ids": ["*"]}


def test_self_service_flow(db):
    from core.exceptions import ForbiddenError, ValidationError
    from seed import seed_production as sp
    from services import self_service as ss

    async def go():
        await sp.init_production(email="owner@contoh.com", password="Rahasia#12345")             # penomoran dokumen
        with pytest.raises(ValidationError):                                                    # belum tertaut
            await ss.request_reimbursement(EMP_USER, date="2026-12-01", category="transport", amount=50000,
                                           description="Parkir")
        assert (await ss.profile(EMP_USER))["tertaut"] is False
        await db.employees.insert_one({"id": "e1", "code": "EMP-1", "full_name": "Budi", "email": "budi@contoh.com",
                                       "outlet_id": "o1", "status": "active", "deleted_at": None})
        assert (await ss.profile(EMP_USER))["karyawan"]["full_name"] == "Budi"               # tertaut lewat email

        rb = await ss.request_reimbursement(EMP_USER, date="2026-12-01", category="transport", amount=50000,
                                            description="Parkir rapat supplier")
        assert rb["doc_no"].startswith("RB-") and rb["status"] == "submitted" and rb["employee_id"] == "e1"
        with pytest.raises(ValidationError):
            await ss.request_reimbursement(EMP_USER, date="2026-12-01", category="liburan", amount=1, description="x")
        with pytest.raises(ForbiddenError):                                                    # setujui sendiri
            await ss.decide_reimbursement(rb["id"], user=EMP_USER, approve=True)
        with pytest.raises(ValidationError):                                                   # tolak tanpa alasan
            await ss.decide_reimbursement(rb["id"], user=HR_USER, approve=False)
        ok = await ss.decide_reimbursement(rb["id"], user=HR_USER, approve=True)
        assert ok["status"] == "approved" and ok["decided_by"] == "u-hr"

        ot = await ss.request_overtime(EMP_USER, date="2026-12-05", start_time="22:00", end_time="01:30",
                                       reason="Stock opname akhir bulan")
        assert ot["hours"] == 3.5 and ot["doc_no"].startswith("OT-")                          # lewat tengah malam
        with pytest.raises(ValidationError):
            await ss.request_overtime(EMP_USER, date="2026-12-05", start_time="08:00", end_time="22:30", reason="x")
        await ss.decide_overtime(ot["id"], user=HR_USER, approve=True)
        summary = await ss.overtime_summary("2026-12")
        assert summary == [{"employee_id": "e1", "employee_name": "Budi", "jam": 3.5, "jumlah": 1}]
        ot2 = await ss.request_overtime(EMP_USER, date="2026-12-06", start_time="18:00", end_time="20:00", reason="Event")
        assert (await ss.cancel_my("overtime_requests", ot2["id"], user=EMP_USER))["status"] == "cancelled"

        await no_advance_cap()
        adv = await ss.request_advance(EMP_USER, principal=1_500_000, terms_months=3, reason="Biaya sekolah")
        assert adv["status"] == "awaiting_approval" and adv["employee_id"] == "e1"
        assert [a["id"] for a in await ss.my_advances(EMP_USER)] == [adv["id"]]

        await db.payroll_cycles.insert_one({"id": "c1", "doc_no": "PAYR-2611-0001", "period": "2026-11", "status": "posted",
                                            "deleted_at": None, "employees": [{"employee_id": "e1", "net_pay": 4_200_000}]})
        await db.payroll_cycles.insert_one({"id": "c2", "doc_no": "PAYR-2612-0001", "period": "2026-12", "status": "draft",
                                            "deleted_at": None, "employees": [{"employee_id": "e1", "net_pay": 1}]})
        slips = await ss.my_payslips(EMP_USER)
        assert [s["period"] for s in slips] == ["2026-11"] and slips[0]["net_pay"] == 4_200_000   # draft tidak tampil
        assert (await ss.my_payslip(EMP_USER, "c1"))["employee"]["employee_id"] == "e1"
    run(go())


def test_self_service_in_approval_center(db):
    """Reimburse & lembur masuk Pusat Persetujuan (antrean + setujui cepat); pengajuan sendiri tidak muncul."""
    from routers import approvals
    from seed import seed_production as sp
    from services import self_service as ss

    async def go():
        await sp.init_production(email="owner@contoh.com", password="Rahasia#12345")
        await db.employees.insert_one({"id": "e1", "full_name": "Budi", "email": "budi@contoh.com", "deleted_at": None})
        await db.roles.insert_one({"id": "r-hr-test", "code": "HR_TEST", "permissions": HR_USER["permissions"], "deleted_at": None})
        rb = await ss.request_reimbursement(EMP_USER, date="2026-12-01", category="makan", amount=75000, description="Rapat")
        ot = await ss.request_overtime(EMP_USER, date="2026-12-02", start_time="18:00", end_time="21:00", reason="Event")
        q = await approvals._build_queue_for_user(HR_USER, entity_types=["reimbursement", "overtime"])
        assert {(i["entity_type"], i["entity_id"]) for i in q} == {("reimbursement", rb["id"]), ("overtime", ot["id"])}
        assert not await approvals._build_queue_for_user(EMP_USER, entity_types=["reimbursement", "overtime"])
        qa = approvals.QuickActionIn   # P3 / G9: body bermodel
        await approvals.quick_action(qa(entity_type="reimbursement", entity_id=rb["id"], action="approve"), user=HR_USER)
        await approvals.quick_action(qa(entity_type="overtime", entity_id=ot["id"], action="reject",
                                        reason="Tidak ada perintah lembur"), user=HR_USER)
        assert (await db.reimbursements.find_one({"id": rb["id"]}))["status"] == "approved"
        assert (await db.overtime_requests.find_one({"id": ot["id"]}))["status"] == "rejected"
    run(go())


def test_hr_can_write_employees_only(db):
    """Karyawan dikelola di SDM (/hr/employees): hr.write boleh menulis entitas employees saja (routers/master.py)."""
    from core.exceptions import ForbiddenError
    from routers.master import _guard_write

    hr = {"id": "u-hr", "permissions": ["hr.write", "hr.employee.read"]}
    admin = {"id": "u-ad", "permissions": ["admin.master_data.manage"]}
    _guard_write("employees", hr)
    _guard_write("vendors", admin)
    _guard_write("employees", admin)
    with pytest.raises(ForbiddenError):
        _guard_write("vendors", hr)
    with pytest.raises(ForbiddenError):
        _guard_write("employees", {"id": "u-x", "permissions": ["hr.read"]})
