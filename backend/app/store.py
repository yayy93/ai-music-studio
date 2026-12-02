"""Project persistence: one directory per project holding project.json and audio files."""

import json
import re
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

DATA_ROOT = Path(__file__).resolve().parent.parent / "data" / "projects"
DATA_ROOT.mkdir(parents=True, exist_ok=True)

_ID_RE = re.compile(r"^[a-z]+_[0-9a-f]{8}$")
_locks: dict[str, threading.RLock] = {}
_locks_guard = threading.Lock()


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def project_dir(pid: str) -> Path:
    if not _ID_RE.match(pid):
        raise KeyError(f"invalid project id {pid!r}")
    return DATA_ROOT / pid


def _lock(pid: str) -> threading.RLock:
    with _locks_guard:
        return _locks.setdefault(pid, threading.RLock())


def exists(pid: str) -> bool:
    try:
        return (project_dir(pid) / "project.json").exists()
    except KeyError:
        return False


def load(pid: str) -> dict:
    path = project_dir(pid) / "project.json"
    if not path.exists():
        raise KeyError(f"project {pid} not found")
    with _lock(pid):
        return json.loads(path.read_text())


def save(project: dict) -> None:
    pid = project["id"]
    path = project_dir(pid) / "project.json"
    project["updated_at"] = time.time()
    with _lock(pid):
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(project, indent=1))
        tmp.replace(path)


@contextmanager
def edit(pid: str):
    """Load-modify-save under the project lock. Nothing is saved if the block raises."""
    with _lock(pid):
        project = load(pid)
        yield project
        save(project)


def read_json(pid: str, name: str, default=None):
    path = project_dir(pid) / name
    return json.loads(path.read_text()) if path.exists() else default


def write_json(pid: str, name: str, data) -> None:
    path = project_dir(pid) / name
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data))
    tmp.replace(path)


def list_projects() -> list[dict]:
    out = []
    for d in DATA_ROOT.iterdir():
        f = d / "project.json"
        if f.exists():
            p = json.loads(f.read_text())
            out.append({"id": p["id"], "name": p["name"], "updated_at": p.get("updated_at", 0)})
    return sorted(out, key=lambda p: -p["updated_at"])
