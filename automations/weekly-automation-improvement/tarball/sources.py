import json
import os
import re
import time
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


def native_secret(name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_]+", name):
        raise ValueError("Invalid native secret name")
    origin = os.environ.get("AGENT_SERVER_URL", "")
    secret = (
        native_request(origin, "/api/settings/secrets/" + name, 32_000).decode().strip()
    )
    if not secret:
        raise ValueError("Native service returned an empty secret")
    return secret


def github_token(config, repositories):
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        return token
    if app := config.get("github_app"):
        return mint_installation_token(app, repositories)
    return native_secret(config.get("github_token_secret", "GITHUB_TOKEN"))


def mint_installation_token(app, repositories):
    import jwt
    from common import register_secret

    app_id = str(app["id"])
    installation = str(app["installation_id"])
    if not app_id.isdecimal() or not installation.isdecimal():
        raise ValueError("GitHub App and installation IDs must be numeric")
    if len({repo.split("/")[0].casefold() for repo in repositories}) != 1:
        raise ValueError("A GitHub App installation covers one repository owner")
    key = native_secret(app["private_key_secret"])
    now = int(time.time())
    signed = jwt.encode(
        {"iss": app_id, "iat": now - 60, "exp": now + 540}, key, algorithm="RS256"
    )
    register_secret(key)
    register_secret(signed)
    return _request_installation_token(installation, signed, repositories)


def _request_installation_token(installation, signed, repositories):
    request = urllib.request.Request(
        f"https://api.github.com/app/installations/{installation}/access_tokens",
        data=json.dumps(
            {
                "repositories": [repo.split("/", 1)[1] for repo in repositories],
                "permissions": {
                    "issues": "write",
                    "contents": "read",
                    "pull_requests": "read",
                },
            }
        ).encode(),
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + signed,
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        with urllib.request.build_opener(NoRedirect()).open(
            request, timeout=30
        ) as response:
            return json.load(response)["token"]
    except urllib.error.HTTPError as error:
        raise ValueError(
            f"GitHub App token request returned HTTP {error.code}"
        ) from None
