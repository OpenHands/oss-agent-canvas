import os
import re
from pathlib import Path

from common import native_secret, register_secret
from github_report import GitHub, WeeklyReport

REPOSITORY = r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"


def github_token(config):
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        token = native_secret(config.get("github_token_secret", "GITHUB_TOKEN"))
    if not token.startswith("ghs_"):
        raise ValueError(
            "Supply a GitHub App installation token scoped to publication repositories"
        )
    return token


class GitHubDestination:
    def __init__(self, config):
        repository = config["repository"]
        repos = config.get("repositories", [])
        search = config.get("search_repositories", [])
        if not isinstance(repos, (dict, list)) or not isinstance(search, list):
            raise ValueError("Repositories must list GitHub destinations")
        if any(
            not isinstance(repo, str) or not re.fullmatch(REPOSITORY, repo)
            for repo in [repository, *repos, *search]
        ):
            raise ValueError("Use owner/repository names for GitHub destinations")
        maintain = config.get("maintain_epic", True)
        if type(maintain) is not bool:
            raise ValueError("maintain_epic must be a boolean")
        writable = {}
        for repo in [repository, *repos]:
            writable.setdefault(repo.casefold(), repo)
        readable = {}
        for repo in search:
            if repo.casefold() not in writable:
                readable.setdefault(repo.casefold(), repo)
        self.settings = {
            "repository": repository,
            "repositories": list(writable.values()),
            "search_repositories": list(readable.values()),
            "maintain_epic": maintain,
        }
        self.key = repository.casefold()
        self.config = config
        self.secrets = {}

    @property
    def instructions(self):
        return Path(__file__).with_name("github.md").read_text(encoding="utf-8")

    def prepare(self, preview):
        read_token = os.environ.get("GH_READ_TOKEN")
        if not read_token and self.config.get("github_read_token_secret"):
            read_token = native_secret(self.config["github_read_token_secret"])
        token = read_token if preview else github_token(self.config)
        self.secrets = {
            name: value
            for name, value in {"GH_TOKEN": token, "GH_READ_TOKEN": read_token}.items()
            if value
        }
        for value in self.secrets.values():
            register_secret(value)
        self.settings.update(
            github_token_available=bool(token),
            github_read_token_available=bool(read_token),
        )

    def environment(self, workspace):
        return {
            "GH_CONFIG_DIR": str(workspace / "gh-config"),
            "GH_HOST": "github.com",
            "GH_PROMPT_DISABLED": "1",
            "GH_NO_UPDATE_NOTIFIER": "1",
        }

    def publish(self, settings, snapshot, result):
        github = GitHub(self.secrets["GH_TOKEN"])
        return WeeklyReport(github, settings | self.settings).publish(snapshot, result)
