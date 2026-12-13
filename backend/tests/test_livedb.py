"""JPA schema extraction, live database connection (SQLite file) and read-only query safety."""
import sqlite3

import pytest

from app.services import repo_store as rs
from app.services.chats import ChatError, ChatStore
from app.services.livedb import DbConfig, DbError, LiveDbManager, check_read_only, suggest_config
from app.services.sqlschema import SchemaManager, _jpa_tables, validate_sql

ENTITY = '''package demo.model;

import jakarta.persistence.*;

@Entity
@Table(name = "vehicles")
public class Vehicle {
    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private int id;

    @Column(name = "reg_no", nullable = false)
    private String registrationNumber;
    private LocalDate firstSeen;
    private static final long serialVersionUID = 1L;
    @Transient
    private String scratch;

//    @ManyToOne
//    private Garage garage;
    @ManyToOne
    @JoinColumn(name = "customer_id")
    private Customer customer;

    @ManyToOne
    private ServiceAdvisor assignedAdvisor;

    @OneToMany(mappedBy = "vehicle")
    private List<ServiceRecord> records = new ArrayList<>();

    public String getRegistrationNumber() { String x = "y"; return registrationNumber; }
}
'''


def test_jpa_entities_become_tables_with_spring_naming():
    [t] = _jpa_tables(ENTITY, "src/Vehicle.java")
    assert (t.name, t.origin, t.line) == ("vehicles", "jpa", 5)
    cols = {c.name: c for c in t.columns}
    assert list(cols) == ["id", "reg_no", "first_seen", "customer_id", "assigned_advisor_id"]
    assert cols["id"].pk and cols["id"].type == "INT" and not cols["id"].nullable
    assert cols["reg_no"].type == "VARCHAR(255)" and not cols["reg_no"].nullable
    assert cols["first_seen"].type == "DATE" and cols["first_seen"].nullable
    assert cols["customer_id"].fk == "customer.id"
    assert cols["assigned_advisor_id"].fk == "service_advisor.id"


# Spaces, "@" and "!" never occur in encrypted (base64) text, so finding this in the saved file
# can only mean the password was stored in plain text. (A short "pw" also appears in random
# ciphertext now and then, which made this test fail about 1 run in 30.)
SECRET = "my p@ss word!"


@pytest.fixture
def project(tmp_path):
    store = rs.RepoStore(tmp_path)
    repo_id = store.create("r", "zip", "r.zip")["id"]
    src = store.source_dir(repo_id)
    (src / "src/main/resources").mkdir(parents=True)
    (src / "src/main/resources/application.properties").write_text(
        "spring.datasource.url=jdbc:mysql://db.local:3307/shop_db?createDatabaseIfNotExist=true\n"
        "spring.datasource.username=${DB_USERNAME:root}\n"
        "spring.datasource.password=${DB_PASSWORD:secret}\n", encoding="utf-8")
    (src / "src/main/java").mkdir(parents=True)
    (src / "src/main/java/Vehicle.java").write_text(ENTITY, encoding="utf-8")
    db = tmp_path / "shop.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE customer (id INTEGER PRIMARY KEY, name TEXT NOT NULL);
        CREATE TABLE vehicles (id INTEGER PRIMARY KEY, reg_no TEXT, customer_id INTEGER REFERENCES customer(id));
        INSERT INTO customer VALUES (1, 'Asha'), (2, 'Ravi');
        INSERT INTO vehicles VALUES (10, 'KA01', 1), (11, 'KA02', 2);
    """)
    conn.commit()
    conn.close()
    return store, repo_id, db, tmp_path


def test_suggestion_comes_from_spring_settings_without_the_password(project):
    store, repo_id, _, _ = project
    s = suggest_config(store, repo_id)
    assert s == {"dialect": "mysql", "host": "db.local", "port": 3307, "database": "shop_db",
                 "username": "root", "source": "src/main/resources/application.properties"}


def test_schema_uses_code_until_a_database_is_connected(project):
    store, repo_id, db, data = project
    live = LiveDbManager(store, data)
    schemas = SchemaManager(store, live)

    code = schemas.get(repo_id)
    assert code["dialect"] == "mysql" and code["database"] == {"connected": False}
    assert [t["name"] for t in code["tables"]] == ["vehicles"]

    with pytest.raises(DbError, match="not found"):
        live.save(repo_id, DbConfig("sqlite", database=str(data / "missing.db")))
    live.save(repo_id, DbConfig("sqlite", database=str(db), password=SECRET))
    merged = schemas.get(repo_id)
    assert merged["database"]["connected"] and merged["database"]["tables"] == 2
    by_name = {t["name"]: t for t in merged["tables"]}
    assert set(by_name) == {"customer", "vehicles"}            # the live tables win
    assert by_name["vehicles"]["origin"] == "database"
    assert {c["name"]: c["fk"] for c in by_name["vehicles"]["columns"]}["customer_id"] == "customer.id"
    # the password is stored encrypted and read back
    assert SECRET not in (store.repo_dir(repo_id) / "database.json").read_text()
    assert live.config(repo_id).password == SECRET
    assert "password" not in live.config(repo_id).public()
    # SQL is now checked against the real tables
    assert validate_sql("SELECT name FROM customer", merged)["valid"]
    assert not validate_sql("SELECT nme FROM customer", merged)["valid"]


def test_run_returns_rows_and_refuses_anything_that_writes(project):
    store, repo_id, db, data = project
    live = LiveDbManager(store, data)
    with pytest.raises(DbError, match="No database is connected"):
        live.run(repo_id, "SELECT 1")
    live.save(repo_id, DbConfig("sqlite", database=str(db)))

    r = live.run(repo_id, "SELECT c.name, v.reg_no FROM customer c JOIN vehicles v ON v.customer_id = c.id ORDER BY v.id;")
    assert r["columns"] == ["name", "reg_no"] and r["rows"] == [["Asha", "KA01"], ["Ravi", "KA02"]]
    assert r["row_count"] == 2 and not r["truncated"]

    for bad in ["DELETE FROM customer", "UPDATE customer SET name = 'x'", "DROP TABLE customer",
                "INSERT INTO customer VALUES (3, 'x')", "SELECT 1; DELETE FROM customer",
                "WITH d AS (DELETE FROM customer RETURNING *) SELECT * FROM d"]:
        with pytest.raises(DbError):
            live.run(repo_id, bad)
    assert live.run(repo_id, "SELECT COUNT(*) FROM customer")["rows"] == [[2]]  # nothing changed


def test_read_only_check_per_dialect():
    assert check_read_only("SHOW TABLES", "mysql") == "SHOW TABLES"
    assert check_read_only("DESCRIBE customer;", "mysql") == "DESCRIBE customer"
    assert check_read_only("EXPLAIN SELECT * FROM customer", "mysql")
    for bad in ["SELECT * FROM customer FOR UPDATE", "SELECT * INTO OUTFILE '/tmp/x' FROM customer",
                "TRUNCATE customer", "GRANT ALL ON *.* TO x", "SET GLOBAL x = 1", ""]:
        with pytest.raises(DbError):
            check_read_only(bad, "mysql")


def test_chat_history_is_per_user_and_repo(tmp_path):
    chats = ChatStore(tmp_path / "app.db")
    turns = [{"role": "user", "content": "Who manages customers?"},
             {"role": "assistant", "content": "The admin."},
             {"role": "assistant", "content": "", "pending": True}]
    saved = chats.save("u1", "r1", "abcdef01", turns)
    assert saved["title"] == "Who manages customers?" and saved["turn_count"] == 2  # pending dropped
    chats.save("u1", "r1", "abcdef02", [{"role": "user", "content": "second"}])
    assert [c["id"] for c in chats.list("u1", "r1")] == ["abcdef02", "abcdef01"]   # newest first
    assert chats.get("u1", "r1", "abcdef01")["turns"][1]["content"] == "The admin."
    assert chats.list("u2", "r1") == []
    with pytest.raises(ChatError):
        chats.get("u2", "r1", "abcdef01")              # other users cannot read it
    with pytest.raises(ChatError):
        chats.save("u2", "r1", "abcdef01", turns)      # ... or overwrite it
    with pytest.raises(ChatError):
        chats.save("u1", "r1", "../etc", turns)
    chats.delete("u1", "r1", "abcdef02")
    chats.delete_repo("r1")
    assert chats.list("u1", "r1") == []
