"""Publish a PR's image as a Replicated release on a throwaway channel, so a fleet VM can be reinstalled on it.

The OpenHands-Cloud chart pins the enterprise-server image tag. The runner builds the chart from the
default branch with the tag set to the PR head's image and releases it to `verify/<repo>-<number>`.
"""
from __future__ import annotations

import base64
import hashlib
import io
import os
import platform
import re
import subprocess
import tarfile
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from deployment import CHANNEL_PREFIX, CHART_DIR, CHART_VALUES, OPENHANDS_CLOUD
from preview_pr import PreviewError

GIT_HOST = "https://github.com"
RELEASE_TIMEOUT_SECONDS = 8 * 60


@dataclass(frozen=True)
class Release:
    """What a release was built from: the chart repo's commit and the chart's values files, with the PR's image set."""

    commit: str
    values_files: list[str]


@dataclass(frozen=True)
class Tool:
    url: str
    sha256: str
    member: str | None = None  # Path inside the tarball; None when the download is the binary itself.


# The versions OpenHands-Cloud's own CI uses (helm, yq) and the Replicated CLI its Makefile drives.
TOOLS = {
    "helm": Tool(
        "https://get.helm.sh/helm-v3.18.4-linux-amd64.tar.gz",
        "f8180838c23d7c7d797b208861fecb591d9ce1690d8704ed1e4cb8e2add966c1",
        "linux-amd64/helm",
    ),
    "yq": Tool(
        "https://github.com/mikefarah/yq/releases/download/v4.44.3/yq_linux_amd64",
        "a2c097180dd884a8d50c956ee16a9cec070f30a7947cf4ebf87d5f36213e9ed7",
    ),
    "replicated": Tool(
        "https://github.com/replicatedhq/replicated/releases/download/v0.129.16/replicated_0.129.16_linux_amd64.tar.gz",
        "3af738be1ee5e41b9e014399459348c217b38f152cde15ebe0c35ba3c180fd46",
        "replicated",
    ),
}

_IMAGE_TAG = re.compile(r"(?m)^(image:\n(?:[ \t]+.*\n|[ \t]*\n)*?[ \t]+tag:[ \t]*)\S+")


def channel_name(repo: str, number: int) -> str:
    return f"{CHANNEL_PREFIX}{repo.split('/')[-1]}-{number}"


def pin_image_tag(values: str, tag: str) -> str:
    """Set the chart's top-level `image.tag`."""
    pinned, count = _IMAGE_TAG.subn(lambda match: match.group(1) + tag, values, count=1)
    if not count:
        raise PreviewError(f"`image.tag` was not found in {OPENHANDS_CLOUD}'s {CHART_VALUES}; its layout has changed.")
    return pinned


def install_tools(bin_dir: Path) -> None:
    if platform.machine() != "x86_64":
        raise PreviewError(f"The release tools are pinned for x86_64, and this machine is {platform.machine()}.")
    bin_dir.mkdir(parents=True, exist_ok=True)
    for name, tool in TOOLS.items():
        with urllib.request.urlopen(tool.url, timeout=120) as response:
            data = response.read()
        if (digest := hashlib.sha256(data).hexdigest()) != tool.sha256:
            raise PreviewError(f"The download of {name} from {tool.url} has checksum {digest}, not the pinned {tool.sha256}.")
        if tool.member:
            with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                data = tar.extractfile(tool.member).read()
        binary = bin_dir / name
        binary.write_bytes(data)
        binary.chmod(0o755)


def _run(command: list[str], what: str, **kwargs) -> None:
    """Run a command; its output goes to the automation run log, and only `what` goes into the error.

    The error ends up in a comment on a public PR, and a command line can carry a credential.
    """
    done = subprocess.run(command, capture_output=True, text=True, **kwargs)
    if done.returncode:
        print(f"{what} failed with exit code {done.returncode}:\n{done.stdout[-4000:]}\n{done.stderr[-4000:]}")
        raise PreviewError(f"{what} failed; the automation run log has the output.")


def chart_values_files(src: Path) -> list[str]:
    chart = src / CHART_DIR
    return [(chart / "values.yaml").read_text(), *(path.read_text() for path in sorted(chart.glob("charts/*/values.yaml")))]


def publish_release(channel: str, image_tag: str, github_token: str, replicated_token: str) -> Release:
    """Release OpenHands-Cloud's default branch, with the enterprise-server image set to `image_tag`, to `channel`."""
    if not channel.startswith(CHANNEL_PREFIX):
        raise PreviewError(f"Refusing to release to `{channel}`: only channels that start with `{CHANNEL_PREFIX}` are allowed.")
    with tempfile.TemporaryDirectory() as tmp:
        bin_dir, src = Path(tmp) / "bin", Path(tmp) / "src"
        install_tools(bin_dir)
        auth = base64.b64encode(f"x-access-token:{github_token}".encode()).decode()
        _run(
            ["git", "-c", f"http.extraheader=AUTHORIZATION: basic {auth}", "clone", "--depth", "1",
             f"{GIT_HOST}/{OPENHANDS_CLOUD}.git", str(src)],
            f"Cloning {OPENHANDS_CLOUD}",
        )
        # The Makefile derives the channel from the branch and refuses `main`.
        _run(["git", "checkout", "-b", channel], f"Creating a local branch in {OPENHANDS_CLOUD}", cwd=src)
        values = src / CHART_VALUES
        values.write_text(pin_image_tag(values.read_text(), image_tag))
        commit = subprocess.run(["git", "rev-parse", "HEAD"], cwd=src, capture_output=True, text=True, check=True).stdout.strip()
        release = Release(commit, chart_values_files(src))
        env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "REPLICATED_API_TOKEN": replicated_token}
        _run(
            ["make", "release", f"CHANNEL={channel}"],
            "Building and publishing the Replicated release",
            cwd=src, env=env, timeout=RELEASE_TIMEOUT_SECONDS,
        )
    return release
