import logging
from pathlib import Path
import psycopg
from langgraph.checkpoint.postgres import PostgresSaver
from src.config import get_db_settings
from src.core.exceptions import DatabaseConnectionError

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)
settings = get_db_settings()

SCHEMA_FILE = Path(__file__).parent / "schema.sql"


def bootstrap_database() -> None:
    """
    One-time idempotent setup script using NEON_DIRECT_URL.
    1. Executes schema.sql (document_jobs, verified_invoices, indexes & triggers).
    2. Initializes LangGraph PostgresSaver checkpoint tables for HITL pause/resume.
    """
    if not SCHEMA_FILE.exists():
        logger.critical("SQL schema file missing at: %s", SCHEMA_FILE)
        raise FileNotFoundError(f"SQL schema file not found at: {SCHEMA_FILE}")

    schema_sql = SCHEMA_FILE.read_text(encoding="utf-8")
    direct_url = settings.neon_direct_url.get_secret_value()

    logger.info("Connecting to Neon.tech via Direct URL for database bootstrap...")

    try:
        with psycopg.connect(direct_url, autocommit=True, connect_timeout=30) as conn:
            # Step 1: Execute DDL Schema (Tables, Constraints, Indexes, Triggers)
            with conn.cursor() as cur:
                cur.execute(schema_sql)
            logger.info("1/2: Business tables, indexes & triggers created from schema.sql.")

            # Step 2: Initialize LangGraph HITL Checkpointer Tables
            checkpointer = PostgresSaver(conn)
            checkpointer.setup()
            logger.info("2/2: LangGraph HITL checkpoint tables created.")

        logger.info("Database bootstrap completed successfully!")

    except psycopg.Error as exc:
        logger.critical("Database bootstrap failed [SQLSTATE %s]: %s", exc.sqlstate, str(exc))
        raise DatabaseConnectionError(
            message="Failed to initialize database schema on Neon.",
            original_error=exc,
        ) from exc


if __name__ == "__main__":
    bootstrap_database()
