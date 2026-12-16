"""Functions and files an answer names must exist in the repository."""
import pytest

from app.services import repo_store as rs
from app.services.agent import run_chat
from app.services.llm import LLMProvider, Message
from app.services.name_check import mark_unknown_names, unknown_names

AUTH = '''import hashlib

class UserStore:
    def delete(self, user_id):
        return user_id

    def create_session(self, user_id):
        return hashlib.sha256(user_id).hexdigest()

    def end_session(self, token):
        pass


class Custom(Framework):
    def own(self):
        pass


class ChatStore:
    def delete_user(self, user_id):
        pass


def load_settings():
    pass
'''


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setattr(rs.settings, "data_dir", tmp_path)
    store = rs.RepoStore(tmp_path)
    meta = store.create("r", "zip", "r.zip")
    services = store.source_dir(meta["id"]) / "app" / "services"
    services.mkdir(parents=True)
    (services / "auth.py").write_text(AUTH)
    (services / "chats.py").write_text("class Other:\n    pass\n")
    return store, store.update(meta["id"], status="ready")


def check(project, answer):
    return dict(unknown_names(answer, project[0], project[1]["id"]))


def test_reported_case_wrong_method_name(project):
    """`delete_user` exists, but on ChatStore: searching the repository for the word is not enough."""
    text = "Call the existing service methods (`UserStore.delete_user`, `ChatStore.delete_user`)."
    assert check(project, text) == {"UserStore.delete_user": "UserStore.delete"}
    marked = mark_unknown_names(text, unknown_names(text, project[0], project[1]["id"]))
    assert "`UserStore.delete_user` ⚠" in marked and "closest real name is `UserStore.delete`" in marked
    assert "`ChatStore.delete_user` ⚠" not in marked


def test_wrong_files_functions_and_places(project):
    assert check(project, "See `app/services/chat.py`.") == {"app/services/chat.py": "app/services/chats.py"}
    assert check(project, "It calls `load_setting()` first.") == {"load_setting()": "load_settings"}
    assert check(project, "In `app/services/auth.py:UserStore.delete_user`.") == {
        "app/services/auth.py:UserStore.delete_user": "UserStore.delete"}
    # no helpful name: offer none rather than the opposite (create_session)
    assert check(project, "`UserStore.revoke_session` ends it.") == {"UserStore.revoke_session": None}


@pytest.mark.parametrize("text", [
    "`UserStore.delete`, `UserStore.create_session(user_id)`, `load_settings()`, `app/services/auth.py:4-6`",  # real
    "`app/services/auth.py:UserStore.delete` and `services/auth.py`",                                        # real
    "Uses `os.path.join`, `hashlib.sha256`, `print()`, `requests.get(url)` and `JSONResponse.render`",       # libraries
    "You could add `UserStore.rename_user` for that.",                                                       # an idea
    "Which file (e.g. `app/services/header.py`)?",                                                           # an example
    "`Custom.save` is inherited from the framework.",                                                        # may exist
    "`SecurityConfig.java`, `users.email`, `node_modules/x/app/index.js`, `/api/repos`",                     # not functions
    "Run `clean_all_rows()`:\n```python\ndef clean_all_rows():\n    pass\n```",                          # shown in the answer
    "```python\nUserStore.delete_user()\n```",                                                             # code blocks are left alone
])
def test_no_false_alarms(project, text):
    assert check(project, text) == {}


@pytest.mark.parametrize("mode, marked", [("ask", True), ("explain", True), ("sql", True), ("docs", False)])
def test_the_chat_answer_is_marked(project, mode, marked):
    class Wrong(LLMProvider):
        def embed(self, texts, task):
            return [[0.0] for _ in texts]

        def run_agent(self, *args):
            yield {"type": "answer", "content": "Call `UserStore.delete_user`."}

        complete_best = LLMProvider.complete_best

        def complete(self, system, user):
            return ""

    events = list(run_chat(project[1], [Message("user", "how?")], mode, project[0], None, Wrong()))
    assert ("Not found in this repository" in events[-1]["content"]) is marked
