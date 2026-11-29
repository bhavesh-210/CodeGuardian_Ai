from textutils import slugify


def test_simple_title():
    assert slugify("Hello World") == "hello-world"


def test_strips_outer_spaces():
    assert slugify("  Python Tips ") == "python-tips"
