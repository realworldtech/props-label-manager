from unittest.mock import MagicMock, patch

import pytest

from printing.services.printer import PrintError, PrinterService, is_reachable


class TestPrinterService:
    def test_send_to_printer_success(self):
        mock_socket = MagicMock()
        with patch("printing.services.printer.socket.socket", return_value=mock_socket):
            service = PrinterService("192.168.1.100", 9100)
            service.send(b"%PDF-fake-data")
            mock_socket.connect.assert_called_once_with(("192.168.1.100", 9100))
            mock_socket.sendall.assert_called_once_with(b"%PDF-fake-data")
            mock_socket.close.assert_called_once()

    def test_send_to_printer_connection_error(self):
        mock_socket = MagicMock()
        mock_socket.connect.side_effect = ConnectionRefusedError("refused")
        with patch("printing.services.printer.socket.socket", return_value=mock_socket):
            service = PrinterService("192.168.1.100", 9100)
            with pytest.raises(PrintError, match="Failed to connect"):
                service.send(b"%PDF-fake-data")

    def test_send_to_printer_timeout(self):
        mock_socket = MagicMock()
        mock_socket.connect.side_effect = TimeoutError("timed out")
        with patch("printing.services.printer.socket.socket", return_value=mock_socket):
            service = PrinterService("192.168.1.100", 9100)
            with pytest.raises(PrintError, match="Failed to connect"):
                service.send(b"%PDF-fake-data")

    def test_send_sets_timeout(self):
        mock_socket = MagicMock()
        with patch("printing.services.printer.socket.socket", return_value=mock_socket):
            service = PrinterService("192.168.1.100", 9100, timeout=10)
            service.send(b"data")
            mock_socket.settimeout.assert_called_once_with(10)


class TestIsReachable:
    def test_true_when_tcp_connection_opens(self):
        with patch("printing.services.printer.socket.create_connection") as connect:
            assert is_reachable("10.66.68.57", 9100) is True
        connect.assert_called_once_with(("10.66.68.57", 9100), timeout=3)
        connect.return_value.close.assert_called_once()

    def test_false_when_tcp_connection_fails(self):
        with patch(
            "printing.services.printer.socket.create_connection",
            side_effect=OSError("No route to host"),
        ):
            assert is_reachable("10.66.66.18", 9100) is False
