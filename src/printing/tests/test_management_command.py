import asyncio
from io import StringIO
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from django.core.management import call_command

from printing.management.commands.run_print_client import Command
from printing.models import Printer, PropsConnection


@pytest.mark.django_db
class TestRunPrintClientCommand:
    def test_handle_starts_async_run(self):
        out = StringIO()
        with patch(
            "printing.management.commands.run_print_client.asyncio"
        ) as mock_asyncio:
            mock_asyncio.run = MagicMock()
            call_command("run_print_client", stdout=out)
            output = out.getvalue()
            assert "Starting print client" in output
            assert "syncing connections every 10s" in output
            mock_asyncio.run.assert_called_once()


def _make_ws_mock():
    """Create a PropsWebSocketClient mock with async connect."""
    mock = MagicMock()
    mock.return_value.connect = AsyncMock()
    return mock


def _make_live_task():
    """Create a task that runs until it is cancelled."""
    return asyncio.create_task(asyncio.Event().wait())


@pytest.mark.django_db(transaction=True)
class TestSyncConnections:
    def _make_command(self):
        cmd = Command()
        cmd._clients = {}
        cmd._tasks = {}
        cmd._client_name = "Test Client"
        cmd._printer_fingerprint = None
        cmd._last_status_check = None
        return cmd

    @pytest.mark.asyncio
    async def test_starts_clients_for_active_connections(self):
        conn = await asyncio.to_thread(
            PropsConnection.objects.create,
            name="Server A",
            server_url="wss://server-a.example.com/ws/",
            pairing_token="token-a",
            is_active=True,
        )
        cmd = self._make_command()

        with patch(
            "printing.management.commands.run_print_client.PropsWebSocketClient",
            new_callable=_make_ws_mock,
        ) as MockClient:
            await cmd._sync_connections()

            assert conn.pk in cmd._clients
            assert conn.pk in cmd._tasks
            MockClient.assert_called_once()
            call_kwargs = MockClient.call_args[1]
            assert call_kwargs["connection_id"] == conn.pk
            assert call_kwargs["server_url"] == conn.server_url
            assert call_kwargs["client_name"] == "Test Client"

    @pytest.mark.asyncio
    async def test_stops_clients_for_deactivated_connections(self):
        conn = await asyncio.to_thread(
            PropsConnection.objects.create,
            name="Server B",
            server_url="wss://server-b.example.com/ws/",
            pairing_token="token-b",
            is_active=True,
        )
        cmd = self._make_command()

        mock_client = MagicMock()
        cmd._clients[conn.pk] = mock_client
        cmd._tasks[conn.pk] = _make_live_task()

        # Deactivate the connection
        conn.is_active = False
        await asyncio.to_thread(conn.save)

        with patch(
            "printing.management.commands.run_print_client.PropsWebSocketClient",
            new_callable=_make_ws_mock,
        ):
            await cmd._sync_connections()

        assert conn.pk not in cmd._clients
        assert conn.pk not in cmd._tasks
        mock_client.stop.assert_called_once()

    @pytest.mark.asyncio
    async def test_deactivated_connection_task_is_finished_after_sync(self):
        conn = await asyncio.to_thread(
            PropsConnection.objects.create,
            name="Server B2",
            server_url="wss://server-b2.example.com/ws/",
            pairing_token="token-b2",
            is_active=False,
        )
        cmd = self._make_command()
        task = _make_live_task()
        cmd._clients[conn.pk] = MagicMock()
        cmd._tasks[conn.pk] = task

        with patch(
            "printing.management.commands.run_print_client.PropsWebSocketClient",
            new_callable=_make_ws_mock,
        ):
            await cmd._sync_connections()

        assert task.done()

    @pytest.mark.asyncio
    async def test_idempotent_when_nothing_changes(self):
        conn = await asyncio.to_thread(
            PropsConnection.objects.create,
            name="Server C",
            server_url="wss://server-c.example.com/ws/",
            pairing_token="token-c",
            is_active=True,
        )
        cmd = self._make_command()

        mock_client = MagicMock()
        cmd._clients[conn.pk] = mock_client
        cmd._tasks[conn.pk] = _make_live_task()

        with patch(
            "printing.management.commands.run_print_client.PropsWebSocketClient",
            new_callable=_make_ws_mock,
        ) as MockClient:
            await cmd._sync_connections()

            # No new clients created, no clients stopped
            MockClient.assert_not_called()
            mock_client.stop.assert_not_called()
            assert conn.pk in cmd._clients

    @pytest.mark.asyncio
    async def test_adds_new_connection_while_existing_runs(self):
        conn_a = await asyncio.to_thread(
            PropsConnection.objects.create,
            name="Server D",
            server_url="wss://server-d.example.com/ws/",
            pairing_token="token-d",
            is_active=True,
        )
        cmd = self._make_command()

        mock_client_a = MagicMock()
        cmd._clients[conn_a.pk] = mock_client_a
        cmd._tasks[conn_a.pk] = _make_live_task()

        # Add a second connection
        conn_b = await asyncio.to_thread(
            PropsConnection.objects.create,
            name="Server E",
            server_url="wss://server-e.example.com/ws/",
            pairing_token="token-e",
            is_active=True,
        )

        with patch(
            "printing.management.commands.run_print_client.PropsWebSocketClient",
            new_callable=_make_ws_mock,
        ) as MockClient:
            await cmd._sync_connections()

            # Original still running, new one started
            assert conn_a.pk in cmd._clients
            assert conn_b.pk in cmd._clients
            mock_client_a.stop.assert_not_called()
            MockClient.assert_called_once()
            assert MockClient.call_args[1]["connection_id"] == conn_b.pk

    @pytest.mark.asyncio
    async def test_restarts_crashed_client(self):
        conn = await asyncio.to_thread(
            PropsConnection.objects.create,
            name="Server F",
            server_url="wss://server-f.example.com/ws/",
            pairing_token="token-f",
            is_active=True,
        )
        cmd = self._make_command()

        # Simulate a crashed task
        dead_task = MagicMock()
        dead_task.done.return_value = True
        dead_task.exception.return_value = RuntimeError("connection died")
        cmd._clients[conn.pk] = MagicMock()
        cmd._tasks[conn.pk] = dead_task

        with patch(
            "printing.management.commands.run_print_client.PropsWebSocketClient",
            new_callable=_make_ws_mock,
        ) as MockClient:
            await cmd._sync_connections()

            # Dead client removed and restarted
            MockClient.assert_called_once()
            assert MockClient.call_args[1]["connection_id"] == conn.pk
            assert conn.pk in cmd._clients
            assert conn.pk in cmd._tasks

    def test_get_desired_state_returns_active_only(self):
        active = PropsConnection.objects.create(
            name="Active",
            server_url="wss://active.example.com/ws/",
            pairing_token="token-123",
            is_active=True,
        )
        PropsConnection.objects.create(
            name="Inactive",
            server_url="wss://inactive.example.com/ws/",
            pairing_token="token-456",
            is_active=False,
        )

        cmd = self._make_command()
        result, printer_fp = cmd._get_desired_state()

        assert active.pk in result
        assert result[active.pk]["server_url"] == active.server_url

    @pytest.mark.asyncio
    async def test_restarts_clients_when_printer_added(self):
        conn = await asyncio.to_thread(
            PropsConnection.objects.create,
            name="Server G",
            server_url="wss://server-g.example.com/ws/",
            pairing_token="token-g",
            is_active=True,
        )
        cmd = self._make_command()

        # First sync — establishes initial printer fingerprint
        with patch(
            "printing.management.commands.run_print_client.PropsWebSocketClient",
            new_callable=_make_ws_mock,
        ):
            await cmd._sync_connections()

        assert conn.pk in cmd._clients
        original_client = cmd._clients[conn.pk]

        # Replace task with a live one so dead-task cleanup doesn't remove it
        cmd._tasks[conn.pk] = _make_live_task()

        # Add a new printer
        await asyncio.to_thread(
            Printer.objects.create,
            name="New Printer",
            ip_address="192.168.1.200",
        )

        # Second sync — should restart because printer list changed
        with patch(
            "printing.management.commands.run_print_client.PropsWebSocketClient",
            new_callable=_make_ws_mock,
        ) as MockClient:
            await cmd._sync_connections()

            original_client.stop.assert_called_once()
            MockClient.assert_called_once()
            assert conn.pk in cmd._clients

    @pytest.mark.asyncio
    async def test_printer_change_ends_old_connection_before_new_one_starts(self):
        """PROPS marks the client disconnected if the old socket closes last."""
        conn = await asyncio.to_thread(
            PropsConnection.objects.create,
            name="Server H",
            server_url="wss://server-h.example.com/ws/",
            pairing_token="token-h",
            is_active=True,
        )
        cmd = self._make_command()
        with patch(
            "printing.management.commands.run_print_client.PropsWebSocketClient",
            new_callable=_make_ws_mock,
        ):
            await cmd._sync_connections()
        old_task = _make_live_task()
        cmd._tasks[conn.pk] = old_task

        await asyncio.to_thread(
            Printer.objects.create, name="New Printer", ip_address="192.168.1.201"
        )

        old_task_done_at_new_client = []

        def _new_client(**kwargs):
            old_task_done_at_new_client.append(old_task.done())
            client = MagicMock()
            client.connect = AsyncMock()
            return client

        with patch(
            "printing.management.commands.run_print_client.PropsWebSocketClient",
            side_effect=_new_client,
        ):
            await cmd._sync_connections()

        assert old_task_done_at_new_client == [True]


@pytest.mark.django_db(transaction=True)
class TestOnPrintJob:
    def _printer(self):
        from printing.models import LabelTemplate

        LabelTemplate.objects.create(
            name="T", width_mm=62, height_mm=62, is_default=True
        )
        conn = PropsConnection.objects.create(name="S", server_url="wss://s/ws/")
        return Printer.objects.create(name="P", printer_type="virtual").pk, conn.pk

    @pytest.mark.asyncio
    async def test_raises_job_error_so_props_is_told_the_job_failed(self):
        from printing.models import JobStatus
        from printing.services.printer import PrintError

        printer_pk, conn_pk = await asyncio.to_thread(self._printer)

        def fail_job(job):
            job.status = JobStatus.FAILED
            job.error_message = "The printer may not exist"
            job.save()

        with patch(
            "printing.management.commands.run_print_client.process_print_job",
            side_effect=fail_job,
        ):
            with pytest.raises(PrintError, match="The printer may not exist"):
                await Command()._on_print_job(
                    conn_pk, {"job_id": "j1", "printer_id": str(printer_pk)}
                )

    @pytest.mark.asyncio
    async def test_returns_normally_when_job_completed(self):
        from printing.models import JobStatus

        printer_pk, conn_pk = await asyncio.to_thread(self._printer)

        def complete_job(job):
            job.status = JobStatus.COMPLETED
            job.save()

        with patch(
            "printing.management.commands.run_print_client.process_print_job",
            side_effect=complete_job,
        ):
            await Command()._on_print_job(
                conn_pk, {"job_id": "j1", "printer_id": str(printer_pk)}
            )


@pytest.mark.django_db(transaction=True)
class TestPrinterStatusCheck:
    REACHABLE = "printing.management.commands.run_print_client.is_reachable"

    def _printers(self):
        dymo = Printer.objects.create(
            name="Dymo",
            printer_type="cups",
            cups_queue="DYMO-5XL",
            ip_address="10.66.68.57",
        )
        no_ip = Printer.objects.create(
            name="No IP", printer_type="cups", cups_queue="OTHER"
        )
        zebra = Printer.objects.create(name="Zebra", ip_address="10.66.68.112")
        return dymo, no_ip, zebra

    def test_sets_cups_printer_online_when_reachable(self):
        dymo, no_ip, zebra = self._printers()

        with patch(self.REACHABLE, return_value=True) as reachable:
            Command()._check_printer_status()

        reachable.assert_called_once_with("10.66.68.57", 9100)
        for p in (dymo, no_ip, zebra):
            p.refresh_from_db()
        assert dymo.status == "online"
        assert no_ip.status == "unknown"
        assert zebra.status == "unknown"

    def test_sets_cups_printer_offline_when_unreachable(self):
        dymo, _, _ = self._printers()

        with patch(self.REACHABLE, return_value=False):
            Command()._check_printer_status()

        dymo.refresh_from_db()
        assert dymo.status == "offline"

    @pytest.mark.asyncio
    async def test_sync_checks_status_at_most_once_a_minute(self):
        cmd = Command()
        cmd._clients = {}
        cmd._tasks = {}
        cmd._client_name = "Test"
        cmd._printer_fingerprint = None
        cmd._last_status_check = None

        with (
            patch.object(cmd, "_discover_printers", return_value=[]),
            patch.object(cmd, "_check_printer_status") as check,
            patch("printing.management.commands.run_print_client.time") as mock_time,
        ):
            mock_time.monotonic.side_effect = [100, 130, 161]
            await cmd._sync_connections()
            await cmd._sync_connections()
            await cmd._sync_connections()

        assert check.call_count == 2
