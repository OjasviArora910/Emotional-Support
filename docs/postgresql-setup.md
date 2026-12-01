# Local PostgreSQL setup

Install PostgreSQL 15 or later using the official installer/package for Windows, macOS, or Linux. Create an application database and a dedicated login role with a strong local password, grant that role access only to `buddy_db`, and set `DATABASE_URL=postgresql+psycopg://buddy_app:YOUR_PASSWORD@localhost:5432/buddy_db` in `backend/.env`. Do not reuse an administrator role.

Install Python dependencies with `python -m pip install -r requirements.txt`. From `backend`, apply the non-vector schema with `alembic upgrade 0005_memory_followups`. If pgvector is installed, use `alembic upgrade head` to include the optional `0004_pgvector` branch. Do not stamp over pending revisions. See [local development](local-development.md) for pgvector setup. Alembic advances its recorded revision only after each migration succeeds. Back up with `pg_dump buddy_db > buddy_db.sql`; restore into an empty database with `psql buddy_db < buddy_db.sql`. There is no SQLite fallback.
