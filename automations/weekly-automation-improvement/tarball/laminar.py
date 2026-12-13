import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from common import encode
from sources import NoRedirect

SESSION = "lmnr.association.properties.session_id"
META = "lmnr.association.properties.metadata."


def object_value(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return {}
    return value if isinstance(value, dict) else {}


class Laminar:
    def __init__(self, args):
        self.args = args
        self.key = getattr(args, "key", None) or os.environ.get(
            "LMNR_PROJECT_API_KEY", ""
        )
        self.base = (
            getattr(args, "base", None) or os.environ.get("LMNR_BASE_URL", "")
        ).rstrip("/")
        parsed = urllib.parse.urlparse(self.base)
        if not self.key or parsed.scheme not in ("https", "http"):
            raise ValueError("Set LMNR_PROJECT_API_KEY and an explicit LMNR_BASE_URL")
        if parsed.scheme == "http" and parsed.hostname not in (
            "localhost",
            "127.0.0.1",
            "::1",
        ):
            raise ValueError("Remote Laminar requires HTTPS")
        self.measurements = []

    def request(self, url, body=None, timeout=30, method=None):
        request = urllib.request.Request(
            url,
            data=encode(body).encode() if body is not None else None,
            method=method,
            headers={
                "Authorization": "Bearer " + self.key,
                "Content-Type": "application/json",
            },
        )
        started = time.monotonic()
        try:
            with urllib.request.build_opener(NoRedirect()).open(
                request, timeout=timeout
            ) as response:
                raw = response.read(self.args.max_response_bytes + 1)
        except urllib.error.HTTPError as error:
            raise ValueError(f"Laminar HTTP {error.code}; no automatic retry") from None
        if len(raw) > self.args.max_response_bytes:
            raise ValueError("Laminar response exceeds its byte budget")
        self.measurements.append(
            {"seconds": round(time.monotonic() - started, 3), "bytes": len(raw)}
        )
        return json.loads(raw)

    def query(self, sql):
        return self.request(self.base + "/v1/sql/query", {"query": sql})["data"]
