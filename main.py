"""Azure Reaper entry point: ``python main.py [--config config/settings.yaml]``."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import dataclasses

from config.loader import ConfigError, load_policies, load_settings, load_suppressions
from engine.orchestrator import Orchestrator, make_client
from storage.lock import LockHeldError
from utils.logging import setup_logging


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Azure Reaper (read-only idle resource detection)")
    ap.add_argument("--config", default="config/settings.yaml")
    ap.add_argument("--policies", default="config/policies.yaml")
    ap.add_argument("--suppressions", default="config/suppressions.yaml")
    ap.add_argument("--probe", metavar="NAMESPACE",
                    help="diagnose one namespace (name or resource id): prints what Azure returns and how it is classified")
    args = ap.parse_args(argv)
    try:
        settings = load_settings(args.config)
        policies = load_policies(args.policies)
        policies = dataclasses.replace(policies, suppressions=load_suppressions(args.suppressions))
    except ConfigError as exc:
        print(exc, file=sys.stderr)
        return 1
    log_dir = settings.log_directory if isinstance(settings.log_directory, Path) else None
    setup_logging(settings.log_level, log_dir)
    if args.probe:
        from engine.probe import format_probe, run_probe
        from storage.file_store import FileStore
        try:
            print(format_probe(run_probe(make_client(settings), settings, args.probe, FileStore(settings.base_directory))))
        except Exception as exc:  # noqa: BLE001 - CLI boundary
            print(f"probe failed: {type(exc).__name__}: {exc}", file=sys.stderr)
            return 1
        return 0
    try:
        scan = Orchestrator(settings, policies).run()
    except LockHeldError as exc:
        print(exc, file=sys.stderr)
        return 3
    print(f"scan {scan.scan_id}: {scan.status}; reports: {', '.join(scan.reports) or 'none'}")
    return {"completed": 0, "partial": 2}.get(scan.status, 1)


if __name__ == "__main__":
    sys.exit(main())
