import re


def slugify(title: str) -> str:
    """Turn a title into a URL slug: lowercase words joined by single hyphens."""
    words = re.split(r" ", title.strip().lower())
    return "-".join(words)
