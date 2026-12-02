"""The speech-to-text models and the spoken languages they cover.

English uses Parakeet. A single multilingual Whisper model covers the other languages and is downloaded only when
someone asks for one, from Settings -> Speech models or when adding a video in that language.

A model is unpacked next to where it will live and moved into place only when it is whole, so a download that was
cut off can never leave half a model behind. When a model's fingerprint (SHA-256) is known, the downloaded file is
checked against it before anything is unpacked. (python -m studio.fetch_model [language] gets one ahead of time.)"""
import hashlib
import shutil
import sys
import tarfile
import threading
import time
import urllib.request

from . import config, safe

_SHERPA = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"

# model key -> (name shown on the pages, folder name, download URL, size in MB, credit, SHA-256 or "", model type)
# The folder name must also be the one folder inside the downloaded .tar.bz2.
MODELS = {
    "en": ("English", config.ASR_MODEL_NAME, _SHERPA + config.ASR_MODEL_NAME + ".tar.bz2", 480,
           "Parakeet TDT 0.6b v2 by NVIDIA (CC-BY-4.0)", "", "transducer"),
    "ar": ("Arabic", config.ASR_MODEL_AR, config.ASR_MODEL_AR_URL, 107,
           "FastConformer Arabic by NVIDIA (CC-BY-4.0)", config.ASR_MODEL_AR_SHA256, "transducer"),
    "multi": ("Multilingual", "sherpa-onnx-whisper-tiny",
              _SHERPA + "sherpa-onnx-whisper-tiny.tar.bz2", 116,
              "Whisper tiny multilingual (99 languages)", "", "whisper"),
}
DEFAULT = "en"
WAIT = 60   # seconds of silence from the connection before giving up, so a stalled download cannot hang everything

LANGUAGES = {
    "en": "English",
    "hi": "Hindi",
    "es": "Spanish",
    "fr": "French",
    "de": "German",
    "pt": "Portuguese",
    "ja": "Japanese",
    "ko": "Korean",
    "zh": "Mandarin Chinese",
    "it": "Italian",
    "id": "Indonesian",
    "tr": "Turkish",
    "ur": "Urdu",
    "ar": "Arabic",
}
MODEL_FOR = {"en": "en", "ar": "ar", **{lang: "multi" for lang in LANGUAGES if lang not in ("en", "ar")}}
_locks = {model: threading.Lock() for model in MODELS}
state = {model: {"doing": False, "percent": 0, "error": ""} for model in MODELS}
for _lang, _model in MODEL_FOR.items():
    state[_lang] = state[_model]


class WrongFile(Exception):
    """The downloaded file is not the one expected: its fingerprint does not match."""


def known(lang) -> bool:
    return lang in MODEL_FOR or lang in MODELS


def model_key(lang: str) -> str:
    return MODEL_FOR.get(lang, lang)


def mode(lang: str) -> str:
    model = MODELS[model_key(lang)]
    return model[6] if len(model) > 6 else "transducer"


def model_languages(model: str) -> list:
    return [lang for lang, key in MODEL_FOR.items() if key == model]


def label(lang) -> str:
    return LANGUAGES.get(lang, MODELS.get(lang, (str(lang),))[0])


def folder(lang: str = DEFAULT):
    return config.MODELS_DIR / MODELS[model_key(lang)][1]


def ready(lang: str = DEFAULT) -> bool:
    """Is the whole model present?"""
    d = folder(lang)
    if mode(lang) == "whisper":
        return (any(d.glob("*-tokens.txt")) and any(d.glob("*-encoder*.onnx"))
                and any(d.glob("*-decoder*.onnx")))
    if not (d / "tokens.txt").is_file():
        return False
    return all(any(d.glob(f"{part}*.onnx")) for part in ("encoder", "decoder", "joiner"))


def status(lang: str) -> str:
    """'ready', 'downloading' or 'missing'."""
    key = model_key(lang)
    return "ready" if ready(lang) else "downloading" if state[key]["doing"] else "missing"


def ensure(lang: str = DEFAULT, start: bool = True) -> None:
    """Make sure the model is on this computer, downloading it if needed. With start=False nothing new is downloaded: this only
    waits for a download that is already running, and says so if the model is not there."""
    key = model_key(lang)
    if ready(lang):
        return
    if not start:
        while state[key]["doing"] and not ready(lang):
            time.sleep(1)
        if ready(lang):
            return
        raise RuntimeError(f"{label(lang)} needs its speech model, which isn't on this computer yet. "
                           "Add it in Settings → Speech models (an admin can do this), then try again.")
    with _locks[key]:
        if not ready(lang):
            _fetch(key)


def _save(lang: str, dest) -> str:
    """Save the archive to dest, giving up if the connection goes quiet for WAIT seconds. Returns its SHA-256."""
    key = model_key(lang)
    st, digest = state[key], hashlib.sha256()
    with urllib.request.urlopen(MODELS[key][2], timeout=WAIT) as r, open(dest, "wb") as f:
        total, got = int(r.headers.get("Content-Length") or 0), 0
        while chunk := r.read(1 << 20):
            f.write(chunk)
            digest.update(chunk)
            got += len(chunk)
            if total > 0:
                st["percent"] = min(99, got * 100 // total)
    return digest.hexdigest()


def _fetch(lang: str):
    key = model_key(lang)
    name, size, want = MODELS[key][1], MODELS[key][3], MODELS[key][5]
    st = state[key]
    st.update(doing=True, percent=0, error="")
    print(f"\n  Downloading the {label(lang)} speech model (one time, about {size} MB)...\n", flush=True)
    config.MODELS_DIR.mkdir(parents=True, exist_ok=True)
    tmp, part = config.MODELS_DIR / f"speech-model-{key}.tar.bz2", config.MODELS_DIR / f"speech-model-{key}.unpacking"
    try:
        got_sha = _save(lang, tmp)
        if want and got_sha != want:
            raise WrongFile(f"its fingerprint (SHA-256) is {got_sha}, but CutRo AI expects {want}")
        shutil.rmtree(part, ignore_errors=True)
        part.mkdir()
        with tarfile.open(tmp, "r:bz2") as t:
            for m in t.getmembers():  # only plain files and folders that stay inside the unpacking folder
                if (m.isfile() or m.isdir()) and not m.name.startswith(("/", "..")) and ".." not in m.name.split("/"):
                    t.extract(m, part)
        got = part / name
        if not got.is_dir():
            raise OSError("the download did not contain the model")
        shutil.rmtree(folder(key), ignore_errors=True)        # a half-finished one from before
        got.rename(folder(key))
        st["percent"] = 100
        print(f"  {label(lang)} speech model ready.\n", flush=True)
    except WrongFile as e:
        st["error"] = f"The downloaded file is not the expected one: {e}."
        raise RuntimeError(f"CutRo AI downloaded the {label(lang)} speech model, but the file is not the one it expects, "
                           "so it was not used: it may have been changed or damaged on the way. Nothing was unpacked. "
                           "Try again later. If a different download address was set (a mirror), it must hold the very "
                           f"same file. Details: {e}.") from e
    except Exception as e:  # noqa: BLE001
        st["error"] = safe.friendly(e, 200)
        raise RuntimeError(f"CutRo AI couldn't download its {label(lang)} speech model (about {size} MB, needed once). "
                           "Check the internet connection and free disk space, then try again, or run "
                           f"python -m studio.fetch_model {lang} to see what goes wrong. What it reported: {st['error']}") from e
    finally:
        st["doing"] = False
        tmp.unlink(missing_ok=True)
        shutil.rmtree(part, ignore_errors=True)


def start(lang: str) -> None:
    """Begin downloading in the background (from the pages); progress is in state[lang]."""
    key = model_key(lang)
    if ready(lang) or state[key]["doing"]:
        return
    state[key].update(doing=True, percent=0, error="")    # shown as downloading straight away

    def run():
        try:
            with _locks[key]:
                if not ready(lang):
                    _fetch(key)
        except Exception:  # noqa: BLE001 - the reason is kept in state[lang]["error"]
            pass
        finally:
            state[key]["doing"] = False
    threading.Thread(target=run, daemon=True, name=f"fetch-{key}").start()


def remove(lang: str) -> None:
    """Delete a downloaded model to free the space. English stays: it is what CutRo AI uses by default."""
    from . import transcribe
    key = model_key(lang)
    if key == DEFAULT:
        raise ValueError("The English speech model is always kept.")
    with _locks[key]:
        if state[key]["doing"]:
            raise RuntimeError(f"The {label(lang)} speech model is still downloading.")
        users = model_languages(key) or [lang]
        for user_lang in users:
            if not transcribe.unload(user_lang):
                raise RuntimeError(f"The {label(user_lang)} speech model is being used right now. Try again when the "
                                   "videos in that language are done.")
        try:
            shutil.rmtree(folder(key))
        except FileNotFoundError:
            pass
        except OSError as e:
            raise RuntimeError(f"Couldn't delete the {label(lang)} speech model: {e}") from e
        state[key].update(percent=0, error="")


def main():
    lang = sys.argv[1] if len(sys.argv) > 1 else DEFAULT
    if not known(lang):
        raise SystemExit(f"Unknown language {lang!r}. Known: {', '.join(LANGUAGES)}")
    if ready(lang):
        print(f"{label(lang)} speech model already present.")
        return
    ensure(lang)


if __name__ == "__main__":
    main()
