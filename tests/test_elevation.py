"""The channel to the administrator process, tested with a normal PowerShell instead of UAC."""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from . import nvda

nvda.install()

from globalPlugins.winMate.core import elevation  # noqa: E402
from globalPlugins.winMate.core.tasks import Job  # noqa: E402

BODIES = {
	"echo": "Send-Step 'one' 10\nSend-Log $Params.text\n@{ complete = $true; text = $Params.text }",
	"fail": "throw 'boom'",
	"slow": (
		'$code = Invoke-Program "$env:SystemRoot\\System32\\ping.exe" "-n 60 127.0.0.1" '
		"([Text.Encoding]::ASCII) { param($t) Send-Log $t }\n"
		"if ($null -eq $code) { return @{} }\n@{ complete = $true }"
	),
	"vanish": "[Environment]::Exit(3)",
}


class ElevationTests(unittest.TestCase):
	@classmethod
	def setUpClass(cls) -> None:
		cls.folder = Path(tempfile.mkdtemp(prefix="WinMateTest-"))
		shutil.copy(elevation.SCRIPTS_DIR / "common.ps1", cls.folder)
		for name, body in BODIES.items():
			(cls.folder / f"{name}.ps1").write_text(body, encoding="utf-8")
		cls.patch = mock.patch.object(elevation, "SCRIPTS_DIR", cls.folder)
		cls.patch.start()

	@classmethod
	def tearDownClass(cls) -> None:
		cls.patch.stop()
		shutil.rmtree(cls.folder)

	def run_script(self, name: str, parameters=None, job: Job | None = None, **options):
		return elevation.run_elevated(name, parameters or {}, job=job or Job(), timeout=30, verb="open", **options)

	def test_parameters_are_data_not_code(self) -> None:
		text = 'O\'Brien \u2019; $(exit 9) `n "x" Қазақша'
		steps = []
		result = self.run_script("echo", {"text": text}, on_step=lambda *step: steps.append(step))
		self.assertTrue(result.ok)
		self.assertEqual((result.data["text"], result.log, steps), (text, [text], [("one", 10)]))

	def test_error_is_reported(self) -> None:
		result = self.run_script("fail")
		self.assertFalse(result.ok)
		self.assertEqual(result.error, "boom")

	def test_cancel_waits_for_the_real_end(self) -> None:
		job = Job()
		threading.Timer(3, job.cancel).start()
		result = self.run_script("slow", job=job)
		self.assertTrue(result.finished and result.cancelled)

	def test_lost_process_is_not_a_success(self) -> None:
		result = self.run_script("vanish")
		self.assertFalse(result.ok)
		self.assertTrue(result.error)

	def test_changed_script_is_refused(self) -> None:
		original = elevation.build_bootstrap
		with mock.patch.object(
			elevation, "build_bootstrap", lambda pipe, event, digest, **kw: original(pipe, event, "0" * 64, **kw)
		):
			result = self.run_script("echo", {"text": "x"})
		self.assertFalse(result.ok)
		self.assertEqual(result.log, [])


class ScriptFileTests(unittest.TestCase):
	def test_scripts_are_valid_powershell(self) -> None:
		command = (
			"$bad=0;foreach($f in Get-ChildItem -LiteralPath $env:WM_SCRIPTS -Filter *.ps1){$e=$null;"
			"[void][Management.Automation.Language.Parser]::ParseFile($f.FullName,[ref]$null,[ref]$e);"
			"if($e.Count){$bad++;$f.Name}};exit $bad"
		)
		import os

		result = subprocess.run(
			["powershell.exe", "-NoProfile", "-Command", command],
			env={**os.environ, "WM_SCRIPTS": str(nvda.PLUGIN / "scripts")},
			capture_output=True,
			creationflags=subprocess.CREATE_NO_WINDOW,
		)
		self.assertEqual(result.returncode, 0, result.stdout)


if __name__ == "__main__":
	unittest.main()
