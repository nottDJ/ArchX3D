"""
Nothing goes to Gemini unless the user asked for it, in this run.

A Gemini key in the environment used to be enough. `--skip-vision` turned the
photographs off and so fell through to the text styling step, which sent the
whole of geometry.json, including the drawing's path on this computer; a run
with no options at all sent the sample photographs.

These tests run the real command line with a key set and a stand-in for both
of Google's SDKs that records what it is given, so they see what would have
left the machine rather than what the code says about itself.
"""

import ast
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODULES = os.path.join(ROOT, "modules")
PLAN = os.path.join(ROOT, "tests", "fixtures", "plans", "residential_us.dxf")

#: Loaded by every Python process the pipeline starts, before anything else.
RECORDER = '''
import json, os, socket, sys, types

def record(kind, what):
    with open(os.environ["RECORD_TO"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps([kind, what]) + "\\n")

def text_of(part):
    if isinstance(part, dict):
        part = part.get("data", b"")
    return part.decode("latin-1") if isinstance(part, bytes) else str(part)

class Model:
    def __init__(self, *args, **kwargs): pass
    def generate_content(self, contents=None, *args, **kwargs):
        parts = contents if isinstance(contents, (list, tuple)) else [contents]
        record("sent", [text_of(part) for part in parts])
        return types.SimpleNamespace(text='{"rooms": []}')

class Client:
    def __init__(self, *args, **kwargs):
        model = Model()
        self.models = types.SimpleNamespace(
            generate_content=lambda model=None, contents=None, config=None:
                Model().generate_content(contents))

legacy = types.ModuleType("google.generativeai")
legacy.configure = lambda **kwargs: None
legacy.GenerativeModel = Model
modern = types.ModuleType("google.genai")
modern.Client = Client
modern.types = types.ModuleType("google.genai.types")
modern.types.Part = types.SimpleNamespace(from_bytes=lambda data, mime_type: data)
modern.types.GenerateContentConfig = lambda **kwargs: None
try:
    import google
except ImportError:
    google = types.ModuleType("google")
    sys.modules["google"] = google
google.generativeai, google.genai = legacy, modern
sys.modules.update({"google.generativeai": legacy, "google.genai": modern,
                    "google.genai.types": modern.types})

def refuse(self, address, *args):
    record("connected", str(address))
    raise OSError("network refused in a test")
socket.socket.connect = refuse
socket.socket.connect_ex = refuse
'''


class Outside:
    """What reached the stand-in SDKs and the network."""

    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self.log = tmp_path / "recorded.jsonl"
        hook = tmp_path / "hook"
        hook.mkdir()
        (hook / "sitecustomize.py").write_text(RECORDER, encoding="utf-8")
        self.env = {**os.environ, "PYTHONPATH": str(hook), "RECORD_TO": str(self.log),
                    "GEMINI_API_KEY": "not-a-real-key",
                    "ARCHX3D_DATA_ROOT": str(tmp_path / "work")}
        self.env.pop("ARCHX3D_OFFLINE", None)

        # A name and a folder that give the client away if they travel.
        folder = tmp_path / "Clients" / "Smith Residence"
        folder.mkdir(parents=True)
        self.plan = folder / "smith-house.dxf"
        with open(PLAN, "rb") as fh:
            self.plan.write_bytes(fh.read())
        from PIL import Image
        self.photo = folder / "smith-lounge.jpg"
        Image.new("RGB", (64, 48), (120, 90, 60)).save(
            self.photo, comment=b"C:\\Clients\\Smith Residence\\lounge.psd")

    def _entries(self, kind):
        if not self.log.exists():
            return []
        lines = [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]
        return [what for k, what in lines if k == kind]

    @property
    def sent(self):
        return self._entries("sent")

    @property
    def connected(self):
        return self._entries("connected")

    def run(self, *command, **env):
        return subprocess.run(
            [sys.executable, *map(str, command)], cwd=str(self.tmp_path),
            env={**self.env, **env}, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=180)

    def build(self, *options, **env):
        """The real CLI, as far as Blender: every AI step comes before it."""
        done = self.run(os.path.join(ROOT, "main.py"), self.plan,
                        "--blender", self.tmp_path / "no-blender.exe",
                        *(self.photo if o == "PHOTO" else o for o in options), **env)
        done.log = done.stdout + done.stderr
        return done


@pytest.fixture
def outside(tmp_path):
    return Outside(tmp_path)


def assert_nothing_private(text):
    lowered = text.lower()
    for private in ("smith", "clients", ".dxf", ".jpg", ".psd", ":\\", ":/", "\\\\",
                    os.path.basename(os.path.expanduser("~")).lower() + "\\"):
        assert private not in lowered, "%r was sent" % private


# ---------------------------------------------------------------------------
# Without consent
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("options", [
    [],
    ["--skip-vision"],
    ["--skip-styling"],
    ["--furnish"],
    ["--images", "PHOTO"],
    ["--images", "PHOTO", "--skip-vision"],
    ["--offline"],
    ["--offline", "--images", "PHOTO", "--furnish"],
    # Consent that names nothing to send, or is withdrawn in the same breath.
    ["--use-ai"],
    ["--use-ai", "--skip-vision", "--images", "PHOTO"],
    ["--ai-styling", "--skip-styling"],
], ids=" ".join)
def test_a_key_alone_sends_nothing(outside, options):
    done = outside.build(*options)

    assert "Step 1: DXF Reconstruction" in done.log and "Blender not found" in done.log, done.log
    assert outside.sent == []
    assert outside.connected == []
    assert "AI:       disabled" in done.log
    assert "Network:  not required" in done.log


def test_photographs_given_without_consent_are_reported_as_not_sent(outside):
    done = outside.build("--images", "PHOTO")
    assert "not sent anywhere" in done.log and "--use-ai" in done.log


@pytest.mark.parametrize("options", [["--use-ai", "--images", "PHOTO"], ["--ai-styling"]],
                         ids=" ".join)
def test_offline_and_consent_together_are_refused(outside, options):
    done = outside.build("--offline", *options)
    assert done.returncode == 2 and "--offline" in done.stderr
    assert outside.sent == [] and outside.connected == []

    # The environment says the same thing as the option, and wins the same way.
    done = outside.build(*options, ARCHX3D_OFFLINE="1")
    assert done.returncode == 2
    assert outside.sent == [] and outside.connected == []


def test_a_build_without_ai_gives_no_later_step_the_key(monkeypatch, tmp_path):
    from test_pipeline_integrity import _run_main

    seen = []
    main, _commands, _output = _run_main(
        monkeypatch, tmp_path, [PLAN, "--skip-vision", "--skip-render"],
        lambda command: seen.append("GEMINI_API_KEY" in os.environ) or True)
    os.environ["GEMINI_API_KEY"] = "not-a-real-key"
    with pytest.raises(SystemExit):
        main.main()
    assert seen and not any(seen)


# ---------------------------------------------------------------------------
# With consent
# ---------------------------------------------------------------------------


def test_consent_to_photographs_sends_those_photographs_only(outside):
    done = outside.build("--use-ai", "--images", "PHOTO")

    assert len(outside.sent) == 1, done.log
    photo, prompt = outside.sent[0]
    assert photo.startswith("\xff\xd8"), "a JPEG goes first"
    assert "smith" not in photo.lower(), "the comment inside the file was sent"
    assert_nothing_private(prompt)
    assert "AI:       enabled (vision scene analysis)" in done.log
    assert "Sending 1 photograph(s) to Google Gemini" in done.log


def test_every_notice_names_everything_sent_with_a_photograph(outside):
    """The user can only agree to what the notice says."""
    done = outside.build("--use-ai", "--images", "PHOTO")
    prompt = outside.sent[0][1]
    facts = [line[2:] for line in prompt.split("KNOWN FACTS")[1].splitlines()
             if line.startswith("- ")]
    # Each fact in the request, and the words a notice needs for it. A new kind
    # of fact fails here until it has been given some.
    disclosed_as = {
        "Floor plan footprint: ": ["overall dimensions"],
        "Ceiling height: ": ["ceiling height"],
        "The plan has ": ["wall count"],
        "The floor plan labels this space as: ": ["room count", "floor area"],
    }
    assert len(facts) == len(disclosed_as)
    words = []
    for fact in facts:
        kinds = [kind for kind in disclosed_as if fact.startswith(kind)]
        assert kinds, "nothing tells the user about %r" % fact
        words += disclosed_as[kinds[0]]

    def read(*path):
        with open(os.path.join(ROOT, *path), encoding="utf-8") as fh:
            return fh.read()

    wizard = read("web", "lib", "wizard.ts").split("PHOTO_UPLOAD_NOTICE =")[1].split(";\n")[0]
    assert "PHOTO_UPLOAD_NOTICE" in read("web", "components", "wizard", "Wizard.tsx")
    guide = read("docs", "USER_GUIDE.md").split("## 6. Using AI")[1].split("## 7.")[0]
    progress = read("modules", "project_api.py").split("reference image(s) to Google")[1][:400]
    for name, notice in {"the wizard": wizard, "the guide": guide, "the command line": done.log,
                         "the progress log": progress}.items():
        text = " ".join(notice.replace('"', " ").split())
        for word in words:
            assert word in text, "%s does not mention the %s" % (name, word)


def test_consent_to_styling_sends_coordinates_and_nothing_that_names_anyone(outside):
    done = outside.build("--ai-styling")

    assert len(outside.sent) == 1, done.log
    prompt = "".join(outside.sent[0])
    assert '"start"' in prompt and '"room_type"' in prompt
    assert_nothing_private(prompt)
    assert "Sending wall, room and opening coordinates to Google Gemini" in done.log

    geometry = json.loads((outside.tmp_path / "work" / "data" / "geometry.json")
                          .read_text(encoding="utf-8"))
    assert "smith" in geometry["metadata"]["source"].lower(), "the test proves nothing without it"
    for name in ("source", "layer", "label", "evidence", "metadata", "cad"):
        assert '"%s"' % name not in prompt


def test_the_styling_prompt_takes_only_what_it_names():
    import style_generator

    path = "C:\\Users\\someone\\Clients\\plan.dxf"
    summary = style_generator.drawing_summary({
        "metadata": {"source": path}, "cad": {"source": path}, "notes": path,
        "walls": [{"start": [0, 0], "end": [1, 0], "thickness": 0.1, "layer": path}],
        "rooms": [{"room_type": "kitchen", "area": 9.0, "polygon": [[0, 0]], "label": path}],
        "openings": [{"kind": "door", "position": [0, 0], "width": 0.9, "evidence": path}],
    })
    assert "someone" not in json.dumps(summary)
    assert summary["walls"] == [{"start": [0, 0], "end": [1, 0], "thickness": 0.1}]
    assert summary["rooms"][0]["room_type"] == "kitchen"


# ---------------------------------------------------------------------------
# The steps themselves, run directly
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("script", ["style_generator.py", "scene_analyzer.py"])
def test_the_steps_refuse_to_send_without_consent_or_when_offline(outside, script):
    outside.build("--offline")  # leaves a geometry.json to point them at
    data = outside.tmp_path / "work" / "data"
    command = [os.path.join(MODULES, script), data / "geometry.json", data / "out.json"]
    if script == "scene_analyzer.py":
        command += ["--images", outside.photo]

    refused = outside.run(*command)
    assert refused.returncode == 2 and "--use-ai" in refused.stdout + refused.stderr
    offline = outside.run(*command, "--use-ai", ARCHX3D_OFFLINE="1")
    assert offline.returncode != 0
    assert outside.sent == [] and outside.connected == []

    assert outside.run(*command, "--use-ai").returncode in (0, 2)
    assert len(outside.sent) == 1, "the refusals above were of something that works"


def test_the_styling_step_has_no_default_drawing_to_send(outside):
    assert outside.run(os.path.join(MODULES, "style_generator.py")).returncode == 2
    assert outside.sent == []


def test_the_client_itself_refuses(monkeypatch):
    from vision import vlm

    monkeypatch.setattr(vlm.GeminiBackend, "_connect",
                        staticmethod(lambda key: pytest.fail("connected")))
    monkeypatch.setenv("GEMINI_API_KEY", "not-a-real-key")
    monkeypatch.delenv("ARCHX3D_OFFLINE", raising=False)
    with pytest.raises(vlm.VLMError, match="agreed"):
        vlm.GeminiBackend("gemini-test")
    monkeypatch.setenv("ARCHX3D_OFFLINE", "1")
    with pytest.raises(vlm.VLMError, match="[Oo]ffline"):
        vlm.GeminiBackend("gemini-test", consent=True)


def test_only_the_two_gated_modules_can_reach_an_ai_service():
    """A third one would need its own gate, and a place in the tests above."""
    found = set()
    for folder, folders, names in os.walk(MODULES):
        folders[:] = [f for f in folders if f != "__pycache__"]
        for name in names:
            if not name.endswith(".py"):
                continue
            path = os.path.join(folder, name)
            with open(path, encoding="utf-8-sig") as fh:
                tree = ast.parse(fh.read())
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and not node.level:
                    modules = [node.module or ""]
                else:
                    continue
                if {m.split(".")[0] for m in modules} & {
                        "google", "openai", "anthropic", "requests", "httpx", "aiohttp",
                        "urllib", "urllib3", "http"}:
                    found.add(os.path.relpath(path, MODULES).replace("\\", "/"))
    assert found == {"style_generator.py", "vision/vlm.py"}


# ---------------------------------------------------------------------------
# The wizard, which asks for itself
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("use_ai, uploads", [(True, 1), (None, 1), (False, 0)])
def test_the_wizard_still_sends_exactly_when_the_user_agreed(
        outside, monkeypatch, use_ai, uploads):
    import project_api

    for name in ("PYTHONPATH", "RECORD_TO", "GEMINI_API_KEY"):
        monkeypatch.setenv(name, outside.env[name])
    monkeypatch.delenv("ARCHX3D_OFFLINE", raising=False)
    monkeypatch.setattr(project_api, "PROJECTS_DIR", str(outside.tmp_path / "projects"))
    monkeypatch.setattr(project_api, "DATA_ROOT", str(outside.tmp_path))
    monkeypatch.setattr(project_api, "_ai_key_configured", lambda: True)
    project = project_api.create_project()["project_id"]
    project_api.attach_dxf(project, "smith-house.dxf", outside.plan.read_bytes())
    project_api.attach_images(project, [("smith-lounge.jpg", outside.photo.read_bytes())])

    options = {"wall_height": 3.0}
    if use_ai is not None:
        options["use_ai"] = use_ai
    job = project_api.JOBS.create(project, "analyse")
    project_api._run_analysis(job, project, options)

    assert job.status == "READY_FOR_REVIEW", job.error
    assert len(outside.sent) == uploads
    for parts in outside.sent:
        assert_nothing_private(parts[1])
