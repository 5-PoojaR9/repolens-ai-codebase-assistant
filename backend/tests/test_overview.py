""" "What does this project do?": RepoLens once described itself as an admin-only records app."""
import pytest

from app.services import repo_store as rs
from app.services.agent import run_chat
from app.services.llm import LLMProvider, Message
from app.services.name_check import unknown_names
from app.services.overview import is_overview_question, project_facts
from app.services.routes import role_note

FILES = {
    "README.md": "# Shelf\n\n![logo](x.png)\nKeeps track of borrowed books.\n\n## Setup\n\n" + "text " * 900 + "\n\n## Reminders\n",
    "requirements.txt": "fastapi>=0.1\nhttpx\n# comment\n",
    "web/package.json": '{"dependencies": {"react": "18", "@types/react": "18"}}',
    "app/main.py": '"""The API of Shelf. More text."""\nfrom fastapi import FastAPI\napp = FastAPI()\n\n\n'
                   '@app.get("/books")\ndef books():\n    return []\n',
    "app/scanner.py": 'import re\n\n\ndef names():\n    """Finds roles, e.g. hasRole("ADMIN"), role.equals("ADVISOR")."""\n'
                      '    return re.compile(r"hasRole|permitAll|@Secured")\n\n\n'
                      'def talk():\n    return [{"role": "user"}, {"role": "assistant"}]\n',
    "tests/test_main.py": "def test_x():\n    assert 1\n",
}


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(rs.settings, "data_dir", tmp_path)
    store = rs.RepoStore(tmp_path)
    meta = store.create("shelf-app", "zip", "s.zip")

    def write(files):
        for path, text in files.items():
            f = store.source_dir(meta["id"]) / path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(text, encoding="utf-8")
    write(FILES)
    return store, store.update(meta["id"], status="ready"), write


def test_facts_are_real(project):
    store, meta, write = project
    facts = project_facts(store, meta["id"])
    for real in ("Keeps track of borrowed books", "Reminders", "fastapi, httpx, react", "GET /books",
                 "main.py (The API of Shelf)", "scanner.py"):
        assert real in facts, real
    assert "@types" not in facts and "test_main" not in facts and "logo" not in facts
    assert len(facts) < 9000
    write({"README.md": "**Edit a file, create a new file, and clone from Bitbucket in under 2 minutes**"})
    assert "Bitbucket" not in project_facts(store, meta["id"])


def test_words_in_texts_are_not_login_roles(project):
    store, meta, write = project
    assert role_note(store, meta["id"]) == ""
    write({"app/guard.py": 'def check(user):\n    if user.role == "MANAGER":  # or "BOSS"\n        return True\n'})
    note = role_note(store, meta["id"])
    assert "MANAGER" in note and "ADMIN" not in note and "BOSS" not in note


def test_the_agent_gets_the_facts(project):
    store, meta, _ = project

    class Agent(LLMProvider):
        def embed(self, texts, task):
            return [[0.0] for _ in texts]

        def run_agent(self, system, *args):
            self.system = system
            yield {"type": "answer", "content": "It keeps track of books."}

    agent = Agent()
    list(run_chat(meta, [Message("user", "What does this project do?")], "ask", store, None, agent))
    assert "PROJECT FACTS" in agent.system and "borrowed books" in agent.system
    list(run_chat(meta, [Message("user", "Where is books() used?")], "ask", store, None, agent))
    assert "PROJECT FACTS" not in agent.system


@pytest.mark.parametrize("question, yes", [
    ("What does this project do?", True), ("what does shelf do", True), ("Explain the whole project", True),
    ("explain this repository in simple terms", True), ("How is the app structured?", True), ("give me an overview", True),
    ("What is the tech stack?", True), ("what is the purpose of this app", True),
    ("Explain app/main.py", False), ("how does login work", False), ("what is the purpose of login", False),
    ("explain the function books()", False), ("", False)])
def test_overview_questions(question, yes):
    assert is_overview_question([Message("user", question)], "shelf-app") is yes


def test_follow_up_keeps_the_facts():
    first = [Message("user", "What does this project do?"), Message("assistant", "...")]
    assert is_overview_question([*first, Message("user", "for a 5 year old kid")])
    assert not is_overview_question([*first, Message("user", "explain app/main.py")])


def test_invented_folders_are_marked(project):
    store, meta, _ = project
    text = "Routes are in `app/routes/*.py` and `app/models/`, the code in `app/` and `app/*.py`, see `lib/x/` and `app/.../main.py`."
    assert [n for n, _ in unknown_names(text, store, meta["id"])] == ["app/routes/*.py", "app/models/"]
