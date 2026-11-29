import fancy_pdf_toolkit  # not installed and not on PyPI


def make_title(name: str) -> str:
    return fancy_pdf_toolkit.title(name)
