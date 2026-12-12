"""Tes regresi parametris dari authz_matrix.json: jalankan authz_matrix.py lebih dulu, lalu `pytest authz_assert.py` (atau python authz_assert.py).
Ekspektasi: tidak ada BYPASS_AUTH/BYPASS_IZIN/BOCOR/UBAH_LINTAS_LINGKUP pada dokumen data NYATA (bukan 'sintetis'); gate anon=401 & tanpa-izin=403."""
import json,os,sys,tempfile,pytest
WORK=os.environ.get("AUDIT_WORK_DIR") or os.path.join(tempfile.gettempdir(),"erp_audit")
M=json.load(open(os.path.join(WORK,"authz","authz_matrix.json")))   # hasil authz_matrix.py
G=[r for r in M["gate"] if r["auth"] in ("izin","login-saja","peran","pelanggan-loyalty")]
@pytest.mark.parametrize("r",G,ids=lambda r:f'{r["metode"]} {r["path"]}')
def test_gate_anon_401(r): assert r["gate_anon"]==401
@pytest.mark.parametrize("r",[x for x in G if x["auth"] in ("izin","peran")],ids=lambda r:f'{r["metode"]} {r["path"]}')
def test_gate_tanpa_izin_403(r): assert r["gate_noperm"]==403
BAD=("BYPASS_AUTH","BYPASS_IZIN","BOCOR","UBAH_LINTAS_LINGKUP")
@pytest.mark.parametrize("r",[x for x in M["lingkup"] if x["victim"] and "sintetis" not in (x.get("sumber_id") or [])],ids=lambda r:f'{r["metode"]} {r["path"]}')
def test_lintas_lingkup_ditolak(r):
    bad={t:k for t,k in r["kelas"].items() if k.split(":")[0] in BAD}
    assert not bad,bad   # saat ini GAGAL untuk ±27 route (lihat laporan R6-01..R6-03)
if __name__=="__main__":
    import sys; sys.exit(pytest.main([__file__,"-q","--tb=no","-x" if False else "-q"]))
