"""Stand-in for the real `az` CLI used in tests. Behaviour is selected with FAKE_AZ_MODE."""

import json
import os
import sys
import time


def main() -> int:
    mode = os.environ.get("FAKE_AZ_MODE", "ok")
    if mode == "fail":
        sys.stderr.write("ERROR: Please run 'az login' to setup account.\n")
        return 1
    if mode == "badjson":
        sys.stdout.write(json.dumps({"wrong": 1}))
        return 0
    if mode == "notjson":
        sys.stdout.write("oops")
        return 0
    if mode == "sleep":
        time.sleep(5)
        return 0

    expected_tenant = os.environ.get("FAKE_AZ_EXPECT_TENANT")
    leaked_secrets = any(key.startswith(("CONFLUENCE_", "AZURE_DEVOPS_")) for key in os.environ)
    if leaked_secrets or (
        expected_tenant is not None
        and (
            "--tenant" not in sys.argv
            or sys.argv[sys.argv.index("--tenant") + 1] != expected_tenant
        )
    ):
        sys.stderr.write("missing --tenant argument or leaked secret environment variables\n")
        return 2

    sys.stdout.write(json.dumps({"accessToken": "az-cli-token"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
