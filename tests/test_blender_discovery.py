"""
Finding Blender: one search, used by every caller.

`main.py` used to try exactly one path — the reference machine's
``C:\\Program Files\\Blender Foundation\\Blender 5.0\\blender.exe`` — so a
machine with Blender 4.2, a portable install, or anything set through
``ARCHX3D_BLENDER`` failed the build step even though the preview renderer,
using ``render.renderer.blender_executable``, would have found it. These tests
hold the build step to that shared search, and hold the search to preferring
the newest install numerically rather than lexically.
"""

import logging
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "modules"))

from render import renderer  # noqa: E402


def _fake_exe(tmp_path, folder):
    path = tmp_path / folder / "blender.exe"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"")
    return str(path)


@pytest.fixture
def no_system_blender(monkeypatch):
    """Hide whatever Blender this machine really has."""
    monkeypatch.delenv("ARCHX3D_BLENDER", raising=False)
    monkeypatch.setattr(renderer, "_WINDOWS_DEFAULT", r"Z:\nowhere\blender.exe")
    monkeypatch.setattr(renderer.shutil, "which", lambda name: None)
    monkeypatch.setattr(renderer, "_INSTALL_PATTERNS", ())


def test_newest_version_wins_numerically(tmp_path, monkeypatch, no_system_blender):
    for folder in ("Blender 4.2", "Blender 5.0", "Blender 10.1", "Blender 9.9"):
        _fake_exe(tmp_path, folder)
    pattern = str(tmp_path / "Blender *" / "blender.exe")
    monkeypatch.setattr(renderer, "_INSTALL_PATTERNS", (pattern,))

    found = renderer.blender_executable()
    assert os.path.basename(os.path.dirname(found)) == "Blender 10.1"


def test_environment_variable_takes_precedence(tmp_path, monkeypatch, no_system_blender):
    newer = _fake_exe(tmp_path, "Blender 5.0")
    chosen = _fake_exe(tmp_path, "portable")
    monkeypatch.setattr(renderer, "_INSTALL_PATTERNS", (newer,))
    monkeypatch.setenv("ARCHX3D_BLENDER", chosen)
    assert renderer.blender_executable() == chosen


def test_nothing_found_is_none(no_system_blender):
    assert renderer.blender_executable() is None


def test_candidates_list_the_search_in_order(tmp_path, monkeypatch, no_system_blender):
    monkeypatch.setenv("ARCHX3D_BLENDER", "from-env")
    order = renderer.blender_candidates("explicit")
    assert order[:3] == ["explicit", "from-env", r"Z:\nowhere\blender.exe"]


# --- main.py -----------------------------------------------------------------


def test_main_has_no_hard_coded_blender_path():
    import main
    assert main.BLENDER_EXECUTABLE_PATH == ""
    with open(os.path.join(ROOT, "main.py"), encoding="utf-8") as fh:
        assert "Blender 5.0" not in fh.read()


def test_main_uses_the_shared_search(tmp_path, monkeypatch, no_system_blender):
    import main
    exe = _fake_exe(tmp_path, "Blender 4.2")
    monkeypatch.setattr(renderer, "_INSTALL_PATTERNS", (exe,))
    assert main.resolve_blender() == exe


def test_main_honours_an_explicit_path(tmp_path, no_system_blender):
    import main
    exe = _fake_exe(tmp_path, "custom")
    assert main.resolve_blender(exe) == exe


def test_a_missing_requested_path_is_reported_not_replaced(
        tmp_path, monkeypatch, caplog, no_system_blender):
    """Asking for a specific Blender and silently getting another is worse
    than an error: the model would be built by a version nobody chose."""
    import main
    other = _fake_exe(tmp_path, "Blender 5.0")
    monkeypatch.setattr(renderer, "_INSTALL_PATTERNS", (other,))
    missing = str(tmp_path / "gone" / "blender.exe")

    with caplog.at_level(logging.ERROR):
        assert main.resolve_blender(missing) is None
    assert missing in caplog.text

    monkeypatch.setenv("ARCHX3D_BLENDER", missing)
    assert main.resolve_blender() is None


def test_no_blender_explains_where_it_looked(caplog, no_system_blender):
    import main
    with caplog.at_level(logging.ERROR):
        assert main.resolve_blender() is None
    assert "Searched" in caplog.text
    assert "ARCHX3D_BLENDER" in caplog.text
