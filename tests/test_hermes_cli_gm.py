import json
import io
import os
import subprocess
import unittest
from unittest.mock import patch

from server import AIRequestError, HermesCLIGM, create_gm_from_env


class HermesCLIGMTests(unittest.TestCase):
    def test_uses_hermes_oauth_model_without_passing_a_key_and_parses_real_output(self):
        output = "\n".join([
            'Session: local-test-session',
            json.dumps({"type": "text", "text": "У ворот видны свежие следы."}),
            json.dumps({"type": "result", "exit_code": 0, "text": "У ворот видны свежие следы."}),
            "session_id: local-test-session",
        ])
        state = {
            "campaignName": "Проверка", "epoch": "2045",
            "scene": {"title": "Склад", "description": "Начальная сцена"},
            "playerName": "Тим", "character": {"name": "Ви", "role": "Соло"},
            "combat": {"active": True, "round": 1, "combatants": [{
                "id": "npc-1", "name": "Охранник", "isPlayer": False, "hp": 11, "maxHp": 24,
                "armor": {"body": {"current": 2, "max": 4}, "head": {"current": 0, "max": 0}},
            }]},
            "events": [{"kind": "action", "text": "Осматриваю ворота"}],
        }
        class FakeProcess:
            def __init__(self):
                self.stdout = io.BytesIO(output.encode("utf-8"))
                self.returncode = 0
                self.wait_timeout = None

            def wait(self, timeout=None):
                self.wait_timeout = timeout
                return self.returncode

            def kill(self):
                self.returncode = -9

        process = FakeProcess()
        with patch("server.subprocess.Popen", return_value=process) as run:
            gm = HermesCLIGM(provider="openai-codex", model="gpt-6-luna")
            self.assertEqual(gm.respond(state), "У ворот видны свежие следы.")
        command = run.call_args.args[0]
        self.assertIn("openai-codex", command)
        self.assertIn("gpt-6-luna", command)
        self.assertNotIn("--api-key", command)
        self.assertEqual(run.call_args.kwargs["stdout"], subprocess.PIPE)
        self.assertEqual(run.call_args.kwargs["stderr"], subprocess.PIPE)  # stderr пишется в лог сервера
        prompt = command[command.index("-q") + 1]
        self.assertIn("Осматриваю ворота", prompt)
        self.assertIn('"name":"Охранник"', prompt)
        self.assertIn('"hp":11', prompt)
        self.assertEqual(process.wait_timeout, 90)

    def test_rejects_oversized_cli_stream_without_buffering_unbounded_output(self):
        output = b"n" * 128_001 + b"\n" + json.dumps({
            "type": "result", "exit_code": 0, "text": "Короткий ответ мастера.",
        }).encode("utf-8") + b"\n"

        class FakeProcess:
            def __init__(self):
                self.stdout = io.BytesIO(output)
                self.returncode = 0
                self.killed = False

            def wait(self, timeout=None):
                return self.returncode

            def kill(self):
                self.killed = True

        fake_process = FakeProcess()
        state = {"campaignName": "Проверка", "scene": {"title": "Склад"}, "events": []}
        with patch("server.subprocess.run", return_value=subprocess.CompletedProcess([], 0, output.decode("utf-8"), "")):
            with patch("server.subprocess.Popen", return_value=fake_process):
                with self.assertRaisesRegex(AIRequestError, "предел.*вывода"):
                    HermesCLIGM(provider="openai-codex", model="gpt-6-luna").respond(state)
        self.assertTrue(fake_process.killed)

    def test_reports_selected_hermes_model_as_ready(self):
        gm = HermesCLIGM(provider="openai-codex", model="gpt-6-luna")
        self.assertTrue(gm.status()["configured"])
        self.assertEqual(gm.status()["model"], "gpt-6-luna")
        self.assertIn("Hermes", gm.status()["message"])

    def test_env_factory_selects_hermes_cli_backend(self):
        with patch.dict(os.environ, {
            "AI_BACKEND": "hermes-cli",
            "HERMES_GM_PROVIDER": "openai-codex",
            "HERMES_GM_MODEL": "gpt-6-luna",
        }, clear=False):
            gm = create_gm_from_env()
        self.assertIsInstance(gm, HermesCLIGM)
        self.assertEqual(gm.provider, "openai-codex")
        self.assertEqual(gm.model, "gpt-6-luna")


if __name__ == "__main__":
    unittest.main()


class HermesCLIGMTimeoutAndEnvTests(unittest.TestCase):
    def test_timeout_kills_process_and_reports_seconds(self):
        class HangingProcess:
            def __init__(self):
                self.stdout = io.BytesIO(b"")
                self.stderr = io.BytesIO(b"slow start")
                self.returncode = None
                self.killed = False

            def wait(self, timeout=None):
                if self.returncode is None:
                    raise subprocess.TimeoutExpired(cmd="hermes", timeout=timeout)
                return self.returncode

            def kill(self):
                self.killed = True
                self.returncode = -9

        process = HangingProcess()
        with patch("server.subprocess.Popen", return_value=process) as run:
            gm = HermesCLIGM(provider="openkodo", model="deepseek-v4.1-flash-1214", timeout=1)
            with self.assertRaisesRegex(AIRequestError, "не ответил за 1 секунд"):
                gm.respond({"campaignName": "Проверка", "scene": {}, "character": None, "events": []})
        self.assertTrue(process.killed)
        self.assertEqual(run.call_args.kwargs["stderr"], subprocess.PIPE)

    def test_invalid_ai_timeout_env_falls_back_to_default(self):
        with patch.dict(os.environ, {"AI_TIMEOUT": "abc"}, clear=False):
            gm = HermesCLIGM.from_env()
            self.assertEqual(gm.timeout, 90)
        with patch.dict(os.environ, {"AI_TIMEOUT": "-5"}, clear=False):
            gm = HermesCLIGM.from_env()
            self.assertEqual(gm.timeout, 90)
