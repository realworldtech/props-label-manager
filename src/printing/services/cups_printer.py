import logging
import os
import re
import subprocess
import tempfile
import time

from printing.services.printer import PrintError

logger = logging.getLogger(__name__)

FAILED_JOB_REASONS = ("job-canceled", "job-aborted", "job-completed-with-errors")


class CupsPrinterService:
    def __init__(
        self,
        queue_name: str,
        server: str | None = None,
        timeout: int = 30,
        poll_interval: float = 1.0,
    ):
        self.queue_name = queue_name
        self.server = server
        self.timeout = timeout
        self.poll_interval = poll_interval

    def send(self, data: bytes) -> str:
        """Submit the PDF to the CUPS queue. Return the CUPS job ID."""
        tmp_file = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
        try:
            tmp_file.write(data)
            tmp_file.close()
            stdout = self._run(
                self._command("lp", "-d", self.queue_name, tmp_file.name)
            )
        finally:
            try:
                os.unlink(tmp_file.name)
            except OSError:
                pass

        job_id = self._parse_job_id(stdout)
        logger.info(
            "CUPS job submitted to %s: %s", self.queue_name, job_id or "unknown"
        )
        return job_id or ""

    def wait_for_completion(self, job_id: str, timeout: float) -> None:
        """Wait until CUPS has sent the job to the printer.

        The job is done when it is in the CUPS completed list. Its alerts tell
        if it failed: a real Dymo job keeps "processing-to-stop-point" when it
        completes, so do not wait for "job-completed-successfully".

        Raise PrintError if the job fails. If the job is not done before the
        timeout, cancel it, so that it does not print at an unexpected time later.
        """
        deadline = time.monotonic() + timeout
        while True:
            state = self._job_state(job_id, "completed")
            if state is not None:
                self._raise_if_failed(job_id, *state)
                return
            alerts, status = self._job_state(job_id, "not-completed") or ("", "")
            self._raise_if_failed(job_id, alerts, status)
            if time.monotonic() >= deadline:
                self._cancel(job_id)
                raise PrintError(
                    f"Printer did not take CUPS job {job_id} within {timeout:g}s, "
                    f"job cancelled: {status or alerts or 'no status from CUPS'}"
                )
            time.sleep(self.poll_interval)

    @staticmethod
    def _raise_if_failed(job_id: str, alerts: str, status: str) -> None:
        if any(reason in alerts for reason in FAILED_JOB_REASONS):
            raise PrintError(f"CUPS job {job_id} failed ({alerts}): {status}")

    def _job_state(self, job_id: str, which: str) -> tuple[str, str] | None:
        """Return (alerts, status) for the job in the "completed" or
        "not-completed" list, or None if the job is not in that list."""
        stdout = self._run(
            self._command("lpstat", "-l", "-W", which, "-o", self.queue_name)
        )
        return self._parse_job_state(stdout, job_id)

    def _cancel(self, job_id: str) -> None:
        try:
            self._run(self._command("cancel", job_id))
        except PrintError as e:
            logger.warning("Could not cancel CUPS job %s: %s", job_id, e)

    def _command(self, name: str, *args: str) -> list[str]:
        if self.server:
            return [name, "-h", self.server, *args]
        return [name, *args]

    def _run(self, cmd: list[str]) -> str:
        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, timeout=self.timeout
            )
        except FileNotFoundError:
            raise PrintError(f"{cmd[0]} command not found. Is cups-client installed?")
        except subprocess.TimeoutExpired:
            raise PrintError(f"{cmd[0]} command timed out after {self.timeout}s")
        if result.returncode != 0:
            raise PrintError(
                f"{cmd[0]} command failed (exit {result.returncode}): "
                f"{result.stderr.strip()}"
            )
        return result.stdout

    @staticmethod
    def _parse_job_id(stdout: str) -> str | None:
        match = re.search(r"request id is (\S+)", stdout)
        return match.group(1) if match else None

    @staticmethod
    def _parse_job_state(stdout: str, job_id: str) -> tuple[str, str] | None:
        alerts = status = ""
        found = in_job = False
        for line in stdout.splitlines():
            if not line.startswith(("\t", " ")):
                in_job = line.split(maxsplit=1)[:1] == [job_id]
                found = found or in_job
            elif in_job:
                key, _, value = line.strip().partition(": ")
                if key == "Alerts":
                    alerts = value
                elif key == "Status":
                    status = value
        return (alerts, status) if found else None
