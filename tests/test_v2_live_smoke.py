"""The live smoke script, with fake HTTP only. No OpenAI and no ElevenLabs."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

os.environ["F1_RADIO_PLANNER"] = "rules"
os.environ["F1_PG_ENABLED"] = "0"
os.environ.pop("F1_RADIO_GROW", None)

from telemetry.radio_delivery import library_voice_id

ROOT = Path(__file__).resolve().parents[1]
SENTINEL_OPENAI = "sk-test-smoke-sentinel-openai"
SENTINEL_ELEVEN = "el-test-smoke-sentinel-eleven"


def _script():
    path = ROOT / "scripts" / "v2_live_smoke.py"
    spec = importlib.util.spec_from_file_location("v2_live_smoke", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class _Body:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self) -> "_Body":
        return self

    def __exit__(self, *_exc: object) -> bool:
        return False


def _fake_urlopen(req: object, timeout: float = 0, context: object = None) -> _Body:
    url = str(getattr(req, "full_url", "") or "")
    if "elevenlabs.io" in url:
        return _Body(b"ID3-fake-mp3")
    raw = getattr(req, "data", b"") or b""
    body = json.loads(raw.decode("utf-8"))
    system = body["messages"][0]["content"]
    if "turn_class" in system:
        content = json.dumps({"intent": "TYRE_STATUS", "turn_class": "question"})
    else:
        content = json.loads(body["messages"][1]["content"])["draft"]
    payload = {
        "choices": [{"message": {"content": content}}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 4},
    }
    return _Body(json.dumps(payload).encode("utf-8"))


class V2LiveSmokeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.script = _script()
        self.env = {
            "OPENAI_API_KEY": SENTINEL_OPENAI,
            "OPEN_AI_API_KEY": "",
            "ELEVENLABS_API_KEY": SENTINEL_ELEVEN,
            "ELEVENLABS_VOICE_ID": library_voice_id(),
            "ELEVENLABS_MODEL_ID": "eleven_v4",
            "F1_RADIO_PLANNER": "rules",
            "F1_PG_ENABLED": "0",
        }

    def _run(self, argv: list[str], *, env: dict[str, str] | None = None, urlopen=None, out: Path | None = None) -> tuple[int, str]:
        sink = io.StringIO()
        opener = urlopen or _fake_urlopen
        with mock.patch.dict(os.environ, env if env is not None else self.env, clear=False):
            with mock.patch("dotenv.load_dotenv", return_value=False):
                with mock.patch("urllib.request.urlopen", side_effect=opener):
                    with redirect_stdout(sink):
                        code = self.script.run(argv, out_path=out)
        return code, sink.getvalue()

    def test_without_yes_calls_nothing(self) -> None:
        calls: list[object] = []

        def boom(*_a, **_k):
            calls.append(True)
            raise AssertionError("network")

        code, text = self._run([], urlopen=boom)
        self.assertEqual(code, 2)
        self.assertIn("without --yes", text)
        self.assertEqual(calls, [])
        self.assertNotIn(SENTINEL_OPENAI, text)

    def test_missing_key_names_the_variable_only(self) -> None:
        env = dict(self.env)
        env["OPENAI_API_KEY"] = ""
        env["OPEN_AI_API_KEY"] = ""
        code, text = self._run(["--yes"], env=env, urlopen=lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("network")))
        self.assertEqual(code, 2)
        self.assertIn("OPENAI_API_KEY", text)
        self.assertNotIn("Traceback", text)
        self.assertNotIn(SENTINEL_ELEVEN, text)

    def test_timeout_has_no_traceback_and_no_secret(self) -> None:
        def timed_out(*_a, **_k):
            raise TimeoutError("slow")

        code, text = self._run(["--yes"], urlopen=timed_out)
        self.assertEqual(code, 1)
        self.assertIn("OpenAI request timed out", text)
        self.assertNotIn("Traceback", text)
        self.assertNotIn(SENTINEL_OPENAI, text)
        self.assertNotIn(SENTINEL_ELEVEN, text)

    def test_success_writes_audio_and_prints_the_metrics(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as folder:
            destination = Path(folder) / "smoke.mp3"
            code, text = self._run(["--yes", "--question", "How are the tyres?"], out=destination)
            self.assertEqual(code, 0, text)
            self.assertEqual(destination.read_bytes(), b"ID3-fake-mp3")
        self.assertIn("provider: openai", text)
        self.assertIn("stage_import_ms:", text)
        self.assertIn("stage_context_ms:", text)
        self.assertIn("unaccounted_ms:", text)
        self.assertIn("prompt_tokens: 22", text)
        self.assertIn("completion_tokens: 8", text)
        self.assertIn("llm_est_cost_usd:", text)
        self.assertIn("tts_chars:", text)
        self.assertIn("voice_id_matches_library: true", text)
        self.assertIn("tts_est_cost_usd:", text)
        self.assertIn("reply:", text)
        self.assertNotIn(SENTINEL_OPENAI, text)
        self.assertNotIn(SENTINEL_ELEVEN, text)
        self.assertNotIn("Traceback", text)
        reply = text.split("reply: ", 1)[1].split("\n", 1)[0].strip()
        self.assertTrue(reply)
        self.assertLessEqual(len(reply), 120)

    def test_unexpected_error_names_the_type_and_hides_the_key(self) -> None:
        def boom(argv: list[str] | None = None, *, out_path: Path | None = None) -> int:
            raise RuntimeError(f"failed {SENTINEL_OPENAI}")

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": SENTINEL_OPENAI}, clear=False):
            with mock.patch.object(self.script, "run", boom):
                sink = io.StringIO()
                with redirect_stdout(sink):
                    code = self.script.main(["--yes"])
        text = sink.getvalue()
        self.assertEqual(code, 1)
        self.assertIn("RuntimeError:", text)
        self.assertIn("[redacted]", text)
        self.assertNotIn(SENTINEL_OPENAI, text)
        self.assertNotIn("Traceback", text)


if __name__ == "__main__":
    unittest.main()
