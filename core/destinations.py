"""Operator registry and bounded administrator-owned destination metadata.

Paths are operator configuration, never accepted from forms or returned to HTTP.
Disposition additionally requires independent physical enrollment at move time;
registry validation alone never enrolls, opens or creates a storage root.
"""
import re
from pathlib import PurePosixPath


def validate_registry(value):
    if not isinstance(value, dict) or len(value) > 32:
        raise ValueError("Destination registry must be an object of at most 32 entries")
    for key, root in value.items():
        if not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9_-]{0,47}", key):
            raise ValueError("Invalid destination ID")
        if (not isinstance(root, str) or len(root) > 1024 or not root.startswith("/")
                or any(ord(c) < 32 or ord(c) == 127 for c in root)
                or ".." in PurePosixPath(root).parts or "\\" in root):
            raise ValueError("Invalid operator destination root")
    return value


def form_values(request, fields):
    if (request.content_type != "application/x-www-form-urlencoded"
            or set(request.POST) != set(fields)
            or any(len(request.POST.getlist(key)) != 1 for key in fields)):
        raise ValueError("Invalid form fields")
    data = request.POST.dict()
    if not re.fullmatch(r"0|[1-9][0-9]{0,9}", data["revision"]):
        raise ValueError("Invalid revision")
    return data


def valid_label(label):
    # Plain single-line display text, never a path, markup or control sequence.
    return (1 <= len(label) <= 80 and label == label.strip()
            and all(c.isprintable() for c in label)
            and not any(c in label for c in "/\\<>"))
