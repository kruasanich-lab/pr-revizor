from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol

ERROR_BODY_CHARS = 500


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_: Any) -> None:
        return None


_OPENER = urllib.request.build_opener(_NoRedirects)


class HttpCallError(Exception):
    def __init__(self, status: int | None, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


class HttpTimeoutError(Exception):
    pass


class JsonTransport(Protocol):
    def get(self, path: str, timeout: float) -> Any: ...

    def post(self, path: str, body: dict[str, Any], timeout: float) -> Any: ...


@dataclass(frozen=True)
class JsonHttp:
    base_url: str
    api_key: str

    def get(self, path: str, timeout: float) -> Any:
        return self._exchange(urllib.request.Request(self._url(path), method="GET"), timeout)

    def post(self, path: str, body: dict[str, Any], timeout: float) -> Any:
        data = json.dumps(body).encode("utf-8")
        request = urllib.request.Request(self._url(path), data=data, method="POST")
        request.add_header("Content-Type", "application/json")
        return self._exchange(request, timeout)

    def _url(self, path: str) -> str:
        return f"{self.base_url.rstrip('/')}/{path.lstrip('/')}"

    def _exchange(self, request: urllib.request.Request, timeout: float) -> Any:
        request.add_header("Authorization", f"Bearer {self.api_key}")
        request.add_header("Accept", "application/json")
        try:
            with _OPENER.open(request, timeout=timeout) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as error:
            raise HttpCallError(error.code, self._masked(_error_body(error))) from None
        except TimeoutError:
            raise HttpTimeoutError from None
        except urllib.error.URLError as error:
            if isinstance(error.reason, TimeoutError):
                raise HttpTimeoutError from None
            raise HttpCallError(None, self._masked(str(error.reason))) from None
        except (ConnectionError, json.JSONDecodeError) as error:
            raise HttpCallError(None, self._masked(f"{type(error).__name__}: {error}")) from None

    def _masked(self, text: str) -> str:
        return text.replace(self.api_key, "***") if self.api_key else text


def _error_body(error: urllib.error.HTTPError) -> str:
    try:
        body = error.read().decode("utf-8", errors="replace").strip()
    except OSError:
        body = ""
    return f"HTTP {error.code}: {body[:ERROR_BODY_CHARS] or error.reason}"
