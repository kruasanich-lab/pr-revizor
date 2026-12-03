import json
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from ru.kruasanich.pr_reviewer.llm.json_http import HttpCallError, HttpTimeoutError, JsonHttp

KEY = "secret-key"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        if self.path == "/v1/slow":
            time.sleep(1)
        if self.path == "/v1/moved":
            self.send_response(302)
            self.send_header("Location", "http://other.example/v1/models")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._answer(200, {"authorization": self.headers["Authorization"]})

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/v1/refused":
            self._answer(400, {"error": f"bad request for {KEY}"})
            return
        self._answer(200, {"echo": body, "type": self.headers["Content-Type"]})

    def _answer(self, status: int, body: object) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def base_url() -> Iterator[str]:
    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/v1/"
    server.shutdown()
    server.server_close()


def test_key_goes_into_the_authorization_header(base_url: str) -> None:
    assert JsonHttp(base_url, KEY).get("models", 5) == {"authorization": f"Bearer {KEY}"}


def test_body_is_sent_as_json(base_url: str) -> None:
    answer = JsonHttp(base_url, KEY).post("chat/completions", {"model": "m"}, 5)

    assert answer == {"echo": {"model": "m"}, "type": "application/json"}


def test_refusal_keeps_the_status_and_hides_the_key(base_url: str) -> None:
    with pytest.raises(HttpCallError) as raised:
        JsonHttp(base_url, KEY).post("refused", {}, 5)

    assert raised.value.status == 400
    assert raised.value.detail == 'HTTP 400: {"error": "bad request for ***"}'


def test_slow_answer_is_a_timeout(base_url: str) -> None:
    with pytest.raises(HttpTimeoutError):
        JsonHttp(base_url, KEY).get("slow", 0.2)


def test_refused_connection_has_no_status() -> None:
    with pytest.raises(HttpCallError) as raised:
        JsonHttp("http://127.0.0.1:9/v1", KEY).get("models", 5)

    assert raised.value.status is None


def test_redirect_is_not_followed_so_the_key_stays_with_the_api(base_url: str) -> None:
    with pytest.raises(HttpCallError) as raised:
        JsonHttp(base_url, KEY).get("moved", 5)

    assert raised.value.status == 302
