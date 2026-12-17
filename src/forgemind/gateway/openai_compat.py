import json
import ipaddress
import math
import os
import urllib.error
import urllib.request
from http.client import HTTPException
from urllib.parse import urlsplit

from ..core.errors import GatewayError
from ..core.models import ModelRequest, ModelResponse, Usage

MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Do not forward a bearer credential to a redirect destination."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _base_url(value: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or any(ord(c) < 33 or c in "\\?#" for c in value)
    ):
        raise ValueError("invalid model endpoint")
    try:
        parsed = urlsplit(value)
        hostname = parsed.hostname
        # Reading .port also validates malformed port syntax.
        parsed.port
    except ValueError:
        raise ValueError("invalid model endpoint") from None
    if (
        parsed.scheme not in ("https", "http")
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("invalid model endpoint")
    if parsed.scheme == "http":
        try:
            loopback = ipaddress.ip_address(hostname).is_loopback
        except ValueError:
            loopback = hostname.casefold() == "localhost"
        if not loopback:
            raise ValueError("plain HTTP is only allowed for loopback endpoints")
    return value.rstrip("/")


class OpenAICompatGateway:
    """OpenAI-compatible Responses API gateway.

    Configure via env: FORGEMIND_BASE_URL, FORGEMIND_API_KEY.
    Explicit nonempty constructor arguments override the environment.
    """

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        timeout: float = 120,
    ) -> None:
        if base_url is not None and not isinstance(base_url, str):
            raise ValueError("invalid model endpoint")
        if api_key is not None and not isinstance(api_key, str):
            raise ValueError("invalid API key")
        if (
            type(timeout) not in (int, float)
            or not math.isfinite(timeout)
            or timeout <= 0
        ):
            raise ValueError("timeout must be a finite positive number")
        endpoint = (
            base_url
            or os.environ.get("FORGEMIND_BASE_URL", "https://api.openai.com/v1")
            or ""
        )
        self.base_url = _base_url(endpoint)
        self.api_key = api_key or os.environ.get("FORGEMIND_API_KEY", "")
        self.timeout = timeout

    def generate(self, request: ModelRequest) -> ModelResponse:
        if not self.api_key:
            raise GatewayError("FORGEMIND_API_KEY is not set")
        payload = {
            "model": request.model,
            "input": [
                {"role": "system", "content": request.system},
                {"role": "user", "content": request.prompt},
            ],
            "max_output_tokens": request.max_output_tokens,
        }
        try:
            req = urllib.request.Request(
                self.base_url + "/responses",
                data=json.dumps(payload).encode(),
                method="POST",
            )
            req.add_header("Content-Type", "application/json")
            req.add_header("Authorization", f"Bearer {self.api_key}")
            opener = urllib.request.build_opener(_NoRedirect())
            with opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read(MAX_RESPONSE_BYTES + 1)
            return self._decode(raw, request.model)
        except urllib.error.HTTPError as exc:
            try:
                exc.close()
            except Exception:
                pass
            raise GatewayError("model request or response failed") from None
        except (
            OSError,
            HTTPException,
            ValueError,
            KeyError,
            AttributeError,
            TypeError,
            RecursionError,
        ):
            raise GatewayError("model request or response failed") from None

    @staticmethod
    def _decode(raw: bytes, model: str) -> ModelResponse:
        """Collect completed text parts in provider order and validate usage."""
        if len(raw) > MAX_RESPONSE_BYTES:
            raise GatewayError("model response too large")
        data = json.loads(raw)
        if data.get("status", "completed") != "completed":
            raise GatewayError("model response incomplete")
        text = "".join(
            part["text"]
            for item in data["output"]
            for part in item.get("content", [])
            if part.get("type") == "output_text"
        )
        usage = data["usage"]
        return ModelResponse(
            text=text,
            model=model,
            usage=Usage(usage["input_tokens"], usage["output_tokens"]),
        )
