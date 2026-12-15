import json
import os
import urllib.request
from http.client import HTTPException

from ..core.errors import GatewayError
from ..core.models import ModelRequest, ModelResponse, Usage

MAX_RESPONSE_BYTES = 2 * 1024 * 1024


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
        self.base_url = (
            base_url
            or os.environ.get("FORGEMIND_BASE_URL", "https://api.openai.com/v1")
            or ""
        ).rstrip("/")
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
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read(MAX_RESPONSE_BYTES + 1)
            return self._decode(raw, request.model)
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
