"""Discover a repository's database schema and validate SQL against it.

Schema sources, most authoritative first:
  * CREATE TABLE statements: *.sql files, migrations and SQL embedded in any source file
  * SQLAlchemy models (declarative classes with __tablename__, and Table(...) objects)
  * Alembic migrations (op.create_table)
  * Django models (models.Model subclasses)
  * Inferred: tables/columns referenced by SQL queries in the code (weakest; types unknown)

Validation of generated SQL (nothing from the repository is executed):
  1. parse with sqlglot in the detected dialect, reject non-statements
  2. resolve every table and column against the schema, with "did you mean" suggestions
  3. dry-run: transpile to SQLite and execute against an EMPTY in-memory database built from
     the schema, which catches what the lenient parser forgives
"""
from __future__ import annotations

import ast
import difflib
import json
import logging
import re
import sqlite3
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import sqlglot
from sqlglot import exp
from sqlglot.errors import ErrorLevel, ParseError

from app.services.repo_store import RepoStore, now_iso

log = logging.getLogger(__name__)

CACHE_VERSION = 2  # 2: test files are no longer scanned

# Test code is full of sample tables and deliberately wrong SQL (used to test this very
# checker), so it is left out: only the application's own tables belong in its schema.
_TEST_DIRS = {"test", "tests", "__tests__", "spec", "specs", "testing"}
_TEST_FILE = re.compile(r"(^test_.*|.*_tests?\.\w+|.*Tests?\.(java|kt|cs)|.*\.(test|spec)\.\w+|conftest\.py)$")


def is_test_file(rel: str) -> bool:
    """True for files under a test folder (tests/, src/test/, __tests__/ ...) or named like a test."""
    parts = rel.replace("\\", "/").split("/")
    return any(p.lower() in _TEST_DIRS for p in parts[:-1]) or bool(_TEST_FILE.match(parts[-1]))
ORIGIN_RANK = {"database": -1, "sql": 0, "sqlalchemy": 1, "alembic": 1, "django": 1, "jpa": 1,
               "inferred": 9}
STATEMENT_TYPES = (exp.Query, exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.Create,
                   exp.Drop, exp.Alter, exp.TruncateTable)


@dataclass
class Column:
    name: str
    type: str = "?"
    pk: bool = False
    nullable: bool = True
    fk: str | None = None  # "table.column"


@dataclass
class Table:
    name: str
    origin: str          # sql | sqlalchemy | alembic | django | inferred
    path: str
    line: int
    columns: list[Column] = field(default_factory=list)

    def column(self, name: str) -> Column | None:
        return next((c for c in self.columns if c.name.lower() == name.lower()), None)

    def add(self, col: Column) -> None:
        if not self.column(col.name):
            self.columns.append(col)


# ====================================================================== dialect
DIALECT_HINTS = [
    ("sqlite", re.compile(r"\bsqlite3\b|sqlite:///|aiosqlite|better-sqlite3|\.sqlite3?\b|jdbc:sqlite")),
    ("postgres", re.compile(r"psycopg|asyncpg|postgres(ql)?://|\bpg\b.*require|django\.db\.backends\.postgresql|SERIAL\b|JSONB\b|jdbc:postgresql|<artifactId>postgresql</artifactId>")),
    ("mysql", re.compile(r"pymysql|mysqlclient|mysql(\+\w+)?://|django\.db\.backends\.mysql|AUTO_INCREMENT|ENGINE\s*=\s*InnoDB|jdbc:mysql|jdbc:mariadb|mysql-connector")),
    ("tsql", re.compile(r"pyodbc|mssql|sqlserver|IDENTITY\(1,\s*1\)")),
]


def detect_dialect(texts: list[tuple[str, str]]) -> tuple[str | None, str]:
    """(sqlglot dialect or None for generic, human-readable reason)."""
    scores: dict[str, tuple[int, str]] = {}
    for path, text in texts:
        for dialect, pattern in DIALECT_HINTS:
            m = pattern.search(text)
            if m:
                n, why = scores.get(dialect, (0, ""))
                scores[dialect] = (n + 1, why or f"'{m.group(0)}' in {path}")
    if not scores:
        return None, "no database driver detected; using generic SQL"
    best = max(scores, key=lambda d: scores[d][0])
    return best, f"detected from {scores[best][1]}"


# ====================================================================== extraction
CREATE_RE = re.compile(r"\bCREATE\s+(?:TEMP(?:ORARY)?\s+)?TABLE\b", re.IGNORECASE)


def _balanced_statement(text: str, start: int) -> str | None:
    """Text of a CREATE TABLE statement starting at `start`, up to its balanced ')'."""
    open_idx = text.find("(", start)
    if open_idx == -1 or open_idx - start > 300:
        return None
    depth = 0
    for i in range(open_idx, min(len(text), open_idx + 20000)):
        ch = text[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return None


def _tables_from_ddl(sql: str, dialect: str | None, path: str, line: int) -> list[Table]:
    tables = []
    try:
        statements = sqlglot.parse(sql, read=dialect, error_level=ErrorLevel.IGNORE)
    except Exception:
        return tables
    for st in statements:
        if not isinstance(st, exp.Create) or (st.args.get("kind") or "").upper() != "TABLE":
            continue
        schema = st.this
        if not isinstance(schema, exp.Schema) or not isinstance(schema.this, exp.Table):
            continue
        table = Table(schema.this.name, "sql", path, line)
        table_pks: set[str] = set()
        fks: dict[str, str] = {}
        for item in schema.expressions:
            if isinstance(item, exp.ColumnDef):
                col = Column(item.name, item.args["kind"].sql(dialect=dialect) if item.args.get("kind") else "?")
                for c in item.args.get("constraints") or []:
                    kind = c.args.get("kind")
                    if isinstance(kind, exp.PrimaryKeyColumnConstraint):
                        col.pk, col.nullable = True, False
                    elif isinstance(kind, exp.NotNullColumnConstraint) and not kind.args.get("allow_null"):
                        col.nullable = False
                    elif isinstance(kind, exp.Reference):
                        ref = kind.this
                        ref_table = ref.this.name if isinstance(ref, exp.Schema) else ref.name
                        ref_cols = [e.name for e in ref.expressions] if isinstance(ref, exp.Schema) else []
                        col.fk = f"{ref_table}.{ref_cols[0] if ref_cols else 'id'}"
                table.add(col)
            elif isinstance(item, exp.PrimaryKey):
                table_pks |= {e.name for e in item.expressions}
            elif isinstance(item, exp.ForeignKey):
                ref = item.args.get("reference")
                if ref is not None:
                    target = ref.this
                    ref_table = target.this.name if isinstance(target, exp.Schema) else target.name
                    ref_cols = [e.name for e in target.expressions] if isinstance(target, exp.Schema) else []
                    for i, e in enumerate(item.expressions):
                        fks[e.name] = f"{ref_table}.{ref_cols[i] if i < len(ref_cols) else 'id'}"
        for col in table.columns:
            if col.name in table_pks:
                col.pk, col.nullable = True, False
            if col.name in fks:
                col.fk = fks[col.name]
        if table.columns:
            tables.append(table)
    return tables


def _ddl_tables_in_text(text: str, dialect: str | None, path: str) -> list[Table]:
    if path.endswith(".sql"):
        return _tables_from_ddl(text, dialect, path, 1) if CREATE_RE.search(text) else []
    tables = []
    for m in CREATE_RE.finditer(text):
        stmt = _balanced_statement(text, m.start())
        if stmt:
            line = text.count("\n", 0, m.start()) + 1
            tables += _tables_from_ddl(stmt, dialect, path, line)
    return tables


# ---------------------------------------------------------------- python ORMs
def _dotted(node) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    if isinstance(node, ast.Call):
        return _dotted(node.func)
    if isinstance(node, ast.Subscript):
        return _dotted(node.value)
    return ""


def _last(name: str) -> str:
    return name.rsplit(".", 1)[-1]


def _kw(call: ast.Call, name: str):
    for k in call.keywords:
        if k.arg == name:
            return k.value
    return None


def _const(node) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _is_true(node) -> bool:
    return isinstance(node, ast.Constant) and node.value is True


def _sa_column(call: ast.Call, attr_name: str | None, annotation=None) -> Column | None:
    """SQLAlchemy Column(...) / mapped_column(...) / sa.Column(...) call -> Column."""
    func = _last(_dotted(call.func))
    if func not in ("Column", "mapped_column"):
        return None
    name, ctype, fk = attr_name, None, None
    for arg in call.args:
        s = _const(arg)
        if s is not None and name == attr_name and ctype is None:
            name = s  # explicit column name: Column("user_name", String)
            continue
        if isinstance(arg, ast.Call) and _last(_dotted(arg.func)) == "ForeignKey":
            fk = _const(arg.args[0]) if arg.args else None
            continue
        if ctype is None and isinstance(arg, (ast.Name, ast.Attribute, ast.Call)):
            ctype = _last(_dotted(arg))
            if isinstance(arg, ast.Call) and arg.args and isinstance(arg.args[0], ast.Constant):
                ctype += f"({arg.args[0].value})"
    if ctype is None and annotation is not None:  # Mapped[int] / Mapped[Optional[str]]
        inner = annotation.slice if isinstance(annotation, ast.Subscript) else None
        ctype = ast.unparse(inner) if inner is not None else None
    if not name:
        return None
    nullable_kw = _kw(call, "nullable")
    pk = _is_true(_kw(call, "primary_key"))
    nullable = not pk and not (isinstance(nullable_kw, ast.Constant) and nullable_kw.value is False)
    return Column(name, ctype or "?", pk=pk, nullable=nullable, fk=fk)


DJANGO_TYPES = {
    "AutoField": "INTEGER", "BigAutoField": "BIGINT", "IntegerField": "INTEGER",
    "BigIntegerField": "BIGINT", "SmallIntegerField": "SMALLINT", "PositiveIntegerField": "INTEGER",
    "CharField": "VARCHAR", "SlugField": "VARCHAR", "EmailField": "VARCHAR", "URLField": "VARCHAR",
    "TextField": "TEXT", "BooleanField": "BOOLEAN", "DateField": "DATE",
    "DateTimeField": "TIMESTAMP", "TimeField": "TIME", "DecimalField": "DECIMAL",
    "FloatField": "FLOAT", "UUIDField": "UUID", "JSONField": "JSON", "BinaryField": "BLOB",
    "FileField": "VARCHAR", "ImageField": "VARCHAR",
}


def _python_tables(source: str, path: str) -> list[Table]:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    tables: list[Table] = []
    django_models: dict[str, Table] = {}
    django_fks: list[tuple[Table, Column, str]] = []
    app_label = Path(path).parent.name or "app"

    for node in ast.walk(tree):
        # --- Table("name", metadata, Column(...)) / op.create_table("name", sa.Column(...))
        if isinstance(node, ast.Call) and _last(_dotted(node.func)) in ("Table", "create_table") \
                and node.args and _const(node.args[0]):
            origin = "alembic" if _last(_dotted(node.func)) == "create_table" else "sqlalchemy"
            table = Table(_const(node.args[0]), origin, path, node.lineno)
            for arg in node.args[1:]:
                if isinstance(arg, ast.Call):
                    col = _sa_column(arg, None)
                    if col:
                        table.add(col)
            if table.columns:
                tables.append(table)

        if not isinstance(node, ast.ClassDef):
            continue
        # --- SQLAlchemy declarative: __tablename__ = "users"
        tablename = None
        for stmt in node.body:
            if isinstance(stmt, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__tablename__"
                                                    for t in stmt.targets):
                tablename = _const(stmt.value)
        if tablename:
            table = Table(tablename, "sqlalchemy", path, node.lineno)
            for stmt in node.body:
                target, value, annotation = None, None, None
                if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                    target, value = stmt.targets[0].id, stmt.value
                elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                    target, value, annotation = stmt.target.id, stmt.value, stmt.annotation
                if isinstance(value, ast.Call):
                    col = _sa_column(value, target, annotation)
                    if col:
                        table.add(col)
            if table.columns:
                tables.append(table)
            continue
        # --- Django: class Order(models.Model)
        if any(_dotted(b).endswith("Model") and "models" in _dotted(b) for b in node.bases):
            db_table = None
            for stmt in node.body:
                if isinstance(stmt, ast.ClassDef) and stmt.name == "Meta":
                    for m in stmt.body:
                        if isinstance(m, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "db_table"
                                                             for t in m.targets):
                            db_table = _const(m.value)
            table = Table(db_table or f"{app_label}_{node.name.lower()}", "django", path, node.lineno)
            has_pk = False
            for stmt in node.body:
                if not (isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                        and isinstance(stmt.targets[0], ast.Name) and isinstance(stmt.value, ast.Call)):
                    continue
                field_type = _last(_dotted(stmt.value.func))
                name = stmt.targets[0].id
                pk = _is_true(_kw(stmt.value, "primary_key"))
                has_pk |= pk
                nullable = _is_true(_kw(stmt.value, "null"))
                if field_type in ("ForeignKey", "OneToOneField"):
                    col = Column(f"{name}_id", "INTEGER", pk=pk, nullable=nullable)
                    target = stmt.value.args[0] if stmt.value.args else None
                    ref = _const(target) or (_dotted(target) if target is not None else "")
                    django_fks.append((table, col, _last(ref)))
                    table.add(col)
                elif field_type in DJANGO_TYPES:
                    table.add(Column(name, DJANGO_TYPES[field_type], pk=pk, nullable=nullable))
            if not has_pk:
                table.columns.insert(0, Column("id", "BIGINT", pk=True, nullable=False))
            django_models[node.name] = table
            tables.append(table)

    for table, col, ref_model in django_fks:  # resolve FK targets to table names
        target = django_models.get(ref_model)
        col.fk = f"{target.name}.id" if target else (f"{ref_model.lower()}.id" if ref_model else None)
    return tables


# ---------------------------------------------------------------- inferred from queries
# ---------------------------------------------------------------- JPA / Hibernate (Java, Kotlin)
JAVA_SQL_TYPES = {
    "int": "INT", "integer": "INT", "short": "SMALLINT", "byte": "TINYINT", "long": "BIGINT",
    "biginteger": "DECIMAL(38,0)", "double": "DOUBLE", "float": "FLOAT", "bigdecimal": "DECIMAL(38,2)",
    "boolean": "BIT", "string": "VARCHAR(255)", "char": "CHAR(1)", "character": "CHAR(1)",
    "localdate": "DATE", "localdatetime": "DATETIME(6)", "localtime": "TIME(6)", "date": "DATETIME(6)",
    "instant": "DATETIME(6)", "offsetdatetime": "DATETIME(6)", "zoneddatetime": "DATETIME(6)",
    "timestamp": "DATETIME(6)", "uuid": "BINARY(16)", "byte[]": "VARBINARY(255)",
}
PRIMITIVES = {"int", "long", "short", "byte", "double", "float", "boolean", "char"}
_JAVA_COMMENTS = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)
_JPA_ENTITY = re.compile(r"@Entity\b(?P<ann>(?:\s*@\w+(?:\([^)]*\))?)*)\s*(?:public\s+|abstract\s+|final\s+)*class\s+(?P<name>\w+)")
_JPA_FIELD = re.compile(
    r"(?P<ann>(?:@\w+(?:\s*\((?:[^()]|\([^()]*\))*\))?\s*)*)"
    r"(?:private|protected|public)\s+(?P<mods>(?:final\s+|transient\s+)*)"
    r"(?P<type>[\w.]+(?:<[^;=]*?>)?(?:\[\])?)\s+(?P<name>\w+)\s*(?:=[^;]*)?;")


def _snake(name: str) -> str:
    """Spring Boot's default physical naming: ServiceRecord -> service_record."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).lower()


def _ann_arg(annotations: str, ann: str, key: str) -> str | None:
    m = re.search(rf"@{ann}\s*\(([^)]*)\)", annotations)
    if not m:
        return None
    k = re.search(rf"\b{key}\s*=\s*\"([^\"]*)\"", m.group(1))
    return k.group(1) if k else None


def _jpa_tables(source: str, path: str) -> list[Table]:
    """@Entity classes -> tables, following Spring Boot / Hibernate defaults:
    table = @Table(name) or snake_case(class); column = @Column(name) or snake_case(field);
    @ManyToOne/@OneToOne -> <@JoinColumn(name) or field_id> foreign key; collections are skipped."""
    if "@Entity" not in source:
        return []
    code = _JAVA_COMMENTS.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), source)  # keep offsets/lines
    tables = []
    for m in _JPA_ENTITY.finditer(code):
        name = _ann_arg(m["ann"] or "", "Table", "name") or _snake(m["name"])
        line = code.count("\n", 0, m.start()) + 1
        body_start = code.find("{", m.end())
        # the class body: up to the matching closing brace
        depth, end = 0, len(code)
        for i in range(body_start, len(code)):
            if code[i] == "{":
                depth += 1
            elif code[i] == "}":
                depth -= 1
                if depth == 0:
                    end = i
                    break
        table = Table(name, "jpa", path, line)
        body = code[body_start + 1 : end]
        # Only class-level fields: blank out method bodies (nested braces) first.
        flat, depth = [], 0
        for ch in body:
            if ch == "{":
                depth += 1
            if depth == 0:
                flat.append(ch)
            if ch == "}":
                depth -= 1
        for f in _JPA_FIELD.finditer("".join(flat)):
            ann, ftype, fname = f["ann"] or "", f["type"], f["name"]
            if "static" in f.group(0).split(fname)[0] or "transient" in (f["mods"] or "") \
                    or re.search(r"@(Transient|OneToMany|ManyToMany)\b", ann):
                continue
            base = ftype.split("<")[0].split(".")[-1]
            if re.search(r"@(ManyToOne|OneToOne)\b", ann):
                if "mappedBy" in ann:
                    continue  # the other side owns the foreign key
                col = _ann_arg(ann, "JoinColumn", "name") or f"{_snake(fname)}_id"
                nullable = _ann_arg(ann, "JoinColumn", "nullable") != "false" and "nullable = false" not in ann
                table.add(Column(col, "?", nullable=nullable, fk=f"{_snake(base)}.id"))
                continue
            if base in ("List", "Set", "Collection", "Map"):
                continue
            col = _ann_arg(ann, "Column", "name") or _snake(fname)
            sql_type = JAVA_SQL_TYPES.get(base.lower() + ("[]" if ftype.endswith("[]") else ""), "?")
            if sql_type == "?" and re.search(r"@Enumerated\s*\(\s*EnumType\.STRING", ann):
                sql_type = "VARCHAR(255)"
            pk = bool(re.search(r"@(Id|EmbeddedId)\b", ann))
            nullable = not pk and base not in PRIMITIVES and not re.search(r"nullable\s*=\s*false", ann) \
                and "@NotNull" not in ann
            table.add(Column(col, sql_type, pk=pk, nullable=nullable))
        tables.append(table)
    return tables


QUERY_START = re.compile(r"^\s*(SELECT|INSERT\s+INTO|UPDATE|DELETE\s+FROM|WITH)\b", re.IGNORECASE)
STRING_LITERAL = re.compile(r"\"\"\"(.*?)\"\"\"|'''(.*?)'''|`([^`]*)`|\"((?:[^\"\\\n]|\\.)*)\"|'((?:[^'\\\n]|\\.)*)'", re.S)


def _query_strings(source: str, path: str) -> list[tuple[str, int]]:
    """SQL-looking string literals with their line numbers. f-string holes become 'x'."""
    found = []
    if path.endswith(".py"):
        try:
            tree = ast.parse(source)
        except (SyntaxError, ValueError):
            return found
        for node in ast.walk(tree):
            text = None
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                text = node.value
            elif isinstance(node, ast.JoinedStr):
                text = "".join(v.value if isinstance(v, ast.Constant) else "x" for v in node.values)
            if text and QUERY_START.match(text):
                found.append((text, node.lineno))
        return found
    for m in STRING_LITERAL.finditer(source):
        text = next(g for g in m.groups() if g is not None)
        if QUERY_START.match(text):
            text = re.sub(r"\$\{[^}]*\}", "x", text)  # JS template holes
            found.append((text, source.count("\n", 0, m.start()) + 1))
    return found


def _infer_from_query(sql: str, dialect: str | None, path: str, line: int) -> list[Table]:
    try:
        tree = sqlglot.parse_one(sql.replace("?", "1").replace("%s", "1"), read=dialect)
    except Exception:
        return []
    cte_names = {c.alias_or_name.lower() for c in tree.find_all(exp.CTE)}
    real = [t for t in tree.find_all(exp.Table) if t.name and t.name.lower() not in cte_names]
    if not real:
        return []
    alias_map = {(t.alias or t.name).lower(): t.name for t in real}
    tables = {t.name.lower(): Table(t.name, "inferred", path, line) for t in real}
    for col in tree.find_all(exp.Column):
        if not col.name or col.name == "*":
            continue
        owner = alias_map.get(col.table.lower()) if col.table else (real[0].name if len(tables) == 1 else None)
        if owner:
            tables[owner.lower()].add(Column(col.name))
    if isinstance(tree, exp.Insert) and isinstance(tree.this, exp.Schema):  # INSERT INTO t (a, b)
        t = tree.this.this
        if isinstance(t, exp.Table) and t.name.lower() in tables:
            for e in tree.this.expressions:
                tables[t.name.lower()].add(Column(e.name))
    return list(tables.values())


# ---------------------------------------------------------------- orchestration
def extract_schema(store: RepoStore, repo_id: str) -> dict:
    started = time.time()
    files = []
    for rel, full in store.iter_source_files(repo_id):
        if is_test_file(rel):
            continue
        try:
            files.append((rel, full.read_text(encoding="utf-8", errors="replace")))
        except OSError:
            continue
    dialect, dialect_reason = detect_dialect(files)

    declared: dict[str, Table] = {}
    inferred: dict[str, Table] = {}

    def merge(target: dict[str, Table], table: Table) -> None:
        key = table.name.lower()
        current = target.get(key)
        if current is None or ORIGIN_RANK[table.origin] < ORIGIN_RANK[current.origin]:
            target[key] = table
        else:
            for col in table.columns:
                current.add(col)

    for rel, text in files:
        if "CREATE" in text.upper():
            for t in _ddl_tables_in_text(text, dialect, rel):
                merge(declared, t)
        if rel.endswith(".py"):
            for t in _python_tables(text, rel):
                merge(declared, t)
        if rel.endswith((".java", ".kt")):
            for t in _jpa_tables(text, rel):
                merge(declared, t)
        for query, line in _query_strings(text, rel):
            for t in _infer_from_query(query, dialect, rel, line):
                merge(inferred, t)

    tables = dict(declared)
    for key, t in inferred.items():
        if key not in tables:
            tables[key] = t
    ordered = sorted(tables.values(), key=lambda t: (t.origin == "inferred", t.name.lower()))
    meta = store.get(repo_id) or {}
    return {
        "cache_version": CACHE_VERSION,
        "commit": meta.get("commit"),
        "created_at": now_iso(),
        "duration_s": round(time.time() - started, 2),
        "dialect": dialect,
        "dialect_reason": dialect_reason,
        "tables": [asdict(t) for t in ordered],
    }


class SchemaManager:
    def __init__(self, store: RepoStore, live=None):
        self.store = store
        self.live = live  # LiveDbManager: the repository's real database, when connected
        self._lock = threading.Lock()

    def _cache_file(self, repo_id: str) -> Path:
        return self.store.repo_dir(repo_id) / "schema.json"

    def code_schema(self, repo_id: str, force: bool = False) -> dict:
        path = self._cache_file(repo_id)
        meta = self.store.get(repo_id) or {}
        if not force and path.exists():
            cached = json.loads(path.read_text(encoding="utf-8"))
            if cached.get("cache_version") == CACHE_VERSION and cached.get("commit") == meta.get("commit"):
                return cached
        with self._lock:
            schema = extract_schema(self.store, repo_id)
            path.write_text(json.dumps(schema), encoding="utf-8")
            return schema

    def get(self, repo_id: str, force: bool = False) -> dict:
        """The code's schema, overlaid with the live database's when one is connected
        (real tables win; tables only the code knows about are kept)."""
        schema = self.code_schema(repo_id, force)
        if self.live is None:
            return schema
        try:
            live = self.live.schema(repo_id, force)
        except Exception as e:  # database down / password changed: fall back to the code
            return {**schema, "database": {"connected": True, "error": str(e)[:400]}}
        if live is None:
            return {**schema, "database": {"connected": False}}
        names = {t["name"].lower() for t in live["tables"]}
        tables = live["tables"] + [t for t in schema["tables"] if t["name"].lower() not in names]
        return {**schema, "tables": tables, "dialect": live["dialect"],
                "dialect_reason": f"connected database {live['database']}",
                "database": {"connected": True, "name": live["database"], "read_at": live["read_at"],
                             "tables": len(live["tables"])}}


# ====================================================================== validation
def _tables_from_schema(schema: dict) -> dict[str, Table]:
    return {t["name"].lower(): Table(t["name"], t["origin"], t["path"], t["line"],
                                     [Column(**c) for c in t["columns"]]) for t in schema["tables"]}


def _suggest(name: str, options) -> str:
    match = difflib.get_close_matches(name.lower(), [o.lower() for o in options], n=1, cutoff=0.6)
    if not match:
        return ""
    original = next(o for o in options if o.lower() == match[0])
    return f" Did you mean '{original}'?"


SQLITE_AFFINITY = [("INT", "INTEGER"), ("SERIAL", "INTEGER"), ("CHAR", "TEXT"), ("CLOB", "TEXT"),
                   ("TEXT", "TEXT"), ("UUID", "TEXT"), ("JSON", "TEXT"), ("BLOB", "BLOB"),
                   ("BYTEA", "BLOB"), ("REAL", "REAL"), ("FLOA", "REAL"), ("DOUB", "REAL")]


def _sqlite_type(t: str) -> str:
    up = (t or "").upper()
    return next((aff for key, aff in SQLITE_AFFINITY if key in up), "NUMERIC")


def _dry_run(statements: list[exp.Expression], tables: dict[str, Table], dialect: str | None) -> dict:
    """Execute the SQL against an EMPTY in-memory SQLite copy of the schema."""
    conn = sqlite3.connect(":memory:")
    started = time.time()
    conn.set_progress_handler(lambda: 1 if time.time() - started > 3 else 0, 10_000)
    try:
        for t in tables.values():
            cols = ", ".join(f'"{c.name}" {_sqlite_type(c.type)}' for c in t.columns) or '"_" TEXT'
            conn.execute(f'CREATE TABLE "{t.name}" ({cols})')
        for st in statements:
            sql = st.sql(dialect="sqlite")
            conn.execute("SAVEPOINT dry")
            try:
                cur = conn.execute(sql)
                if cur.description:
                    cur.fetchmany(1)
            finally:
                conn.execute("ROLLBACK TO dry")
        note = "" if dialect in (None, "sqlite") else f" (translated from {dialect} to SQLite for the check)"
        return {"ok": True, "message": f"Executed against an empty copy of the schema{note}."}
    except sqlite3.Error as e:
        native = dialect in (None, "sqlite")
        return {"ok": False, "native": native,
                "message": f"SQLite {'rejected' if native else 'could not run'} the query: {e}"}
    except Exception as e:  # transpile issues etc.
        return {"ok": False, "native": False, "message": f"Dry run skipped: {e}"}
    finally:
        conn.close()


def validate_sql(sql: str, schema: dict) -> dict:
    dialect = schema.get("dialect")
    tables = _tables_from_schema(schema)
    errors: list[dict] = []
    warnings: list[str] = []
    result = {"sql": sql.strip(), "dialect": dialect or "generic", "valid": False, "errors": errors,
              "warnings": warnings, "tables_used": [], "columns_used": [], "formatted": sql.strip(),
              "statement_types": [], "dry_run": None, "schema_tables": len(tables)}

    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect, error_level=ErrorLevel.RAISE) if s]
    except ParseError as e:
        for err in e.errors[:3]:
            errors.append({"kind": "syntax", "message": err.get("description", "Syntax error"),
                           "line": err.get("line"), "col": err.get("col")})
        return result
    if not statements:
        errors.append({"kind": "syntax", "message": "No SQL statement found."})
        return result

    result["formatted"] = ";\n\n".join(s.sql(dialect=dialect, pretty=True) for s in statements)
    result["statement_types"] = [type(s).__name__.upper() for s in statements]
    for st in statements:
        if not isinstance(st, STATEMENT_TYPES):
            errors.append({"kind": "syntax", "message": f"Not a valid SQL statement: '{st.sql()[:80]}'"})
    if errors:
        return result

    used_tables: set[str] = set()
    used_columns: set[str] = set()
    for st in statements:
        # destructive statements deserve a warning
        if isinstance(st, (exp.Update, exp.Delete)) and not st.args.get("where"):
            warnings.append(f"{type(st).__name__.upper()} without WHERE affects every row.")
        if isinstance(st, (exp.Drop, exp.TruncateTable)):
            warnings.append(f"{type(st).__name__.upper()} permanently removes data.")

        cte_names = {c.alias_or_name.lower() for c in st.find_all(exp.CTE)}
        derived = {s.alias.lower() for s in st.find_all(exp.Subquery) if s.alias}
        sources = [t for t in st.find_all(exp.Table) if t.name and t.name.lower() not in cte_names]
        alias_map: dict[str, str | None] = {}
        for t in sources:
            key = t.name.lower()
            resolved = key if key in tables else None
            if resolved:
                used_tables.add(tables[key].name)
            elif not isinstance(st, exp.Create):
                hint = _suggest(t.name, [x.name for x in tables.values()])
                errors.append({"kind": "table", "message": f"Unknown table '{t.name}'.{hint}"})
                # Check its columns against the likely intended table, so every problem is
                # reported in one pass (each retry costs the model another request).
                close = difflib.get_close_matches(key, list(tables), n=1, cutoff=0.6)
                resolved = close[0] if close else None
            alias_map[(t.alias or t.name).lower()] = resolved
            alias_map.setdefault(key, resolved)
        for name in cte_names | derived:
            alias_map[name] = None  # columns of CTEs / subqueries cannot be checked against the schema
        for t in st.find_all(exp.Table):  # "FROM big_cte b": the alias b is a CTE too
            if t.name and t.name.lower() in cte_names and t.alias:
                alias_map[t.alias.lower()] = None

        output_aliases = {a.alias.lower() for a in st.find_all(exp.Alias) if a.alias}
        real_sources = [alias_map[k] for k in alias_map if alias_map[k]]
        unverifiable = any(v is None for v in alias_map.values())
        for col in st.find_all(exp.Column):
            name = col.name
            if not name or name == "*":
                continue
            qualifier = col.table.lower() if col.table else None
            if qualifier:
                if qualifier not in alias_map:
                    errors.append({"kind": "table", "message": f"Unknown table or alias '{col.table}' in '{col.sql()}'."})
                    continue
                owner = alias_map[qualifier]
                if owner is None:
                    continue
                if not tables[owner].column(name):
                    errors.append({"kind": "column", "message": f"Table '{tables[owner].name}' has no column '{name}'."
                                   f"{_suggest(name, [c.name for c in tables[owner].columns])}"})
                else:
                    used_columns.add(f"{tables[owner].name}.{tables[owner].column(name).name}")
                continue
            owners = [o for o in dict.fromkeys(real_sources) if tables[o].column(name)]
            if len(owners) == 1:
                used_columns.add(f"{tables[owners[0]].name}.{tables[owners[0]].column(name).name}")
            elif len(owners) > 1 and not isinstance(st, (exp.Insert, exp.Update)):
                errors.append({"kind": "ambiguous", "message": f"Column '{name}' is ambiguous: it exists in "
                               f"{', '.join(tables[o].name for o in owners)}. Qualify it with a table alias."})
            elif not owners and name.lower() not in output_aliases and not unverifiable and real_sources:
                candidates = [c.name for o in real_sources for c in tables[o].columns]
                errors.append({"kind": "column", "message": f"Column '{name}' does not exist in "
                               f"{', '.join(sorted({tables[o].name for o in real_sources}))}.{_suggest(name, candidates)}"})

    # de-duplicate messages while keeping order
    seen = set()
    errors[:] = [e for e in errors if not (e["message"] in seen or seen.add(e["message"]))]
    result["tables_used"] = sorted(used_tables)
    result["columns_used"] = sorted(used_columns)
    if not tables:
        warnings.append("No schema was found in this repository, so only syntax was checked.")
    if not errors and tables:
        result["dry_run"] = _dry_run(statements, tables, dialect)
        if not result["dry_run"]["ok"] and result["dry_run"].get("native"):
            errors.append({"kind": "dry_run", "message": result["dry_run"]["message"]})
        elif not result["dry_run"]["ok"]:
            warnings.append(result["dry_run"]["message"])
    if any(t.origin == "inferred" for t in tables.values() if t.name in used_tables):
        warnings.append("Some tables were inferred from queries in the code (no CREATE TABLE or model "
                        "found), so their column lists may be incomplete.")
    result["valid"] = not errors
    return result


# ====================================================================== agent formatting
def schema_for_agent(schema: dict, table_filter: str = "", limit: int = 40) -> str:
    tables = schema["tables"]
    if table_filter:
        f = table_filter.lower()
        tables = [t for t in tables if f in t["name"].lower()]
    if not schema["tables"]:
        return ("No database schema found in this repository (no CREATE TABLE statements, ORM models, "
                "migrations or SQL queries). Ask the user for the table structure, or state your assumptions.")
    lines = [f"Dialect: {schema['dialect'] or 'generic SQL'} ({schema['dialect_reason']}). "
             f"{len(schema['tables'])} tables."]
    for t in tables[:limit]:
        cols = []
        for c in t["columns"]:
            s = c["name"] + (f" {c['type']}" if c["type"] != "?" else "")
            if c["pk"]:
                s += " PK"
            if c["fk"]:
                s += f" -> {c['fk']}"
            cols.append(s)
        origin = "inferred from queries" if t["origin"] == "inferred" else t["origin"]
        where = f"{t['path']}:{t['line']}" if t["path"] else "live database"
        lines.append(f"- {t['name']} [{origin if t['path'] else 'connected database'}, {where}]: {', '.join(cols)}")
    if len(tables) > limit:
        lines.append(f"... {len(tables) - limit} more tables; call get_schema with a table filter.")
    return "\n".join(lines)


def validation_for_agent(r: dict) -> str:
    if r["valid"]:
        lines = [f"VALID against the schema ({r['dialect']}). Tables: {', '.join(r['tables_used']) or '-'}."]
        if r["dry_run"]:
            lines.append(("Dry run OK: " if r["dry_run"]["ok"] else "Dry run note: ") + r["dry_run"]["message"])
    else:
        lines = ["INVALID. Fix these problems and call validate_sql again:"]
        lines += [f"- [{e['kind']}] {e['message']}" + (f" (line {e['line']}, col {e['col']})" if e.get("line") else "")
                  for e in r["errors"]]
    lines += [f"- warning: {w}" for w in r["warnings"]]
    return "\n".join(lines)
