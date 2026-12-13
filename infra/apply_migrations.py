import argparse
import json
from pathlib import Path

from app.storage.config import DEFAULT_MIGRATIONS_DIR, StorageConfig
from app.storage.migrations import apply_migrations_dsn
from app.storage.runtime import run_async


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Apply versioned AegisGate PostgreSQL SQL migrations."
    )
    parser.add_argument(
        "--dsn",
        default=None,
        help="PostgreSQL connection DSN (defaults to AEGISGATE_DATABASE_DSN or StorageConfig default).",
    )
    parser.add_argument(
        "--migrations-dir",
        type=Path,
        default=DEFAULT_MIGRATIONS_DIR,
        help="Directory containing versioned *.sql migrations.",
    )
    return parser.parse_args(argv)


async def _run(dsn: str, migrations_dir: Path) -> dict[str, list[str]]:
    report = await apply_migrations_dsn(
        dsn,
        migrations_dir=migrations_dir,
    )
    return {
        "applied": list(report.applied),
        "skipped": list(report.skipped),
    }


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = StorageConfig.from_env()
    dsn = config.database_dsn if args.dsn is None else str(args.dsn)
    payload = run_async(_run(dsn, args.migrations_dir))
    print(json.dumps(payload, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
