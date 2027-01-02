"""Keep Windows numeric metadata separate from the displayed candidate version."""
import re


def windows_numeric_version(version):
    match = re.fullmatch(r"([0-9]+)\.([0-9]+)\.([0-9]+)(?: RC[1-9][0-9]{0,2})?", version)
    if match is None:
        raise ValueError("Expected a numeric release or bounded RC version")
    parts = tuple(map(int, match.groups()))
    if any(part > 65535 for part in parts):
        raise ValueError("Windows version components must fit unsigned 16-bit fields")
    return ".".join(map(str, (*parts, 0)))


# Maintained stable identities; the old package remains independently reproducible.
STABLE_BACKEND_BY_RELEASE = {"windows-334-stable1": "3.3.4", "windows-335-stable1": "3.3.5", "windows-336-stable1": "3.3.6", "windows-337-stable1": "3.3.7", "windows-338-stable1": "3.3.8", "windows-339-stable1": "3.3.9", "windows-3310-stable1": "3.3.10", "windows-3311-stable1": "3.3.11", "windows-3312-stable1": "3.3.12", "windows-3313-stable1": "3.3.13", "windows-340-stable1": "3.4.0", "windows-341-stable1": "3.4.1"}
