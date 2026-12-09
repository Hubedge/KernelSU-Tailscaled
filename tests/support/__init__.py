from pathlib import Path


def replace_once(path: Path, old: str, new: str) -> None:
    """Inject a test change only while its source anchor remains unambiguous."""
    source = path.read_text()
    count = source.count(old)
    assert old and count == 1, f"{path}: expected one source fragment, found {count}: {old!r}"
    path.write_text(source.replace(old, new, 1))
