"""Starts the exporter `cme` with changes that it has no setting for.

docvendor runs this module as a program of its own, so the changes do not reach docvendor.
"""

import functools
import sys
from importlib.metadata import entry_points
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    import atlassian
    import requests

SYSTEM_CA_OPTION = "--system-ca"


def main() -> None:
    # docvendor imports this module too, for the constant. It must not load the library of cme.
    import atlassian.rest_client  # noqa: PLC0415
    import truststore  # noqa: PLC0415

    if sys.argv[1:2] == [SYSTEM_CA_OPTION]:
        del sys.argv[1]
        truststore.inject_into_ssl()
    # The library of cme limits only the retries after an HTTP answer. Without a connection, or
    # with a certificate that is not trusted, it tries again for ever.
    limited = functools.partial(atlassian.rest_client.Retry, connect=3, read=3, other=2)
    vars(atlassian.rest_client)["Retry"] = limited
    _write_http_errors(atlassian.Confluence)
    (cme,) = entry_points(group="console_scripts", name="cme")
    cme.load()()


def _write_http_errors(client: type[atlassian.Confluence]) -> None:
    """Write each HTTP error on stderr: cme says only that it could not access the page."""
    raise_for_status = client.raise_for_status

    def write_and_raise(self: atlassian.Confluence, response: requests.Response) -> None:
        if not response.ok:
            # Only the path: the rest of the address can have a user name in it.
            path = urlsplit(response.url).path
            sys.stderr.write(f"HTTP {response.status_code} for {path}\n")
        raise_for_status(self, response)

    client.raise_for_status = write_and_raise


if __name__ == "__main__":
    main()
