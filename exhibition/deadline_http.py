"""Bound local HTTP requests by elapsed time and disconnect on expiry."""
import http.client
import io
import socket
import threading
import time
from contextlib import contextmanager
from urllib.error import HTTPError
from urllib.parse import urlsplit

DEADLINE_HEADER = "X-OnSTT-Deadline"
PROCESSING_BUDGET = 15.0
FALLBACK_BUDGET = 10.0


def remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError("Exhibition request deadline exceeded")
    return seconds


@contextmanager
def open_until(request, deadline):
    url = urlsplit(request.full_url)
    connection = http.client.HTTPConnection(url.hostname, url.port, timeout=remaining(deadline))
    timer = None
    try:
        connection.connect()
        sock = connection.sock

        def disconnect():
            # Wake a blocked read, including when HTTPResponse owns the socket file.
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        timer = threading.Timer(remaining(deadline), disconnect)
        timer.daemon = True
        timer.start()
        connection.request(request.get_method(), url.path + (f"?{url.query}" if url.query else ""),
                           body=request.data, headers=dict(request.header_items()))
        with connection.getresponse() as response:
            if response.status >= 400:
                detail = io.BytesIO(response.read(600))
                raise HTTPError(request.full_url, response.status, response.reason, response.headers, detail)
            yield response
            remaining(deadline)
    except http.client.HTTPException as exc:
        remaining(deadline)
        raise RuntimeError(str(exc)) from exc
    except OSError:
        remaining(deadline)
        raise
    finally:
        if timer is not None:
            timer.cancel()
        connection.close()
