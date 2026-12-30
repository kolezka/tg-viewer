"""CLI entry: `python -m api <data_dir> --host --port`."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import uvicorn

from api.app import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="Start the tg-viewer web UI")
    parser.add_argument(
        "data_dir",
        nargs="?",
        help="Directory containing decrypted parsed_data (optional with --webui-first)",
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--account", help="Only load this account-{id} directory")
    parser.add_argument(
        "--webui-first",
        action="store_true",
        help="Start even when data_dir is missing or empty; trigger a pipeline run from the UI",
    )
    parser.add_argument(
        "--backup-root",
        help="Where pipeline runs write new backups (default: $TG_VIEWER_BACKUP_ROOT or ./tg_pipeline)",
    )
    parser.add_argument("--inbox", help="DM inbox archive directory (default: env TG_VIEWER_INBOX)")
    args = parser.parse_args()

    if args.data_dir is None and not args.webui_first:
        parser.error("data_dir is required unless --webui-first is given")
    if args.data_dir is not None and not args.webui_first and not Path(args.data_dir).exists():
        print(f"ERROR: Data directory not found: {args.data_dir}", file=sys.stderr)
        sys.exit(1)

    print("\n🚀 Starting Telegram Data Web UI (FastAPI)")
    print(f"📂 Data directory: {args.data_dir or '(none yet, WebUI-first mode)'}")
    if args.account:
        print(f"👤 Account filter: {args.account}")
    print(f"🌐 URL: http://{args.host}:{args.port}")
    print(f"📖 OpenAPI docs: http://{args.host}:{args.port}/docs")
    print("\nPress Ctrl+C to stop\n")

    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print(
            f"WARNING: binding to non-loopback host {args.host!r} — this server has NO "
            "authentication and will expose decrypted Telegram data to anyone on the network.",
            file=sys.stderr,
        )

    app = create_app(
        args.data_dir,
        account=args.account,
        inbox_dir=args.inbox,
        webui_first=args.webui_first,
        backup_root=args.backup_root,
        restore_capture=True,
        restore_account_sync=True,
        # A specific --host is a name clients use; loopback names and
        # $TG_VIEWER_ALLOWED_HOSTS are always added (see resolve_allowed_hosts).
        allowed_hosts=[args.host],
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
