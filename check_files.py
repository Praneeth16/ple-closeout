"""Read-only checks run inside the task container, using only the standard library."""

import json
import sys
import zipfile
import zlib
from pathlib import Path


def check(path, members):
    if not path.is_file():
        return "missing or not a file"
    if not path.stat().st_size:
        return "empty file"
    if not members and path.suffix.lower() != ".zip":
        return None
    with zipfile.ZipFile(path) as archive:
        files = [item for item in archive.infolist() if not item.is_dir()]
        if not any(item.file_size for item in files):
            return "no nonempty files in archive"
        names = {item.filename for item in files}
        if len(names) != len(files):
            return "duplicate file names in archive"
        missing = set(members) - {item.filename for item in files if item.file_size}
        if missing:
            return f"missing or empty archive members: {sorted(missing)}"
        corrupt = archive.testzip()
        if corrupt is not None:
            return f"bad checksum: {corrupt}"
    return None


if __name__ == "__main__":
    for item in json.loads(sys.argv[1]):
        path = Path(item["path"])
        try:
            issue = check(path, item.get("members", []))
        except (OSError, zipfile.BadZipFile, RuntimeError, EOFError, zlib.error) as exc:
            issue = str(exc) or type(exc).__name__
        if issue:
            print(f"{path}: {issue}")
