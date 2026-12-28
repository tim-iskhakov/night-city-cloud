import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import launch_with_hermes
from launch_with_hermes import build_hermes_cli_environment, main


class HermesEnvBridgeTests(unittest.TestCase):
    def test_selects_current_hermes_cheap_backend_without_copying_api_keys(self):
        env = build_hermes_cli_environment({"PATH": "/bin"})
        self.assertEqual(env["AI_BACKEND"], "hermes-cli")
        self.assertEqual(env["HERMES_GM_PROVIDER"], "openkodo")
        self.assertEqual(env["HERMES_GM_MODEL"], "deepseek-v4.1-flash-1214")
        self.assertNotIn("AI_API_KEY", env)
        self.assertEqual(env["PATH"], "/bin")

    def test_launcher_runs_server_as_a_child_with_hermes_environment_on_windows(self):
        run = Mock(return_value=SimpleNamespace(returncode=0))
        old_subprocess = getattr(launch_with_hermes, "subprocess", None)
        launch_with_hermes.subprocess = SimpleNamespace(run=run)
        try:
            with patch.dict("launch_with_hermes.os.environ", {"PATH": "test-path"}, clear=True), \
                    patch("launch_with_hermes.sys.argv", ["launch_with_hermes.py", "--port", "18773"]), \
                    patch("launch_with_hermes.sys.executable", "python-test.exe"), \
                    patch("launch_with_hermes.os.execvpe") as execvpe:
                main()
            run.assert_called_once()
            command = run.call_args.args[0]
            self.assertEqual(command[0], "python-test.exe")
            self.assertTrue(command[1].endswith("server.py"))
            self.assertEqual(command[-2:], ["--port", "18773"])
            self.assertEqual(run.call_args.kwargs["env"]["AI_BACKEND"], "hermes-cli")
            self.assertEqual(run.call_args.kwargs["env"]["HERMES_GM_MODEL"], "deepseek-v4.1-flash-1214")
            self.assertNotIn("AI_API_KEY", run.call_args.kwargs["env"])
            execvpe.assert_not_called()
        finally:
            if old_subprocess is None:
                del launch_with_hermes.subprocess
            else:
                launch_with_hermes.subprocess = old_subprocess

    def test_explicit_hermes_model_overrides_are_preserved(self):
        env = build_hermes_cli_environment({
            "PATH": "/bin",
            "HERMES_GM_PROVIDER": "xai-oauth",
            "HERMES_GM_MODEL": "grok-current",
        })
        self.assertEqual(env["HERMES_GM_PROVIDER"], "xai-oauth")
        self.assertEqual(env["HERMES_GM_MODEL"], "grok-current")


if __name__ == "__main__":
    unittest.main()
