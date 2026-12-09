import argparse
import os
import sys

import certifi

if getattr(sys, "frozen", False):
    os.environ["SSL_CERT_FILE"] = certifi.where()


def _parse_web_cli_args() -> None:
    """Extract Web Mode CLI flags before Kivy parses sys.argv on import."""
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--web", action="store_true", default=None)
    parser.add_argument("--web-port", type=int, default=None)
    parser.add_argument("--web-host", type=str, default=None)
    known, remaining = parser.parse_known_args(sys.argv[1:])
    sys.argv = [sys.argv[0], *remaining]
    if known.web is not None or known.web_port is not None or known.web_host is not None:
        from carveracontroller.addons.web import set_cli_overrides

        set_cli_overrides(enabled=known.web, host=known.web_host, port=known.web_port)


_parse_web_cli_args()

from carveracontroller.main import main  # noqa: E402
from carveracontroller.translation import tr  # noqa: F401, E402

if __name__ == "__main__":
    main()
