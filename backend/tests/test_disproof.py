"""Claims the AI really made about RepoLens's own code, all wrong, and true ones that must stay."""
import pytest

from app.services.disproof import python_names, why_wrong
from app.services.llm import ChatModel

CODE = '''import os
from app.db import Runner, Schemas

TOOLS = ["a"]


class Box:
    def __init__(self, runner: Runner, schemas: Schemas):
        self.x = runner


def make(rows):
    total = 0
    for r in rows:
        total += r
        last = r
    print(last)
    return totl


def steps():
    yield TOOLS


def go(latest, user):
    if not latest or latest["at"] <= 3:
        return None
    yield from steps()
    return latest["b"]


def wrong_use():
    other_steps()


def other_steps():
    yield 1
'''
LINE = {text.strip(): n for n, text in enumerate(CODE.splitlines(), 1)}


def check(line, title, claim, source=CODE, path="a.py"):
    at = next(n for n, text in enumerate(source.splitlines(), 1) if text.strip().startswith(line))
    return why_wrong(path, source, at, at, title, claim, {path: source.splitlines()})


def test_defined_names():
    assert "line 4" in check("yield TOOLS", "Undefined variable TOOLS", "TOOLS is referenced but not defined in this file.")
    assert "Runner" in check("class Box", "Missing imports for types", "Runner and Schemas are never imported in the file.")
    assert check("return totl", "Undefined variable", "The variable totl is not defined, total was meant.") is None
    assert check("print(last)", "Undefined name", "last is not defined when rows is empty (NameError).") is None
    assert python_names(CODE)[2] == {"totl"}
    assert python_names("from x import *\nprint(y)\n") is None and python_names("def (") is None


def test_none_checked_on_the_same_line():
    claim = "It reads latest without a check. If 'latest' is None there is a TypeError."
    assert "checks `latest` first" in check("if not latest", "Crash", claim)
    assert check('return latest["b"]', "Crash", claim) is None


@pytest.mark.parametrize("line, safe", [
    ("if (user != null && user.name) {", True), ("const n = user?.name;", True), ("if (!user || user.name) {", True),
    ("if (user == null || user.name.isEmpty()) {", True), ("return user.name && user.age;", False),
    ("if (user.name && user) {", False), ("if (!user && user.name) {", False), ("show(user.name);", False)])
def test_null_checks_in_other_languages(line, safe):
    reason = why_wrong("a.ts", line, 1, 1, "Null access", "It fails when user is null.", {})
    assert bool(reason) is safe
    assert why_wrong("a.ts", line, 1, 1, "Null access", "It fails when user.address is null.", {}) is None


def test_generators():
    src = CODE.replace("steps", "all_steps")
    say = "The function {} contains yield, so it is a generator, but it is called as a regular function."
    assert "all_steps" in check("yield TOOLS", "Generator", say.format("all_steps"), src)
    assert check("yield 1", "Generator", say.format("other_all_steps"), src) is None


CUSTOMER = """public class Customer {
    private int id;
    private String name;
    private Vehicle vehicle;
    public int getId() { return id; }
}
"""
CONTROLLER = """public class VehicleController {
    public ResponseEntity<Vehicle> update(@PathVariable int id, @RequestBody Vehicle changes) {
        if (changes.getCustomer() != null) {
            Customer customer = repo.findById(changes.getCustomer().getId()).orElse(null);
"""


def test_a_java_int_is_never_null():
    def java(claim, controller=CONTROLLER, **more):
        files = {"Customer.java": CUSTOMER.splitlines(), "VehicleController.java": controller.splitlines(),
                 **{f"{k}.java": v.splitlines() for k, v in more.items()}}
        return why_wrong("VehicleController.java", controller, 3, 3, "NullPointerRisk on Customer ID", claim, files)

    real = ("Null ID is not checked before calling findById, which throws. If the client sends a Customer object with a "
            "null id, findById(null) throws IllegalArgumentException, causing a 500 error.")     # reported for VSM
    assert "Customer.java, line 2" in java(real) and "`int`" in java(real)
    assert "never be null" in java("getId() returns null for a new customer.")
    assert java("The name is null when it is left out.") is None
    assert java("The id is null and the name is null.") is None            # one of them can be
    assert java("The id is null.", Order="class Order {\n    private Long id;\n}") is None
    assert java("The id is null.", CONTROLLER.replace("@PathVariable int id", "@RequestParam Integer id")) is None
    assert java("A null pointer exception happens here.") is None


class Model(ChatModel):
    def __init__(self, broken):
        super().__init__({"model": "big", "fallbacks": ["small"]})
        self.models, self.broken, self.asked = ["big", "small"], broken, []

    def _demote_seconds(self, e):
        return 1000

    def run_agent(self, *a):
        raise NotImplementedError

    def complete(self, system, user):
        def call(model):
            self.asked.append(model)
            if model in self.broken:
                raise RuntimeError("tokens per day")
            return model
        return self._with_fallback(call, lambda e: True)


def test_says_which_model_judged():
    assert Model([]).complete_best("", "") == ("big", True)
    assert Model(["big"]).complete_best("", "") == ("small", False)


def test_no_waiting_when_the_day_is_used_up():
    m = Model(["big", "small"])
    for _ in range(3):      # the later ones must fail at once too, with the real reason
        with pytest.raises(RuntimeError, match="per day"):
            m.complete("", "")
    assert m.asked == ["big", "small"]
