"""
db_adapter.py
─────────────
Universal database adapter.
Supports: MySQL, PostgreSQL, SQLite, no-live-DB (schema-only mode).

The schema returned by get_schema() is now a rich dict:
  {
    "table_name": [
      {"name": "id",    "type": "INT",         "nullable": False, "key": "PRI"},
      {"name": "email", "type": "VARCHAR(255)", "nullable": False, "key": "UNI"},
      ...
    ]
  }

query() returns JSON-serialised rows as before.
"""

import json
import re
from typing import Optional


class DBAdapter:

    def __init__(self, db_config: dict, offline_schema: Optional[dict] = None):
        """
        db_config keys (all optional):
          type       : "mysql" | "postgresql" | "sqlite" | ""
          host       : str
          port       : int
          name       : str   (database name)
          user       : str
          password   : str
          path       : str   (for sqlite file path)

        offline_schema: pre-parsed schema from a dump file.
                        Used when no live DB connection is configured.
        """
        self.cfg            = db_config or {}
        self.offline_schema = offline_schema or {}
        self.db_type        = (self.cfg.get("type") or "mysql").lower()
        self._conn          = None
        self._connected     = False

        self._try_connect()

    # ─────────────────────────────────────────
    # CONNECTION
    # ─────────────────────────────────────────
    def _try_connect(self):
        if not self.cfg.get("host") and not self.cfg.get("path"):
            return   # no credentials → offline / schema-only mode

        try:
            if self.db_type == "sqlite":
                self._connect_sqlite()
            elif self.db_type == "postgresql":
                self._connect_postgres()
            else:
                self._connect_mysql()
            self._connected = True
        except Exception as e:
            print(f"[DBAdapter] Could not connect ({self.db_type}): {e}")
            print("[DBAdapter] Running in offline/schema-only mode.")

    def _connect_mysql(self):
        import mysql.connector
        self._conn = mysql.connector.connect(
            host               = self.cfg.get("host", "localhost"),
            port               = int(self.cfg.get("port", 3306)),
            database           = self.cfg.get("name", ""),
            user               = self.cfg.get("user", "root"),
            password           = self.cfg.get("password", ""),
            connection_timeout = 8
        )
        self._cursor_factory = lambda: self._conn.cursor(dictionary=True)

    def _connect_postgres(self):
        import psycopg2
        import psycopg2.extras
        self._conn = psycopg2.connect(
            host            = self.cfg.get("host", "localhost"),
            port            = int(self.cfg.get("port", 5432)),
            dbname          = self.cfg.get("name", ""),
            user            = self.cfg.get("user", "postgres"),
            password        = self.cfg.get("password", ""),
            connect_timeout = 8
        )
        self._conn.autocommit = True
        self._cursor_factory  = lambda: self._conn.cursor(
            cursor_factory=psycopg2.extras.RealDictCursor
        )

    def _connect_sqlite(self):
        import sqlite3
        path = self.cfg.get("path") or self.cfg.get("name", "db.sqlite3")
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._cursor_factory   = lambda: self._conn.cursor()

    def close(self):
        if self._conn:
            try:
                self._conn.close()
            except Exception:
                pass

    # ─────────────────────────────────────────
    # GET SCHEMA  (rich format)
    # ─────────────────────────────────────────
    def get_schema(self) -> dict:
        """
        Returns:
          {
            "table": [
              {"name": "col", "type": "INT", "nullable": False, "key": "PRI"},
              ...
            ]
          }
        Falls back to offline_schema when not connected.
        """
        if self._connected:
            try:
                return self._live_schema()
            except Exception as e:
                print(f"[DBAdapter] Schema fetch failed: {e}. Using offline schema.")

        return self.offline_schema or {}

    def _live_schema(self) -> dict:
        schema = {}
        cur    = self._cursor_factory()

        if self.db_type == "sqlite":
            cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
            tables = [row[0] for row in cur.fetchall()]
            for t in tables:
                cur.execute(f"PRAGMA table_info(`{t}`)")
                schema[t] = [
                    {
                        "name":     row[1],
                        "type":     row[2],
                        "nullable": not row[3],
                        "key":      "PRI" if row[5] else ""
                    }
                    for row in cur.fetchall()
                ]

        elif self.db_type == "postgresql":
            cur.execute("""
                SELECT table_name FROM information_schema.tables
                WHERE table_schema='public' AND table_type='BASE TABLE'
            """)
            tables = [row["table_name"] for row in cur.fetchall()]
            for t in tables:
                cur.execute("""
                    SELECT column_name, data_type, is_nullable,
                           CASE WHEN column_name IN (
                               SELECT kcu.column_name
                               FROM information_schema.table_constraints tc
                               JOIN information_schema.key_column_usage kcu
                                 ON tc.constraint_name = kcu.constraint_name
                               WHERE tc.table_name = %s
                                 AND tc.constraint_type = 'PRIMARY KEY'
                           ) THEN 'PRI' ELSE '' END AS key
                    FROM information_schema.columns
                    WHERE table_name = %s ORDER BY ordinal_position
                """, (t, t))
                schema[t] = [
                    {
                        "name":     row["column_name"],
                        "type":     row["data_type"].upper(),
                        "nullable": row["is_nullable"] == "YES",
                        "key":      row["key"]
                    }
                    for row in cur.fetchall()
                ]

        else:   # mysql
            cur.execute("SHOW TABLES")
            tables_raw = cur.fetchall()
            tables     = [list(row.values())[0] for row in tables_raw]
            for t in tables:
                cur.execute(f"DESCRIBE `{t}`")
                schema[t] = [
                    {
                        "name":     row["Field"],
                        "type":     row["Type"].upper(),
                        "nullable": row["Null"] == "YES",
                        "key":      row["Key"]   # PRI / UNI / MUL / ""
                    }
                    for row in cur.fetchall()
                ]

        cur.close()
        return schema

    # ─────────────────────────────────────────
    # QUERY
    # ─────────────────────────────────────────
    def query(self, sql: str, params: tuple = ()) -> str:
        """
        Runs a read-only SELECT query.
        Returns JSON string of rows, or an error string.
        """
        sql_clean = sql.strip()

        # safety: only SELECT
        if not re.match(r"^\s*SELECT\b", sql_clean, re.IGNORECASE):
            return json.dumps({"error": "Only SELECT queries are permitted."})

        if not self._connected:
            return json.dumps({
                "error": (
                    "No live database connection. "
                    "Agent is operating in schema-only mode. "
                    "Schema is available via get_schema."
                )
            })

        try:
            cur = self._cursor_factory()
            cur.execute(sql_clean, params)
            rows_raw = cur.fetchall()
            cur.close()

            # normalise rows to plain dicts / lists
            rows = []
            for row in rows_raw:
                if hasattr(row, "_asdict"):
                    rows.append(dict(row))
                elif hasattr(row, "keys"):
                    rows.append(dict(row))
                else:
                    rows.append(list(row))

            return json.dumps(rows, indent=2, default=str)

        except Exception as e:
            return json.dumps({"error": str(e)})
