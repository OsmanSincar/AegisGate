from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from psycopg import AsyncConnection

from app.storage.config import DEFAULT_MIGRATIONS_DIR
from app.storage.postgres import PostgresPool

MIGRATION_LOCK_KEY = 784_512_002


class MigrationError(RuntimeError):
    """Raised when migration integrity or execution fails."""


@dataclass(frozen=True, slots=True)
class MigrationFile:
    version: str
    checksum: str
    sql: str
    path: Path


@dataclass(frozen=True, slots=True)
class MigrationReport:
    applied: tuple[str, ...]
    skipped: tuple[str, ...]


def discover_migrations(
    migrations_dir: Path = DEFAULT_MIGRATIONS_DIR,
) -> list[MigrationFile]:
    if not migrations_dir.exists() or not migrations_dir.is_dir():
        raise MigrationError("Migrations directory does not exist")
    files = sorted(migrations_dir.glob("*.sql"), key=lambda item: item.name)
    discovered: list[MigrationFile] = []
    for file_path in files:
        raw_text = file_path.read_text(encoding="utf-8")
        normalized_text = raw_text.replace("\r\n", "\n")
        checksum = sha256(normalized_text.encode("utf-8")).hexdigest()
        discovered.append(
            MigrationFile(
                version=file_path.name,
                checksum=checksum,
                sql=normalized_text,
                path=file_path,
            )
        )
    return discovered


async def _ensure_migrations_table(
    conn: AsyncConnection[tuple[object, ...]],
) -> None:
    async with conn.cursor() as cur:
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS schema_migrations (
                version TEXT PRIMARY KEY,
                checksum TEXT NOT NULL,
                applied_at TIMESTAMPTZ NOT NULL DEFAULT (
                    CURRENT_TIMESTAMP AT TIME ZONE 'UTC'
                )
            )
            """
        )


async def apply_migrations_on_connection(
    conn: AsyncConnection[tuple[object, ...]],
    *,
    migrations_dir: Path = DEFAULT_MIGRATIONS_DIR,
) -> MigrationReport:
    migrations = discover_migrations(migrations_dir)
    applied: list[str] = []
    skipped: list[str] = []

    async with conn.transaction():
        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT pg_advisory_xact_lock(%s)",
                (MIGRATION_LOCK_KEY,),
            )
        await _ensure_migrations_table(conn)

        async with conn.cursor() as cur:
            await cur.execute(
                "SELECT version, checksum FROM schema_migrations ORDER BY version"
            )
            existing_rows = await cur.fetchall()
        existing = {str(row[0]): str(row[1]) for row in existing_rows}

        for migration in migrations:
            recorded_checksum = existing.get(migration.version)
            if recorded_checksum is not None:
                if recorded_checksum != migration.checksum:
                    raise MigrationError(
                        f"Checksum mismatch for applied migration {migration.version}"
                    )
                skipped.append(migration.version)
                continue

            async with conn.cursor() as cur:
                await cur.execute(migration.sql)  # type: ignore[arg-type]
                await cur.execute(
                    """
                    INSERT INTO schema_migrations (version, checksum)
                    VALUES (%s, %s)
                    """,
                    (migration.version, migration.checksum),
                )
            applied.append(migration.version)

    return MigrationReport(applied=tuple(applied), skipped=tuple(skipped))


async def apply_migrations(
    postgres: PostgresPool,
    *,
    migrations_dir: Path = DEFAULT_MIGRATIONS_DIR,
) -> MigrationReport:
    async with postgres.pool.connection() as conn:
        return await apply_migrations_on_connection(
            conn,
            migrations_dir=migrations_dir,
        )


async def apply_migrations_dsn(
    database_dsn: str,
    *,
    migrations_dir: Path = DEFAULT_MIGRATIONS_DIR,
    connect_timeout_s: float = 5.0,
) -> MigrationReport:
    conn = await AsyncConnection.connect(
        conninfo=database_dsn,
        connect_timeout=max(1, int(connect_timeout_s)),
    )
    async with conn:
        return await apply_migrations_on_connection(
            conn,
            migrations_dir=migrations_dir,
        )
