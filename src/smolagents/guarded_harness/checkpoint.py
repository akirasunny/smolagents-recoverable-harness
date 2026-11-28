"""Compare recorded workspace inputs before reusing observations or approvals."""

import hashlib
import os
import stat
from pathlib import Path

from .sandbox import sensitive


def fingerprint(root):
    files = {}

    def unavailable(error):
        raise error

    # Read through directory descriptors so a symlink swap cannot redirect a fingerprint read.
    for directory, directories, names, parent in os.fwalk(root, onerror=unavailable):
        directories[:] = [name for name in directories if not sensitive(name)]
        for name in [*directories, *names]:
            if sensitive(name):
                continue
            key = str((Path(directory) / name).relative_to(root))
            mode = os.stat(name, dir_fd=parent, follow_symlinks=False).st_mode
            if stat.S_ISLNK(mode):
                files[key] = "link:" + os.readlink(name, dir_fd=parent)
            elif stat.S_ISREG(mode):
                digest = hashlib.sha256()
                fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
                with os.fdopen(fd, "rb") as stream:
                    if not stat.S_ISREG(os.fstat(fd).st_mode):
                        raise ValueError("Workspace changed during fingerprinting")
                    for chunk in iter(lambda: stream.read(131072), b""):
                        digest.update(chunk)
                files[key] = f"{mode}:{digest.hexdigest()}"
            else:
                files[key] = str(mode)
    return files


def invalidate(state, current):
    before = state["files"]
    changed = sorted(key for key in before.keys() | current.keys() if before.get(key) != current.get(key))
    for evidence in state["evidence"]:
        affected = (
            changed
            if evidence["dependencies"] is None
            else sorted(set(changed).intersection(evidence["dependencies"]))
        )
        if affected and evidence["valid"]:
            evidence.update(valid=False, changed=affected)
    state["files"] = current
    return changed
