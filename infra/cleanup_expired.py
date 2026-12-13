import argparse
import json

from psycopg import AsyncConnection

from app.storage.cleanup import cleanup_expired_semantic_entries_on_connection
from app.storage.config import StorageConfig
from app.storage.runtime import run_async


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Bounded cleanup of expired semantic cache entries."
    )
    parser.add_argument(
        "--dsn",
        default=None,
        help="PostgreSQL connection DSN (defaults to AEGISGATE_DATABASE_DSN or StorageConfig default).",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=500,
        help="Maximum rows deleted per batch (1..10000).",
    )
    parser.add_argument(
        "--max-batches",
        type=int,
        default=1,
        help="Maximum bounded batches to execute in a single invocation.",
    )
    return parser.parse_args(argv)


async def _run(dsn: str, batch_size: int, max_batches: int) -> dict[str, int]:
    if max_batches <= 0 or max_batches > 100:
        raise ValueError("max_batches must be between 1 and 100")
    total_deleted = 0
    batches_executed = 0
    conn = await AsyncConnection.connect(conninfo=dsn, connect_timeout=5)
    async with conn:
        for _ in range(max_batches):
            deleted = await cleanup_expired_semantic_entries_on_connection(
                conn,
                batch_size=batch_size,
            )
            batches_executed += 1
            total_deleted += deleted
            if deleted < batch_size:
                break
    return {
        "batches_executed": batches_executed,
        "deleted_rows": total_deleted,
    }


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = StorageConfig.from_env()
    dsn = config.database_dsn if args.dsn is None else str(args.dsn)
    payload = run_async(_run(dsn, args.batch_size, args.max_batches))
    print(json.dumps(payload, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
