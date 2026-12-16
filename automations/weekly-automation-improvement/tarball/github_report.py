import json
import os
import re
import subprocess
from urllib.parse import urlencode

from common import PublicationError, redact

START = "<!-- automation-improvement-coverage:start -->"
END = "<!-- automation-improvement-coverage:end -->"
DASHBOARD_START = "<!-- automation-improvement-dashboard:start -->"
DASHBOARD_END = "<!-- automation-improvement-dashboard:end -->"
HEADING = "| Start (UTC) | End (UTC) | Eligible findings | Signal attempts |"
DIVIDER = "| --- | --- | ---: | --- |"
TITLE = "Automation improvement report"
LINK = re.compile(
    r"https://github\.com/(?P<repo>[\w.-]+/[\w.-]+)/(?P<kind>issues|pull)/"
    r"(?P<number>[1-9]\d*)(?:#issuecomment-[1-9]\d*)?"
)


class ReportError(PublicationError):
    pass


class GitHub:
    def __init__(self, token):
        names = (
            "PATH",
            "HOME",
            "GH_CONFIG_DIR",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
            "HTTPS_PROXY",
            "HTTP_PROXY",
            "NO_PROXY",
            "https_proxy",
            "http_proxy",
            "no_proxy",
        )
        self.env = {name: os.environ[name] for name in names if name in os.environ}
        self.env.update(GH_TOKEN=token, GH_HOST="github.com", GH_PROMPT_DISABLED="1")

    def __call__(self, method, path, body=None, *, pages=False):
        args = ["gh", "api", "--method", method, path]
        if pages:
            args += ["--paginate", "--slurp"]
        if body is not None:
            args += ["--input", "-"]
            if isinstance(body, str):
                body = {"body": body}
        try:
            result = subprocess.run(
                args,
                input=json.dumps(body) if body is not None else None,
                env=self.env,
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            data = json.loads(result.stdout)
        except subprocess.CalledProcessError as error:
            detail = redact(error.stderr).strip().splitlines()
            raise ReportError(
                f"GitHub report request failed: {detail[-1][:160] if detail else error.returncode}"
            ) from None
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            raise ReportError(
                f"GitHub report request failed ({type(error).__name__})"
            ) from None
        return [item for page in data for item in page] if pages else data


def matches_marker(items, marker):
    matched = [
        item for item in items if marker in (item.get("body") or "").splitlines()
    ]
    if len(matched) > 1:
        raise ReportError("More than one GitHub report has the same marker")
    return matched[0] if matched else None


def read_after_write(read, change, write):
    before = read()
    for _ in range(2):
        candidate = change(before)
        if candidate == before:
            return
        try:
            write(candidate)
        except ReportError:
            pass
        before = read()
        if before.rstrip() == candidate.rstrip():
            return
    raise ReportError("Could not verify the saved GitHub report")


def create_once(find, create):
    try:
        return create()
    except ReportError:
        result = find()
        if result is None:
            raise ReportError("Could not confirm GitHub report creation") from None
        return result


def marked_block(body, start, end):
    if start not in body and end not in body:
        return None
    if (
        body.count(start) != 1
        or body.count(end) != 1
        or body.index(start) > body.index(end)
    ):
        raise ReportError("Expected one complete managed report block")
    before, _, remaining = body.partition(start)
    block, _, after = remaining.partition(end)
    return before, block, after


def update_coverage(body, snapshot):
    health = snapshot["health"]
    window = health["window"]
    key = tuple(window[name].replace("+00:00", "Z") for name in ("since", "until"))
    statuses = health["statuses"]
    attempts = (
        "Unknown"
        if statuses is None
        else ", ".join(
            f"{count} {status.lower().replace('_', ' ')}"
            for status, count in sorted(statuses.items())
            if count
        )
        or "0"
    )
    rows = {}
    if marked := marked_block(body, START, END):
        before, block, after = marked
        lines = block.strip().splitlines()
        if lines[:2] != [HEADING, DIVIDER]:
            raise ReportError("Unrecognized weekly coverage table")
        for line in lines[2:]:
            cells = tuple(cell.strip() for cell in line.strip("|").split("|"))
            if len(cells) != 4 or cells[:2] in rows:
                raise ReportError("Unexpected or duplicate weekly coverage row")
            rows[cells[:2]] = cells[2:]
    else:
        match = re.search(r"^### Coverage[ \t]*\n", body, re.M)
        if match:
            before, after = (
                body[: match.end()] + "\n",
                "\n\n" + body[match.end() :].lstrip("\n"),
            )
        else:
            before, after = body.rstrip() + "\n\n### Coverage\n\n", "\n"
    rows[key] = (str(snapshot["finding_count"]), attempts)
    rendered = "\n".join(
        [START, "", HEADING, DIVIDER]
        + ["| " + " | ".join((*window, *data)) + " |" for window, data in rows.items()]
        + ["", END]
    )
    return before + rendered + after


def section(body, heading):
    return re.search(
        rf"^{re.escape(heading)}\n(.*?)(?=^#{{1,6}} |\Z)", body, re.M | re.S
    )


def set_section(body, heading, content):
    match = section(body, heading)
    block = f"{heading}\n{content.rstrip()}\n\n"
    if match:
        original = match[1]
        if original.strip() == content.strip():
            return body
        return (body[: match.start()] + block + body[match.end() :]).rstrip() + "\n"
    return (body.rstrip() + "\n\n" + block).rstrip() + "\n"


def append_outcomes(body, heading, outcomes):
    match = section(body, heading)
    old = match[1].strip() if match else ""
    saved = {link[0].casefold() for link in LINK.finditer(old)}
    new = []
    for outcome in outcomes:
        url = outcome["url"]
        if url.casefold() in saved:
            continue
        saved.add(url.casefold())
        new.append(
            f"- [#{LINK.fullmatch(url)['number']}]({url}) — {outcome['summary']}"
        )
    if not new:
        return body
    return set_section(body, heading, "\n".join(filter(None, [old, *new])))


def public_summary(text):
    text = re.sub(r"https?://[^\s)>]+", "[link omitted]", redact(text))
    return " ".join(text.split())[:360]


class WeeklyReport:
    def __init__(self, github, settings):
        self.github = github
        self.repository = settings["repository"]
        self.repos = {repo.casefold() for repo in settings["repositories"]}
        self.issues = f"repos/{self.repository}/issues"
        self.scope = settings["scope"]
        self.week = settings["week"]
        self.maintain = settings["maintain_epic"]
        self.issue_marker = f"<!-- automation-improvement-epic: {self.scope} -->"
        self.week_marker = (
            f"<!-- automation-improvement-week: {self.scope}/{self.week} -->"
        )
        self.visibility = {}

    def find_issue(self):
        query = urlencode(
            {
                "q": f'repo:{self.repository} is:issue in:title "{TITLE}"',
                "per_page": 100,
            }
        )
        search = self.github("GET", "search/issues?" + query)
        if search["incomplete_results"] or search["total_count"] > len(search["items"]):
            raise ReportError("GitHub report search was incomplete")
        return matches_marker(search["items"], self.issue_marker) or matches_marker(
            self.github("GET", self.issues + "?state=all&per_page=100"),
            self.issue_marker,
        )

    def is_private(self, repo):
        if repo not in self.visibility:
            self.visibility[repo] = self.github("GET", f"repos/{repo}")["private"]
        return self.visibility[repo]

    def outcomes(self, result, name):
        for item in result.get(name, []):
            url = item["url"]
            link = LINK.fullmatch(url)
            if not link or link["repo"].casefold() not in self.repos:
                continue
            repo = link["repo"]
            if (
                repo.casefold() != self.repository.casefold()
                and self.is_private(repo)
                and not self.is_private(self.repository)
            ):
                continue
            yield {"url": url, "summary": public_summary(item["summary"])}

    def publish(self, snapshot, result):
        issue = self.find_issue()
        if issue is None:
            if not snapshot["finding_count"]:
                return None
            issue = create_once(
                self.find_issue,
                lambda: self.github(
                    "POST", self.issues, {"title": TITLE, "body": self.issue_marker}
                ),
            )
        path = f"{self.issues}/{issue['number']}"

        def find_comment():
            comments = self.github("GET", path + "/comments?per_page=100", pages=True)
            return matches_marker(comments, self.week_marker)

        filed = list(self.outcomes(result, "filed"))
        evidence = list(self.outcomes(result, "evidence"))

        def render(body):
            updated = update_coverage(body, snapshot)
            updated = append_outcomes(updated, "### Filed", filed)
            updated = append_outcomes(updated, "### Added evidence", evidence)
            if updated != body:
                follow_ups = list(
                    dict.fromkeys(
                        public_summary(note) for note in result.get("follow_ups", [])
                    )
                )
                existing = section(updated, "### Follow-ups")
                old = existing[1].strip() if existing else ""
                notes = [
                    f"- {note}"
                    for note in follow_ups
                    if note and f"- {note}" not in old.splitlines()
                ]
                if notes:
                    updated = set_section(
                        updated,
                        "### Follow-ups",
                        "\n".join(filter(None, [old, *notes])),
                    )
            return updated

        comment = find_comment()
        if comment is None:
            body = render(f"## {self.week}\n\n{self.week_marker}\n\n### Coverage\n")
            comment = create_once(
                find_comment, lambda: self.github("POST", path + "/comments", body)
            )
        comment_path = f"{self.issues}/comments/{comment['id']}"
        read_after_write(
            lambda: self.github("GET", comment_path)["body"],
            render,
            lambda body: self.github("PATCH", comment_path, body),
        )
        url = comment["html_url"]

        read_after_write(
            lambda: self.github("GET", path)["body"],
            lambda body: self.dashboard(body, url, [*filed, *evidence]),
            lambda body: self.github("PATCH", path, body),
        )
        return url

    def dashboard(self, body, url, outcomes):
        before, previous, after = marked_block(
            body, DASHBOARD_START, DASHBOARD_END
        ) or (body.rstrip() + "\n\n", body, "\n")
        dashboard = f"## Latest weekly report\n[{self.week}]({url})"
        if self.maintain:
            open_work = section(previous, "## Open work")
            old_links = (
                [match[0] for match in LINK.finditer(open_work[1])] if open_work else []
            )
            work = self.open_work([*old_links, *(item["url"] for item in outcomes)])
            if open_work or work:
                dashboard += "\n\n## Open work\n" + (
                    "\n".join(work) or "No open topics."
                )
        return f"{before}{DASHBOARD_START}\n\n{dashboard}\n\n{DASHBOARD_END}{after}"

    def open_work(self, urls):
        entries = {}
        for url in urls:
            match = LINK.fullmatch(url)
            if not match or match["repo"].casefold() not in self.repos:
                continue
            repo, kind, number = match["repo"], match["kind"], match["number"]
            key = (repo.casefold(), number)
            if key not in entries:
                issue = self.github("GET", f"repos/{repo}/issues/{number}")
                title = (
                    " ".join(issue["title"].split())
                    .replace("[", "\\[")
                    .replace("]", "\\]")
                )
                entries[key] = (
                    f"- [{title}](https://github.com/{repo}/{kind}/{number})"
                    if issue["state"] == "open"
                    else ""
                )
        return [entry for entry in entries.values() if entry]
