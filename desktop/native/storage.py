"""Private desktop profile and explicit, verified workspace-generation selection."""

import fcntl
import hashlib
import json
import os
import re
import stat
import tempfile
from pathlib import Path
from uuid import uuid4

from .build_identity import APP_ID as APP_ID  # noqa: PLC0414 - explicit public re-export


def private_directory(path: Path):
    path = path.absolute()
    # Inspect each existing component before mkdir/resolve can follow a symlink.
    for component in reversed((path, *path.parents)):
        if component.is_symlink():
            raise ValueError("Symbolic links are not allowed in desktop storage")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not path.is_dir() or path.stat().st_uid != os.getuid():
        raise ValueError("Desktop storage must be an owned directory")
    path.chmod(0o700)
    return path


def open_private(path: Path):
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    info = os.fstat(fd)
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_nlink != 1
    ):
        os.close(fd)
        raise ValueError("Unsafe desktop storage file")
    os.fchmod(fd, 0o600)
    return fd


def successor(selection):
    """One reserved UUIDv8 generation per stopped schema-5 predecessor."""
    Profile.validate_selection(selection)
    digest = hashlib.sha256(("CyrNava/schema-5-to-6/" + selection).encode()).hexdigest()
    return "workspaces/56c0" + digest[4:12] + "8" + digest[13:16] + "a" + digest[17:32]


def export_selection(root, selection):
    # Ordinary new/import/recovery generations use independent UUIDv4 keys.
    if not re.fullmatch(
        r"workspaces/56c0[0-9a-f]{8}8[0-9a-f]{3}a[0-9a-f]{15}", selection
    ):
        return selection
    marker = root / ("continuation-" + Path(selection).name + ".json")
    try:
        if marker.is_symlink() or marker.stat().st_size > 256:
            raise ValueError
        source = json.loads(marker.read_bytes())["source"]
        if (
            successor(source) == selection
            and (root / source / "engage.sqlite3").is_file()
            and (root / ("web-profile-" + Path(selection).name)).is_dir()
        ):
            return source
    except (OSError, ValueError, KeyError, TypeError):
        pass
    raise ValueError(
        "Missing or invalid workspace continuation. Preserve the profile for recovery."
    )


class Profile:
    def __init__(self, root: Path, *, recovery=False):
        self.root = private_directory(root)
        self.lock = open_private(self.root / ".instance.lock")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # Refuse unsafe pre-existing content, including SQLite sidecars and
            # Qt profile files. Same-user replacement races remain a host limit.
            for directory, dirs, files in os.walk(self.root, followlinks=False):
                for name in dirs + files:
                    path = Path(directory) / name
                    if path.is_symlink() or path.stat().st_uid != os.getuid():
                        raise ValueError("Unsafe existing desktop profile")
                    if path.is_dir():
                        path.chmod(0o700)
                    elif path.is_file():
                        fd = open_private(path)
                        os.close(fd)
                    else:
                        raise ValueError("Unexpected special file in desktop profile")
            self.selection = "workspace"
            pointer = self.root / "active-workspace.json"
            self.pointer_error = False
            if pointer.exists():
                try:
                    fd = open_private(pointer)
                    with os.fdopen(fd, "r") as stream:
                        value = json.loads(stream.read(1025))
                    if not isinstance(value, dict) or value.get("version") != 1:
                        raise ValueError("Unsupported workspace pointer")
                    self.selection = value.get("workspace")
                    self.validate_selection(self.selection)
                    export_selection(self.root, self.selection)
                    if not (self.root / self.selection / "engage.sqlite3").is_file():
                        raise ValueError("Selected workspace is missing")
                except (ValueError, TypeError, AttributeError):
                    if not recovery:
                        raise ValueError(
                            "Workspace pointer invalid; use backup and recovery"
                        ) from None
                    self.selection = "workspace"
                    self.pointer_error = True
            self.select_paths(self.selection)
            self.config = self.root / "desktop.json"
            fd = open_private(self.config)
            with os.fdopen(fd, "r") as stream:
                text = stream.read(1025)
            self.port = json.loads(text).get("port") if text else 0
            if type(self.port) is not int or not 0 <= self.port <= 65535:
                raise ValueError("Invalid desktop port configuration")
        except BaseException:
            os.close(self.lock)
            raise

    @staticmethod
    def validate_selection(selection):
        if not isinstance(selection, str) or not re.fullmatch(
            r"workspace|workspaces/[0-9a-f]{32}", selection
        ):
            raise ValueError("Invalid workspace selection")

    @property
    def export_selection(self):
        # Re-resolve on every lookup, including after a workspace switch.
        return export_selection(self.root, self.selection)

    def select_paths(self, selection):
        self.validate_selection(selection)
        self.selection = selection
        self.data = private_directory(self.root / selection)
        suffix = "" if selection == "workspace" else "-" + selection.split("/")[1]
        self.qt = private_directory(self.root / ("web-profile" + suffix))
        self.cache = private_directory(self.root / ("web-cache" + suffix))
        self.database = self.data / "engage.sqlite3"

    def activate_workspace(self, selection):
        """Caller retains instance lock. Validate before one atomic pointer change."""
        self.validate_selection(selection)
        from app.migration import SCHEMA, durable_json, inspect, migrate, pack

        source = self.root / selection
        summary = inspect(source)
        if summary["schema"] in (3, 4, 5):
            # Explicit recovery only. Never run migration against a retained generation.
            parent = private_directory(self.root / "workspaces")
            generation = uuid4().hex
            with tempfile.TemporaryDirectory(dir=self.root) as tmp:
                archive = Path(tmp) / "workspace.cyrnava"
                pack(source, archive)
                migrate(archive, parent / generation)
            selection = "workspaces/" + generation
            summary = inspect(self.root / selection)
        if summary["schema"] != SCHEMA:
            raise ValueError("Unsupported recovery workspace schema")
        suffix = "" if selection == "workspace" else "-" + selection.split("/")[1]
        export_selection(self.root, selection)
        private_directory(self.root / ("web-profile" + suffix))
        private_directory(self.root / ("web-cache" + suffix))
        durable_json(
            self.root / "active-workspace.json",
            {
                "version": 1,
                "workspace": selection,
            },
        )
        self.select_paths(selection)

    def remember_port(self, port):
        self.write_settings("desktop.json", {"version": 1, "port": port})
        self.port = port

    def write_settings(self, name, data):
        if name not in {"desktop.json", "display.json"}:
            raise ValueError("Unexpected desktop setting")
        temporary = self.root / ("." + name + ".new")
        fd = open_private(temporary)
        with os.fdopen(fd, "w") as stream:
            # fdopen does not truncate a longer staging file left by interruption.
            stream.truncate(0)
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, self.root / name)
        directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def close(self):
        if self.lock is not None:
            os.close(self.lock)
            self.lock = None
