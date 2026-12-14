import os
import sys
from pathlib import Path

from common import encode, read_json, register_secret
from sources import NoRedirect


def load_credentials(config):
    names = ("LMNR_PROJECT_API_KEY", "LITELLM_API_KEY", "LLM_API_KEY")
    credentials = {name: os.environ[name] for name in names if name in os.environ}
    if config.get("credentials_file"):
        path = Path(config["credentials_file"]).expanduser()
        if path.stat().st_mode & 0o077:
            raise ValueError("Credentials file must be owner-only")
        values = read_json(path)
        credentials.update({name: values[name] for name in names if name in values})
    if any(not isinstance(value, str) for value in credentials.values()):
        raise ValueError("Credential values must be strings")
    for value in credentials.values():
        register_secret(value)
    return credentials


def callback(status):
    import urllib.request

    url = os.environ.get("AUTOMATION_CALLBACK_URL")
    if url:
        request = urllib.request.Request(
            url,
            data=encode(
                {"status": status, "run_id": os.environ.get("AUTOMATION_RUN_ID")}
            ).encode(),
            headers={
                "Content-Type": "application/json",
                "Authorization": "Bearer "
                + os.environ.get("AUTOMATION_CALLBACK_API_KEY", ""),
            },
        )
        try:
            urllib.request.build_opener(NoRedirect()).open(request, timeout=10).close()
        except OSError:
            print("Completion callback failed", file=sys.stderr)
