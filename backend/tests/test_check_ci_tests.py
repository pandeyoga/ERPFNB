"""Penjaga daftar tes CI (`scripts/check_ci_tests.py`): pengurai daftar "Tes offline" & deteksi marker live. Tanpa jaringan."""
import importlib.util
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _guard():
    spec = importlib.util.spec_from_file_location("check_ci_tests", ROOT / "scripts" / "check_ci_tests.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_parses_only_the_offline_step():
    g = _guard()
    yml = textwrap.dedent("""\
        jobs:
          backend:
            steps:
              - run: pip install -r requirements.lock
              - name: Tes offline
                run: >
                  python -m pytest -q
                  tests/test_a.py tests/unit/test_b.py
                  tests/audit_regression
              - name: Lain
                run: python -m pytest tests/test_bukan_daftar.py
          audit:
            steps:
              - run: echo tests/test_juga_bukan.py
        """)
    assert g.ci_test_paths(yml) == ["tests/test_a.py", "tests/unit/test_b.py", "tests/audit_regression"]


def test_real_workflow_lists_existing_files_and_repo_is_clean():
    g = _guard()
    paths = g.ci_test_paths((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    assert "tests/test_ai_agent.py" in paths and "tests/audit_regression" in paths
    assert g.main() == 0   # setiap test_*.py ada di daftar CI atau bermarker live


def test_live_marker_detection(tmp_path):
    g = _guard()
    g.ROOT = tmp_path
    cases = {
        "pytestmark = pytest.mark.live\n": True,
        "pytestmark = [pytest.mark.live, pytest.mark.e2e]\n": True,
        "import pytest\nfrom pytest import mark\npytestmark = (mark.live,)\n": True,
        "pytestmark = pytest.mark.integration\n": False,
        "def f():\n    pytestmark = pytest.mark.live\n": False,          # bukan tingkat modul
        "# pytestmark = pytest.mark.live\n": False,
    }
    for i, (src, want) in enumerate(cases.items()):
        f = tmp_path / f"test_{i}.py"
        f.write_text(src)
        assert g.is_live(f) is want, src
