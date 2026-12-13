import base64
import datetime as dt
import functools
import hashlib
import json
import re
import subprocess
from urllib.parse import quote

from backlog import IDENTITY, TOPIC, block, ensure_labels, identity, namespace, publish
from common import page, redact
from discovery_contracts import NeedsAttention, WorkEntry
from epic import EPIC, ISSUE_URL, WEEKLY, is_index, issue_line
from github_io import (
    IMPROVEMENT_LABEL,
    WORK_URL,
    GitHubClient,
    github_pages,
    repository_private,
    safe_work_link,
    work_item,
)
from public_text import public_reason
from repository_scope import permits, resolve
from topic_issue import TopicIssue
from tracked_work import comment


class GitHubWorkDestination:
    def __init__(self, config, state_dir, output, request=None):
        self.config = config
        self.repository = config["repository"]
        self.state_dir = state_dir
        self.output = output
        self.policy = resolve(config)
        self.scope = namespace(config, state_dir)
        self.request = request or GitHubClient(config)
        self.cache = {}
        self.visibility = {}

    @property
    def key(self):
        return "github:" + self.scope

    def _list(self, repository, *, topics=False):
        key = (repository.casefold(), topics)
        if key not in self.cache:
            endpoint = f"repos/{repository}/issues?state=open&per_page=100"
            if topics:
                endpoint += f"&labels={TOPIC}"
            self.cache[key] = [
                self._listing_item(row, repository)
                for row in github_pages(endpoint, self.request)
            ]
        return self.cache[key]

    def _closed_history(self, repository):
        since = dt.datetime.now(dt.UTC) - dt.timedelta(days=90)
        endpoint = (
            f"repos/{repository}/issues?state=closed&per_page=100&labels={IMPROVEMENT_LABEL}"
            f"&since={since.strftime('%Y-%m-%dT%H:%M:%SZ')}"
        )
        return [
            self._listing_item(row, repository)
            for row in github_pages(endpoint, self.request)
        ]

    def _listing_item(self, row, repository):
        item = work_item(row, repository)
        marker = identity(item, self.scope)
        body = item.pop("body")
        return item | {
            "managed": marker,
            "has_identity": bool(IDENTITY.search(body)),
            "finding_keys": _finding_keys(body)
            if IDENTITY.search(body) or IMPROVEMENT_LABEL in item["labels"]
            else [],
            "index": is_index(body),
            "excerpt": re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL).strip()[:360],
        }

    def _visible(self, repository):
        if repository.casefold() == self.repository.casefold():
            return True
        key = repository.casefold()
        if key not in self.visibility:
            self.visibility[key] = not repository_private(repository, self.request)
        return self.visibility[key]

    def discover(self) -> dict[str, WorkEntry]:
        catalog = {}
        isolated = self.config.get("isolated_validation", False)
        for repository in self.policy["repositories"]:
            rows = self._list(repository, topics=isolated)
            if not isolated:
                rows = [*rows, *self._closed_history(repository)]
            for item in rows:
                marker = item["managed"]
                match = WORK_URL.fullmatch(item["url"])
                if (
                    item["locked"]
                    or type(item["id"]) is not int
                    or not match
                    or match[4]
                    or match[1].casefold() != repository.casefold()
                    or item["index"]
                    or (isolated and not marker)
                ):
                    continue
                target = {key: item[key] for key in ("id", "url", "repository", "kind")}
                target["topic_id"] = marker
                can_comment = item["state"] == "OPEN" and (
                    not item["has_identity"] or bool(marker)
                )
                catalog[item["url"].casefold()] = {
                    "target": target,
                    "finding_keys": item["finding_keys"],
                    "card": redact(
                        {
                            "url": item["url"],
                            "title": item["title"][:200],
                            "state": item["state"],
                            "closed_at": item["closedAt"],
                            "labels": item["labels"][:12],
                            "kind": item["kind"],
                            "can_comment": can_comment,
                            "managed_topic": marker,
                            "excerpt": item["excerpt"],
                        }
                    ),
                }
        return catalog

    def _current(self, target, *, reading_only=False):
        url = target["url"]
        match = WORK_URL.fullmatch(url)
        if (
            not match
            or match[4]
            or match[1].casefold() != target["repository"].casefold()
            or not permits(self.policy, match[1])
        ):
            raise NeedsAttention(
                "Recurrence target is outside the configured repositories"
            )
        try:
            row = self.request(["gh", "api", f"repos/{match[1]}/issues/{match[3]}"])
        except subprocess.CalledProcessError as error:
            if _missing(error):
                raise NeedsAttention("Recurrence target is unavailable") from error
            raise
        item = work_item(json.loads(row), match[1])
        marker = identity(item, self.scope)
        if (
            url.casefold() != item["url"].casefold()
            or target["id"] != item["id"]
            or target["kind"] != item["kind"]
            or (not reading_only and item["state"] != "OPEN")
            or item["locked"]
            or is_index(item["body"])
            or target["topic_id"] != marker
            or (not reading_only and IDENTITY.search(item["body"]) and not marker)
        ):
            raise NeedsAttention(
                "Recurrence target changed, closed or locked since discovery"
            )
        return item

    def detail(self, target, offset):
        return page(self._current(target, reading_only=True)["body"], offset)

    @functools.cached_property
    def guide(self):
        endpoint = f"repos/{self.repository}/contents"
        paths = []
        for folder in (".github", ".github/ISSUE_TEMPLATE"):
            try:
                contents = json.loads(
                    self.request(["gh", "api", f"{endpoint}/{folder}"])
                )
            except subprocess.CalledProcessError as error:
                if _missing(error):
                    continue
                raise
            paths.extend(
                item["path"]
                for item in contents
                if item["type"] == "file"
                and (
                    folder.endswith("ISSUE_TEMPLATE")
                    or item["path"]
                    .casefold()
                    .endswith(("/issue_template.md", "/contributing.md"))
                )
            )
        documents = []
        for path in sorted(set(paths))[:8]:
            if not re.fullmatch(r"[a-zA-Z0-9_./-]+", path) or ".." in path.split("/"):
                continue
            document = json.loads(
                self.request(["gh", "api", f"{endpoint}/{quote(path, safe='/')}"])
            )
            if (
                document.get("encoding") == "base64"
                and document.get("size", 0) <= 30_000
            ):
                text = base64.b64decode(document["content"]).decode(errors="replace")[
                    :6000
                ]
                documents.append(f"{path}\n{text}")
        return "\n\n".join(documents) or "No issue guidance was found."

    def guidance(self, offset):
        return page(self.guide, offset)

    @functools.cached_property
    def labels(self):
        return ensure_labels(self.repository, request=self.request)

    def effects(self, decision):
        if decision["kind"] == "topic":
            return ["topic"]
        return [
            effect
            for i, target in enumerate(decision["targets"])
            for effect in (
                [f"comment:{i}", f"evidence:{i}"]
                if target["topic_id"]
                else [f"comment:{i}"]
            )
        ]

    def publish(self, effect, decision, context):
        output = self.state_dir / "publication" / decision["id"]
        if effect == "topic":
            return {
                "url": publish(
                    self.config,
                    context,
                    decision,
                    None,
                    output,
                    self.labels,
                    request=self.request,
                )
            }
        action, _, index = effect.partition(":")
        target = decision["targets"][int(index)]
        item = self._current(target)
        if action == "comment":
            return comment(
                decision, target, context, self.repository, output, self.request
            )
        return {
            "url": publish(
                self.config, context, decision, item, output, {}, request=self.request
            )
        }

    def summarize(self, batch, decisions, checkpoint):
        reference = batch["context"]["preparation"]
        marker = f"{WEEKLY} {batch['week']}/{batch['id']} -->"
        body = (
            f"{marker}\n\n## Findings\n\nReviewed {batch['finding_count']} findings."
            "\n\n## Prioritized topics\n\n"
            + block("triage-plan", "Publication in progress.")
            + "\n\n"
            + block("triage-epic", "")
            + f"\n\n## Evidence\n\nPrivate preparation reference: `{reference}`."
        )
        output = self.output / "summary" / batch["id"]
        if batch.get("summary"):
            issue = TopicIssue(
                self.repository, output, batch["summary"], request=self.request
            )
        else:
            issue = TopicIssue.ensure_brief(
                self.repository,
                output,
                body,
                f"Automation improvement triage: {batch['week']}",
                state_dir=self.state_dir,
                request=self.request,
            )
        receipt = {
            "url": issue.value.get("html_url") or issue.value["url"],
            "number": issue.value["number"],
            "marker": marker,
        }
        checkpoint(receipt)
        lines = []
        for decision in decisions:
            topic = decision["topic"]
            title = topic["title"].replace("@", "&#64;")
            title = re.sub(r"([*_\[\]])", r"\\\1", title)
            links = []
            for effect, result in decision.get("receipts", {}).items():
                url = result["url"]
                if safe_work_link(
                    self.repository, url, self.visibility_for_links, self.request
                ):
                    links.append(
                        f"[{'Recurrence' if effect.startswith('comment:') else 'Issue'}]({url})"
                    )
            detail = " · ".join([decision["status"].replace("_", " "), *links])
            lines.append(
                f"- **P{topic['priority']}** {title} — {detail}. {public_reason(topic['reason'])}"
            )
        issue.update_block("triage-plan", "\n".join(lines), expected=marker)
        return receipt

    @functools.cached_property
    def visibility_for_links(self):
        return {}

    def refresh_index(self, recent, latest):
        items = {}
        recent_urls = {}
        for receipt in recent:
            url = receipt.get("target", receipt["url"])
            match = ISSUE_URL.fullmatch(url)
            if match and permits(self.policy, match[1]) and self._visible(match[1]):
                recent_urls[url.casefold()] = (url, match[1], match[2])
        for _, repo, number in recent_urls.values():
            try:
                item = self._listing_item(
                    json.loads(
                        self.request(["gh", "api", f"repos/{repo}/issues/{number}"])
                    ),
                    repo,
                )
            except subprocess.CalledProcessError as error:
                if _missing(error):
                    continue
                raise
            items[item["url"].casefold()] = item
        directly_checked = set(recent_urls)
        for repo in self.policy["repositories"]:
            if not self._visible(repo):
                continue
            rows = self.cache.get((repo.casefold(), False))
            if rows is None:
                rows = self._list(repo, topics=True)
            for item in rows:
                url = item["url"].casefold()
                if (
                    url not in directly_checked
                    and item["managed"]
                    and TOPIC in item["labels"]
                ):
                    items[url] = item
        rows = [
            item
            for url, item in items.items()
            if item["kind"] == "issue"
            and item["state"] == "OPEN"
            and ISSUE_URL.fullmatch(item["url"])
            and not item["index"]
            and (not item["has_identity"] or item["managed"])
            and (url in recent_urls or TOPIC in item["labels"])
        ]
        lines = "\n".join(line for _, line in sorted(map(issue_line, rows)))
        summary = f"[Latest triage summary]({latest['url']})" if latest else ""
        blocks = {
            "epic-latest": summary,
            "epic-issues": lines or "There are no open improvement issues.",
        }
        body = (
            f"{EPIC} {self.scope} -->\n\nReview open automation improvement work here.\n\n"
            + block("epic-latest", blocks["epic-latest"])
            + "\n\n## Open issues\n\n"
            + block("epic-issues", blocks["epic-issues"])
        )
        title = "Automation improvement epic" + (
            " (validation)" if self.config.get("isolated_validation") else ""
        )
        output = self.output / "epic"
        issue = TopicIssue.ensure_brief(
            self.repository,
            output,
            body,
            title,
            state_dir=self.state_dir,
            request=self.request,
        )
        if issue.value["state"] != "open":
            raise NeedsAttention("The persistent discovery epic is closed")
        issue.update_blocks(blocks, expected=f"{EPIC} {self.scope} -->")
        url = issue.value["html_url"]
        if latest:
            weekly = TopicIssue(
                self.repository, output / "summary", latest, request=self.request
            )
            weekly.update_block(
                "triage-epic",
                f"[Open improvement issues]({url})",
                expected=latest.get("marker"),
            )
        return {"status": "refreshed", "url": url, "open_issues": len(rows)}


def _finding_keys(body):
    hashes = re.findall(
        r"(?m)^<!-- automation-improvement-finding: ([a-f0-9]{64}) -->$", body
    )
    previous = re.findall(
        r"(?m)^<!-- automation-improvement-event: ([0-9a-f-]{36}) -->$", body
    )
    if body.startswith("<!-- automation-improvement-topic:"):
        previous.extend(re.findall(r"(?m)^- Signal event `([a-f0-9-]{36})` ", body))
    return sorted(
        set(hashes)
        | {hashlib.sha256(identifier.encode()).hexdigest() for identifier in previous}
    )


def _missing(error):
    return any(
        "(HTTP " + str(status) + ")" in str(error.stderr or "") for status in (404, 410)
    )
