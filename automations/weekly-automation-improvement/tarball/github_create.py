import datetime as dt
import hashlib
import json
import re
import subprocess
from itertools import chain

from common import encode, read_json, replace_json
from github_io import IMPROVEMENT_LABEL, WORK_URL, command, github_pages, label_names

REJECTED = {400, 401, 403, 404, 410, 422, 429}


def http_status(response):
    line = (response or "").partition("\n")[0]
    match = re.fullmatch(r"HTTP/\d+(?:\.\d+)? (\d{3})(?: .*)?", line)
    return int(match[1]) if match else None


def unknown_outcome(record):
    return ValueError(
        f"GitHub create outcome is unknown for {record['endpoint']} "
        f"({record['marker']}, attempted {record['attempted_at']})"
    )


def send_create(journal, record, payload_file, id_field, request):
    try:
        response = request(
            [
                "gh",
                "api",
                "--include",
                "--method",
                "POST",
                record["endpoint"],
                "--input",
                str(payload_file),
            ]
        )
        if http_status(response) != 201:
            raise ValueError("Missing GitHub creation response")
        identifier = json.loads(response.partition("\n\n")[2])[id_field]
        if type(identifier) is not int or identifier < 1:
            raise ValueError("Invalid GitHub creation ID")
        return identifier
    except subprocess.CalledProcessError as error:
        status = http_status(error.stdout)
        if status in REJECTED:
            replace_json(
                journal,
                record | {"status": "rejected", "http_status": status},
                durable=True,
            )
            raise ValueError(
                f"GitHub rejected POST {record['endpoint']} with HTTP {status}"
            ) from error
        raise unknown_outcome(record) from error
    except (
        OSError,
        subprocess.SubprocessError,
        ValueError,
        KeyError,
        TypeError,
    ) as error:
        raise unknown_outcome(record) from error


def ensure_created(
    state_dir,
    repository,
    marker,
    payload_file,
    payload,
    *,
    discussion=None,
    legacy_payloads=(),
    request=command,
):
    issues = f"repos/{repository}/issues"
    if discussion:
        target = WORK_URL.fullmatch(discussion)
        if not target or target[1].casefold() != repository.casefold() or target[4]:
            raise ValueError("Invalid GitHub comment destination")
        endpoint = f"{issues}/{target[3]}/comments"
        resource = f"{issues}/comments"
        html_prefix = discussion + "#issuecomment-"
        id_field = "id"
    else:
        endpoint = resource = issues
        html_prefix = f"https://github.com/{repository}/issues/"
        id_field = "number"

    identity = {"endpoint": endpoint, "marker": marker}
    key = hashlib.sha256(encode([endpoint.casefold(), marker]).encode()).hexdigest()
    journal = state_dir / f"github-create-{key}.json"
    record = None
    if journal.exists():
        record = read_json(journal)
        if (
            not isinstance(record, dict)
            or str(record.get("endpoint", "")).casefold() != endpoint.casefold()
            or record.get("marker") != marker
            or record.get("status")
            not in ("pending", "rejected", "accepted", "verified")
        ):
            raise ValueError("Invalid GitHub create record")
    else:
        for path in chain((payload_file,), legacy_payloads):
            if not path.is_file():
                continue
            previous = read_json(path)
            if previous["body"].splitlines()[:1] == [marker]:
                record = identity | {
                    "status": "pending",
                    "attempted_at": dt.datetime.fromtimestamp(
                        path.stat().st_mtime, dt.UTC
                    ).isoformat(),
                    "required_labels": previous.get("labels", []),
                }
                replace_json(journal, record, durable=True)
                break

    def matches(row):
        lines = (row.get("body") or "").splitlines()
        return (
            marker in (lines[:1] if discussion else lines) and "pull_request" not in row
        )

    if record and record["status"] in ("accepted", "verified"):
        identifier = record["resource_id"]
    else:
        query = "per_page=100"
        if not discussion:
            query += "&state=all"
            if record is None:
                query += f"&labels={IMPROVEMENT_LABEL}"
        found = {
            row[id_field]
            for row in github_pages(f"{endpoint}?{query}", request)
            if matches(row)
        }
        if len(found) > 1:
            raise ValueError(f"Multiple GitHub objects have the marker {marker}")
        if found:
            identifier = found.pop()
        else:
            if record and record["status"] == "pending":
                raise unknown_outcome(record)
            replace_json(payload_file, payload)
            record = identity | {
                "status": "pending",
                "attempted_at": dt.datetime.now(dt.UTC).isoformat(),
                "required_labels": payload.get("labels", []),
            }
            replace_json(journal, record, durable=True)
            identifier = send_create(journal, record, payload_file, id_field, request)
        record = (record or identity) | {
            "status": "accepted",
            "resource_id": identifier,
        }
        replace_json(journal, record, durable=True)

    if type(identifier) is not int or identifier < 1:
        raise ValueError("Invalid GitHub create ID")
    value = json.loads(request(["gh", "api", f"{resource}/{identifier}"]))
    if (
        value[id_field] != identifier
        or value["html_url"].casefold() != (html_prefix + str(identifier)).casefold()
        or not matches(value)
        or (value.get("body") or "").splitlines().count(marker) != 1
    ):
        raise ValueError("GitHub did not confirm the publication identity")
    if record["status"] == "accepted":
        missing = {label.casefold() for label in record.get("required_labels", [])} - {
            label.casefold() for label in label_names(value)
        }
        if missing:
            raise ValueError(
                "GitHub issue is missing publication labels: "
                + ", ".join(sorted(missing))
            )
        replace_json(journal, record | {"status": "verified"}, durable=True)
    return value
