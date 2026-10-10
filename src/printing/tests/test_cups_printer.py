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


def _completed(stdout):
    return subprocess.CompletedProcess(args=[], returncode=0, stdout=stdout, stderr="")


@patch("printing.services.cups_printer.time")
@patch("printing.services.cups_printer.subprocess.run")
class TestCupsWaitForCompletion:
    def _service(self):
        return CupsPrinterService("DYMO-5XL", server="dymo-5xl:631")

    def test_returns_when_job_completed_successfully(self, mock_run, mock_time):
        mock_time.monotonic.return_value = 0
        mock_run.return_value = _completed(
            _lpstat("DYMO-5XL-7", "", "job-completed-successfully")
        )

        self._service().wait_for_completion("DYMO-5XL-7", timeout=20)

        args = mock_run.call_args[0][0]
        assert args == [
            "lpstat",
            "-h",
            "dymo-5xl:631",
            "-l",
            "-W",
            "all",
            "-o",
            "DYMO-5XL",
        ]

    def test_keeps_polling_while_job_is_pending(self, mock_run, mock_time):
        mock_time.monotonic.return_value = 0
        mock_run.side_effect = [
            _completed(_lpstat("DYMO-5XL-7", "Connected to printer.", "job-printing")),
            _completed(_lpstat("DYMO-5XL-7", "", "job-completed-successfully")),
        ]

        self._service().wait_for_completion("DYMO-5XL-7", timeout=20)

        assert mock_run.call_count == 2
        mock_time.sleep.assert_called_once()

    def test_ignores_other_jobs_in_the_queue(self, mock_run, mock_time):
        mock_time.monotonic.return_value = 0
        mock_run.side_effect = [
            _completed(
                _lpstat("DYMO-5XL-17", "", "job-completed-successfully")
                + _lpstat("DYMO-5XL-7", "", "job-queued")
            ),
            _completed(_lpstat("DYMO-5XL-7", "", "job-completed-successfully")),
        ]

        self._service().wait_for_completion("DYMO-5XL-7", timeout=20)

        assert mock_run.call_count == 2

    @pytest.mark.parametrize(
        "alerts",
        ["job-canceled-by-user", "job-aborted-by-system", "job-completed-with-errors"],
    )
    def test_raises_with_cups_status_when_job_did_not_print(
        self, mock_run, mock_time, alerts
    ):
        mock_time.monotonic.return_value = 0
        mock_run.return_value = _completed(
            _lpstat("DYMO-5XL-7", "Filter failed", alerts)
        )

        with pytest.raises(PrintError, match="Filter failed"):
            self._service().wait_for_completion("DYMO-5XL-7", timeout=20)

    def test_cancels_job_and_raises_on_timeout(self, mock_run, mock_time):
        mock_time.monotonic.side_effect = [0, 5, 25]
        pending = _completed(
            _lpstat(
                "DYMO-5XL-7",
                "The printer may not exist or is unavailable at this time.",
                "job-printing",
            )
        )
        mock_run.side_effect = [pending, pending, _completed("")]

        with pytest.raises(PrintError, match="may not exist"):
            self._service().wait_for_completion("DYMO-5XL-7", timeout=20)

        cancel_args = mock_run.call_args_list[-1][0][0]
        assert cancel_args == ["cancel", "-h", "dymo-5xl:631", "DYMO-5XL-7"]

    def test_raises_when_lpstat_fails(self, mock_run, mock_time):
        mock_time.monotonic.return_value = 0
        mock_run.return_value = subprocess.CompletedProcess(
            args=[], returncode=1, stdout="", stderr="lpstat: Scheduler is not running."
        )

        with pytest.raises(PrintError, match="Scheduler is not running"):
            self._service().wait_for_completion("DYMO-5XL-7", timeout=20)
