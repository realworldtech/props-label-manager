from unittest.mock import patch

import pytest
from django.test import Client
from django.urls import reverse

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

PROCESS_JOB = "printing.services.job_processor.process_print_job"


@pytest.fixture
def admin_client(db):
    from django.contrib.auth.models import User

    user = User.objects.create_superuser("admin", "admin@test.com", "password")
    client = Client()
    client.force_login(user)
    return client


@pytest.fixture
def template(db):
    t = LabelTemplate.objects.create(name="Test Label", width_mm=62, height_mm=62)
    LabelElement.objects.create(
        template=t,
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
    return t


@pytest.fixture
def printer(template):
    return Printer.objects.create(
        name="Test Printer",
        printer_type=PrinterType.VIRTUAL,
        ip_address="192.168.1.100",
        default_template=template,
    )


def _test_print_url(printer_pk):
    return f"/admin/printing/printer/{printer_pk}/test-print/"


@pytest.mark.django_db
class TestSendTestPrint:
    @patch(PROCESS_JOB)
    def test_successful_test_print(self, mock_process, admin_client, printer, template):
        def complete_job(job):
            job.status = JobStatus.COMPLETED
            job.save(update_fields=["status"])

        mock_process.side_effect = complete_job

        response = admin_client.post(_test_print_url(printer.pk))

        assert response.status_code == 302
        mock_process.assert_called_once()

        job = PrintJob.objects.get()
        assert job.printer == printer
        assert job.template == template
        assert job.barcode == "TEST-001"
        assert job.asset_name == "Test Print"
        assert response.url == reverse("admin:printing_printjob_change", args=[job.pk])

    def test_no_templates_shows_error(self, admin_client, db):
        LabelTemplate.objects.all().delete()
        printer = Printer.objects.create(
            name="No Template Printer",
            printer_type=PrinterType.VIRTUAL,
            ip_address="192.168.1.100",
        )

        response = admin_client.post(_test_print_url(printer.pk))

        assert response.status_code == 302
        assert response.url == reverse(
            "admin:printing_printer_change", args=[printer.pk]
        )
        assert PrintJob.objects.count() == 0

    @patch(PROCESS_JOB)
    def test_uses_printer_default_template(
        self, mock_process, admin_client, template, db
    ):
        other_template = LabelTemplate.objects.create(
            name="Other", width_mm=50, height_mm=25, is_default=True
        )
        printer = Printer.objects.create(
            name="With Default",
            printer_type=PrinterType.VIRTUAL,
            ip_address="192.168.1.101",
            default_template=template,
        )

        mock_process.side_effect = lambda job: None

        admin_client.post(_test_print_url(printer.pk))

        job = PrintJob.objects.get()
        assert job.template == template
        assert job.template != other_template

    @patch(PROCESS_JOB)
    def test_falls_back_to_default_template(self, mock_process, admin_client, db):
        LabelTemplate.objects.all().delete()
        default = LabelTemplate.objects.create(
            name="Default", width_mm=62, height_mm=62, is_default=True
        )
        LabelTemplate.objects.create(
            name="Other", width_mm=50, height_mm=25, is_default=False
        )
        printer = Printer.objects.create(
            name="Fallback Printer",
            printer_type=PrinterType.VIRTUAL,
            ip_address="192.168.1.100",
        )

        mock_process.side_effect = lambda job: None

        admin_client.post(_test_print_url(printer.pk))

        job = PrintJob.objects.get()
        assert job.template == default

    @patch(PROCESS_JOB)
    def test_failed_print_shows_error_message(
        self, mock_process, admin_client, printer, template
    ):
        def fail_job(job):
            job.status = JobStatus.FAILED
            job.error_message = "Connection refused"
            job.save(update_fields=["status", "error_message"])

        mock_process.side_effect = fail_job

        response = admin_client.post(_test_print_url(printer.pk))

        assert response.status_code == 302
        job = PrintJob.objects.get()
        assert job.status == JobStatus.FAILED


@pytest.fixture
def cups_printer(template):
    return Printer.objects.create(
        name="Upstairs Dymo",
        printer_type=PrinterType.CUPS,
        cups_queue="DYMO-5XL",
        cups_server="dymo-5xl:631",
        ip_address="10.66.68.57",
        cups_device_uri="socket://10.66.68.57:9100",
        default_template=template,
    )


def _change_url(printer_pk):
    return f"/admin/printing/printer/{printer_pk}/change/"


def _messages(response):
    return [str(m) for m in response.context["messages"]]


@pytest.mark.django_db
class TestCupsPrinterAddressAdmin:
    @patch(PROCESS_JOB)
    def test_test_print_waits_until_new_address_is_applied(
        self, mock_process, admin_client, cups_printer
    ):
        cups_printer.cups_device_uri = "socket://10.66.66.18:9100"
        cups_printer.save()

        response = admin_client.post(_test_print_url(cups_printer.pk), follow=True)

        mock_process.assert_not_called()
        assert PrintJob.objects.count() == 0
        assert any("not applied yet" in m for m in _messages(response))

    @patch(PROCESS_JOB)
    def test_test_print_runs_when_address_is_applied(
        self, mock_process, admin_client, cups_printer
    ):
        admin_client.post(_test_print_url(cups_printer.pk))

        mock_process.assert_called_once()

    def test_change_page_shows_address_in_use_by_cups(self, admin_client, cups_printer):
        response = admin_client.get(_change_url(cups_printer.pk))

        assert b"socket://10.66.68.57:9100" in response.content

    def test_changing_address_tells_user_when_it_applies(
        self, admin_client, cups_printer, template
    ):
        response = admin_client.post(
            _change_url(cups_printer.pk),
            {
                "name": cups_printer.name,
                "printer_type": PrinterType.CUPS,
                "ip_address": "10.66.70.20",
                "port": 9100,
                "cups_queue": "DYMO-5XL",
                "is_active": "on",
                "default_template": template.pk,
                "status": "unknown",
            },
            follow=True,
        )

        cups_printer.refresh_from_db()
        assert cups_printer.ip_address == "10.66.70.20"
        assert any("10 seconds" in m for m in _messages(response))

    def test_list_shows_printer_address_for_cups_printer(
        self, admin_client, cups_printer
    ):
        response = admin_client.get("/admin/printing/printer/")

        assert b"10.66.68.57:9100" in response.content
