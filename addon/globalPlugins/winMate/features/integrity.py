"""Checks and repairs Windows system files with SFC and DISM."""

from __future__ import annotations

from dataclasses import dataclass

from ..core.elevation import run_elevated
from ..core.result import Outcome, Status
from ..core.tasks import Job
from ..i18n import _

REBOOT_CODE = 3010
TIMEOUT = 3 * 3600
NO_REPAIR_FILES = (0x800F0915, 0x800F081F)
NO_DOWNLOAD = (0x800F0906, 0x800F0907)


@dataclass(frozen=True)
class Mode:
	id: str
	title: str
	description: str


def modes() -> list[Mode]:
	return [
		Mode(
			"CheckHealth",
			_("Quick check of the Windows image (DISM)"),
			_("Takes a few seconds. Shows whether damage has already been recorded. Changes nothing."),
		),
		Mode(
			"ScanHealth",
			_("Full check of the Windows image (DISM)"),
			_("Takes several minutes. Looks for damage. Changes nothing."),
		),
		Mode(
			"RestoreHealth",
			_("Repair the Windows image (DISM)"),
			_("Takes 10 to 40 minutes. Downloads healthy files from Windows Update. Run it before SFC."),
		),
		Mode(
			"sfc",
			_("Check and repair system files (SFC)"),
			_("Takes 5 to 20 minutes. Replaces damaged system files with healthy copies."),
		),
	]


def interpret_sfc(code: int, log: str) -> tuple[bool, str]:
	"""Read the verdict from the CBS log: SFC itself prints only in the language of Windows."""
	if "Cannot repair" in log:
		return False, _(
			"SFC found damaged files and could not repair some of them. Repair the Windows image, then run SFC again."
		)
	if "Repairing" in log and not all("Repairing 0" in line for line in log.splitlines() if "Repairing" in line):
		return True, _("SFC found damaged files and repaired them.")
	if code == 0 and "Verify complete" in log:
		return True, _("SFC found no damaged system files.")
	if code == 0:
		return True, _("SFC finished. Read its answer in the report.")
	return False, _("SFC could not finish the check.")


def interpret_dism(mode: str, code: int, output: str) -> tuple[bool, str]:
	"""Read the answer of DISM, which is always asked to speak English."""
	text = output.lower()
	if code not in (0, REBOOT_CODE):
		if code in NO_REPAIR_FILES:
			return False, _(
				"The Windows image is not fully repaired: Windows Update does not have some of the healthy files. "
				"Another try will not help, installation media of the same Windows is needed. "
				"The user guide explains how to use it."
			)
		if code in NO_DOWNLOAD:
			return False, _(
				"DISM could not download healthy files. Check the internet connection and run the repair again."
			)
		return False, _("DISM ended with error {code}.").format(code=f"0x{code:08X}" if code > 65535 else code)
	if "no component store corruption detected" in text:
		return True, _("The Windows image is healthy.")
	if "is repairable" in text:
		return False, _("The Windows image is damaged but can be repaired. Run the repair.")
	if "cannot be repaired" in text or "not repairable" in text:
		return False, _("The Windows image is damaged and cannot be repaired.")
	if mode == "RestoreHealth":
		return True, _(
			"The repair of the Windows image is finished. Run the full check to make sure that no damage is left."
		)
	return True, _("DISM finished. Read its answer in the report.")


def run_check(mode: Mode, job: Job) -> Outcome:
	def on_step(_code: str, percent: int | None) -> None:
		job.report(mode.title, percent, stage=mode.id)

	result = run_elevated("integrity", {"mode": mode.id}, job=job, timeout=TIMEOUT, on_step=on_step)
	if result.cancelled:
		return Outcome(Status.CANCELLED, _("The check was stopped."), "\n".join(result.log))
	if not result.ok:
		return Outcome(Status.FAILED, _("The check could not be completed."), result.error)
	code = int(result.data.get("code") or 0) & 0xFFFFFFFF
	output = str(result.data.get("output") or "")
	verdict = str(result.data.get("verdict") or "")
	good, summary = interpret_sfc(code, verdict) if mode.id == "sfc" else interpret_dism(mode.id, code, output)
	return Outcome(
		Status.OK if good else Status.FAILED,
		summary,
		"\n\n".join(filter(None, [output, verdict])),
		code=code,
		reboot_required=code == REBOOT_CODE,
	)
