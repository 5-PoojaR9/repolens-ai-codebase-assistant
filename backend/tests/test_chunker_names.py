"""Every parsed language must give functions and classes their real names."""
import pytest

from app.services.chunker import _get_parser, chunk_file

CPP = """#ifndef SHOP_H
#define SHOP_H
namespace shop {
template <typename T> class Box : public Base {
 public:
  ~Box() {}
  int get() const { return v; }
  bool operator==(const Box& o) const { return true; }
};
int* Cart::total(std::vector<int> items) {
  return 0;
}
static const char& ref() { throw 1; }
template <typename T> T Box<T>::first() { return v; }
}
#endif
"""
C = """static char *name_of(struct user *u) {
  return u->n;
}
int add_two(int a) {
  return a;
}
int (*pick(int a))(int) {
  return 0;
}
"""
KOTLIN = """class Cart(val a: Int) {
  fun addTwo(a: Int): Int { return a }
  companion object { fun make() = Cart(1) }
}
fun String.shout(): String = this
object Config { fun load() {} }
"""
CASES = {
    "cpp": (CPP, {"Box", "Box.~Box", "Box.get", "Box.operator==", "Cart.total", "ref", "Box.first"}),
    "c": (C, {"name_of", "add_two", "pick"}),
    "kotlin": (KOTLIN, {"Cart", "Cart.addTwo", "Cart.make", "shout", "Config", "Config.load"}),
    "java": ("class A {\n  int addTwo(int a) {\n    return a;\n  }\n}\n", {"A", "A.addTwo"}),
    "csharp": ("class A {\n  int AddTwo(int a) {\n    return a;\n  }\n}\n", {"A", "A.AddTwo"}),
    "javascript": ("const addTwo = (a) => {\n  return a;\n};\n", {"addTwo"}),
    "typescript": ("function addTwo(a: number) {\n  return a;\n}\n", {"addTwo"}),
    "tsx": ("function AddTwo() {\n  return <p>x</p>;\n}\n", {"AddTwo"}),
    "go": ("package m\nfunc AddTwo(a int) int {\n  return a\n}\n", {"AddTwo"}),
    "rust": ("struct Cart;\nimpl Cart {\n  fn total(&self) -> i32 {\n    1\n  }\n}\n", {"Cart", "Cart.total"}),
    "ruby": ("class A\n  def add_two(a)\n    a\n  end\nend\n", {"A", "A.add_two"}),
    "php": ("<?php\nfunction addTwo($a) {\n  return $a;\n}\n", {"addTwo"}),
    "swift": ("func addTwo(a: Int) -> Int {\n  return a\n}\n", {"addTwo"}),
    "scala": ("object A {\n  def addTwo(a: Int): Int = {\n    a\n  }\n}\n", {"A", "A.addTwo"}),
}


@pytest.mark.parametrize("language", CASES)
def test_real_names(language):
    if _get_parser(language) is None:
        pytest.skip(f"no {language} grammar installed")
    source, expected = CASES[language]
    assert {c.symbol for c in chunk_file("a", source, language) if c.symbol} == expected
