"""
DWG input: converted by an external tool, or refused with instructions.

There is no reliable Python DWG reader, so ArchX3D does not pretend to have
one: a DWG goes through the ODA File Converter or LibreDWG's ``dwg2dxf`` when
either is installed, and is otherwise refused with a message saying how to fix
it. These tests cover every branch of that with stand-in converters — small
scripts that honour each real tool's command line and copy a known DXF into
place — because neither real converter is installed on the reference machine.
What they cannot prove is that a *real* converter's output reconstructs well;
that is recorded as untested in info.md.
"""

import json
import os
import sys
import textwrap

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "modules"))

from cad import dwg  # noqa: E402

RENAMED_DWG = os.path.join(ROOT, "tests", "fixtures", "failures", "f07_dwg_renamed.dxf")
APARTMENT = os.path.join(ROOT, "tests", "fixtures", "apartment.dxf")


@pytest.fixture
def no_converter(monkeypatch):
    monkeypatch.delenv("ARCHX3D_DWG_CONVERTER", raising=False)
    monkeypatch.setattr(dwg.shutil, "which", lambda name: None)
    monkeypatch.setattr(dwg, "_ODA_WINDOWS_PATTERNS", ())
    import ezdxf.addons.odafc as odafc
    monkeypatch.setattr(odafc, "get_win_exec_path", lambda: "")


@pytest.fixture
def a_dwg(tmp_path):
    path = tmp_path / "house plan.dwg"
    path.write_bytes(open(RENAMED_DWG, "rb").read())
    return str(path)


def _fake_converter(tmp_path, name, body):
    """A converter executable: a .cmd shim (Windows) or script running ``body``."""
    script = tmp_path / "fake_converter.py"
    script.write_text(textwrap.dedent(body), encoding="utf-8")
    if os.name == "nt":
        shim = tmp_path / f"{name}.cmd"
        shim.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
    else:
        shim = tmp_path / name
        shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n', encoding="utf-8")
        shim.chmod(0o755)
    return str(shim)


LIBREDWG_OK = f"""
    import shutil, sys
    args = sys.argv[1:]
    out = args[args.index("-o") + 1]
    shutil.copyfile({APARTMENT!r}, out)
"""

ODA_OK = f"""
    import os, shutil, sys
    in_dir, out_dir, version, kind, recurse, audit, pattern = sys.argv[1:8]
    assert kind == "DXF" and os.path.isfile(os.path.join(in_dir, "plan.dwg"))
    shutil.copyfile({APARTMENT!r}, os.path.join(out_dir, "plan.dxf"))
"""


# --- detection ------------------------------------------------------------


def test_detects_dwg_by_content_not_name():
    assert dwg.dwg_version(RENAMED_DWG) == "AC1032"
    assert dwg.is_dwg(RENAMED_DWG)
    assert not dwg.is_dwg(APARTMENT)
    assert dwg.dwg_version(os.path.join(ROOT, "nope.dwg")) is None
    assert dwg.release_name("AC1032") == "AutoCAD 2018+ DWG"


def test_status_without_a_converter(no_converter):
    status = dwg.converter_status()
    assert status["available"] is False
    assert "ODA File Converter" in status["help"]


# --- conversion -----------------------------------------------------------


def test_no_converter_is_an_instructive_error(no_converter, a_dwg, tmp_path):
    with pytest.raises(dwg.DwgConversionError) as exc:
        dwg.convert_to_dxf(a_dwg, str(tmp_path / "out.dxf"))
    assert "Save As > DXF" in str(exc.value)
    assert not (tmp_path / "out.dxf").exists()


def test_a_non_dwg_is_refused(tmp_path):
    with pytest.raises(dwg.DwgConversionError, match="not a DWG"):
        dwg.convert_to_dxf(APARTMENT, str(tmp_path / "out.dxf"))


def test_named_converter_that_does_not_exist(monkeypatch, a_dwg, tmp_path):
    monkeypatch.setenv("ARCHX3D_DWG_CONVERTER", str(tmp_path / "missing" / "dwg2dxf.exe"))
    with pytest.raises(dwg.DwgConversionError, match="does not exist"):
        dwg.convert_to_dxf(a_dwg, str(tmp_path / "out.dxf"))


def test_libredwg_route(monkeypatch, no_converter, a_dwg, tmp_path):
    monkeypatch.setenv("ARCHX3D_DWG_CONVERTER", _fake_converter(tmp_path, "dwg2dxf", LIBREDWG_OK))
    assert dwg.find_converter().kind == "libredwg"
    out = dwg.convert_to_dxf(a_dwg, str(tmp_path / "out" / "plan.dxf"))
    assert open(out, "rb").read() == open(APARTMENT, "rb").read()


def test_oda_route(monkeypatch, no_converter, a_dwg, tmp_path):
    monkeypatch.setenv("ARCHX3D_DWG_CONVERTER", _fake_converter(tmp_path, "ODAFileConverter", ODA_OK))
    assert dwg.find_converter().kind == "oda"
    out = dwg.convert_to_dxf(a_dwg, str(tmp_path / "plan.dxf"))
    assert os.path.getsize(out) == os.path.getsize(APARTMENT)


@pytest.mark.parametrize("body, message", [
    ("import sys; sys.stderr.write('bad header'); sys.exit(3)", "exit 3"),
    ("pass", "produced no DXF"),
    ("import sys; a=sys.argv[1:]; open(a[a.index('-o')+1],'w').write('garbage')", "readable DXF"),
])
def test_converter_failures_are_reported(monkeypatch, no_converter, a_dwg, tmp_path, body, message):
    monkeypatch.setenv("ARCHX3D_DWG_CONVERTER", _fake_converter(tmp_path, "dwg2dxf", body))
    dest = tmp_path / "out.dxf"
    with pytest.raises(dwg.DwgConversionError, match=message):
        dwg.convert_to_dxf(a_dwg, str(dest))
    assert not dest.exists()


# --- the engine and the API -----------------------------------------------


def test_engine_names_a_disguised_dwg():
    from modules.recon.ir import ReconstructionError
    from modules.recon.pipeline import reconstruct
    with pytest.raises(ReconstructionError) as exc:
        reconstruct(RENAMED_DWG)
    assert "DWG" in str(exc.value) and exc.value.stage == "read"


@pytest.fixture
def projects(monkeypatch, tmp_path):
    import project_api
    monkeypatch.setattr(project_api, "PROJECTS_DIR", str(tmp_path / "projects"))
    return project_api


def test_upload_dwg_without_converter(projects, no_converter, a_dwg):
    project = projects.create_project()["project_id"]
    with pytest.raises(ValueError, match="no DWG converter"):
        projects.attach_dxf(project, "house plan.dwg", open(a_dwg, "rb").read())
    # The unconvertible original is not left behind as if it were the plan.
    assert not any(n.endswith(".dwg") for n in os.listdir(projects.project_dir(project)))
    assert projects.load_manifest(project)["dxf"] is None


def test_upload_dwg_with_converter(projects, monkeypatch, no_converter, a_dwg, tmp_path):
    monkeypatch.setenv("ARCHX3D_DWG_CONVERTER", _fake_converter(tmp_path, "dwg2dxf", LIBREDWG_OK))
    project = projects.create_project()["project_id"]
    manifest = projects.attach_dxf(project, "house plan.dwg", open(a_dwg, "rb").read())

    assert manifest["dxf"]["filename"] == "house_plan.converted.dxf"
    assert manifest["dxf"]["source"] == {
        "filename": "house_plan.dwg", "bytes": os.path.getsize(a_dwg), "format": "dwg",
        "version": "AC1032", "converter": "libredwg"}
    converted = os.path.join(projects.project_dir(project), manifest["dxf"]["filename"])
    assert not dwg.is_dwg(converted)


def test_dxf_upload_is_unchanged(projects):
    project = projects.create_project()["project_id"]
    manifest = projects.attach_dxf(project, "plan.dxf", open(APARTMENT, "rb").read())
    assert manifest["dxf"] == {"filename": "plan.dxf", "bytes": os.path.getsize(APARTMENT)}


@pytest.mark.parametrize("name", ["plan.dwgx", "plan.pdf", "plan"])
def test_other_extensions_still_refused(projects, name):
    project = projects.create_project()["project_id"]
    with pytest.raises(ValueError, match=r"\.dxf or \.dwg"):
        projects.attach_dxf(project, name, b"0\nSECTION\n")
