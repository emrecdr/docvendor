"""Parses Azure DevOps Git repository file URLs into structured references."""

import posixpath
import re
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import Literal, Self
from urllib.parse import SplitResult, quote, unquote, urlsplit

from docvendor.adapters.filesystem import flat_name
from docvendor.adapters.http import effective_port, url_origin
from docvendor.adapters.markdown_utils import relative_link_path
from docvendor.domain.errors import ConfigurationError

type VersionType = Literal["branch", "tag", "commit"]

_VERSION_PREFIXES: dict[str, VersionType] = {
    "GB": "branch",
    "GT": "tag",
    "GC": "commit",
}
_FILE_EXTENSION_RE = re.compile(r"\.[A-Za-z][A-Za-z0-9]*$")  # not the end of "Release-1.0"


def _is_hosted_azure_devops(parts: SplitResult) -> bool:
    host = (parts.hostname or "").lower()
    subdomain = host.removesuffix(".visualstudio.com") if host.endswith(".visualstudio.com") else ""
    is_hosted_name = host == "dev.azure.com" or (bool(subdomain) and "." not in subdomain)
    return parts.scheme.lower() == "https" and is_hosted_name and effective_port(parts) == 443


def normalize_org_url(org_url: str) -> str:
    """Normalize an Azure DevOps organization/collection URL (percent-encoding & trailing slash)."""
    parts = urlsplit(org_url.strip().rstrip("/"))
    base = f"{parts.scheme}://{parts.netloc}"
    segs = [quote(unquote(seg), safe="") for seg in parts.path.split("/") if seg]
    return f"{base}/{'/'.join(segs)}" if segs else base


def _validate_segment(segment: str, url: str) -> str:
    if (
        not segment.strip()
        or segment in {".", ".."}
        or "/" in segment
        or "\\" in segment
        or "\x00" in segment
    ):
        raise ConfigurationError(f"Unsafe path segment {segment!r} in Azure DevOps URL: {url}")
    return segment


def _parse_query(raw_query: str) -> dict[str, str]:
    """Parse RFC 3986 query string using `unquote` so literal '+' characters are preserved."""
    params: dict[str, str] = {}
    if not raw_query:
        return params
    for pair in raw_query.split("&"):
        if not pair:
            continue
        key, _, value = pair.partition("=")
        decoded_key = unquote(key)
        if decoded_key not in params:
            params[decoded_key] = unquote(value)
    return params


def _org_identifier(org_url: str) -> str:
    parts = urlsplit(org_url)
    host = (parts.hostname or "").lower()
    path_segs = [unquote(seg) for seg in parts.path.split("/") if seg]
    if host == "dev.azure.com" and path_segs:
        return "/".join(path_segs)
    if host.endswith(".visualstudio.com"):
        subdomain = host.removesuffix(".visualstudio.com")
        return "/".join([subdomain, *path_segs])
    host_label = f"{host}-{parts.port}" if parts.port is not None else host
    return "/".join([host_label, *path_segs])


@dataclass(frozen=True, slots=True)
class RepoFileRef:
    org_url: str
    project: str
    repository: str
    file_path: str  # starts with "/", e.g. "/docs/guide.md"
    version: str | None = None
    version_type: VersionType | None = None

    @property
    def document_id(self) -> str:
        """The name of the folder with the images. Two versions of a file have different ones."""
        parts = (
            _org_identifier(self.org_url),
            self.project,
            self.repository,
            self.file_path,
            self.version_type or "",
            self.version or "",
        )
        return flat_name(PurePosixPath(self.file_path).stem, "\0".join(parts))

    @property
    def web_url(self) -> str:
        """The address of the file in the browser."""
        url = (
            f"{self.org_url}/{quote(self.project, safe='')}/_git/{quote(self.repository, safe='')}"
            f"?path={quote(self.file_path)}"
        )
        if self.version is None or self.version_type is None:
            return url
        prefix = next(key for key, kind in _VERSION_PREFIXES.items() if kind == self.version_type)
        return f"{url}&version={prefix}{quote(self.version)}"

    def relative(self, target: str) -> Self | None:
        """Return the file of the same repository and version that the relative `target` names."""
        path = relative_link_path(target)
        if path is None or "\\" in path or "\x00" in path:
            return None
        candidate = posixpath.normpath(posixpath.join(posixpath.dirname(self.file_path), path))
        if (
            self.repository.lower().endswith(".wiki")
            and candidate != "/"
            and _FILE_EXTENSION_RE.search(candidate) is None
        ):
            candidate += ".md"  # a link to a page of a wiki leaves out the extension of its file
        return replace(self, file_path=candidate)


def _parse_version(raw_version: str | None) -> tuple[str | None, VersionType | None]:
    if not raw_version:
        return None, None
    prefix = raw_version[:2]
    value = raw_version[2:]
    version_type = _VERSION_PREFIXES.get(prefix)
    if version_type is None or not value:
        raise ConfigurationError(
            f"Unsupported Azure DevOps version '{raw_version}' "
            "(expected GB<branch>, GT<tag>, or GC<commit>)"
        )
    return value, version_type


def _normalize_file_path(raw_path: str, url: str) -> str:
    cleaned = raw_path.strip()
    if not cleaned or "\\" in cleaned or "\x00" in cleaned:
        raise ConfigurationError(f"Azure DevOps URL is missing a valid 'path' parameter: {url}")
    raw_segments = [s for s in cleaned.split("/") if s]
    if not raw_segments or any(not seg.strip() or seg in {".", ".."} for seg in raw_segments):
        raise ConfigurationError(f"Invalid repository file path '{raw_path}' in URL: {url}")
    return f"/{'/'.join(raw_segments)}"


def _parse_custom_org_url(
    parts: SplitResult,
    before: list[str],
    repository: str,
    *,
    allowed_org_url: str,
    url: str,
) -> tuple[str, str]:
    org_parts = urlsplit(allowed_org_url.rstrip("/"))
    if url_origin(parts) != url_origin(org_parts):
        raise ConfigurationError(
            f"{url} does not match configured AZURE_DEVOPS_ORG_URL ({allowed_org_url})"
        )
    org_prefix = [_validate_segment(unquote(seg), url) for seg in org_parts.path.split("/") if seg]
    if len(before) < len(org_prefix) or [s.lower() for s in before[: len(org_prefix)]] != [
        s.lower() for s in org_prefix
    ]:
        raise ConfigurationError(
            f"{url} is not in the configured AZURE_DEVOPS_ORG_URL ({allowed_org_url})"
        )
    rest = before[len(org_prefix) :]
    base = f"{parts.scheme}://{parts.netloc}"
    matched_prefix = [quote(seg, safe="") for seg in before[: len(org_prefix)]]
    org_url = f"{base}/{'/'.join(matched_prefix)}" if matched_prefix else base
    match rest:
        case []:
            return org_url, repository
        case [project]:
            return org_url, project
        case _:
            raise ConfigurationError(f"Unsupported Azure DevOps Git URL: {url}")


def _parse_hosted_org_and_project(
    host: str,
    base: str,
    before: list[str],
    repository: str,
    *,
    url: str,
) -> tuple[str, str]:
    if host == "dev.azure.com":
        match before:
            case [org, project]:
                return f"{base}/{quote(org, safe='')}", project
            case [org]:
                return f"{base}/{quote(org, safe='')}", repository
            case _:
                raise ConfigurationError(f"Unsupported dev.azure.com Git URL: {url}")
    match before:
        case []:
            return base, repository
        case [project]:
            return base, project
        case [collection, project]:
            return f"{base}/{quote(collection, safe='')}", project
        case _:
            raise ConfigurationError(f"Unsupported Azure DevOps Git URL: {url}")


def parse_repo_file_url(url: str, *, allowed_org_url: str | None = None) -> RepoFileRef:
    """Parse dev.azure.com, *.visualstudio.com, or configured AZURE_DEVOPS_ORG_URL `/_git/` URLs."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    is_hosted = _is_hosted_azure_devops(parts)

    segments = [_validate_segment(unquote(seg), url) for seg in parts.path.split("/") if seg]
    if "_git" not in segments:
        raise ConfigurationError(
            f"Unsupported Azure DevOps URL (expected '/_git/<repo>?path=...'): {url}"
        )

    git_idx = segments.index("_git")
    before = segments[:git_idx]
    after = segments[git_idx + 1 :]
    if len(after) != 1:
        raise ConfigurationError(f"Unsupported Azure DevOps Git URL path: {url}")
    repository = after[0]
    base = f"{parts.scheme}://{parts.netloc}"

    if not is_hosted:
        if allowed_org_url is None:
            raise ConfigurationError(
                f"Untrusted Azure DevOps host '{host}' in URL "
                f"(configure AZURE_DEVOPS_ORG_URL to allow custom servers): {url}"
            )
        org_url, project = _parse_custom_org_url(
            parts,
            before,
            repository,
            allowed_org_url=allowed_org_url,
            url=url,
        )
    else:
        org_url, project = _parse_hosted_org_and_project(host, base, before, repository, url=url)

    query = _parse_query(parts.query)
    raw_path = query.get("path", "")
    file_path = _normalize_file_path(raw_path, url)
    raw_version = query.get("version")
    version, version_type = _parse_version(raw_version)

    return RepoFileRef(
        org_url=org_url,
        project=project,
        repository=repository,
        file_path=file_path,
        version=version,
        version_type=version_type,
    )
