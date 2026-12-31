import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


BOT = Path(__file__).resolve().parents[1] / "gate_bot.py"


class OfflineDemoTests(unittest.TestCase):
    def run_demo(self, *options, commands=""):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            shutil.copyfile(BOT, folder / BOT.name)
            # The demo must not depend on a valid config or bootstrap the Mini App.
            config = folder / "config.json"
            config.write_bytes(b"invalid local config")
            result = subprocess.run(
                [sys.executable, "-I", "-S", "-X", "utf8", BOT.name, *options],
                cwd=folder, input=commands, encoding="utf-8", capture_output=True,
                timeout=15,
            )
            self.assertEqual(config.read_bytes(), b"invalid local config")
            self.assertEqual({p.name for p in folder.iterdir()}, {BOT.name, config.name})
            return result

    def test_grant_open_revoke_and_deny(self):
        result = self.run_demo("--demo")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.count("Симулятор открыл ворота."), 1)
        self.assertIn("отозвал доступ", result.stdout)
        self.assertTrue(result.stdout.rstrip().endswith("Гостя нет в списке разрешённых."))

    def test_interactive_access_changes(self):
        result = self.run_demo("--demo", "--interactive", commands="2\n1\n2\n4\n2\n5\n2\n0\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Гостя нет в списке", result.stdout)
        self.assertEqual(result.stdout.count("Симулятор открыл ворота."), 1)
        self.assertIn("Нужна активная подписка", result.stdout)
        self.assertIn("Отказ. Гость заблокирован.", result.stdout)

    def test_invalid_options_do_not_launch_the_live_bot(self):
        for options in [("--interactive",), ("--demo", "--typo")]:
            with self.subTest(options=options):
                result = self.run_demo(*options)
                self.assertEqual(result.returncode, 2)
                self.assertNotIn("Traceback", result.stderr)
