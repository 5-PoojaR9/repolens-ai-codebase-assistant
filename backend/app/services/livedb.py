"""Connect a repository to its real database: read the live schema and run read-only queries.

Supported: MySQL/MariaDB (pymysql), PostgreSQL (psycopg) and SQLite files.

Safety, because this touches the user's real data:
  * Only ONE read-only statement per run: SELECT / WITH ... SELECT / SHOW / DESCRIBE / EXPLAIN.
    Anything that writes (INSERT, UPDATE, DELETE, DDL, SELECT ... INTO, FOR UPDATE, a data-
    modifying CTE) is rejected before it reaches the database.
  * The statement then runs inside a READ ONLY transaction (MySQL, PostgreSQL) or with
    `PRAGMA query_only` (SQLite), and is rolled back: a write the parser missed still fails.
  * At most MAX_ROWS rows are returned, with a statement time limit and connect timeout.
  * The password is stored encrypted (Fernet, key in data/db_secret.key) and never returned
    by the API.
  * On a public server (LOCAL_DATABASES_ENABLED=false) SQLite files and hosts on the server's own
    machine or private network are refused. Checked on every connection, not only when saving.
"""
from __future__ import annotations

import base64
import datetime as dt
import decimal
import ipaddress
import json
import logging
import re
import socket
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from app.config import settings
from app.services.repo_store import RepoStore, now_iso

log = logging.getLogger(__name__)

MAX_ROWS = 200
TIMEOUT_S = 15
DIALECTS = {  # ours -> (SQLAlchemy driver, sqlglot dialect, default port)
    "mysql": ("mysql+pymysql", "mysql", 3306),
    "postgres": ("postgresql+psycopg", "postgres", 5432),
    "sqlite": ("sqlite", "sqlite", None),
}
READ_COMMANDS = ("SHOW", "DESCRIBE", "DESC", "EXPLAIN")
WRITE_NODES = (exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Create, exp.Drop, exp.Alter,
               exp.TruncateTable, exp.Into, exp.Lock)


class DbError(Exception):
    pass


@dataclass
class DbConfig:
    dialect: str
    host: str = "localhost"
    port: int | None = None
    database: str = ""
    username: str = ""
    password: str = ""

    def public(self) -> dict:
        d = asdict(self)
        d.pop("password")
        d["has_password"] = bool(self.password)
        return d


# ---------------------------------------------------------------- suggestions from the code
_JDBC = re.compile(r"jdbc:(mysql|mariadb|postgresql|sqlite):(?://([^:/?\s]+)(?::(\d+))?/)?([^?\s;\"']+)")
_URL = re.compile(r"\b(mysql|mariadb|postgres(?:ql)?|sqlite)(?:\+\w+)?://(?:([^:@/\s]+)(?::[^@/\s]*)?@)?([^:/\s]*)(?::(\d+))?/([\w.\-/]+)")
_PROP = re.compile(r"^\s*spring\.datasource\.username\s*[=:]\s*(.+)$", re.M)
_YAML_USER = re.compile(r"^\s+username\s*:\s*(.+)$", re.M)


def _default(value: str) -> str:
    """'${DB_USERNAME:root}' -> 'root' (Spring placeholder with a default)."""
    value = value.strip().strip("\"'")
    m = re.fullmatch(r"\$\{[^:}]+:([^}]*)\}", value)
    return m.group(1) if m else ("" if value.startswith("${") else value)


def suggest_config(store: RepoStore, repo_id: str) -> dict | None:
    """Connection details the project itself uses (Spring datasource, DATABASE_URL, ...),
    to prefill the form. Never includes a password."""
    for rel, full in store.iter_source_files(repo_id):
        name = rel.rsplit("/", 1)[-1].lower()
        if not (name.startswith(("application", "settings", "config", "database", ".env", "docker-compose"))
                or name.endswith((".properties", ".yml", ".yaml", ".env", ".toml", ".ini"))):
            continue
        if "/test" in f"/{rel}".lower():
            continue
        try:
            text = full.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        m = _JDBC.search(text)
        if m:
            kind = {"mariadb": "mysql", "postgresql": "postgres"}.get(m.group(1), m.group(1))
            user = _PROP.search(text) or _YAML_USER.search(text)
            return {"dialect": kind, "host": m.group(2) or "localhost",
                    "port": int(m.group(3)) if m.group(3) else DIALECTS[kind][2],
                    "database": m.group(4), "username": _default(user.group(1)) if user else "",
                    "source": rel}
        m = _URL.search(text)
        if m:
            kind = {"mariadb": "mysql", "postgresql": "postgres"}.get(m.group(1), m.group(1))
            return {"dialect": kind, "host": m.group(3) or "localhost",
                    "port": int(m.group(4)) if m.group(4) else DIALECTS[kind][2],
                    "database": m.group(5), "username": m.group(2) or "", "source": rel}
    return None


# ---------------------------------------------------------------- read-only check
def check_read_only(sql: str, dialect: str) -> str:
    """Return the single statement if it is read-only, else raise DbError."""
    sql = sql.strip().rstrip(";").strip()
    if not sql:
        raise DbError("Type a query first.")
    first = sql.split(None, 1)[0].upper()
    try:
        statements = [s for s in sqlglot.parse(sql, read=DIALECTS[dialect][1]) if s]
    except ParseError as e:
        raise DbError(f"Could not parse the query: {str(e).splitlines()[0][:200]}") from e
    if len(statements) != 1:
        raise DbError("Run one statement at a time.")
    st = statements[0]
    if isinstance(st, exp.Command):
        if first in READ_COMMANDS and not re.search(r"\bANALYZE\b", sql, re.I):
            return sql
        raise DbError(f"Only read-only queries can run here (SELECT, SHOW, DESCRIBE, EXPLAIN), not {first}.")
    if not isinstance(st, (exp.Query, exp.Describe, exp.Show)):
        raise DbError(f"Only read-only queries can run here (SELECT, SHOW, DESCRIBE, EXPLAIN), not {first}.")
    for node_type in WRITE_NODES:
        if st.find(node_type):
            raise DbError("This query would change data (or lock rows), so it is not run. Only read-only queries are allowed.")
    if isinstance(st, exp.Query) and st.args.get("locks"):
        raise DbError("SELECT ... FOR UPDATE/SHARE locks rows, so it is not run.")
    return sql


def _json_value(v):
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, decimal.Decimal):
        return float(v) if v == v.to_integral_value() or abs(v) < 1e15 else str(v)
    if isinstance(v, (dt.date, dt.datetime, dt.time, dt.timedelta)):
        return str(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        b = bytes(v)
        return f"0x{b[:32].hex()}{'…' if len(b) > 32 else ''}"
    if isinstance(v, uuid.UUID):
        return str(v)
    return str(v)


# ---------------------------------------------------------------- manager
def public_address(host: str) -> str:
    """The IPv4 address of a host on the public internet; DbError for this machine or a private
    network. The caller connects to the returned address, not the name, so the name cannot be
    pointed at a private address between this check and the connection (DNS rebinding)."""
    try:
        found = {i[4][0] for i in socket.getaddrinfo(host, None, socket.AF_INET, socket.SOCK_STREAM)}
    except (OSError, UnicodeError) as e:
        raise DbError("Could not connect: the host name was not found.") from e
    if not found or any(not ipaddress.ip_address(a).is_global or ipaddress.ip_address(a).is_multicast
                        for a in found):
        raise DbError("This public server can only connect to databases on the public internet. "
                      "Run RepoLens on your own computer to connect to a local database.")
    return sorted(found)[0]


class LiveDbManager:
    def __init__(self, store: RepoStore, data_dir: Path):
        self.store = store
        self.key_file = data_dir / "db_secret.key"
        self._lock = threading.Lock()
        self._fernet = None

    # --- encryption of the stored password
    def _cipher(self):
        if self._fernet is None:
            from cryptography.fernet import Fernet
            with self._lock:
                if not self.key_file.exists():
                    self.key_file.parent.mkdir(parents=True, exist_ok=True)
                    self.key_file.write_bytes(Fernet.generate_key())
                self._fernet = Fernet(self.key_file.read_bytes().strip())
        return self._fernet

    def _file(self, repo_id: str) -> Path:
        return self.store.repo_dir(repo_id) / "database.json"

    def _schema_file(self, repo_id: str) -> Path:
        return self.store.repo_dir(repo_id) / "database_schema.json"

    def config(self, repo_id: str) -> DbConfig | None:
        path = self._file(repo_id)
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        secret = data.pop("password_enc", "")
        password = self._cipher().decrypt(base64.b64decode(secret)).decode() if secret else ""
        return DbConfig(**data, password=password)

    def save(self, repo_id: str, cfg: DbConfig) -> dict:
        """Test the connection, then store it (password encrypted) and read the live schema."""
        if cfg.dialect not in DIALECTS:
            raise DbError(f"Unsupported database type '{cfg.dialect}'.")
        if not cfg.database.strip():
            raise DbError("Enter the database name (or the SQLite file path).")
        schema = self._read_schema(cfg)
        data = asdict(cfg)
        password = data.pop("password")
        data["password_enc"] = base64.b64encode(self._cipher().encrypt(password.encode())).decode() if password else ""
        self._file(repo_id).write_text(json.dumps(data), encoding="utf-8")
        self._schema_file(repo_id).write_text(json.dumps(schema), encoding="utf-8")
        return schema

    def delete(self, repo_id: str) -> None:
        self._file(repo_id).unlink(missing_ok=True)
        self._schema_file(repo_id).unlink(missing_ok=True)

    # --- connections
    def _engine(self, cfg: DbConfig):
        from sqlalchemy import create_engine
        from sqlalchemy.engine import URL
        from sqlalchemy.pool import NullPool

        driver = DIALECTS[cfg.dialect][0]
        host, pinned = cfg.host or "localhost", {}
        if not settings.local_databases_enabled:
            if cfg.dialect == "sqlite":
                raise DbError("SQLite files can't be opened on this public server. "
                              "Run RepoLens on your own computer to use them.")
            address = public_address(host)
            if cfg.dialect == "postgres":
                pinned = {"hostaddr": address}  # keeps the name too: hosted databases need it for TLS
            else:
                host = address
        if cfg.dialect == "sqlite":
            path = Path(cfg.database).expanduser()
            if not path.is_file():
                raise DbError(f"SQLite file not found: {cfg.database}")
            return create_engine(f"sqlite:///{path.as_posix()}", poolclass=NullPool)
        url = URL.create(driver, username=cfg.username or None, password=cfg.password or None,
                         host=host, port=cfg.port or DIALECTS[cfg.dialect][2],
                         database=cfg.database)
        args = ({"connect_timeout": 5, "read_timeout": TIMEOUT_S + 5} if cfg.dialect == "mysql"
                else {"connect_timeout": 5, **pinned})
        return create_engine(url, poolclass=NullPool, connect_args=args)

    def _connect(self, cfg: DbConfig):
        try:
            return self._engine(cfg).raw_connection()
        except DbError:
            raise
        except Exception as e:  # driver errors: wrong password, unknown database, server down
            raise DbError(f"Could not connect: {_driver_message(e)}") from e

    def _read_schema(self, cfg: DbConfig) -> dict:
        from sqlalchemy import inspect

        started = time.time()
        try:
            insp = inspect(self._engine(cfg))
            tables = []
            for name in sorted(insp.get_table_names()):
                pks = set((insp.get_pk_constraint(name) or {}).get("constrained_columns") or [])
                fks = {}
                for fk in insp.get_foreign_keys(name):
                    for col, ref in zip(fk["constrained_columns"], fk["referred_columns"]):
                        fks[col] = f"{fk['referred_table']}.{ref}"
                cols = [{"name": c["name"], "type": str(c["type"]), "pk": c["name"] in pks,
                         "nullable": bool(c.get("nullable", True)) and c["name"] not in pks,
                         "fk": fks.get(c["name"])} for c in insp.get_columns(name)]
                tables.append({"name": name, "origin": "database", "path": "", "line": 0, "columns": cols})
        except DbError:
            raise
        except Exception as e:
            raise DbError(f"Could not connect: {_driver_message(e)}") from e
        where = cfg.database if cfg.dialect == "sqlite" else f"{cfg.database} on {cfg.host}:{cfg.port or DIALECTS[cfg.dialect][2]}"
        return {"dialect": DIALECTS[cfg.dialect][1], "database": where, "tables": tables,
                "read_at": now_iso(), "duration_s": round(time.time() - started, 2)}

    def schema(self, repo_id: str, force: bool = False) -> dict | None:
        cfg = self.config(repo_id)
        if cfg is None:
            return None
        path = self._schema_file(repo_id)
        if not force and path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        schema = self._read_schema(cfg)
        path.write_text(json.dumps(schema), encoding="utf-8")
        return schema

    def run(self, repo_id: str, sql: str) -> dict:
        cfg = self.config(repo_id)
        if cfg is None:
            raise DbError("No database is connected. Connect one in the Schema tab first.")
        sql = check_read_only(sql, cfg.dialect)
        conn = self._connect(cfg)
        started = time.time()
        try:
            cur = conn.cursor()
            if cfg.dialect == "mysql":
                cur.execute(f"SET SESSION MAX_EXECUTION_TIME = {TIMEOUT_S * 1000}")
                cur.execute("SET SESSION TRANSACTION READ ONLY")
                cur.execute("START TRANSACTION READ ONLY")
            elif cfg.dialect == "postgres":
                # This transaction. (SET SESSION CHARACTERISTICS would only count from the next one.)
                cur.execute("SET TRANSACTION READ ONLY")
                cur.execute(f"SET statement_timeout = {TIMEOUT_S * 1000}")
            else:
                cur.execute("PRAGMA query_only = ON")
                conn.driver_connection.set_progress_handler(
                    lambda: 1 if time.time() - started > TIMEOUT_S else 0, 10_000)
            cur.execute(sql)
            columns = [d[0] for d in cur.description] if cur.description else []
            raw = cur.fetchmany(MAX_ROWS + 1) if columns else []
            rows = [[_json_value(v) for v in r] for r in raw[:MAX_ROWS]]
            return {"sql": sql, "columns": columns, "rows": rows, "row_count": len(rows),
                    "truncated": len(raw) > MAX_ROWS, "duration_ms": round((time.time() - started) * 1000)}
        except DbError:
            raise
        except Exception as e:
            raise DbError(_driver_message(e)) from e
        finally:
            try:
                conn.rollback()
            finally:
                conn.close()


def _driver_message(e: Exception) -> str:
    """Short, readable driver error (no stack, no connection URL with the password)."""
    orig = getattr(e, "orig", None) or e
    args = getattr(orig, "args", ())
    if len(args) >= 2 and isinstance(args[0], int):  # pymysql: (1045, "Access denied for user ...")
        text = f"{args[1]} (MySQL error {args[0]})"
    else:
        text = str(orig).strip().splitlines()[0] if str(orig).strip() else type(orig).__name__
    return re.sub(r"://[^@\s]*@", "://***@", text)[:400]
