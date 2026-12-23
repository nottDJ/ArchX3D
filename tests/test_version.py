"""
One product, one version.

The installer's name and the "Apps & features" entry come from
``tauri.conf.json``; the desktop binary from ``Cargo.toml``; the web bundle
from ``package.json``; and what the API reports from ``modules/version.py``.
They are four files because four toolchains read them — and a release where
they disagree ships a shell that claims one version around a backend that
reports another, which is exactly what a bug report needs to be able to trust.
"""

import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "modules"))


def _read(*parts):
    with open(os.path.join(ROOT, *parts), "r", encoding="utf-8") as fh:
        return fh.read()


def test_every_component_states_the_same_version():
    from version import __version__

    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__), __version__

    tauri = json.loads(_read("desktop", "src-tauri", "tauri.conf.json"))["version"]
    web = json.loads(_read("web", "package.json"))["version"]
    cargo = re.search(r'^\[package\].*?^version\s*=\s*"([^"]+)"',
                      _read("desktop", "src-tauri", "Cargo.toml"), re.S | re.M).group(1)

    assert {"python": __version__, "tauri": tauri, "web": web, "cargo": cargo} == {
        "python": __version__, "tauri": __version__, "web": __version__, "cargo": __version__}


def test_the_api_reports_the_product_version():
    import server
    from version import __version__

    assert server.app.version == __version__


def test_the_frozen_backend_bundles_the_version_module():
    """It is imported by name at runtime, which PyInstaller cannot see."""
    spec = _read("desktop", "archx3d-backend.spec")
    assert '"version"' in spec
