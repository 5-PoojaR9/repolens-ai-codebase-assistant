"""Schema extraction from every supported source, and SQL validation against it."""
import pytest

from app.services import repo_store as rs
from app.services.sqlschema import SchemaManager, schema_for_agent, validate_sql, validation_for_agent

SCHEMA_SQL = """
CREATE TABLE customers (
    id SERIAL PRIMARY KEY,
    email VARCHAR(255) NOT NULL UNIQUE,
    full_name TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT NOW()
);
CREATE TABLE orders (
    id SERIAL PRIMARY KEY,
    customer_id INT NOT NULL,
    total NUMERIC(10, 2) NOT NULL,
    status VARCHAR(20) DEFAULT 'new',
    FOREIGN KEY (customer_id) REFERENCES customers(id)
);
"""

SQLALCHEMY = '''
from sqlalchemy import Column, ForeignKey, Integer, String, Table, MetaData
from sqlalchemy.orm import Mapped, mapped_column, declarative_base
import psycopg2  # driver hint

Base = declarative_base()
metadata = MetaData()

class Product(Base):
    __tablename__ = "products"
    id = Column(Integer, primary_key=True)
    name = Column(String(120), nullable=False)
    price_cents: Mapped[int] = mapped_column()

class Review(Base):
    __tablename__ = "reviews"
    id = Column(Integer, primary_key=True)
    product_id = Column(Integer, ForeignKey("products.id"))
    body = Column("review_text", String)

tags = Table("tags", metadata, Column("id", Integer, primary_key=True), Column("label", String(30)))
'''

DJANGO = '''
from django.db import models

class Author(models.Model):
    name = models.CharField(max_length=100)

class Book(models.Model):
    title = models.CharField(max_length=200)
    author = models.ForeignKey(Author, on_delete=models.CASCADE)
    published = models.DateField(null=True)

    class Meta:
        db_table = "library_books"
'''

ALEMBIC = '''
from alembic import op
import sqlalchemy as sa

def upgrade():
    op.create_table("audit_log", sa.Column("id", sa.Integer(), primary_key=True),
                    sa.Column("action", sa.String(50), nullable=False))
'''

QUERIES = '''
def recent(conn):
    return conn.execute("SELECT s.id, s.amount FROM shipments s WHERE s.amount > 10").fetchall()

def add(conn, x):
    conn.execute("INSERT INTO shipments (id, amount, carrier) VALUES (?, ?, ?)", x)
'''

EMBEDDED_JS = 'db.exec(`CREATE TABLE IF NOT EXISTS sessions (sid TEXT PRIMARY KEY, expires INTEGER)`);\n'


@pytest.fixture(scope="module")
def schema(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("schema")
    store = rs.RepoStore(tmp)
    meta = store.create("shop", "zip", "x.zip")
    src = store.source_dir(meta["id"])
    for rel, text in {"db/schema.sql": SCHEMA_SQL, "app/models.py": SQLALCHEMY,
                      "library/models.py": DJANGO, "migrations/versions/001_audit.py": ALEMBIC,
                      "app/queries.py": QUERIES, "web/session.js": EMBEDDED_JS}.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(text)
    store.update(meta["id"], commit="c1")
    return SchemaManager(store).get(meta["id"])


def _table(schema, name):
    return next(t for t in schema["tables"] if t["name"] == name)


def _cols(schema, name):
    return {c["name"]: c for c in _table(schema, name)["columns"]}


def test_dialect_detected(schema):
    assert schema["dialect"] == "postgres"


def test_sql_file_tables(schema):
    cols = _cols(schema, "orders")
    assert _table(schema, "orders")["origin"] == "sql"
    assert cols["id"]["pk"] and cols["customer_id"]["fk"] == "customers.id"
    assert not _cols(schema, "customers")["email"]["nullable"]


def test_sqlalchemy_models(schema):
    p = _cols(schema, "products")
    assert p["id"]["pk"] and p["name"]["type"] == "String(120)" and p["price_cents"]["type"] == "int"
    r = _cols(schema, "reviews")
    assert r["product_id"]["fk"] == "products.id"
    assert "review_text" in r and "body" not in r  # explicit column name wins
    assert set(_cols(schema, "tags")) == {"id", "label"}


def test_django_models(schema):
    book = _cols(schema, "library_books")
    assert set(book) == {"id", "title", "author_id", "published"}
    assert book["author_id"]["fk"] == "library_author.id"
    assert book["published"]["nullable"] and not book["title"]["nullable"]


def test_alembic_and_embedded_ddl(schema):
    assert set(_cols(schema, "audit_log")) == {"id", "action"}
    assert _table(schema, "sessions")["path"] == "web/session.js"


def test_inferred_tables(schema):
    t = _table(schema, "shipments")
    assert t["origin"] == "inferred" and {"id", "amount", "carrier"} <= set(_cols(schema, "shipments"))


def test_valid_join_query(schema):
    r = validate_sql("SELECT c.email, SUM(o.total) AS spent FROM customers c JOIN orders o "
                     "ON o.customer_id = c.id GROUP BY c.email ORDER BY spent DESC LIMIT 10", schema)
    assert r["valid"], r["errors"]
    assert r["tables_used"] == ["customers", "orders"]
    assert r["dry_run"]["ok"]


def test_unknown_column_with_suggestion(schema):
    r = validate_sql("SELECT c.emial FROM customers c", schema)
    assert not r["valid"]
    assert "Did you mean 'email'" in r["errors"][0]["message"]


def test_unknown_table_with_suggestion(schema):
    r = validate_sql("SELECT * FROM ordrs", schema)
    assert not r["valid"] and "Did you mean 'orders'" in r["errors"][0]["message"]


def test_all_problems_reported_in_one_pass(schema):
    r = validate_sql("SELECT emial, ful_name FROM customer WHERE id = 1", schema)
    messages = " ".join(e["message"] for e in r["errors"])
    assert "Did you mean 'customers'" in messages
    assert "Did you mean 'email'" in messages and "Did you mean 'full_name'" in messages


def test_ambiguous_column(schema):
    r = validate_sql("SELECT id FROM customers JOIN orders ON orders.customer_id = customers.id", schema)
    assert not r["valid"] and r["errors"][0]["kind"] == "ambiguous"


def test_unqualified_unknown_column(schema):
    r = validate_sql("SELECT email, totl FROM customers", schema)
    assert any("totl" in e["message"] for e in r["errors"])


def test_syntax_error_and_non_statement(schema):
    assert validate_sql("SELECT * FRM orders", schema)["errors"][0]["kind"] == "syntax"
    assert not validate_sql("SELEC * FRM orders", schema)["valid"]


def test_cte_and_aliases_are_not_false_positives(schema):
    sql = ("WITH big AS (SELECT customer_id, total FROM orders WHERE total > 100) "
           "SELECT c.full_name, b.total AS amount FROM big b JOIN customers c ON c.id = b.customer_id "
           "ORDER BY amount")
    r = validate_sql(sql, schema)
    assert r["valid"], r["errors"]


def test_destructive_statement_warning(schema):
    r = validate_sql("DELETE FROM orders", schema)
    assert r["valid"] and any("without WHERE" in w for w in r["warnings"])


def test_dry_run_runs_on_empty_copy(schema):
    r = validate_sql("UPDATE orders SET status = 'shipped' WHERE id = 1", schema)
    assert r["valid"] and r["dry_run"]["ok"]


def test_agent_formatting(schema):
    text = schema_for_agent(schema)
    assert "Dialect: postgres" in text and "orders [sql, db/schema.sql" in text
    assert "customer_id INT -> customers.id" in text
    assert validation_for_agent(validate_sql("SELECT nope FROM orders", schema)).startswith("INVALID")


def test_unvalidated_sql_answer_is_checked_automatically(tmp_path):
    from app.services.agent import run_chat
    from app.services.llm import LLMProvider, Message

    store = rs.RepoStore(tmp_path)
    meta = store.create("shop", "zip", "x.zip")
    (store.source_dir(meta["id"])).mkdir(parents=True)
    (store.source_dir(meta["id"]) / "schema.sql").write_text(SCHEMA_SQL)
    meta = store.update(meta["id"], status="ready", commit="c1")

    class SkipsValidation(LLMProvider):  # answers immediately, never calls validate_sql
        def embed(self, texts, task):
            return [[0.0] for _ in texts]

        def run_agent(self, system, history, tools, execute, max_steps):
            yield {"type": "answer", "content": "Here:\n```sql\nSELECT c.emial FROM customers c\n```"}

    events = list(run_chat(meta, [Message("user", "emails")], "sql", store, None,
                           SkipsValidation(), schemas=SchemaManager(store)))
    assert [e["type"] for e in events] == ["sql_check", "answer"]
    assert not events[0]["check"]["valid"]
    assert "does not pass validation" in events[1]["content"]
    assert "Did you mean 'email'" in events[1]["content"]


def test_reformatted_validated_query_is_not_checked_twice(tmp_path):
    from app.services.agent import run_chat
    from app.services.llm import LLMProvider, Message

    store = rs.RepoStore(tmp_path)
    meta = store.create("shop", "zip", "x.zip")
    (store.source_dir(meta["id"])).mkdir(parents=True)
    (store.source_dir(meta["id"]) / "schema.sql").write_text(SCHEMA_SQL)
    meta = store.update(meta["id"], status="ready", commit="c1")

    class Validates(LLMProvider):
        def embed(self, texts, task):
            return [[0.0] for _ in texts]

        def run_agent(self, system, history, tools, execute, max_steps):
            execute("validate_sql", {"sql": "select c.email from customers c where c.id = 1"})
            yield {"type": "tool_result", "name": "validate_sql", "preview": ""}
            yield {"type": "answer", "content": "```sql\nSELECT c.email\nFROM customers AS c\nWHERE c.id = 1;\n```"}

    events = list(run_chat(meta, [Message("user", "q")], "sql", store, None, Validates(),
                           schemas=SchemaManager(store)))
    assert [e["type"] for e in events].count("sql_check") == 1


def test_no_schema_repo(tmp_path):
    store = rs.RepoStore(tmp_path)
    meta = store.create("empty", "zip", "x.zip")
    (store.source_dir(meta["id"])).mkdir(parents=True)
    (store.source_dir(meta["id"]) / "main.py").write_text("print('hi')\n")
    s = SchemaManager(store).get(meta["id"])
    assert s["tables"] == [] and "No database schema found" in schema_for_agent(s)
    r = validate_sql("SELECT 1", s)
    assert r["valid"] and any("only syntax" in w for w in r["warnings"])


def test_test_files_are_not_scanned(tmp_path):
    store = rs.RepoStore(tmp_path)
    meta = store.create("app", "zip", "x.zip")
    src = store.source_dir(meta["id"])
    files = {
        "db/schema.sql": "CREATE TABLE users (id INT PRIMARY KEY);",
        "tests/test_db.py": 'SQL = """CREATE TABLE fake_a (id INT);"""',
        "src/test/java/RepoTest.java": 'String q = "CREATE TABLE fake_b (id INT)";',
        "web/__tests__/db.js": 'const q = "CREATE TABLE fake_c (id INT)";',
        "web/db.spec.ts": 'const q = "CREATE TABLE fake_d (id INT)";',
        "app/test_helpers.py": 'Q = "SELECT emial FROM ordrs"',
    }
    for rel, text in files.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(text)
    names = {t["name"] for t in SchemaManager(store).get(meta["id"])["tables"]}
    assert names == {"users"}


@pytest.mark.parametrize("rel, expected", [
    ("tests/test_x.py", True), ("src/test/java/A.java", True), ("pkg/user_test.go", True),
    ("src/UserServiceTest.java", True), ("ui/app.test.tsx", True), ("conftest.py", True),
    ("src/main/java/Contest.java", False), ("app/latest.py", False), ("db/schema.sql", False),
    ("app/attestation.py", False),
])
def test_is_test_file(rel, expected):
    from app.services.sqlschema import is_test_file
    assert is_test_file(rel) is expected
