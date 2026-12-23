"""Tests for the images of Azure DevOps files, from the manifest to the files on disk."""

import json
import re
from collections.abc import Generator
from pathlib import Path
from urllib.parse import unquote

import httpx
import pytest
import respx

from docvendor.bootstrap import FetchOptions, RunOptions, run_fetch, run_sync
from docvendor.domain.models import SyncStatus

ORG = "https://dev.azure.com/myorg"
REPO_API = f"{ORG}/proj/_apis/git/repositories/repo"
REPO_URL = f"{ORG}/proj/_git/repo?path="
IMAGE_RE = re.compile(r"""attachments/[^)\s'">]+""")


class FakeRepo:
    """The files of a repository, by path and branch. `status` replaces the answer for a path."""

    def __init__(self, router: respx.MockRouter) -> None:
        self.files: dict[str, bytes] = {}
        self.status: dict[str, int] = {}
        self.requested: list[str] = []
        router.get(f"{REPO_API}/items").mock(side_effect=self._item)
        router.get(url__startswith=f"{REPO_API}/blobs/").mock(side_effect=self._blob)

    def _item(self, request: httpx.Request) -> httpx.Response:
        params = request.url.params
        path = params["path"]
        self.requested.append(path)
        name = f"{path}@{params['versionDescriptor.version']}"
        if path in self.status or name not in self.files:
            return httpx.Response(self.status.get(path, 404))
        return httpx.Response(200, json={"objectId": name.encode().hex(), "path": path})

    def _blob(self, request: httpx.Request) -> httpx.Response:
        name = bytes.fromhex(request.url.path.rpartition("/")[2]).decode()
        return httpx.Response(200, content=self.files[name])


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[FakeRepo]:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AZURE_DEVOPS_ORG_URL", ORG)
    monkeypatch.setenv("AZURE_DEVOPS_PAT", "pat")
    with respx.mock(assert_all_called=False) as router:
        yield FakeRepo(router)


def _fetch(repo: FakeRepo, markdown: str) -> str:
    repo.files["/docs/guide.md@main"] = markdown.encode()
    report = run_fetch(FetchOptions(f"{REPO_URL}/docs/guide.md&version=GBmain", Path("out")))
    assert report.result.status is SyncStatus.CREATED, report.result.message
    return Path("out/source.md").read_text(encoding="utf-8")


def _saved(folder: Path, line: str) -> bytes:
    """Return the content of the file that the image in `line` shows."""
    link = IMAGE_RE.search(line)
    assert link is not None, line
    return (folder / unquote(link[0]).partition("#")[0]).read_bytes()


def test_fetch_copies_the_images(repo: FakeRepo) -> None:
    repo.files |= {
        "/docs/img/flow.png@main": b"flow",
        "/shared/flow.png@main": b"shared flow",
        "/.attachments/my plan.svg@main": b"plan",
    }
    lines = [
        '![Flow](img/flow.png "The flow")',
        "![Flow](./img/flow.png =300x200)",
        "![Shared](../shared/flow.png)",
        "![Plan](/.attachments/my%20plan.svg#my%20layer)",
        "| <img alt='x' src='/.attachments/my plan.svg' width=9> |",
        "![By name][flow]",
        "[flow]: <img/flow.png>",
        "[^1]: ![Flow](img/flow.png)",
        '<img\n  width="9"\n  src="img/flow.png">',
    ]
    copy = _fetch(repo, "\n\n".join(lines)).split("\n\n")

    contents = [b"flow", b"flow", b"shared flow", b"plan", b"plan", None, b"flow", b"flow", b"flow"]
    for line, content in zip(copy, contents, strict=True):
        if content is not None:
            assert _saved(Path("out"), line) == content
    assert copy[0].endswith(' "The flow")')
    assert copy[1].endswith(" =300x200)")
    assert copy[3].endswith("#my%20layer)")
    assert copy[4].endswith("' width=9> |")
    assert repo.requested.count("/docs/img/flow.png") == 1
    report = Path("out/conversion-report.md").read_text(encoding="utf-8")
    assert "Image is not saved" not in report


def test_other_targets_are_not_requested(repo: FakeRepo) -> None:
    lines = [
        "[Flow](img/flow.png)",
        "[Spec](spec.pdf)",
        "![Web](https://example.com/a.png)",
        "![No suffix](img/flow)",
        "`![Code](img/a.png)`",
        "```\n![Code](img/a.png)\n```",
    ]
    assert _fetch(repo, "\n\n".join(lines)) == "\n\n".join(lines) + "\n"
    assert repo.requested == ["/docs/guide.md"]
    assert not Path("out/attachments").exists()


@pytest.mark.parametrize(
    "text",
    [
        "[^1]: flow.png is the old name.\n",
        "[Note]: flow.png is old\n",
        "Text:\n\n    ![Flow](flow.png)\n",
    ],
)
def test_text_and_code_with_the_name_of_an_image_stay(repo: FakeRepo, text: str) -> None:
    repo.files["/docs/flow.png@main"] = b"flow"
    assert _fetch(repo, f"# Guide\n\n{text}") == f"# Guide\n\n{text}"
    assert repo.requested == ["/docs/guide.md"]


def test_a_diagram_stays_and_the_image_after_it_is_saved(repo: FakeRepo) -> None:
    repo.files["/docs/flow.png@main"] = b"flow"
    diagram = "graph TD\n  A[\"<img src='flow.png'/>\"] --> B\n"
    copy = _fetch(repo, f"# Guide\n\n::: mermaid\n{diagram}:::\n\n![Flow](flow.png)\n")
    start = f"# Guide\n\n```mermaid\n{diagram}```\n\n"
    assert copy.startswith(start)
    assert _saved(Path("out"), copy.removeprefix(start)) == b"flow"


@pytest.mark.parametrize(
    ("markdown", "title"),
    [
        ("\ufeff# Guide\n\n# Chapter\n", "Guide"),
        ("My Guide\n========\n\n# Chapter\n", "My Guide"),
        # Two halves of one character, as JSON writes it. They cannot be saved as they are.
        ('---\ntitle: "\\ud83d\\ude80 Release"\n---\nText\n', "\U0001f680 Release"),
        ('---\ntitle: "\\ud83d Release"\n---\nText\n', "\ufffd Release"),
        ("Text\n\n    # pip install\n", "guide.md"),
    ],
)
def test_the_title_is_the_one_of_the_document(repo: FakeRepo, markdown: str, title: str) -> None:
    _fetch(repo, markdown)
    provenance = json.loads(Path("out/provenance.json").read_text(encoding="utf-8"))
    assert provenance["title"] == title


def test_a_missing_image_is_reported(repo: FakeRepo, caplog: pytest.LogCaptureFixture) -> None:
    assert _fetch(repo, "![Gone](img/gone.png)\n") == "![Gone](img/gone.png)\n"
    assert "img/gone.png" in caplog.text
    report = Path("out/conversion-report.md").read_text(encoding="utf-8")
    assert report.count("img/gone.png") == 1


@pytest.mark.parametrize("status", [403, 302])
def test_an_image_that_cannot_be_read_fails_the_document(repo: FakeRepo, status: int) -> None:
    """The revision stays the same later, so a copy without its image would stay like that."""
    repo.files["/docs/guide.md@main"] = b"![Flow](img/flow.png)\n"
    repo.status["/docs/img/flow.png"] = status
    report = run_fetch(FetchOptions(f"{REPO_URL}/docs/guide.md&version=GBmain", Path("out")))
    assert report.result.status is SyncStatus.FAILED
    assert "/docs/img/flow.png" in report.result.message
    assert not Path("out/source.md").exists()


def _sync(attachments: str) -> None:
    Path("sources.yaml").write_text(
        f"""
version: 1
defaults:
  attachments_dir: attachments
  attachments_export: {attachments}
documents:
  - source: azure_devops
    url: {REPO_URL}/docs/guide.md&version=GBmain
    destination: docs/new.md
  - source: azure_devops
    url: {REPO_URL}/docs/guide.md&version=GBold
    destination: docs/old.md
""",
        encoding="utf-8",
    )
    report = run_sync(RunOptions(Path("sources.yaml")))
    assert not report.has_failures, report.results


def test_sync_keeps_the_images_of_two_versions_apart(repo: FakeRepo) -> None:
    for branch in ("main", "old"):
        repo.files[f"/docs/guide.md@{branch}"] = b"![Flow](img/flow.png) [Other](other.md)\n"
        repo.files[f"/docs/img/flow.png@{branch}"] = branch.encode()
    _sync("referenced")

    for name, branch in (("new", "main"), ("old", "old")):
        text = Path(f"docs/{name}.md").read_text(encoding="utf-8")
        assert _saved(Path("docs"), text) == branch.encode()
        assert f"[Other]({REPO_URL}/docs/other.md&version=GB{branch})" in text
    # A later run finds no change, also none in the attachments.
    report = run_sync(RunOptions(Path("sources.yaml"), dry_run=True))
    assert report.count(SyncStatus.SKIPPED) == 2


def test_sync_without_attachments_links_to_the_repository(repo: FakeRepo) -> None:
    for branch in ("main", "old"):
        repo.files[f"/docs/guide.md@{branch}"] = b"![Flow](img/flow.png)\n"
    _sync("disabled")
    text = Path("docs/new.md").read_text(encoding="utf-8")
    assert text == f"![Flow]({REPO_URL}/docs/img/flow.png&version=GBmain)\n"
    assert "/docs/img/flow.png" not in repo.requested
