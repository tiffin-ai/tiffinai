"""Project automation settings and the user's rework setting.

Whether the starting map goes along with every prompt, and how much guidance the hooks send by themselves,
belong to the project, so they are kept in `.context/settings.json` and shared with the repository. Whether edits are counted for `tiffinai rework`
is yours alone: it is kept in your home folder, where no repository can turn it back on.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from .project import CACHE_DIR, Project

SETTINGS_FILE = "settings.json"
MAP, REWORK, AUTO_IMPORT, DELIVERY = "map_with_prompts", "count_rework", "auto_import", "delivery"
# How much guidance the hooks send by themselves. Each is described in route.DELIVERIES.
DELIVERY_NAMES = ("legacy", "comprehensive", "balanced", "minimal", "enforcement-only")


def _load(path: Path) -> dict:
    """The settings in a file, {} if there is none. Raises ValueError if it can't be understood."""
    try:
        data = json.loads(path.read_text(encoding="utf-8") or "{}")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        raise ValueError(f"{path} can't be read as JSON. Fix it first ({error}).") from error
    if not isinstance(data, dict):
        raise ValueError(f"{path} must hold a JSON object. Fix it first.")
    return data


def _set(path: Path, key: str, value: bool | str) -> None:
    data = {**_load(path), key: value}
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(f"{path.name}.{os.getpid()}")
    part.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    part.replace(path)


def project_file(project: Project) -> Path:
    return project.context_dir / SETTINGS_FILE


def own_file(home: Path | None = None) -> Path:
    return (home or Path.home()) / CACHE_DIR / SETTINGS_FILE


def map_with_prompts(project: Project) -> bool:
    """Off unless the project turned it on."""
    try:
        return _load(project_file(project)).get(MAP) is True
    except ValueError:
        return False


def set_map_with_prompts(project: Project, on: bool) -> None:
    _set(project_file(project), MAP, on)


def delivery(project: Project) -> str:
    """How much guidance the hooks send by themselves: "legacy", as always, unless the project chose another."""
    try:
        value = _load(project_file(project)).get(DELIVERY)
    except ValueError:
        return "legacy"
    return value if value in DELIVERY_NAMES else "legacy"


def set_delivery(project: Project, name: str) -> None:
    if name not in DELIVERY_NAMES:
        raise ValueError(f"No such delivery: {name}. Choose one of {', '.join(DELIVERY_NAMES)}.")
    _set(project_file(project), DELIVERY, name)


def auto_import_enabled(project: Project) -> bool:
    try:
        return _load(project_file(project)).get(AUTO_IMPORT) is True
    except ValueError:
        return False


def configure_auto_import(project: Project, enabled: bool | None) -> None:
    path = project_file(project)
    current = _load(path).get(AUTO_IMPORT)
    if enabled is None:
        enabled = current if isinstance(current, bool) else True
    if current is not enabled:
        _set(path, AUTO_IMPORT, enabled)


def counting(home: Path | None = None) -> bool:
    """On unless you turned it off. A file that can't be read may say no, so it counts as a no."""
    try:
        return _load(own_file(home)).get(REWORK, True) is True
    except ValueError:
        return False


def set_counting(on: bool, home: Path | None = None) -> None:
    _set(own_file(home), REWORK, on)
