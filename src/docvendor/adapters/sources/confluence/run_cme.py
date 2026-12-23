"""Starts the exporter `cme` with two changes that it has no setting for.

docvendor runs this module as a program of its own, so the changes do not reach docvendor.
"""

import functools
import sys
from importlib.metadata import entry_points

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
    (cme,) = entry_points(group="console_scripts", name="cme")
    cme.load()()


if __name__ == "__main__":
    main()
