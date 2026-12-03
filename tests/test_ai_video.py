"""The free AI video maker uses one shared daily slot and keeps videos private to their creator."""
import json
import os
import secrets
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

DATA = tempfile.TemporaryDirectory(prefix="cutro-aivideo-")
os.environ["CUTRO_DATA"] = DATA.name
os.environ["DATABASE_URL"] = ""
os.environ["CUTRO_AI_VIDEO_SECRET"] = secrets.token_urlsafe(48)
sys.path.insert(0, ".")
from studio import ai_video, ctx, db, media, tools  # noqa: E402

db.init()
fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


uid, other = "aivideo_user_0001", "aivideo_user_0002"
with db.engine.begin() as c:
    for user_id, email in ((uid, "video-one@example.test"), (other, "video-two@example.test")):
        c.execute(db.users.insert().values(id=user_id, email=email, name="Test", created_at=time.time()))

story = {"title": "A test story", "scenes": [
    {"heading": f"Scene {i}", "caption": "A short scene for a test.", "theme": "ocean"} for i in range(1, 6)
]}
api_keys = [f"test-gemini-api-key-{i}-not-a-real-secret" for i in range(1, 6)]
ai_video.save_keys(api_keys)
with db.engine.connect() as c:
    encrypted_keys = c.execute(db.ai_video_settings.select()).mappings().one()["encrypted_keys"]
check("saved Gemini keys are encrypted at rest", all(key not in encrypted_keys for key in api_keys))
check("only key status, never the keys, is reported",
      ai_video.key_status()["keys_configured"] and all(key not in str(ai_video.status(uid)) for key in api_keys))


try:
    ai_video.save_keys(api_keys[:4])
    check("all five keys are required", False)
except ValueError:
    check("all five keys are required", True)

with patch.object(ai_video.config, "ai_video_secret", return_value="a-different-encryption-secret-that-is-long-enough"):
    check("changing the encryption secret does not silently lose saved keys",
          not ai_video.key_status()["keys_configured"] and "cannot be unlocked" in ai_video.key_status()["key_problem"])

rejected_key = "test-gemini-key-that-must-not-leak"
rejected = ai_video.ai.httpx.Response(401, text=f"Invalid key: {rejected_key}")
with patch.object(ai_video.ai, "base_url", return_value="https://gemini.example/models"), \
        patch.object(ai_video.ai.httpx, "post", return_value=rejected) as request:
    try:
        ai_video.ai.call_gemini("gemini-test", "A test", ai_video.SCHEMA, rejected_key)
        check("Gemini rejects an invalid key", False)
    except ai_video.ai.AIError as e:
        check("Gemini error messages never include the supplied key", rejected_key not in str(e))
        check("the supplied key goes in the Gemini header",
              request.call_args.kwargs["headers"]["x-goog-api-key"] == rejected_key)


def write_video(_story, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(b"test video")


with patch.object(ai_video.ai, "provider", return_value="gemini"), \
        patch.object(ai_video.ai, "models", return_value=["gemini-test"]), \
        patch.object(ai_video.ai, "call_gemini", return_value=(story, 12, 8)) as call:
    with ctx.as_user(uid):
        try:
            ai_video.create(uid, "")
            check("empty prompts are rejected", False)
        except ValueError:
            check("empty prompts are rejected", True)

        with patch.object(ai_video, "_render", side_effect=RuntimeError("test render failure")):
            try:
                ai_video.create(uid, "A story")
                check("failed renders release today's shared slot", False)
            except RuntimeError:
                check("failed renders release today's shared slot", ai_video.status(uid)["available"])

        with patch.object(ai_video, "_render", side_effect=write_video):
            made = ai_video.create(uid, "A story")
        state = ai_video.status(uid)
        check("Gemini is called once per attempted video", call.call_count == 2)
        check("the generated video appears in the owner's history",
              bool(state["today_video"]) and len(state["history"]) == 1)
        own_file = ai_video.video_file(uid, made["id"])
        check("only its owner can fetch the video",
              bool(own_file and own_file.is_file()) and ai_video.video_file(other, made["id"]) is None)
        try:
            ai_video.create(other, "Another story")
            check("the daily slot is shared across users", False)
        except ai_video.DailyLimit:
            check("the daily slot is shared across users", True)

    with patch.object(ai_video.ai, "call_gemini", side_effect=[
            ai_video.ai.AIError("HTTP 403 invalid key"),
            ai_video.ai.AIError("HTTP 429 quota"),
            (story, 12, 8),
    ]) as fallback, ctx.as_user(uid):
        ai_video._storyboard("A story", api_keys)
        check("invalid and rate-limited keys fall back in order",
              fallback.call_count == 3 and [call.args[3] for call in fallback.call_args_list]
              == api_keys[:3])

if tools.missing():
    print("SKIP the 30-second video render: FFmpeg tools are not installed")
else:
    with tempfile.TemporaryDirectory(prefix="cutro-render-test-") as folder:
        rendered = os.path.join(folder, "video.mp4")
        ai_video._render(story, Path(rendered))
        probe = json.loads(media.run([
            "ffprobe", "-v", "error", "-show_entries", "format=duration:stream=width,height",
            "-of", "json", rendered,
        ]))
        stream = probe["streams"][0]
        check("rendered output is exactly 30 seconds at 720 by 1280",
              float(probe["format"]["duration"]) == 30 and (stream["width"], stream["height"]) == (720, 1280))

ai_video.clear_keys()
check("the server owner can remove saved keys", not ai_video.key_status()["keys_saved"])
db.engine.dispose()
DATA.cleanup()
sys.exit(1 if fails else 0)
