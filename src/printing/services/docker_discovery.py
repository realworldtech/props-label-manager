import ipaddress
import logging
from urllib.parse import urlsplit

import docker

from printing.models import LabelTemplate, Printer, PrinterType

logger = logging.getLogger(__name__)


def discover_printers() -> list[dict]:
    """Discover CUPS printers from Docker containers with props.printer labels.

    Returns list of dicts with keys: name, cups_queue, cups_server, created.
    """
    try:
        client = docker.from_env()
    except docker.errors.DockerException:
        logger.warning("Docker not available for printer discovery", exc_info=True)
        return []

    containers = client.containers.list(
        filters={"label": "props.printer=true", "status": "running"}
    )

    results = []
    default_template = LabelTemplate.objects.filter(is_default=True).first()

    for container in containers:
        labels = container.labels
        env = _parse_env(container.attrs["Config"]["Env"])

        queue_name = env.get("PRINTER_NAME", "")
        if not queue_name:
            continue

        friendly_name = labels.get("props.printer.name", queue_name)
        cups_server = f"{container.name}:631"

        printer, created = Printer.objects.update_or_create(
            cups_queue=queue_name,
            printer_type=PrinterType.CUPS,
            defaults={
                "name": friendly_name,
                "cups_server": cups_server,
                "is_active": True,
            },
        )
        if created and default_template:
            printer.default_template = default_template
            printer.save(update_fields=["default_template"])
        _sync_device_uri(container, printer)

        results.append(
            {
                "name": friendly_name,
                "cups_queue": queue_name,
                "cups_server": cups_server,
                "created": created,
            }
        )

    return results


def _sync_device_uri(container, printer: Printer) -> None:
    """Make the CUPS queue send to the address that is set on the printer.

    If the printer has no address, copy the address from the CUPS queue.
    Record the address that the queue uses in cups_device_uri.
    """
    live_uri = _read_device_uri(container, printer.cups_queue)
    if live_uri is None:
        return

    target_uri = printer.cups_target_uri
    if target_uri and target_uri != live_uri:
        exit_code, output = container.exec_run(
            ["lpadmin", "-p", printer.cups_queue, "-v", target_uri, "-E"]
        )
        if exit_code == 0:
            logger.info(
                "Changed CUPS queue %s from %s to %s",
                printer.cups_queue,
                live_uri,
                target_uri,
            )
            live_uri = target_uri
        else:
            logger.warning(
                "Could not change CUPS queue %s to %s: %s",
                printer.cups_queue,
                target_uri,
                output.decode(errors="replace").strip(),
            )
    elif not target_uri:
        _copy_address_from_uri(printer, live_uri)

    printer.cups_device_uri = live_uri
    printer.save(update_fields=["cups_device_uri", "ip_address", "port"])


def _read_device_uri(container, queue: str) -> str | None:
    exit_code, output = container.exec_run(["lpstat", "-v", queue])
    if exit_code != 0:
        logger.warning("Could not read CUPS device URI for queue %s", queue)
        return None
    _, sep, uri = output.decode(errors="replace").partition(f"device for {queue}: ")
    if not sep or not uri.strip():
        return None
    return uri.strip()


def _copy_address_from_uri(printer: Printer, uri: str) -> None:
    parts = urlsplit(uri)
    try:
        ipaddress.ip_address(parts.hostname or "")
    except ValueError:
        return
    printer.ip_address = parts.hostname
    printer.port = parts.port or printer.port


def _parse_env(env_list: list[str]) -> dict[str, str]:
    result = {}
    for item in env_list:
        if "=" in item:
            k, v = item.split("=", 1)
            result[k] = v
    return result
