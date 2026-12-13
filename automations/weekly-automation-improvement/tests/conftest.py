import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "tarball"))


import github_io
import pytest


@pytest.fixture(autouse=True)
def avoid_real_github(monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("Tests must inject a GitHub fixture")

    monkeypatch.setattr(github_io, "command", offline)
