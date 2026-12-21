"""The text behind `uses:`, before and after pinning."""

import re

from workflow_fixer.github_files import InvalidProject, Version, checked_project, is_ref

_COMMENT_FITS = re.compile(r"[ \t]+#|[ \t]*(?:\r?\n|\Z)")


def version_of(uses: str) -> Version:
    """`github/codeql-action/init@v3` -> `github/codeql-action` at `v3`."""
    path, at_sign, ref = uses.rpartition("@")
    if not at_sign:
        raise ValueError("it names no version, so nobody knows which one is meant")
    owner, _, rest = path.partition("/")
    project = f"{owner}/{rest.partition('/')[0]}"
    try:
        known = checked_project(project) == project
    except InvalidProject:
        known = False
    if not known or not is_ref(ref):
        raise ValueError("this isn't a normal owner/name@version")
    return Version(project, ref)


def pinned(uses: str, commit: str) -> str:
    return f"{uses.rpartition('@')[0]}@{commit}"


def version_comment(uses: str) -> str:
    """The old version for people to read. Dependabot and others know this form too."""
    return f" # {uses.rpartition('@')[2]}"


def comment_fits(text: str, position: int) -> bool:
    """Is the rest of the line empty or a comment? Otherwise ours would swallow it."""
    return _COMMENT_FITS.match(text, position) is not None


def has_version_comment(text: str, position: int, uses: str) -> bool:
    version = re.escape(uses.rpartition("@")[2])
    return re.compile(rf"[ \t]+#[ \t]*{version}(?=\s|\Z)").match(text, position) is not None
