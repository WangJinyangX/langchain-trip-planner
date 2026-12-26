"""Keep temporary Git repositories independent of the invoking checkout."""
from contextlib import contextmanager
import os
from unittest.mock import patch


@contextmanager
def isolated_git():
    # Git hooks can export the real Git directory and index even when cwd changes.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    with patch.dict(os.environ, env, clear=True):
        yield
