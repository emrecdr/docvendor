"""Stand-in for the real `cme` CLI used in tests. Behaviour is selected with FAKE_CME_MODE."""

import json
import os
import re
import sys
import time
from pathlib import Path


def main() -> int:
    mode = os.environ.get("FAKE_CME_MODE", "ok")
    if mode == "fail":
        sys.stderr.write("boom: page not found\n")
        return 3
    if mode == "sleep":
        time.sleep(5)
        return 0
    if mode == "nofile" or sys.argv[1:] == ["version"]:
        return 0

    output = Path(os.environ["CME_EXPORT__OUTPUT_PATH"])
    match = re.search(r"/pages/(\d+)", sys.argv[-1])
    page_id = match.group(1) if match else "0"
    page_file = output / os.environ["CME_EXPORT__PAGE_PATH"]
    cme_env = {key: value for key, value in os.environ.items() if key.startswith("CME_")}
    (output / "env.json").write_text(json.dumps(cme_env), encoding="utf-8")

    if mode == "disabled_attachments":
        prefix = os.environ["CME_EXPORT__ATTACHMENT_PATH"].rsplit("/", 1)[0]
        page_file.write_text(
            "---\ntitle: Demo\n---\n\n"
            f"![Arch]({prefix}/img.png)\n"
            f"![]({prefix}/blank.png)\n"
            f"[Spec]({prefix}/spec.pdf)\n"
            f"[](./{prefix}/rel.zip)\n"
            f"[External](https://example.com/{prefix}/doc.pdf)\n"
            f"Inline: `![keep]({prefix}/img.png)`\n"
            f"```markdown\n![fence]({prefix}/img.png)\n```\n",
            encoding="utf-8",
        )
        return 0

    if mode == "missing_attachments":
        # Real cme logs a failed download as a warning, skips the file, still links it, and lists
        # every attempted attachment in its lockfile. It exits 0 before version 5.10, then 1.
        # "unselected.png" is linked but never attempted (cme's title heuristics can miss
        # e.g. "R&D.png" on Data Center).
        prefix = os.environ["CME_EXPORT__ATTACHMENT_PATH"].rsplit("/", 1)[0]
        (output / prefix).mkdir(parents=True, exist_ok=True)
        (output / prefix / "arch.png").write_bytes(b"png")
        page_file.write_text(
            "# Demo\n"
            f"![Arch]({prefix}/arch.png)\n"
            f"![Gone]({prefix}/gone.png)\n"
            f"[Spec]({prefix}/spec.pdf)\n"
            f"![R&D]({prefix}/unselected.png)\n",
            encoding="utf-8",
        )
        _write_lockfile(
            output,
            page_id,
            [f"{prefix}/arch.png", f"{prefix}/gone.png", f"{prefix}/spec.pdf", "elsewhere/x.png"],
        )
        return int(os.environ.get("FAKE_CME_EXIT_CODE", "0"))

    attachment = os.environ["CME_EXPORT__ATTACHMENT_PATH"].format(
        attachment_file_id="img", attachment_extension=".png"
    )
    (output / attachment).parent.mkdir(parents=True, exist_ok=True)
    (output / attachment).write_bytes(b"png")
    page_file.write_text(f"# Page {page_id}\n![img]({attachment})\n", encoding="utf-8")
    _write_lockfile(output, page_id, [attachment])
    return int(os.environ.get("FAKE_CME_EXIT_CODE", "0"))


def _write_lockfile(output: Path, page_id: str, attachment_paths: list[str]) -> None:
    """Write the lockfile in the format of cme's ConfluenceLock.model_dump()."""
    attachments = {
        f"att{n}": {"version": 1, "path": path} for n, path in enumerate(attachment_paths)
    }
    page = {"title": "Demo", "export_path": f"{page_id}.md"}
    # Real cme always writes the version. This stand-in does not know the version of the test.
    if version := os.environ.get("FAKE_CME_PAGE_VERSION"):
        page["version"] = json.loads(version)
    lock = {
        "lockfile_version": 2,
        "last_export": "",
        "orgs": {
            "https://company.atlassian.net": {
                "spaces": {"ENG": {"pages": {page_id: {**page, "attachments": attachments}}}}
            }
        },
    }
    lockfile = output / os.environ["CME_EXPORT__LOCKFILE_NAME"]
    lockfile.write_text(json.dumps(lock), encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
