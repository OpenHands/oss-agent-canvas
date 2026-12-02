import os
import urllib.error
import urllib.parse
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def native_request(base, path, limit=1_000_000, *, expose_secrets=False):
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.hostname in ("localhost", "127.0.0.1", "::1")
    ):
        raise ValueError("Native service requires HTTPS or a loopback URL")
    key = os.environ.get("OH_SESSION_API_KEYS_0") or os.environ.get("SESSION_API_KEY")
    if not key:
        raise ValueError("Native service session credential is unavailable")
    headers = {"X-Session-API-Key": key}
    if expose_secrets:
        headers["X-Expose-Secrets"] = "plaintext"
    request = urllib.request.Request(base.rstrip("/") + path, headers=headers)
    opener = urllib.request.build_opener(NoRedirect())
    with opener.open(request, timeout=30) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Native response exceeds its byte budget")
    return raw


def github_auth(config):
    if not os.environ.get("GH_TOKEN"):
        origin = os.environ.get("AGENT_SERVER_URL", "")
        name = config.get("github_token_secret", "GITHUB_TOKEN")
        if not name.replace("_", "").isalnum():
            raise ValueError("Invalid configured GitHub secret name")
        token = (
            native_request(origin, "/api/settings/secrets/" + name, 16000)
            .decode()
            .strip()
        )
        if not token:
            raise ValueError("GitHub credential is empty")
        os.environ["GH_TOKEN"] = token
    os.environ.update(
        {
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "credential.helper",
            "GIT_CONFIG_VALUE_0": "!gh auth git-credential",
            "GIT_TERMINAL_PROMPT": "0",
        }
    )
