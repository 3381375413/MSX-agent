"""Temporary work directories compatible with Windows restricted tokens.

On Windows, inherit the approved scratch parent's ACL. Python's 0700 mkdir
installs a private ACL that can exclude the restricted token which created it.
POSIX keeps TemporaryDirectory's private permissions.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import tempfile
import uuid


@contextmanager
def scratch_directory(*, prefix='msx-', dir=None):
    if os.name != 'nt':
        with tempfile.TemporaryDirectory(prefix=prefix, dir=dir) as name:
            yield name
        return
    if not prefix or any(char in prefix for char in ('/', '\\', ':', '\x00')):
        raise ValueError('Scratch prefix must be a plain filename prefix')
    parent = Path(dir if dir is not None else tempfile.gettempdir()).resolve(strict=True)
    # A unique, exclusive child inherits exactly the scratch parent's ACL.
    target = parent / (prefix + uuid.uuid4().hex)
    target.mkdir()
    resolved = target.resolve(strict=True)
    try:
        yield str(target)
    finally:
        # Verify the exact absolute child before recursive cleanup on Windows.
        if target.is_symlink() or target.is_junction() or target.resolve(strict=True) != resolved or resolved.parent != parent:
            raise RuntimeError('Scratch directory identity changed; cleanup refused')
        shutil.rmtree(target)
