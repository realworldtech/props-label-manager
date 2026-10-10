from pathlib import Path
from unittest.mock import patch

import pytest

from printing.models import (
    ElementType,
    FontChoices,
    JobStatus,
    LabelElement,
    LabelTemplate,
    Printer,
    PrinterType,
    PrintJob,
    TextAlign,
)
from printing.services.job_processor import process_print_job
from printing.services.printer import PrintError


@pytest.mark.django_db
class TestJobProcessor:
    def _setup(self):
        template = LabelTemplate.objects.create(
            name="Square", width_mm=62, height_mm=62
        )
        LabelElement.objects.create(
            template=template,
            element_type=ElementType.BARCODE_TEXT,
            x_mm=2,
            y_mm=50,
            width_mm=58,
            height_mm=5,
            font_name=FontChoices.COURIER,
            font_size_pt=8,
            text_align=TextAlign.CENTER,
            sort_order=1,
        )
        printer = Printer.objects.create(name="Test", ip_address="192.168.1.100")
        return template, printer

    @patch("printing.services.job_processor.PrinterService")
    @patch("printing.services.job_processor.LabelRenderer")
    def test_successful_job(self, MockRenderer, MockPrinterService):
        template, printer = self._setup()
        MockRenderer.return_value.render.return_value = b"%PDF-fake"
        job = PrintJob.objects.create(
            printer=printer,
            template=template,
            barcode="BEAMS-12345678",
            asset_name="Test",
            category_name="Cat",
        )
        process_print_job(job)
        job.refresh_from_db()
        assert job.status == JobStatus.COMPLETED
        assert job.completed_at is not None

    @patch("printing.services.job_processor.PrinterService")
    @patch("printing.services.job_processor.LabelRenderer")
    def test_render_failure(self, MockRenderer, MockPrinterService):
        template, printer = self._setup()
        MockRenderer.return_value.render.side_effect = Exception("render error")
        job = PrintJob.objects.create(
            printer=printer,
            template=template,
            barcode="BEAMS-12345678",
            asset_name="Test",
            category_name="Cat",
        )
        process_print_job(job)
        job.refresh_from_db()
        assert job.status == JobStatus.FAILED
        assert "render error" in job.error_message

    @patch("printing.services.job_processor.PrinterService")
    @patch("printing.services.job_processor.LabelRenderer")
    def test_print_failure(self, MockRenderer, MockPrinterService):
        template, printer = self._setup()
        MockRenderer.return_value.render.return_value = b"%PDF-fake"
        MockPrinterService.return_value.send.side_effect = PrintError(
            "connection refused"
        )
        job = PrintJob.objects.create(
            printer=printer,
            template=template,
            barcode="BEAMS-12345678",
            asset_name="Test",
            category_name="Cat",
        )
        process_print_job(job)
        job.refresh_from_db()
        assert job.status == JobStatus.FAILED
        assert "connection refused" in job.error_message

    @patch("printing.services.job_processor.PrinterService")
    @patch("printing.services.job_processor.LabelRenderer")
    def test_job_passes_quantity(self, MockRenderer, MockPrinterService):
        template, printer = self._setup()
        MockRenderer.return_value.render.return_value = b"%PDF-fake"
        job = PrintJob.objects.create(
            printer=printer,
            template=template,
            barcode="BEAMS-12345678",
            asset_name="Test",
            category_name="Cat",
            quantity=5,
        )
        process_print_job(job)
        MockRenderer.return_value.render.assert_called_once_with(
            barcode_text="BEAMS-12345678",
            asset_name="Test",
            category_name="Cat",
            qr_content="",
            quantity=5,
            department_name="",
            site_short_name="",
            location_name="",
            location_description="",
            location_categories="",
            location_departments="",
        )

    @patch("printing.services.job_processor.PrinterService")
    @patch("printing.services.job_processor.LabelRenderer")
    def test_job_passes_qr_content(self, MockRenderer, MockPrinterService):
        template, printer = self._setup()
        MockRenderer.return_value.render.return_value = b"%PDF-fake"
        job = PrintJob.objects.create(
            printer=printer,
            template=template,
            barcode="BEAMS-12345678",
            asset_name="Test",
            category_name="Cat",
            qr_content="https://beams.example.com/assets/12345678",
        )
        process_print_job(job)
        MockRenderer.return_value.render.assert_called_once_with(
            barcode_text="BEAMS-12345678",
            asset_name="Test",
            category_name="Cat",
            qr_content="https://beams.example.com/assets/12345678",
            quantity=1,
            department_name="",
            site_short_name="",
            location_name="",
            location_description="",
            location_categories="",
            location_departments="",
        )

    @patch("printing.services.job_processor.LabelRenderer")
    def test_virtual_printer_saves_pdf_to_file(self, MockRenderer, tmp_path, settings):
        settings.MEDIA_ROOT = str(tmp_path)
        template, _ = self._setup()
        printer = Printer.objects.create(
            name="Virtual",
            printer_type=PrinterType.VIRTUAL,
        )
        pdf_content = b"%PDF-fake-virtual"
        MockRenderer.return_value.render.return_value = pdf_content
        job = PrintJob.objects.create(
            printer=printer,
            template=template,
            barcode="BEAMS-99999999",
            asset_name="Virtual Test",
            category_name="Cat",
        )

        process_print_job(job)

        job.refresh_from_db()
        assert job.status == JobStatus.COMPLETED
        assert job.completed_at is not None
        assert job.output_file
        assert job.output_file.name.startswith("labels/")
        assert "BEAMS-99999999" in job.output_file.name

        saved_path = Path(tmp_path) / job.output_file.name
        assert saved_path.exists()
        assert saved_path.read_bytes() == pdf_content

    @patch("printing.services.job_processor.CupsPrinterService")
    @patch("printing.services.job_processor.LabelRenderer")
    def test_cups_printer_success(self, MockRenderer, MockCupsService):
        template, _ = self._setup()
        printer = Printer.objects.create(
            name="CUPS Dymo",
            printer_type=PrinterType.CUPS,
            cups_queue="DYMO_LabelWriter_5XL",
        )
        MockRenderer.return_value.render.return_value = b"%PDF-fake"
        MockCupsService.return_value.send.return_value = "DYMO_LabelWriter_5XL-42"
        job = PrintJob.objects.create(
            printer=printer,
            template=template,
            barcode="BEAMS-12345678",
            asset_name="Test",
            category_name="Cat",
        )

        process_print_job(job)

        job.refresh_from_db()
        assert job.status == JobStatus.COMPLETED
        assert job.completed_at is not None
        MockCupsService.assert_called_once_with("DYMO_LabelWriter_5XL", server=None)
        MockCupsService.return_value.send.assert_called_once_with(b"%PDF-fake")

    @patch("printing.services.job_processor.CupsPrinterService")
    @patch("printing.services.job_processor.LabelRenderer")
    def test_cups_printer_passes_server(self, MockRenderer, MockCupsService):
        template, _ = self._setup()
        printer = Printer.objects.create(
            name="CUPS Dymo",
            printer_type=PrinterType.CUPS,
            cups_queue="DYMO-5XL",
            cups_server="dymo-5xl:631",
        )
        MockRenderer.return_value.render.return_value = b"%PDF-fake"
        MockCupsService.return_value.send.return_value = "DYMO-5XL-1"
        job = PrintJob.objects.create(
            printer=printer,
            template=template,
            barcode="BEAMS-12345678",
            asset_name="Test",
            category_name="Cat",
        )

        process_print_job(job)

        MockCupsService.assert_called_once_with("DYMO-5XL", server="dymo-5xl:631")

    @patch("printing.services.job_processor.CupsPrinterService")
    @patch("printing.services.job_processor.LabelRenderer")
    def test_cups_printer_failure(self, MockRenderer, MockCupsService):
        template, _ = self._setup()
        printer = Printer.objects.create(
            name="CUPS Dymo",
            printer_type=PrinterType.CUPS,
            cups_queue="DYMO_LabelWriter_5XL",
        )
        MockRenderer.return_value.render.return_value = b"%PDF-fake"
        MockCupsService.return_value.send.side_effect = PrintError("lp command failed")
        job = PrintJob.objects.create(
            printer=printer,
            template=template,
            barcode="BEAMS-12345678",
            asset_name="Test",
            category_name="Cat",
        )

        process_print_job(job)

        job.refresh_from_db()
        assert job.status == JobStatus.FAILED
        assert "lp command failed" in job.error_message

    def _cups_job(self, quantity=1):
        template, _ = self._setup()
        printer = Printer.objects.create(
            name="CUPS Dymo",
            printer_type=PrinterType.CUPS,
            cups_queue="DYMO-5XL",
            cups_server="dymo-5xl:631",
        )
        return PrintJob.objects.create(
            printer=printer, template=template, barcode="B-1", quantity=quantity
        )

    @patch("printing.services.job_processor.CupsPrinterService")
    @patch("printing.services.job_processor.LabelRenderer")
    def test_cups_job_waits_for_cups_to_finish_before_completing(
        self, MockRenderer, MockCupsService
    ):
        MockRenderer.return_value.render.return_value = b"%PDF-fake"
        MockCupsService.return_value.send.return_value = "DYMO-5XL-9"
        job = self._cups_job(quantity=3)

        process_print_job(job)

        MockCupsService.return_value.wait_for_completion.assert_called_once_with(
            "DYMO-5XL-9", timeout=30
        )
        job.refresh_from_db()
        assert job.status == JobStatus.COMPLETED

    @patch("printing.services.job_processor.CupsPrinterService")
    @patch("printing.services.job_processor.LabelRenderer")
    def test_cups_job_fails_when_cups_cannot_reach_printer(
        self, MockRenderer, MockCupsService
    ):
        MockRenderer.return_value.render.return_value = b"%PDF-fake"
        MockCupsService.return_value.send.return_value = "DYMO-5XL-9"
        MockCupsService.return_value.wait_for_completion.side_effect = PrintError(
            "The printer may not exist or is unavailable at this time."
        )
        job = self._cups_job()

        process_print_job(job)

        job.refresh_from_db()
        assert job.status == JobStatus.FAILED
        assert "may not exist" in job.error_message
        assert job.completed_at is None

    @patch("printing.services.job_processor.CupsPrinterService")
    @patch("printing.services.job_processor.LabelRenderer")
    def test_cups_job_fails_when_lp_returns_no_job_id(
        self, MockRenderer, MockCupsService
    ):
        MockRenderer.return_value.render.return_value = b"%PDF-fake"
        MockCupsService.return_value.send.return_value = ""
        job = self._cups_job()

        process_print_job(job)

        job.refresh_from_db()
        assert job.status == JobStatus.FAILED
        assert "job ID" in job.error_message
