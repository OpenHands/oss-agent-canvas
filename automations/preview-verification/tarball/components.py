"""The versions of every component a verification ran against, as a section of the evidence comment.

Stdlib only. A preview runs the published chart, so a component's version is its image tag in the
preview's `version.yaml` when this run set one, and otherwise the tag the chart ships. A fleet VM runs
the chart as built for its release. The running app's own `/server_info` is listed as a cross-check.
"""
from __future__ import annotations

import json
import posixpath
import re
import subprocess
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from deployment import CHART_NAME, CHART_TAG, COMPONENTS, OPENHANDS_CLOUD, DEPLOY_REPO

SECTION_MARKER = "<!-- preview-verification:components -->"
_KEY = re.compile(r"^(\s*)([A-Za-z0-9_.\-]+):(?:\s+(.*))?$")


@dataclass(frozen=True)
class Row:
    component: str
    version: str
    source: str


def _scalar(value: str) -> str:
    if value[0] in "\"'":
        end = value.find(value[0], 1)
        return value[1:end] if end > 0 else value[1:]
    return value.split(" #", 1)[0].strip()


def yaml_scalars(text: str) -> dict[str, str]:
    """Dotted path -> value of every `key: value` line. Enough for Helm values: list items and block scalars are skipped."""
    found: dict[str, str] = {}
    stack: list[tuple[int, str]] = []
    skip_deeper_than: int | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        indent = len(line) - len(line.lstrip())
        if skip_deeper_than is not None:
            if indent > skip_deeper_than:
                continue
            skip_deeper_than = None
        if stripped == "-" or stripped.startswith("- "):
            skip_deeper_than = indent
            continue
        match = _KEY.match(line)
        if not match:
            continue
        while stack and stack[-1][0] >= indent:
            stack.pop()
        key, value = match.group(2), (match.group(3) or "").strip()
        stack.append((indent, key))
        if not value or value.startswith("#"):
            continue
        if value[0] in "|>":
            skip_deeper_than = indent
            continue
        found.setdefault(".".join(name for _, name in stack), _scalar(value))
    return found


def chart_image_tags(values_files: list[str]) -> dict[str, list[str]]:
    """Image repository -> the distinct tags the chart's values files set for it."""
    tags: dict[str, list[str]] = {}
    for text in values_files:
        scalars = yaml_scalars(text)
        for path, repository in scalars.items():
            parent, _, leaf = path.rpartition(".")
            if leaf != "repository" or not repository:
                continue
            tag = scalars.get(f"{parent}.tag" if parent else "tag")
            if tag and tag not in tags.setdefault(repository, []):
                tags[repository].append(tag)
    return tags


def locked_chart_version(lock_text: str, name: str = CHART_NAME) -> str:
    match = re.search(rf"^- name: {re.escape(name)}\n(?:  \S.*\n)*?  version: (\S+)", lock_text, re.M)
    if not match:
        raise ValueError(f"Chart.lock has no locked version of the `{name}` chart")
    return match.group(1)


def image_overrides(version_files: dict[str, str], targets: dict) -> dict[str, str]:
    """Image repository -> the tag a preview's version file sets for it. `targets` maps repo -> Target."""
    overrides = {}
    for target in targets.values():
        tag = yaml_scalars(version_files[target.values_file]).get(f"{target.values_key}.tag")
        if tag:
            overrides[target.image] = tag
    return overrides


def env_overrides(version_files: dict[str, str], targets: dict) -> dict[str, str]:
    """Env var -> the value a preview's version file sets for it. `targets` maps repo -> EnvTarget."""
    overrides = {}
    for target in targets.values():
        value = yaml_scalars(version_files[target.values_file]).get(f"{target.values_key}.{target.env}")
        if value:
            overrides[target.env] = value
    return overrides


def env_rows(targets: dict, overrides: dict[str, str], pinned_by: dict[str, str], unset_source: str) -> list[Row]:
    """One row per env-pinned component: the value set for this preview, or what it defaults to when unset."""
    rows = []
    for target in targets.values():
        if target.env in overrides:
            rows.append(Row(target.label, overrides[target.env], pinned_by.get(target.env, "set for this preview")))
        else:
            rows.append(Row(target.label, target.unset_value, unset_source))
    return rows


def component_rows(defaults: dict[str, list[str]], overrides: dict[str, str], pinned_by: dict[str, str], default_source: str) -> list[Row]:
    rows = []
    for label, image in COMPONENTS:
        if image in overrides:
            rows.append(Row(label, overrides[image], pinned_by.get(image, "set for this preview")))
        elif tags := defaults.get(image):
            note = "" if len(tags) == 1 else "; the chart files list more than one tag"
            rows.append(Row(label, " / ".join(tags), default_source + note))
        else:
            rows.append(Row(label, "not found", "the chart values set no tag for this image"))
    return rows


def preview_rows(github, preview: int, targets: dict, env_targets: dict, pins: list) -> list[Row]:
    """The components of a feature preview: its version files and Chart.lock, and the chart those lock to."""
    head = github.pull(DEPLOY_REPO, preview)["head"]["sha"]
    version_files = {
        path: github.file_text(DEPLOY_REPO, path, head)
        for path in sorted({t.values_file for t in {*targets.values(), *env_targets.values()}})
    }
    versions = sorted({
        locked_chart_version(github.file_text(DEPLOY_REPO, f"{posixpath.dirname(path)}/Chart.lock", head))
        for path in version_files
    })
    chart_files = [text for version in versions for text in github.chart_values(OPENHANDS_CLOUD, CHART_TAG.format(version=version))]
    chart = ", ".join(versions)
    rows = component_rows(
        chart_image_tags(chart_files),
        image_overrides(version_files, targets),
        {pin.target.image: f"pinned: {pin.ref}" for pin in pins if pin.target.kind == "image"},
        f"chart default ({CHART_NAME} {chart})",
    )
    return [
        *rows,
        *env_rows(
            env_targets,
            env_overrides(version_files, env_targets),
            {pin.target.env: f"pinned: {pin.ref}" for pin in pins if pin.target.kind == "env"},
            f"chart default: the agent-server loads public skills from main ({CHART_NAME} {chart})",
        ),
        Row("OpenHands chart", chart, "locked in the preview's Chart.lock"),
    ]


def vm_rows(commit: str, values_files: list[str], channel: str, pin_image: str, pin_tag: str, pin_ref: str) -> list[Row]:
    """The components of a fleet VM: the chart files its release was built from, with the PR's image already set."""
    rows = component_rows(
        chart_image_tags(values_files),
        {pin_image: pin_tag},
        {pin_image: f"pinned: {pin_ref}"},
        f"chart default ({OPENHANDS_CLOUD}@{commit[:7]})",
    )
    return [*rows, Row("OpenHands chart", f"{commit[:7]}", f"{OPENHANDS_CLOUD} default branch, released to channel `{channel}`")]


def running_row(app_url: str) -> Row:
    """What the deployed app says it runs, to compare with the configured versions above."""
    try:
        with urllib.request.urlopen(f"{app_url}/server_info", timeout=15) as response:
            info = json.load(response)
        return Row("Running app (reported)", f"app {info['app_version']}, SDK {info['sdk_version']}", "the deployment's /server_info")
    except Exception as exc:
        return Row("Running app (reported)", "unavailable", f"/server_info failed: {exc}")


def plugin_row(repo_dir: Path, repo_url: str, ref: str, manifest: Path) -> Row:
    commit = subprocess.run(["git", "-C", str(repo_dir), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    version = json.loads((repo_dir / manifest).read_text())["version"]
    return Row("Verification plugin", f"{version} @ {commit[:7]}", f"{repo_url.rstrip('/').rsplit('/', 1)[-1]}, ref {ref}")


def render_section(rows: list[Row]) -> str:
    def cell(text: str) -> str:
        return text.replace("|", "\\|")

    lines = [SECTION_MARKER, "### Components under test", "", "| Component | Version | Source |", "|---|---|---|"]
    lines += [f"| {cell(row.component)} | `{cell(row.version)}` | {cell(row.source)} |" for row in rows]
    return "\n".join(lines)


def attach_section(body: str, section: str) -> str:
    """The comment with `section` as its last part. An earlier copy of the section is replaced."""
    return f"{body.split(SECTION_MARKER, 1)[0].rstrip()}\n\n{section}\n"
