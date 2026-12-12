"""Single-instance exclusive lock: exactly one process may act on the team token."""
import fcntl, os, sys
from . import config

_fh = None

def acquire_or_exit():
    global _fh
    config.RUN.mkdir(exist_ok=True)
    _fh = open(config.LOCK_PATH, "a+")
    try:
        fcntl.flock(_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.stderr.write("token.lock is held by another process - exiting.\n")
        sys.exit(3)
    _fh.seek(0); _fh.truncate(); _fh.write(str(os.getpid())); _fh.flush()
    return _fh

def is_held() -> bool:
    try:
        fh = open(config.LOCK_PATH, "a+")
    except OSError:
        return False
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        fh.close()
