"""
ArchX3D — version
=================
The one place the Python side states the product version.

The desktop installer (``desktop/src-tauri/tauri.conf.json``, ``Cargo.toml``)
and the web app (``web/package.json``) each carry their own copy because their
toolchains read it from there; ``tests/test_version.py`` fails when any of the
four disagree, so a release cannot ship a shell that claims one version around
a backend that reports another.
"""

__version__ = "2.1.0"
