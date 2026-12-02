import socket
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.request import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from deadline_http import open_until


class DeadlineHttpTest(unittest.TestCase):
    def test_body_read_expiry_shuts_down_connection(self):
        disconnected = threading.Event()
        connection = MagicMock()
        connection.sock.shutdown.side_effect = lambda _: disconnected.set()
        response = connection.getresponse.return_value.__enter__.return_value
        response.status = 200

        def blocked_read():
            if not disconnected.wait(1):
                self.fail("HTTP connection was not shut down")
            return b""

        response.read.side_effect = blocked_read
        began = time.monotonic()
        with patch("deadline_http.http.client.HTTPConnection", return_value=connection):
            with self.assertRaises(TimeoutError):
                with open_until(Request("http://127.0.0.1/"), began + 0.1) as body:
                    body.read()
        connection.sock.shutdown.assert_called_once_with(socket.SHUT_RDWR)
        connection.close.assert_called_once()
