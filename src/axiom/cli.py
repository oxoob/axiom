"""Command-line entry point: ``axiom serve`` and ``axiom config``."""

from __future__ import annotations

import argparse
import json
import sys

import uvicorn

from axiom import __version__
from axiom.app import create_app
from axiom.config import load_settings


def _serve(args: argparse.Namespace) -> int:
    settings = load_settings()
    host = args.host or settings.server.host
    port = args.port or settings.server.port
    # The app answers to its bind address (axiom.local_only): pass the override on.
    server = settings.server.model_copy(update={"host": host, "port": port})
    settings = settings.model_copy(update={"server": server})
    if args.reload:
        # Reload mode needs an import string; the factory re-reads the config on each reload.
        uvicorn.run("axiom.app:create_app", factory=True, host=host, port=port, reload=True)
    else:
        uvicorn.run(create_app(settings), host=host, port=port)
    return 0


def _config(args: argparse.Namespace) -> int:
    settings = load_settings()
    if args.path:
        print(settings.config_file)
        return 0
    # Never print the API key: this output ends up in terminals, logs and ssh sessions.
    data = settings.model_dump(mode="json")
    data["llm"]["api_key"] = "(set)" if settings.llm.api_key else None
    print(json.dumps(data, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="axiom", description=__doc__)
    parser.add_argument("--version", action="version", version=f"axiom {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the web server")
    serve.add_argument("--host", help="bind address (default: from config, 127.0.0.1)")
    serve.add_argument("--port", type=int, help="port (default: from config, 8904)")
    serve.add_argument("--reload", action="store_true", help="auto-reload on code changes (dev)")
    serve.set_defaults(func=_serve)

    config = sub.add_parser("config", help="show the effective configuration")
    config.add_argument("--path", action="store_true", help="only print the config file path")
    config.set_defaults(func=_config)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
