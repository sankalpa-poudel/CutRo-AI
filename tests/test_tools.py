"""The errors people hit on a fresh install: ffmpeg not found ("[WinError 2]"), the speech model not downloaded,
and an AI model name the service does not know. Runs against the code directly; nothing is downloaded."""
import builtins, io, os, shutil, sys, tarfile, tempfile, types
from pathlib import Path
os.environ["PEAKCUT_DATA"] = tempfile.mkdtemp(prefix="pc-tools-"); os.environ["DATABASE_URL"] = ""
os.environ.pop("PEAKCUT_MODELS", None)          # this test makes and removes a model: only ever inside its own folder
os.environ.update(PEAKCUT_AI_PROVIDER="gemini", PEAKCUT_AI_MODELS="gemini-old", PEAKCUT_AI_KEY="test-key-123456")
sys.path.insert(0, ".")
from studio import ai, config, fetch_model, safe, tools
fails = []
def check(n, got, want=True):
    ok = want(got) if callable(want) else got == want
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else f"   got {got!r}")); ok or fails.append(n)

# ---- ffmpeg
real_path = os.environ.get("PATH", "")
exe = ".exe" if sys.platform == "win32" else ""
hidden = tempfile.mkdtemp(prefix="pc-ff-")
for name in tools.NEEDED:
    f = Path(hidden) / (name + exe); f.write_bytes(b"x"); f.chmod(0o755)
os.environ["PATH"] = tempfile.mkdtemp(prefix="pc-empty-")            # a PATH with no ffmpeg on it
real_places = tools._places
tools._places = lambda: []
check("with ffmpeg nowhere, both programs are reported missing", tools.setup(), ["ffmpeg", "ffprobe"])
err = FileNotFoundError(2, "The system cannot find the file specified")
check("the bare Windows error becomes what to do about it", "ffmpeg" in safe.friendly(err) and "install" in safe.friendly(err), True)
check("...also when it arrives as text", "ffmpeg" in safe.friendly(RuntimeError("[WinError 2] The system cannot find the file specified")), True)
check("an unrelated error is left as it is", safe.friendly(ValueError("That link is a playlist.")), "That link is a playlist.")
tools._places = lambda: [Path(hidden)]
check("installed but not on the PATH yet: found in its folder and used from there", (tools.setup(), bool(shutil.which("ffmpeg"))), ([], True))
os.environ["PATH"] = real_path
os.environ["PEAKCUT_FFMPEG_DIR"] = hidden
tools._places = real_places
check("PEAKCUT_FFMPEG_DIR is looked in first", tools._places()[0], Path(hidden))
tools.setup()

# ---- Vercel's function bundle supplies its own Linux ffmpeg and ffprobe
bundled = types.ModuleType("ffprobe_binaries")
bundled.get_ffmpeg_path = lambda: str(Path(hidden) / ("ffmpeg" + exe))
bundled.get_ffprobe_path = lambda: str(Path(hidden) / ("ffprobe" + exe))
previous_bundle = sys.modules.get("ffprobe_binaries")
sys.modules["ffprobe_binaries"] = bundled
os.environ.pop("PEAKCUT_FFMPEG_DIR", None)
os.environ["VERCEL"] = "1"
os.environ["PATH"] = tempfile.mkdtemp(prefix="pc-empty-vercel-")
check("Vercel finds its bundled ffmpeg and ffprobe",
      (tools.setup(), os.path.normcase(shutil.which("ffmpeg")), os.path.normcase(shutil.which("ffprobe"))),
      ([], os.path.normcase(str(Path(hidden) / ("ffmpeg" + exe))),
       os.path.normcase(str(Path(hidden) / ("ffprobe" + exe)))))
real_import = builtins.__import__
tools._ffprobe_binaries = None
def no_bundle(name, *args, **kwargs):
    if name == "ffprobe_binaries":
        raise ModuleNotFoundError("No module named 'ffprobe_binaries'", name=name)
    return real_import(name, *args, **kwargs)
builtins.__import__ = no_bundle
try:
    tools._places()
    check("a missing Vercel bundle is reported without crashing app startup", "ffprobe_binaries" in tools._bundle_error)
finally:
    builtins.__import__ = real_import
    tools._ffprobe_binaries = bundled
os.environ.pop("VERCEL", None)
os.environ["PATH"] = real_path
if previous_bundle is None:
    sys.modules.pop("ffprobe_binaries", None)
else:
    sys.modules["ffprobe_binaries"] = previous_bundle
os.environ["PEAKCUT_FFMPEG_DIR"] = hidden
tools.setup()

# ---- the speech model
d = config.ASR_MODEL_DIR
assert str(d).startswith(os.environ["PEAKCUT_DATA"]), "the test must only touch its own folder"
check("no model to begin with", fetch_model.ready(), False)
d.mkdir(parents=True); (d / "tokens.txt").write_text("a 1")
check("half a model (a download that was cut off) does not count", fetch_model.ready(), False)
class Stream:
    """What urlopen gives back: read() in pieces, then b"". `stall` makes it time out partway, like a dead connection."""
    def __init__(self, data, stall=False): self.f, self.stall = io.BytesIO(data), stall; self.headers = {"Content-Length": str(len(data))}
    def __enter__(self): return self
    def __exit__(self, *a): pass
    def read(self, n=-1):
        if self.stall and self.f.tell() > 0: raise TimeoutError("The read operation timed out")
        return self.f.read(5 if self.stall else n)
def model_bytes():
    buf = tempfile.mkdtemp(prefix="pc-tar-"); src = Path(buf) / config.ASR_MODEL_NAME; src.mkdir()
    for n in ("tokens.txt", "encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx"):
        (src / n).write_bytes(b"model")
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:bz2") as t:
        t.add(src, arcname=config.ASR_MODEL_NAME)
    return out.getvalue()
seen = {}
def fake_open(req, timeout=None):
    seen["timeout"] = timeout
    return Stream(model_bytes())
fetch_model.urllib.request.urlopen = fake_open
fetch_model.ensure()
check("the model is downloaded by itself and put in place whole", (fetch_model.ready(), sorted(p.name for p in d.iterdir())),
      (True, ["decoder.int8.onnx", "encoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"]))
check("nothing is left over from the download", sorted(p.name for p in config.MODELS_DIR.iterdir()), [config.ASR_MODEL_NAME])
check("the download gives up on a silent connection instead of waiting forever", seen["timeout"], lambda t: t is not None and 0 < t <= 120)
shutil.rmtree(d)
def no_internet(req, timeout=None):
    raise OSError("getaddrinfo failed")
fetch_model.urllib.request.urlopen = no_internet
try:
    fetch_model.ensure(); said = ""
except RuntimeError as e:
    said = str(e)
check("no internet: said in plain words, and no half model left behind", ("internet" in said, fetch_model.ready(), d.exists()), (True, False, False))
check("the real reason is shown too, so it can be fixed", "getaddrinfo failed" in said, True)
check("and so is how to try again by hand", "python -m studio.fetch_model" in said, True)
fetch_model.urllib.request.urlopen = lambda req, timeout=None: Stream(model_bytes(), stall=True)
try:
    fetch_model.ensure(); said = ""
except RuntimeError as e:
    said = str(e)
check("a connection that stalls partway fails cleanly, with its reason", "timed out" in said, True)
check("a stalled download leaves no partial file and frees the lock", (sorted(p.name for p in config.MODELS_DIR.iterdir()), fetch_model.state["en"]["doing"], fetch_model._locks["en"].locked()), ([], False, False))

# ---- the AI
check("an unknown model name", ai.explain("HTTP 404 models/gemini-old is not found for API version v1beta"), lambda s: "gemini-old" in s and "Find models" in s)
check("a refused key", ai.explain("HTTP 400 API key not valid. Please pass a valid API key."), lambda s: "refused the key" in s)
check("out of quota", ai.explain("HTTP 429 You exceeded your current quota"), lambda s: "limit" in s)
check("cannot be reached", ai.explain("[Errno 11001] getaddrinfo failed"), lambda s: "couldn't reach" in s)
check("anything else is not guessed at", ai.explain("something odd"), "")
ai.note_problem("HTTP 404 model not found")
check("the reason is kept for the dashboard, and cleared when the AI answers again", (bool(ai.problem["text"]), (ai.clear_problem(), ai.problem["text"])[1]), (True, ""))

print("ALL PASSED" if not fails else f"{len(fails)} failed")
shutil.rmtree(os.environ["PEAKCUT_DATA"], ignore_errors=True); shutil.rmtree(hidden, ignore_errors=True)
sys.exit(1 if fails else 0)
