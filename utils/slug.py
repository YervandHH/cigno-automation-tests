import re


def slug(text: str) -> str:
    return "".join(c.lower() if c.isalnum() else "-" for c in text).strip("-")


def param_id(text: str) -> str:
    """The deliverable tests' parametrize ids ("M&A Strategy" -> "m-a-strategy"). The control panel builds node ids
    from it, so both must use this one function."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
