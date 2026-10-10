from unittest.mock import MagicMock, patch

import pytest

from printing.models import LabelTemplate, Printer, PrinterType


def _make_container(name, labels, env_list):
    container = MagicMock()
    container.name = name
    container.labels = labels
    container.attrs = {"Config": {"Env": env_list}}
    # By default lpstat fails, so the device URI is not known.
    container.exec_run.return_value = (1, b"")
    return container


def _make_cups_container(live_uri, lpadmin_exit=0):
    """A sidecar whose DYMO-5XL queue sends to live_uri."""
    container = _make_container(
        "dymo-5xl", {"props.printer": "true"}, ["PRINTER_NAME=DYMO-5XL"]
    )

    def exec_run(cmd):
        if cmd[0] == "lpstat":
            return (0, f"device for DYMO-5XL: {live_uri}\n".encode())
        if cmd[0] == "lpadmin":
            return (lpadmin_exit, b"lpadmin: error" if lpadmin_exit else b"")
        raise AssertionError(f"unexpected command {cmd}")

    container.exec_run.side_effect = exec_run
    return container


def _lpadmin_calls(container):
    return [
        c.args[0]
        for c in container.exec_run.call_args_list
        if c.args[0][0] == "lpadmin"
    ]


@pytest.mark.django_db
class TestDockerDiscovery:
    @patch("printing.services.docker_discovery.docker")
    def test_discovers_container_creates_printer(self, mock_docker):
        container = _make_container(
            "dymo-5xl",
            {"props.printer": "true", "props.printer.name": "DYMO LabelWriter 5XL"},
            ["PRINTER_NAME=DYMO-5XL", "PRINTER_URI=socket://10.0.0.50:9100"],
        )
        mock_docker.from_env.return_value.containers.list.return_value = [container]

        from printing.services.docker_discovery import discover_printers

        results = discover_printers()

        assert len(results) == 1
        assert results[0]["name"] == "DYMO LabelWriter 5XL"
        assert results[0]["cups_queue"] == "DYMO-5XL"
        assert results[0]["cups_server"] == "dymo-5xl:631"
        assert results[0]["created"] is True

        printer = Printer.objects.get(cups_queue="DYMO-5XL")
        assert printer.printer_type == PrinterType.CUPS
        assert printer.cups_server == "dymo-5xl:631"
        assert printer.name == "DYMO LabelWriter 5XL"
        assert printer.is_active is True

    @patch("printing.services.docker_discovery.docker")
    def test_idempotent_second_run(self, mock_docker):
        container = _make_container(
            "dymo-5xl",
            {"props.printer": "true", "props.printer.name": "DYMO LabelWriter 5XL"},
            ["PRINTER_NAME=DYMO-5XL"],
        )
        mock_docker.from_env.return_value.containers.list.return_value = [container]

        from printing.services.docker_discovery import discover_printers

        results1 = discover_printers()
        results2 = discover_printers()

        assert results1[0]["created"] is True
        assert results2[0]["created"] is False
        assert Printer.objects.filter(cups_queue="DYMO-5XL").count() == 1

    @patch("printing.services.docker_discovery.docker")
    def test_updates_cups_server_on_container_name_change(self, mock_docker):
        container1 = _make_container(
            "dymo-old",
            {"props.printer": "true"},
            ["PRINTER_NAME=DYMO-5XL"],
        )
        mock_docker.from_env.return_value.containers.list.return_value = [container1]

        from printing.services.docker_discovery import discover_printers

        discover_printers()

        container2 = _make_container(
            "dymo-new",
            {"props.printer": "true"},
            ["PRINTER_NAME=DYMO-5XL"],
        )
        mock_docker.from_env.return_value.containers.list.return_value = [container2]

        discover_printers()

        printer = Printer.objects.get(cups_queue="DYMO-5XL")
        assert printer.cups_server == "dymo-new:631"

    @patch("printing.services.docker_discovery.docker")
    def test_assigns_default_template_on_creation_only(self, mock_docker):
        template = LabelTemplate.objects.create(
            name="Default", width_mm=62, height_mm=62, is_default=True
        )
        container = _make_container(
            "dymo-5xl",
            {"props.printer": "true"},
            ["PRINTER_NAME=DYMO-5XL"],
        )
        mock_docker.from_env.return_value.containers.list.return_value = [container]

        from printing.services.docker_discovery import discover_printers

        results = discover_printers()
        assert results[0]["created"] is True

        printer = Printer.objects.get(cups_queue="DYMO-5XL")
        assert printer.default_template == template

        # Second run should not overwrite template even if we clear it
        printer.default_template = None
        printer.save(update_fields=["default_template"])

        discover_printers()
        printer.refresh_from_db()
        assert printer.default_template is None

    @patch("printing.services.docker_discovery.docker")
    def test_skips_container_without_printer_name(self, mock_docker):
        container = _make_container(
            "some-service",
            {"props.printer": "true"},
            ["OTHER_VAR=value"],
        )
        mock_docker.from_env.return_value.containers.list.return_value = [container]

        from printing.services.docker_discovery import discover_printers

        results = discover_printers()

        assert len(results) == 0
        assert Printer.objects.count() == 0

    @patch("printing.services.docker_discovery.docker")
    def test_handles_docker_exception_gracefully(self, mock_docker):
        import docker as docker_lib

        mock_docker.errors.DockerException = docker_lib.errors.DockerException
        mock_docker.from_env.side_effect = docker_lib.errors.DockerException(
            "Cannot connect"
        )

        from printing.services.docker_discovery import discover_printers

        results = discover_printers()
        assert results == []

    @patch("printing.services.docker_discovery.docker")
    def test_uses_queue_name_as_friendly_name_when_label_missing(self, mock_docker):
        container = _make_container(
            "dymo-5xl",
            {"props.printer": "true"},
            ["PRINTER_NAME=DYMO-5XL"],
        )
        mock_docker.from_env.return_value.containers.list.return_value = [container]

        from printing.services.docker_discovery import discover_printers

        results = discover_printers()

        assert results[0]["name"] == "DYMO-5XL"
        printer = Printer.objects.get(cups_queue="DYMO-5XL")
        assert printer.name == "DYMO-5XL"


@pytest.mark.django_db
@patch("printing.services.docker_discovery.docker")
class TestCupsAddressSync:
    def _existing_printer(self, **kwargs):
        return Printer.objects.create(
            name="Dymo",
            printer_type=PrinterType.CUPS,
            cups_queue="DYMO-5XL",
            **kwargs,
        )

    def _discover(self, mock_docker, container):
        from printing.services.docker_discovery import discover_printers

        mock_docker.from_env.return_value.containers.list.return_value = [container]
        discover_printers()

    def test_applies_changed_address_to_cups_queue(self, mock_docker):
        printer = self._existing_printer(ip_address="10.66.68.57", port=9100)
        container = _make_cups_container("socket://10.66.66.18:9100")

        self._discover(mock_docker, container)

        assert _lpadmin_calls(container) == [
            ["lpadmin", "-p", "DYMO-5XL", "-v", "socket://10.66.68.57:9100", "-E"]
        ]
        printer.refresh_from_db()
        assert printer.cups_device_uri == "socket://10.66.68.57:9100"

    def test_does_not_run_lpadmin_when_address_already_matches(self, mock_docker):
        printer = self._existing_printer(ip_address="10.66.68.57", port=9100)
        container = _make_cups_container("socket://10.66.68.57:9100")

        self._discover(mock_docker, container)

        assert _lpadmin_calls(container) == []
        printer.refresh_from_db()
        assert printer.cups_device_uri == "socket://10.66.68.57:9100"

    def test_copies_address_from_cups_when_printer_has_none(self, mock_docker):
        container = _make_cups_container("socket://10.66.68.57:9101")

        self._discover(mock_docker, container)

        printer = Printer.objects.get(cups_queue="DYMO-5XL")
        assert printer.ip_address == "10.66.68.57"
        assert printer.port == 9101
        assert printer.cups_device_uri == "socket://10.66.68.57:9101"
        assert _lpadmin_calls(container) == []

    def test_does_not_copy_hostname_address_from_cups(self, mock_docker):
        container = _make_cups_container("socket://dymo.local:9100")

        self._discover(mock_docker, container)

        printer = Printer.objects.get(cups_queue="DYMO-5XL")
        assert printer.ip_address is None
        assert printer.cups_device_uri == "socket://dymo.local:9100"

    def test_keeps_live_address_when_lpadmin_fails(self, mock_docker):
        printer = self._existing_printer(ip_address="10.66.68.57", port=9100)
        container = _make_cups_container("socket://10.66.66.18:9100", lpadmin_exit=1)

        self._discover(mock_docker, container)

        printer.refresh_from_db()
        assert printer.cups_device_uri == "socket://10.66.66.18:9100"
        assert printer.cups_address_pending is True

    def test_makes_no_change_when_lpstat_fails(self, mock_docker):
        printer = self._existing_printer(
            ip_address="10.66.68.57", cups_device_uri="socket://10.66.68.57:9100"
        )
        container = _make_container(
            "dymo-5xl", {"props.printer": "true"}, ["PRINTER_NAME=DYMO-5XL"]
        )

        self._discover(mock_docker, container)

        assert _lpadmin_calls(container) == []
        printer.refresh_from_db()
        assert printer.cups_device_uri == "socket://10.66.68.57:9100"
