#!/usr/bin/env python3
"""Check the application's dependency closure in the selected runtime Python.

The supported Pi environment includes Debian's system site-packages. Unrelated
OS utilities and type stubs must not turn a code update into a pip repair job.
Missing or incompatible application dependencies still fail the update.
"""

import argparse
from importlib import metadata
from pathlib import Path
import sys

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def check_requirements(path, distribution=metadata.distribution):
    pending = []
    for line in Path(path).read_text().splitlines():
        line = line.split(" #", 1)[0].strip()
        if line and not line.startswith("#"):
            pending.append((Requirement(line), "application", frozenset()))
    visited = set()
    problems = set()
    while pending:
        requirement, parent, parent_extras = pending.pop()
        if requirement.marker and not any(
            requirement.marker.evaluate({"extra": extra})
            for extra in {"", *parent_extras}
        ):
            continue
        try:
            installed = distribution(requirement.name)
        except metadata.PackageNotFoundError:
            problems.add(f"{parent} requires {requirement}: not installed")
            continue
        if requirement.specifier and installed.version not in requirement.specifier:
            problems.add(
                f"{parent} requires {requirement}: installed {installed.version}"
            )
        key = (canonicalize_name(requirement.name), frozenset(requirement.extras))
        if key in visited:
            continue
        visited.add(key)
        pending.extend(
            (Requirement(child), requirement.name, key[1])
            for child in installed.requires or []
        )
    return sorted(problems)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 13):
        print("MFNavis updates require Trixie with Python 3.13.", file=sys.stderr)
        return 1
    filename = "requirements-trixie.txt"
    problems = check_requirements(args.repo / "python" / filename)
    if problems:
        print(f"Runtime dependencies failed in {sys.executable}:", file=sys.stderr)
        print("\n".join(problems), file=sys.stderr)
        return 1
    print(f"Application dependencies verified in {sys.executable} ({filename})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
