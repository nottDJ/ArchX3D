"""
ArchX3D — DWG input, by conversion to DXF
=========================================
Turns a ``.dwg`` into a ``.dxf`` the reconstruction engine can read, using a
converter installed on this machine — or says precisely why it cannot.

Why conversion, and not a DWG reader
------------------------------------
DWG is Autodesk's undocumented binary format, revised with most AutoCAD
releases. There is no Python library that reads it reliably: ezdxf reads DXF
only, and the open reverse-engineered readers cover some versions and some
entities. Pretending otherwise would mean building from a partial read and
producing a building with walls quietly missing — exactly the silent failure
the reconstruction engine refuses everywhere else.

So a DWG is converted by a real DWG implementation first, and the pipeline
continues from the DXF exactly as it would for a DXF upload::

    plan.dwg ──► converter ──► plan.dxf ──► recon.reconstruct(...)

Converters, in order of preference
----------------------------------
1. **ODA File Converter** (Open Design Alliance). Free to download, closed
   source, reads every DWG version AutoCAD writes. Driven through ezdxf's
   ``odafc`` add-on. Found on ``PATH``, at ezdxf's configured path, or under
   ``C:\\Program Files\\ODA\\ODAFileConverter*``.
2. **LibreDWG ``dwg2dxf``** (GNU, GPLv3). Open source; good on common
   R2000–R2018 drawings, weaker on the newest releases and exotic entities.

``ARCHX3D_DWG_CONVERTER`` names either executable explicitly; which one it is
is decided from its file name.

Neither is bundled or required. Both run locally, so no drawing ever leaves
the machine. DXF input needs neither, and never touches this module.

Nothing here is Blender- or network-dependent, and a missing converter is an
:class:`DwgConversionError` with instructions, never a crash.
"""

from __future__ import annotations

import glob
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from typing import List, Optional

#: DWG files begin with a six-byte version tag, "AC1012" … "AC1032".
DWG_SIGNATURE = b"AC10"

#: A conversion taking longer than this is treated as hung.
CONVERSION_TIMEOUT_S = 300

#: Where the ODA installer puts its versioned folders on Windows.
_ODA_WINDOWS_PATTERNS = (
    r"C:\Program Files\ODA\ODAFileConverter*\ODAFileConverter.exe",
    r"C:\Program Files (x86)\ODA\ODAFileConverter*\ODAFileConverter.exe",
)

#: The AutoCAD release behind each DWG version tag, for error messages.
_RELEASES = {
    "AC1012": "R13", "AC1014": "R14", "AC1015": "2000", "AC1018": "2004",
    "AC1021": "2007", "AC1024": "2010", "AC1027": "2013", "AC1032": "2018+",
}

INSTALL_HELP = (
    "DWG files are converted to DXF before reconstruction, and no DWG "
    "converter was found on this computer. Either install the free ODA File "
    "Converter (https://www.opendesign.com/guestfiles/oda_file_converter) or "
    "LibreDWG's dwg2dxf, then try again, or set ARCHX3D_DWG_CONVERTER to the "
    "converter's full path. Alternatively, save the drawing as DXF from your "
    "CAD program (File > Save As > DXF) and upload that."
)


class DwgConversionError(RuntimeError):
    """The DWG could not be turned into a DXF. The message says what to do."""


@dataclass(frozen=True)
class Converter:
    kind: str  # "oda" | "libredwg"
    path: str

    def describe(self) -> str:
        name = "ODA File Converter" if self.kind == "oda" else "LibreDWG dwg2dxf"
        return f"{name} ({self.path})"


# ---------------------------------------------------------------------------
# Detection
# ---------------------------------------------------------------------------


def dwg_version(path: str) -> Optional[str]:
    """The DWG version tag (e.g. ``"AC1032"``) if ``path`` is a DWG, else ``None``.

    Decided from the file's content, not its name: a DWG renamed ``.dxf`` is
    still a DWG, and deserves to be told so rather than "invalid group code".
    """
    try:
        with open(path, "rb") as fh:
            head = fh.read(6)
    except OSError:
        return None
    if head.startswith(DWG_SIGNATURE) and head[4:6].isdigit():
        return head.decode("ascii")
    return None


def is_dwg(path: str) -> bool:
    return dwg_version(path) is not None


def release_name(version: Optional[str]) -> str:
    """"AC1032" -> "AutoCAD 2018+ DWG", for messages."""
    if not version:
        return "DWG"
    return f"AutoCAD {_RELEASES.get(version, version)} DWG"


# ---------------------------------------------------------------------------
# Finding a converter
# ---------------------------------------------------------------------------


def _kind_from_name(path: str) -> str:
    name = os.path.basename(path).lower()
    return "libredwg" if "dwg2dxf" in name else "oda"


def find_converter() -> Optional[Converter]:
    """The converter this machine has, preferring ODA, or ``None``."""
    explicit = os.environ.get("ARCHX3D_DWG_CONVERTER", "").strip().strip('"')
    if explicit:
        # Named but missing is reported by `convert_to_dxf`, not papered over
        # by quietly using some other converter.
        return Converter(_kind_from_name(explicit), explicit)

    oda = shutil.which("ODAFileConverter")
    if not oda:
        try:
            from ezdxf.addons import odafc

            configured = odafc.get_win_exec_path()
            if configured and os.path.isfile(configured):
                oda = configured
        except Exception:  # an ezdxf without the add-on is not an error here
            pass
    if not oda:
        for pattern in _ODA_WINDOWS_PATTERNS:
            matches = sorted(glob.glob(pattern), reverse=True)
            if matches:
                oda = matches[0]
                break
    if oda:
        return Converter("oda", oda)

    libredwg = shutil.which("dwg2dxf")
    if libredwg:
        return Converter("libredwg", libredwg)
    return None


def converter_status() -> dict:
    """What the API and UI report about DWG support on this machine."""
    converter = find_converter()
    return {
        "available": bool(converter and os.path.isfile(converter.path)),
        "converter": converter.kind if converter else None,
        "path": converter.path if converter else None,
        "help": None if converter else INSTALL_HELP,
    }


# ---------------------------------------------------------------------------
# Conversion
# ---------------------------------------------------------------------------


def convert_to_dxf(source: str, dest: str, *, converter: Optional[Converter] = None) -> str:
    """Convert ``source`` (a DWG) to the DXF file ``dest``; return ``dest``.

    Raises :class:`DwgConversionError` when the file is not a DWG, no
    converter is available, or the converter fails or produces nothing
    readable. ``dest`` is only ever written when conversion succeeds.
    """
    version = dwg_version(source)
    if version is None:
        raise DwgConversionError(
            f"{os.path.basename(source)} is not a DWG file (it does not start "
            "with an AutoCAD version tag). If it is a DXF, upload it as .dxf.")

    converter = converter or find_converter()
    if converter is None:
        raise DwgConversionError(INSTALL_HELP)
    if not os.path.isfile(converter.path):
        raise DwgConversionError(
            f"The DWG converter named by ARCHX3D_DWG_CONVERTER does not exist: "
            f"{converter.path}")

    os.makedirs(os.path.dirname(os.path.abspath(dest)) or ".", exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="archx3d-dwg-") as work:
        produced = (_run_oda if converter.kind == "oda" else _run_libredwg)(
            converter, source, work)
        _check_output(produced, source, converter, version)
        shutil.move(produced, dest)
    return dest


def _run_oda(converter: Converter, source: str, work: str) -> str:
    """ODA File Converter works on folders: stage the file in, convert out."""
    in_dir = os.path.join(work, "in")
    out_dir = os.path.join(work, "out")
    os.makedirs(in_dir)
    os.makedirs(out_dir)
    staged = os.path.join(in_dir, "plan.dwg")
    shutil.copyfile(source, staged)
    # ODAFileConverter <in> <out> <version> <type> <recurse> <audit> [filter]
    command = [converter.path, in_dir, out_dir, "ACAD2018", "DXF", "0", "1", "plan.dwg"]
    _execute(command, converter)
    return os.path.join(out_dir, "plan.dxf")


def _run_libredwg(converter: Converter, source: str, work: str) -> str:
    out = os.path.join(work, "plan.dxf")
    _execute([converter.path, "-y", "-o", out, source], converter)
    return out


def _execute(command: List[str], converter: Converter) -> None:
    kwargs = {}
    if os.name == "nt":
        # ODA File Converter is a GUI application; without this a window
        # flashes up over the app for every upload.
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0  # SW_HIDE
        kwargs["startupinfo"] = startup
    if os.name == "nt":
        # dwg2dxf is a console program: started from the desktop app, which
        # has no console, it would otherwise open a terminal of its own.
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=CONVERSION_TIMEOUT_S, **kwargs)
    except subprocess.TimeoutExpired:
        raise DwgConversionError(
            f"{converter.describe()} did not finish within "
            f"{CONVERSION_TIMEOUT_S} s converting the drawing.")
    except OSError as exc:
        raise DwgConversionError(f"Could not run {converter.describe()}: {exc}")
    if result.returncode != 0:
        tail = " | ".join((result.stderr or result.stdout or "").strip().splitlines()[-4:])
        raise DwgConversionError(
            f"{converter.describe()} failed (exit {result.returncode})"
            + (f": {tail}" if tail else "."))


def _check_output(produced: str, source: str, converter: Converter, version: str) -> None:
    """A converter that exits 0 but writes nothing, or not a DXF, has failed."""
    if not os.path.isfile(produced) or os.path.getsize(produced) == 0:
        raise DwgConversionError(
            f"{converter.describe()} produced no DXF from "
            f"{os.path.basename(source)} ({release_name(version)}). The file may "
            "be damaged, or newer than this converter supports.")
    with open(produced, "rb") as fh:
        head = fh.read(4096)
    binary_dxf = head.startswith(b"AutoCAD Binary DXF")
    text_dxf = b"SECTION" in head.upper()
    if is_dwg(produced) or not (binary_dxf or text_dxf):
        raise DwgConversionError(
            f"{converter.describe()} did not produce a readable DXF from "
            f"{os.path.basename(source)}.")
