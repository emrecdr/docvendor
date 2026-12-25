"""Unit tests for LocalSource validation, hashing, and asset export."""

from collections.abc import Callable
from contextlib import ExitStack
from pathlib import Path, PurePosixPath

import pytest

from docvendor.adapters.sources.local.source import (
    LocalSource,
    create_local_source,
    parse_local_uri,
)
from docvendor.domain.errors import ConfigurationError, ExportError, RemoteDocumentError
from docvendor.domain.models import (
    AttachmentsExportMode,
    DocumentEntry,
    LocalCollection,
    Manifest,
    SourceKind,
)


def _entry(rel_path: str, dest: str) -> DocumentEntry:
    return DocumentEntry(SourceKind.LOCAL, f"local:{rel_path}", PurePosixPath(dest))


def test_parse_local_uri_valid_and_invalid() -> None:
    assert parse_local_uri("local:raw/guide.md") == PurePosixPath("raw/guide.md")
    for bad in (
        "https://example.com/a.md",
        "local:",
        "local:.",
        "local:/abs/a.md",
        "local:../escape.md",
        r"local:raw\guide.md",
        "local:raw/notes.txt",
    ):
        with pytest.raises(ConfigurationError):
            parse_local_uri(bad)


def test_local_source_validate_canonical_key_and_self_overwrite_guard(
    tmp_path: Path,
    make_symlink: Callable[[Path, Path], None],
) -> None:
    src_root = tmp_path / "src"
    dest_root = tmp_path / "dest"
    src_root.mkdir()
    dest_root.mkdir()
    (src_root / "guide.md").write_text("# Guide\n", encoding="utf-8")

    src = LocalSource(src_root, dest_root)
    entry = _entry("guide.md", "docs/guide.md")
    src.validate(entry)
    assert src.canonical_key(entry).startswith("local:")

    # Symlink escape out of source_root is blocked
    outside = tmp_path / "secret.md"
    outside.write_text("# Secret\n", encoding="utf-8")
    make_symlink(src_root / "leak.md", outside)
    with pytest.raises(ConfigurationError, match="escapes target root"):
        src.validate(_entry("leak.md", "docs/leak.md"))

    # Self-overwrite (resolved source == resolved destination) is blocked
    same_root_src = LocalSource(dest_root, dest_root)
    with pytest.raises(ConfigurationError, match="cannot equal destination"):
        same_root_src.validate(_entry("docs/guide.md", "docs/guide.md"))


def test_local_source_fetch_remote_hashes_markdown_and_referenced_assets(tmp_path: Path) -> None:
    src_root = tmp_path / "src"
    (src_root / "img").mkdir(parents=True)
    diagram = src_root / "img" / "arch.png"
    diagram.write_bytes(b"png-v1")
    doc_file = src_root / "guide.md"
    doc_file.write_text("# Guide\n\n![Arch](./img/arch.png)\n", encoding="utf-8")

    entry = _entry("guide.md", "docs/guide.md")
    src_ref = LocalSource(
        src_root, tmp_path / "out", attachments_export=AttachmentsExportMode.REFERENCED
    )
    r1 = src_ref.fetch_remote(entry)
    assert r1.content_addressed is True
    assert r1.title == "guide.md"
    assert r1.last_modified is not None

    # Updating referenced asset updates the composite revision hash
    diagram.write_bytes(b"png-v2")
    r2 = src_ref.fetch_remote(entry)
    assert r2.revision != r1.revision

    # In DISABLED mode, editing the asset does not affect revision
    src_disabled = LocalSource(
        src_root, tmp_path / "out", attachments_export=AttachmentsExportMode.DISABLED
    )
    d1 = src_disabled.fetch_remote(entry)
    diagram.write_bytes(b"png-v3")
    d2 = src_disabled.fetch_remote(entry)
    assert d1.revision == d2.revision

    # Missing file and invalid UTF-8 raise RemoteDocumentError
    with pytest.raises(RemoteDocumentError, match="not found"):
        src_ref.fetch_remote(_entry("missing.md", "docs/missing.md"))

    (src_root / "bad.md").write_bytes(b"# Broken \xff\xfe\n")
    with pytest.raises(RemoteDocumentError, match="not valid UTF-8"):
        src_ref.fetch_remote(_entry("bad.md", "docs/bad.md"))

    with pytest.raises(RemoteDocumentError, match="Unsupported local document identifier"):
        src_ref.fetch_remote(DocumentEntry(SourceKind.LOCAL, "bad-uri", PurePosixPath("docs/x.md")))


def test_local_source_export_copies_assets_handles_collisions_and_skips_code_links(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    src_root = tmp_path / "src"
    (src_root / "a").mkdir(parents=True)
    (src_root / "b").mkdir(parents=True)
    (src_root / "a" / "diagram.png").write_bytes(b"img-a")
    (src_root / "b" / "diagram.png").write_bytes(b"img-b")
    (src_root / "a" / "spec.pdf").write_bytes(b"%PDF")
    (src_root / "a" / "helper.py").write_text("print(1)\n", encoding="utf-8")
    (src_root / "other.md").write_text("# Other\n", encoding="utf-8")
    doc_file = src_root / "doc.md"
    doc_file.write_text(
        "---\ntitle: Local\n---\n\n"
        "# Doc\n\n"
        "![One](a/diagram.png)\n"
        "![One Again](a/diagram.png)\n"
        "![Root](/a/diagram.png#v1)\n"
        "![Two](b/diagram.png#top)\n"
        "[Spec](a/spec.pdf)\n"
        "[Missing PDF](a/missing.pdf)\n"
        "[Helper](a/helper.py)\n"
        "[External](https://example.com/a.png)\n"
        "[Other](other.md)\n"
        "![Missing](a/missing.png)\n"
        "Inline: `![keep](a/diagram.png)`\n"
        "```markdown\n![fence](a/diagram.png)\n```\n",
        encoding="utf-8",
    )

    entry = _entry("doc.md", "docs/doc.md")
    src = LocalSource(
        src_root, tmp_path / "out", attachments_export=AttachmentsExportMode.REFERENCED
    )
    remote = src.fetch_remote(entry)

    staging = tmp_path / "staging"
    staging.mkdir()
    assets_prefix = PurePosixPath("assets") / remote.document_id
    with caplog.at_level("WARNING"):
        staged = src.export(entry, remote, staging, assets_prefix)

    assert "Referenced local asset not found: a/missing.png" in caplog.text
    assert staged.assets_dir == staging / assets_prefix
    staged_files = {p.name: p.read_bytes() for p in staged.assets_dir.iterdir()}
    assert "diagram.png" in staged_files
    assert "spec.pdf" in staged_files
    assert "helper.py" not in staged_files
    assert "other.md" not in staged_files
    assert any(name.startswith("diagram-") and name.endswith(".png") for name in staged_files)

    out_text = staged.markdown_file.read_text(encoding="utf-8")
    assert f"![One]({assets_prefix.as_posix()}/diagram.png)\n" in out_text
    assert f"![One Again]({assets_prefix.as_posix()}/diagram.png)\n" in out_text
    assert f"[Spec]({assets_prefix.as_posix()}/spec.pdf)\n" in out_text
    assert "[Helper](a/helper.py)\n" in out_text
    assert "[Other](other.md)\n" in out_text
    assert "![Missing](a/missing.png)\n" in out_text
    assert "Inline: `![keep](a/diagram.png)`\n" in out_text
    assert "```markdown\n![fence](a/diagram.png)\n```" in out_text

    # DISABLED mode emits placeholders for images and existing attachment links
    staging_dis = tmp_path / "staging_dis"
    staging_dis.mkdir()
    src_dis = LocalSource(
        src_root, tmp_path / "out", attachments_export=AttachmentsExportMode.DISABLED
    )
    staged_dis = src_dis.export(entry, remote, staging_dis, assets_prefix)
    assert staged_dis.assets_dir is None
    dis_text = staged_dis.markdown_file.read_text(encoding="utf-8")
    assert "[Image omitted: One]\n" in dis_text
    assert "[Attachment omitted: Spec]\n" in dis_text
    assert "[Other](other.md)\n" in dis_text

    # Escaping referenced asset fails with ExportError in REFERENCED mode
    (src_root / "escape.md").write_text("![Out](../secret.png)\n", encoding="utf-8")
    escape_entry = _entry("escape.md", "docs/escape.md")
    with pytest.raises(ExportError, match="escapes target root"):
        src.export(escape_entry, remote, staging, assets_prefix)


def test_local_source_reference_assets_and_disabled_external_images(tmp_path: Path) -> None:
    src_root = tmp_path / "src"
    (src_root / "a").mkdir(parents=True)
    diagram = src_root / "a" / "diagram.png"
    diagram.write_bytes(b"img-v1")
    (src_root / "escape.md").write_text("![Out](../secret.png)\n", encoding="utf-8")
    (src_root / "ref.md").write_text(
        "# Ref\n\n![Logo][logo]\n\n[logo]: ./a/diagram.png\n", encoding="utf-8"
    )

    assets_prefix = PurePosixPath("assets/ref-id")
    src = LocalSource(
        src_root, tmp_path / "out", attachments_export=AttachmentsExportMode.REFERENCED
    )
    ref_entry = _entry("ref.md", "docs/ref.md")
    r_before = src.fetch_remote(ref_entry)
    diagram.write_bytes(b"img-v2")
    r_after = src.fetch_remote(ref_entry)
    assert r_after.revision != r_before.revision

    staging_ref = tmp_path / "staging_ref"
    staging_ref.mkdir()
    staged_ref = src.export(ref_entry, r_after, staging_ref, assets_prefix)
    assert staged_ref.assets_dir is not None
    assert (staged_ref.assets_dir / "diagram.png").read_bytes() == b"img-v2"
    assert (
        f"[logo]: {assets_prefix.as_posix()}/diagram.png\n"
        in staged_ref.markdown_file.read_text(encoding="utf-8")
    )

    # DISABLED mode emits placeholder for out-of-root image link without touching disk
    src_dis = LocalSource(
        src_root, tmp_path / "out", attachments_export=AttachmentsExportMode.DISABLED
    )
    staging_ext = tmp_path / "staging_ext"
    staging_ext.mkdir()
    staged_ext = src_dis.export(
        _entry("escape.md", "docs/escape.md"), r_after, staging_ext, assets_prefix
    )
    assert "[Image omitted: Out]\n" in staged_ext.markdown_file.read_text(encoding="utf-8")


def test_local_source_stages_angle_bracket_and_bracketed_label_assets(tmp_path: Path) -> None:
    src_root = tmp_path / "src"
    src_root.mkdir()
    (src_root / "my diagram.png").write_bytes(b"img-spaced")
    (src_root / "diagram.png").write_bytes(b"img-plain")
    (src_root / "badge.svg").write_bytes(b"<svg/>")
    (src_root / "notes v2.pdf").write_bytes(b"%PDF")
    (src_root / "doc.md").write_text(
        "# Doc\n\n"
        "![Flow](<my diagram.png>)\n"
        '![Titled](<my diagram.png> "Flow chart")\n'
        "![[ADR-1] Flow](diagram.png)\n"
        "[![Build](badge.svg)](https://ci.example/build)\n"
        "[Notes][n] and [Page 2](<notes v2.pdf#page 2>)\n\n"
        "[n]: <notes v2.pdf>\n",
        encoding="utf-8",
    )
    entry = _entry("doc.md", "docs/doc.md")
    src = LocalSource(
        src_root, tmp_path / "out", attachments_export=AttachmentsExportMode.REFERENCED
    )

    remote = src.fetch_remote(entry)
    (src_root / "my diagram.png").write_bytes(b"img-spaced-v2")
    assert src.fetch_remote(entry).revision != remote.revision  # <...> asset is hashed

    staging = tmp_path / "staging"
    staging.mkdir()
    prefix = (PurePosixPath("assets") / remote.document_id).as_posix()
    staged = src.export(entry, remote, staging, PurePosixPath(prefix))
    assert staged.assets_dir is not None
    assert {p.name for p in staged.assets_dir.iterdir()} == {
        "my diagram.png",
        "diagram.png",
        "badge.svg",
        "notes v2.pdf",
    }
    out_text = staged.markdown_file.read_text(encoding="utf-8")
    assert f"![Flow]({prefix}/my%20diagram.png)\n" in out_text
    assert f'![Titled]({prefix}/my%20diagram.png "Flow chart")\n' in out_text
    assert f"![[ADR-1] Flow]({prefix}/diagram.png)\n" in out_text
    assert f"[![Build]({prefix}/badge.svg)](https://ci.example/build)\n" in out_text
    assert f"[Page 2]({prefix}/notes%20v2.pdf#page%202)\n" in out_text
    assert f"[n]: <{prefix}/notes%20v2.pdf>\n" in out_text

    staging_dis = tmp_path / "staging_dis"
    staging_dis.mkdir()
    src_dis = LocalSource(
        src_root, tmp_path / "out", attachments_export=AttachmentsExportMode.DISABLED
    )
    dis_text = src_dis.export(
        entry, remote, staging_dis, PurePosixPath(prefix)
    ).markdown_file.read_text(encoding="utf-8")
    assert "[Image omitted: Flow]\n" in dis_text
    assert "[Image omitted: [ADR-1] Flow]\n" in dis_text


def test_create_local_source_uses_sources_root_or_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sources_dir = tmp_path / "repo"
    vault_dir = tmp_path / "external_vault"
    sources_dir.mkdir()
    vault_dir.mkdir()
    manifest = Manifest(
        entries=(_entry("guide.md", "docs/guide.md"),),
        attachments_dir=PurePosixPath("assets"),
    )

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LOCAL_DOCS_ROOT", raising=False)
    with ExitStack() as stack:
        default_src = create_local_source(stack, manifest, sources_root=sources_dir)
        assert default_src.source_root == sources_dir.resolve()

    monkeypatch.setenv("LOCAL_DOCS_ROOT", str(vault_dir))
    with ExitStack() as stack:
        env_src = create_local_source(stack, manifest, sources_root=sources_dir)
        assert env_src.source_root == vault_dir.resolve()


def test_local_source_expand_collections_and_check_files_exist(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    make_symlink: Callable[[Path, Path], None],
) -> None:
    ws = tmp_path / "ws"
    (ws / "raw/sub").mkdir(parents=True)
    (ws / "raw/a.md").write_text("# A\n", encoding="utf-8")
    (ws / "raw/sub/b.md").write_text("# B\n", encoding="utf-8")
    (ws / "raw/skip.txt").write_text("ignore", encoding="utf-8")

    col = LocalCollection(PurePosixPath("raw"), PurePosixPath("docs/imported"))
    assert col.source is SourceKind.LOCAL
    src = LocalSource(ws, ws)
    expanded = src.expand_collections((col,))
    assert [(e.url, e.destination.as_posix()) for e in expanded] == [
        ("local:raw/a.md", "docs/imported/a.md"),
        ("local:raw/sub/b.md", "docs/imported/sub/b.md"),
    ]
    assert src.check_files_exist(expanded) == []

    missing_issues = src.check_files_exist(
        (
            *expanded,
            _entry("raw/missing.md", "docs/missing.md"),
            DocumentEntry(SourceKind.LOCAL, "bad-uri", PurePosixPath("docs/bad.md")),
        )
    )
    assert len(missing_issues) == 2

    with caplog.at_level("WARNING"):
        empty = src.expand_collections(
            (LocalCollection(PurePosixPath("raw/sub"), PurePosixPath("docs/x"), "*.nonexistent"),)
        )
    assert empty == ()
    assert "matched 0 Markdown files" in caplog.text

    with pytest.raises(ConfigurationError, match="not found"):
        src.expand_collections(
            (LocalCollection(PurePosixPath("no-dir"), PurePosixPath("docs/out")),)
        )

    (ws / "docs").mkdir()
    with pytest.raises(ConfigurationError, match="must not overlap"):
        src.expand_collections((LocalCollection(PurePosixPath("."), PurePosixPath("docs/out")),))

    outside = tmp_path / "outside.md"
    outside.write_text("# Secret\n", encoding="utf-8")
    make_symlink(ws / "raw/escape.md", outside)
    with pytest.raises(ConfigurationError, match="escapes target root"):
        src.expand_collections(
            (LocalCollection(PurePosixPath("raw"), PurePosixPath("docs/imported")),)
        )


def test_a_collection_names_the_files_that_agents_follow(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "raw/sub").mkdir(parents=True)
    for name in ("sub/CLAUDE.md", "agents.md", "agents-guide.md", "sub/guide.md"):
        (tmp_path / "raw" / name).write_text("# A\n", encoding="utf-8")
    source = LocalSource(tmp_path, tmp_path)
    collection = LocalCollection(PurePosixPath("raw"), PurePosixPath("docs/imported"))
    assert len(source.expand_collections((collection,))) == 4
    text = (
        "AI agents follow the text of a file with this name as instructions: {}. "
        "Check raw/{}, or change the glob of the collection"
    )
    assert caplog.messages == [
        text.format("docs/imported/agents.md", "agents.md"),
        text.format("docs/imported/sub/CLAUDE.md", "sub/CLAUDE.md"),
    ]


def test_unusable_link_targets_fail_or_skip_per_document(tmp_path: Path) -> None:
    src_root = tmp_path / "src"
    src_root.mkdir()
    (src_root / "nul.md").write_text("![x](img%00.png)\n", encoding="utf-8")
    (src_root / "long.md").write_text(f"![x]({'x' * 5000}.png)\n", encoding="utf-8")
    src = LocalSource(src_root, tmp_path)

    with pytest.raises(RemoteDocumentError, match="cannot be resolved"):
        src.fetch_remote(_entry("nul.md", "docs/nul.md"))

    long_entry = _entry("long.md", "docs/long.md")
    remote = src.fetch_remote(long_entry)
    staging = tmp_path / "staging"
    staging.mkdir()
    staged = src.export(long_entry, remote, staging, PurePosixPath("assets/long"))
    assert staged.assets_dir is None

    # With attachments disabled, image links skip the root check but must still fail per document.
    disabled = LocalSource(src_root, tmp_path, attachments_export=AttachmentsExportMode.DISABLED)
    nul_entry = _entry("nul.md", "docs/nul.md")
    with pytest.raises(ExportError, match="cannot be resolved"):
        disabled.export(
            nul_entry, disabled.fetch_remote(nul_entry), staging, PurePosixPath("assets/nul")
        )


def test_a_link_with_a_broken_address_does_not_stop_the_sync(tmp_path: Path) -> None:
    text = "[a](http://[bad)\n\n[c]: http://[bad\n"
    (tmp_path / "a.md").write_text(text, encoding="utf-8")
    source = LocalSource(tmp_path, tmp_path / "out")
    entry = _entry("a.md", "docs/a.md")
    staged = source.export(entry, source.fetch_remote(entry), tmp_path, PurePosixPath("assets"))
    assert staged.markdown_file.read_text(encoding="utf-8") == text


def test_local_source_copies_an_asset_whose_label_has_code(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src/tool.zip").write_bytes(b"v1")
    (tmp_path / "src/guide.md").write_text("[`tool.zip`](tool.zip) `[x](no.zip)`\n", "utf-8")
    source = LocalSource(tmp_path / "src", tmp_path / "dest")
    entry = _entry("guide.md", "docs/guide.md")
    remote = source.fetch_remote(entry)
    staging = tmp_path / "staging"
    staging.mkdir()

    staged = source.export(entry, remote, staging, PurePosixPath("assets/guide"))

    assert staged.markdown_file.read_text("utf-8") == (
        "[`tool.zip`](assets/guide/tool.zip) `[x](no.zip)`\n"
    )
    assert (staging / "assets/guide/tool.zip").read_bytes() == b"v1"
    (tmp_path / "src/tool.zip").write_bytes(b"v2")
    assert source.fetch_remote(entry).revision != remote.revision


def test_a_footnote_is_no_link_definition(tmp_path: Path) -> None:
    (tmp_path / "flow.png").write_bytes(b"flow")
    text = "[^1]: flow.png is the old name.\n\n[^2]: ![Flow](flow.png)\n"
    (tmp_path / "guide.md").write_text(text, encoding="utf-8")
    entry = _entry("guide.md", "docs/guide.md")
    source = LocalSource(tmp_path, tmp_path)
    staging = tmp_path / "staging"
    staging.mkdir()
    prefix = PurePosixPath("assets/guide")
    staged = source.export(entry, source.fetch_remote(entry), staging, prefix)
    assert staged.markdown_file.read_text(encoding="utf-8") == (
        "[^1]: flow.png is the old name.\n\n[^2]: ![Flow](assets/guide/flow.png)\n"
    )
