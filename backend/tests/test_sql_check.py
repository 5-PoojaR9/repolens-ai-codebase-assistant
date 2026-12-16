"""A reported SQL injection is only waved through when no outside text can reach the query."""
import pytest

from app.services.review_check import is_style_only, mark_review, only_if_changed
from app.services.sql_check import injection_impossible, is_injection_claim

SAFE = {
    "reported case": '''
def delete_unverified(self, ids):
    with self._db:
        for table in ("sessions", "password_resets", "email_codes"):
            self._db.executemany(f"DELETE FROM {table} WHERE user_id = ?", [(i,) for i in ids])  # HERE
''',
    "fixed names in the module": '''
TABLES = ("a", "b")
SIZE = 15
def clear(db):
    for t in TABLES:
        db.execute("DELETE FROM " + t + f" LIMIT {SIZE * 1000}")  # HERE
''',
    "a list of question marks": '''
def get(db, ids):
    marks = ", ".join("?" for _ in ids)
    return db.execute(f"SELECT * FROM users WHERE id IN ({marks})", ids)  # HERE
''',
    "one of two fixed words": '''
def get(db, newest):
    return db.execute(f"SELECT * FROM users ORDER BY id {'DESC' if newest else 'ASC'}")  # HERE
''',
}
DANGEROUS = {
    "a parameter": '''
def find(db, name):
    db.execute(f"SELECT * FROM users WHERE name = '{name}'")  # HERE
''',
    "a parameter through another name": '''
def find(db, name):
    n = name.strip()
    sql = "SELECT * FROM users WHERE name = '%s'" % n  # HERE
    db.execute(sql)
''',
    "tables from outside": '''
def clear(db, tables):
    for table in tables:
        db.execute(f"DELETE FROM {table}")  # HERE
''',
    "set twice, once from outside": '''
def clear(db, request):
    table = "users"
    if request.args:
        table = request.args["table"]
    db.execute(f"DELETE FROM {table}")  # HERE
''',
    "a list that something is added to": '''
def clear(db, extra):
    tables = ["users"]
    tables.append(extra)
    for table in tables:
        db.execute(f"DELETE FROM {table}")  # HERE
''',
    "a real injection next to a safe query": '''
def clear(db, name):
    for table in ("a", "b"):
        db.execute(f"DELETE FROM {table}")  # HERE
    db.execute("DELETE FROM users WHERE name = '{}'".format(name))
''',
    "a finished query from outside": '''
def clear(db, query):
    for table in ("a", "b"):
        db.execute(f"DELETE FROM {table}")  # HERE
    db.execute(query)
''',
    "changed with +=": '''
def find(db, name):
    sql = "SELECT * FROM users"
    sql += name
    db.execute(f"{sql} LIMIT 1 -- select")  # HERE
''',
    "a name from outside hides the fixed one": '''
table = "users"
def clear(db, table):
    db.execute(f"DELETE FROM {table}")  # HERE
''',
    "not Python": "public void x() { db.execute(\"DELETE FROM \" + t); } // HERE",
    "no query at that line": "x = 1  # HERE",
}


def look(code):
    line = next(n for n, text in enumerate(code.splitlines(), 1) if "HERE" in text)
    return injection_impossible(code, line, line)


@pytest.mark.parametrize("name", SAFE)
def test_safe_queries(name):
    assert "written in the code itself" in (look(SAFE[name]) or "")


@pytest.mark.parametrize("name", DANGEROUS)
def test_never_waves_a_possible_injection_through(name):
    assert look(DANGEROUS[name]) is None


def test_which_claims_are_about_injection():
    assert is_injection_claim("SQL injection risk in bulk delete")
    assert is_injection_claim("User input is interpolated directly into a SQL query")
    assert not is_injection_claim("Command injection via subprocess.call")
    assert not is_injection_claim("SQL query without a limit")


def test_safe_unless_changed_is_not_a_bug():
    assert only_if_changed("The code uses an f-string with hard-coded table names, which is safe now "
                           "but could become vulnerable if changed.")
    assert not only_if_changed("It is not clear whether the caller checks the name.")
    assert not only_if_changed("The session is not deleted when the password is changed.")


def test_style_is_not_a_bug():
    assert is_style_only("Missing `__all__`") and is_style_only("No type hints in helpers")
    assert not is_style_only("Missing authorization check") and not is_style_only("No type check on uploads")


@pytest.mark.parametrize("heading, labelled", [("What I could not check", False), ("What was not checked", False),
                                               ("Password is not checked", True)])
def test_only_issues_get_a_label(heading, labelled):
    answer = f"### Plain passwords\n\nBad.\n\n### Slow login\n\nSlow.\n\n### {heading}\n\nText.\n"
    done = [{"title": t, "state": "proven", "reason": ""} for t in ("Plain passwords", "Slow login")]
    assert ("**Not checked**" in mark_review(answer, done)) is labelled


def test_wrong_issue_with_a_file_name_in_its_heading_is_removed():
    """Reported: judged wrong, but shown in the list as "Not checked"."""
    answer = ("### 1. **`app/auth.py:10` - Plain passwords**\n\nBad.\n\n"
              "### 8. **`backend/app/main.py:1` - Missing `__all__`**\n\nNo `__all__`.\n")
    text = mark_review(answer, [{"title": "Plain passwords", "state": "proven", "reason": ""},
                                {"title": "Missing __all__", "state": "wrong", "reason": "optional"}])
    assert "Missing" not in text and "Not checked" not in text and "Plain passwords" in text
