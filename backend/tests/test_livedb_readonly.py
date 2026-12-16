"""Every query on a connected database runs read-only and is rolled back."""
import pytest

from app.services import livedb
from app.services.livedb import DbConfig, DbError, LiveDbManager


class FakeConnection:
    """Stands in for a MySQL or PostgreSQL server and writes down what it is told, in order."""
    description = [("n",)]

    def __init__(self):
        self.log = []

    def cursor(self):
        return self

    def execute(self, sql):
        self.log.append(sql)

    def fetchmany(self, n):
        return [(1,)]

    def rollback(self):
        self.log.append("ROLLBACK")

    def close(self):
        self.log.append("CLOSE")


@pytest.fixture
def connect(monkeypatch, tmp_path):
    def make(dialect):
        conn = FakeConnection()
        manager = LiveDbManager(store=None, data_dir=tmp_path)
        monkeypatch.setattr(manager, "config", lambda repo_id: DbConfig(dialect, database="shop"))
        monkeypatch.setattr(manager, "_connect", lambda cfg: conn)
        return manager, conn
    return make


@pytest.mark.parametrize("dialect, lock", [("postgres", "SET TRANSACTION READ ONLY"),
                                           ("mysql", "START TRANSACTION READ ONLY")])
def test_this_transaction_is_read_only_before_the_query_runs(connect, dialect, lock):
    """PostgreSQL's SET SESSION CHARACTERISTICS only counts from the next transaction."""
    manager, conn = connect(dialect)
    assert manager.run("r", "SELECT 1 AS n")["rows"] == [[1]]
    assert conn.log.index(lock) < conn.log.index("SELECT 1 AS n")
    assert conn.log[-2:] == ["ROLLBACK", "CLOSE"]
    if dialect == "postgres":   # it must come first: PostgreSQL refuses it after a query
        assert conn.log[0] == lock


@pytest.mark.parametrize("dialect", list(livedb.DIALECTS))
@pytest.mark.parametrize("sql", [
    "DELETE FROM users", "DROP TABLE users", "ALTER TABLE users DROP COLUMN name", "UPDATE users SET name = 'x'",
    "INSERT INTO users(name) VALUES ('x')", "TRUNCATE TABLE users", "SELECT 1; DROP TABLE users",
    "WITH d AS (DELETE FROM users RETURNING id) SELECT * FROM d", "/* hi */ DROP TABLE users"])
def test_changes_never_reach_the_database(connect, dialect, sql):
    manager, conn = connect(dialect)
    with pytest.raises(DbError):
        manager.run("r", sql)
    assert conn.log == []
