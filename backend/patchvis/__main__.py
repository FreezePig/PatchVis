from __future__ import annotations

import argparse
import os
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description="PatchVis local workspace and read-only resource service")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=8000, type=int)
    parser.add_argument("--data-dir", default=os.getenv("PATCHVIS_DATA_DIR", ".patchvis"))
    roots = parser.add_mutually_exclusive_group()
    roots.add_argument("--config", help="JSON file containing allowed_roots (or set PATCHVIS_CONFIG)")
    roots.add_argument("--allow-root", action="append", default=[], help="Legacy startup directory grant")
    args = parser.parse_args()
    from patchvis.config import Settings
    from patchvis.api.app import create_app
    from patchvis.infrastructure import native_picker
    import uvicorn
    values = {"data_dir": Path(args.data_dir)}
    if args.config:
        values["config_file"] = Path(args.config)
    elif args.allow_root:
        values["allowed_roots"] = tuple(Path(p) for p in args.allow_root)
    try:
        settings = Settings(**values)
    except ValueError as exc:
        parser.error(str(exc))
    if args.host not in {"127.0.0.1", "localhost", "::1"} and not settings.api_token:
        parser.error("Non-loopback deployment requires PATCHVIS_API_TOKEN; terminate HTTPS at a reverse proxy")
    settings.native_picker = (
        args.host in {"127.0.0.1", "localhost", "::1"} and not args.allow_root
        and "PATCHVIS_ALLOWED_ROOTS" not in os.environ and settings.config_file is None
        and not settings.admin_token and not settings.api_token and native_picker.available()
    )
    uvicorn.run(create_app(settings), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
