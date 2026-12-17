from .client import GitHubClient
from .offline import OfflineGitHub
from .live import LiveGitHub

__all__ = ["GitHubClient", "OfflineGitHub", "LiveGitHub", "build_github"]


def build_github(settings) -> GitHubClient:
    if settings.github_mode == "live":
        return LiveGitHub(settings)
    return OfflineGitHub(settings.github_root)