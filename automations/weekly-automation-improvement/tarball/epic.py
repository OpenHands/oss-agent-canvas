import re

from backlog import PRIORITIES
from common import redact

EPIC = "<!-- automation-improvement-epic:"
WEEKLY = "<!-- automation-improvement-triage:"
ISSUE_URL = re.compile(r"https://github\.com/([\w.-]+/[\w.-]+)/issues/([1-9][0-9]*)")


def is_index(body):
    return body.lstrip().startswith((EPIC, WEEKLY))


def issue_line(item):
    _, number = ISSUE_URL.fullmatch(item["url"]).groups()
    title = redact(" ".join(item["title"].split()))
    title = re.sub(r"https?://\S+|[\w.-]+/[\w./-]+", "[reference]", title)
    title = re.sub(r"([\\`*_\[\]<>])", r"\\\1", title).replace("@", "&#64;")
    labels = set(item["labels"])
    priorities = [i for i, label in enumerate(PRIORITIES) if label in labels]
    rank = priorities[0] if len(priorities) == 1 else len(PRIORITIES)
    suffix = f" — P{rank}" if rank < len(PRIORITIES) else ""
    return rank, f"- [{item['repository']}#{number}]({item['url']}) {title}{suffix}"
