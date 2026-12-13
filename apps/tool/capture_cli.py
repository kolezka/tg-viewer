"""Argument handling shared by the daemon and launchd installer."""
import argparse
import sys
from pathlib import Path
from typing import NoReturn


class CaptureArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # argparse diagnostics can include raw argv, including rejected credentials.
        self.refuse("invalid arguments; see --help for usage")

    def refuse(self, message: str) -> NoReturn:
        self.print_usage(file=sys.stderr)
        self.exit(2, f"{self.prog}: error: {message}\n")


class RefuseInlinePassword(argparse.Action):
    """With nargs='?', refuse even if the value starts with a dash."""

    def __call__(self, parser, namespace, values, option_string=None):
        parser.refuse("--password is not accepted: arguments are visible in the process list; use --password-file PATH")


def resolve_cli_path(parser: CaptureArgumentParser, option: str, value: str, *, expand_user: bool = False) -> Path:
    try:
        path = Path(value)
        return (path.expanduser() if expand_user else path).resolve()
    except (OSError, RuntimeError, ValueError):
        parser.refuse(f"{option} path could not be resolved")
