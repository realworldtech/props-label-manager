import subprocess
from unittest.mock import patch

import pytest

from printing.services.cups_printer import CupsPrinterService
from printing.services.printer import PrintError


class TestCupsPrinterService:
    def test_send_success(self, tmp_path):
        service = CupsPrinterService("DYMO_LabelWriter_5XL")
        stdout = "request id is DYMO_LabelWriter_5XL-42 (1 file(s))\n"

        with patch("printing.services.cups_printer.subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(
                args=[], returncode=0, stdout=stdout, stderr=""
            )
            job_id = service.send(b"%PDF-fake")

        assert job_id == "DYMO_LabelWriter_5XL-42"
        mock_run.assert_called_once()
        args = mock_run.call_args
        assert args[0][0][:3] == ["lp", "-d", "DYMO_LabelWriter_5XL"]

    def test_send_nonzero_exit(self):
        service = CupsPrinterService("bad_queue")

        with patch("printing.services.cups_printer.subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(
                args=[], returncode=1, stdout="", stderr="lp: Unknown destination"
            )
            with pytest.raises(PrintError, match="lp command failed"):
                service.send(b"%PDF-fake")

    def test_send_timeout(self):
        service = CupsPrinterService("slow_queue", timeout=5)

        with patch("printing.services.cups_printer.subprocess.run") as mock_run:
            mock_run.side_effect = subprocess.TimeoutExpired(cmd="lp", timeout=5)
            with pytest.raises(PrintError, match="timed out"):
                service.send(b"%PDF-fake")

    def test_send_lp_not_found(self):
        service = CupsPrinterService("any_queue")

        with patch("printing.services.cups_printer.subprocess.run") as mock_run:
            mock_run.side_effect = FileNotFoundError()
            with pytest.raises(PrintError, match="lp command not found"):
                service.send(b"%PDF-fake")

    def test_parse_job_id_standard(self):
        stdout = "request id is DYMO_LabelWriter_5XL-123 (1 file(s))\n"
        assert CupsPrinterService._parse_job_id(stdout) == "DYMO_LabelWriter_5XL-123"

    def test_parse_job_id_no_match(self):
        assert CupsPrinterService._parse_job_id("unexpected output") is None

    def test_send_with_server_includes_h_flag(self):
        service = CupsPrinterService("DYMO-5XL", server="dymo-5xl:631")
        stdout = "request id is DYMO-5XL-1 (1 file(s))\n"

        with patch("printing.services.cups_printer.subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(
                args=[], returncode=0, stdout=stdout, stderr=""
            )
            service.send(b"%PDF-fake")

        args = mock_run.call_args[0][0]
        assert args[:5] == ["lp", "-h", "dymo-5xl:631", "-d", "DYMO-5XL"]

    def test_send_without_server_omits_h_flag(self):
        service = CupsPrinterService("DYMO-5XL")
        stdout = "request id is DYMO-5XL-1 (1 file(s))\n"

        with patch("printing.services.cups_printer.subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(
                args=[], returncode=0, stdout=stdout, stderr=""
            )
            service.send(b"%PDF-fake")

        args = mock_run.call_args[0][0]
        assert args[:3] == ["lp", "-d", "DYMO-5XL"]
        assert "-h" not in args

    def test_send_returns_empty_string_when_no_job_id(self):
        service = CupsPrinterService("test_queue")

        with patch("printing.services.cups_printer.subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(
                args=[], returncode=0, stdout="ok\n", stderr=""
            )
            job_id = service.send(b"%PDF-fake")

        assert job_id == ""


def _lpstat(job_id, status, alerts, queue="DYMO-5XL"):
    return (
        f"{job_id}                  appuser           8192   Sat Oct 10 06:05:07 2026\n"
        f"\tStatus: {status}\n"
        f"\tAlerts: {alerts}\n"
        f"\tqueued for {queue}\n"
    )


class FakeCups:
    """Answer lpstat and cancel like CUPS, from a list of queue states.

    Each state is a (completed_output, not_completed_output) pair. The
    next state is used after each sleep.
    """

    def __init__(self, *states):
        self.states = list(states)
        self.commands = []

    def run(self, cmd, **kwargs):
        self.commands.append(cmd)
        completed, not_completed = self.states[0]
        if cmd[0] == "cancel":
            stdout = ""
        elif "completed" in cmd:
            stdout = completed
        else:
            stdout = not_completed
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=stdout)

    def sleep(self, seconds):
        if len(self.states) > 1:
            self.states.pop(0)


@patch("printing.services.cups_printer.time")
@patch("printing.services.cups_printer.subprocess.run")
class TestCupsWaitForCompletion:
    def _wait(self, mock_run, mock_time, cups, timeout=20):
        mock_run.side_effect = cups.run
        mock_time.sleep.side_effect = cups.sleep
        if not mock_time.monotonic.side_effect:
            mock_time.monotonic.return_value = 0
        service = CupsPrinterService("DYMO-5XL", server="dymo-5xl:631")
        service.wait_for_completion("DYMO-5XL-7", timeout=timeout)

    def test_returns_when_job_is_in_completed_list(self, mock_run, mock_time):
        # A real Dymo job keeps "processing-to-stop-point" when it completes.
        cups = FakeCups(
            (_lpstat("DYMO-5XL-7", "", "processing-to-stop-point"), ""),
        )

        self._wait(mock_run, mock_time, cups)

        assert cups.commands[0] == [
            "lpstat",
            "-h",
            "dymo-5xl:631",
            "-l",
            "-W",
            "completed",
            "-o",
            "DYMO-5XL",
        ]

    def test_keeps_polling_while_job_is_not_completed(self, mock_run, mock_time):
        cups = FakeCups(
            ("", _lpstat("DYMO-5XL-7", "Connected to printer.", "job-printing")),
            (_lpstat("DYMO-5XL-7", "", "job-completed-successfully"), ""),
        )

        self._wait(mock_run, mock_time, cups)

        assert mock_time.sleep.call_count == 1
        assert [
            "lpstat",
            "-h",
            "dymo-5xl:631",
            "-l",
            "-W",
            "not-completed",
            "-o",
            "DYMO-5XL",
        ] in cups.commands

    def test_ignores_other_jobs_in_the_queue(self, mock_run, mock_time):
        cups = FakeCups(
            (_lpstat("DYMO-5XL-17", "", "processing-to-stop-point"), ""),
            (_lpstat("DYMO-5XL-7", "", "processing-to-stop-point"), ""),
        )

        self._wait(mock_run, mock_time, cups)

        assert mock_time.sleep.call_count == 1

    @pytest.mark.parametrize(
        "alerts",
        ["job-canceled-by-user", "job-aborted-by-system", "job-completed-with-errors"],
    )
    def test_raises_with_cups_status_when_completed_job_did_not_print(
        self, mock_run, mock_time, alerts
    ):
        cups = FakeCups((_lpstat("DYMO-5XL-7", "Filter failed", alerts), ""))

        with pytest.raises(PrintError, match="Filter failed"):
            self._wait(mock_run, mock_time, cups)

    def test_raises_when_pending_job_reports_errors(self, mock_run, mock_time):
        cups = FakeCups(
            ("", _lpstat("DYMO-5XL-7", "Filter failed", "job-completed-with-errors"))
        )

        with pytest.raises(PrintError, match="Filter failed"):
            self._wait(mock_run, mock_time, cups)

    def test_cancels_job_and_raises_on_timeout(self, mock_run, mock_time):
        mock_time.monotonic.side_effect = [0, 5, 25]
        cups = FakeCups(
            (
                "",
                _lpstat(
                    "DYMO-5XL-7",
                    "The printer may not exist or is unavailable at this time.",
                    "job-printing",
                ),
            )
        )

        with pytest.raises(PrintError, match="may not exist"):
            self._wait(mock_run, mock_time, cups)

        assert cups.commands[-1] == ["cancel", "-h", "dymo-5xl:631", "DYMO-5XL-7"]

    def test_raises_when_lpstat_fails(self, mock_run, mock_time):
        mock_time.monotonic.return_value = 0
        mock_run.return_value = subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr="lpstat: Scheduler is not running."
        )
        service = CupsPrinterService("DYMO-5XL", server="dymo-5xl:631")

        with pytest.raises(PrintError, match="Scheduler is not running"):
            service.wait_for_completion("DYMO-5XL-7", timeout=20)
