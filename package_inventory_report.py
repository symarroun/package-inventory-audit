#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


PROJECT_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT_DIR = PROJECT_DIR / "snapshots_v1"
TIMESTAMP_FORMAT = "%Y-%m-%dT%H-%M-%SZ"
MAX_CHANGE_NAMES_IN_SUMMARY = 20
MAX_DATED_PACKAGES_IN_SUMMARY = 15


@dataclass
class CommandResult:
    ok: bool
    stdout: str = ""
    stderr: str = ""
    error: str | None = None


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def isoformat(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def run_command(args: list[str]) -> CommandResult:
    try:
        completed = subprocess.run(args, capture_output=True, text=True, check=False)
    except Exception as exc:
        return CommandResult(ok=False, error=str(exc))
    return CommandResult(
        ok=completed.returncode == 0,
        stdout=completed.stdout,
        stderr=completed.stderr,
        error=None if completed.returncode == 0 else f"exit_code={completed.returncode}",
    )


def which(name: str) -> str | None:
    return shutil.which(name)


def stat_dates(path_value: str | Path | None) -> dict[str, Any]:
    if not path_value:
        return {
            "install_path": None,
            "first_seen_at": None,
            "first_seen_source": "unknown",
            "last_modified_at": None,
        }

    path = Path(path_value).expanduser()
    if not path.exists():
        return {
            "install_path": str(path),
            "first_seen_at": None,
            "first_seen_source": "path_missing",
            "last_modified_at": None,
        }

    stats = path.stat()
    birth = getattr(stats, "st_birthtime", None)
    first_seen = datetime.fromtimestamp(birth, tz=timezone.utc) if birth else datetime.fromtimestamp(stats.st_mtime, tz=timezone.utc)
    first_seen_source = "filesystem_birthtime" if birth else "filesystem_mtime"
    modified = datetime.fromtimestamp(stats.st_mtime, tz=timezone.utc)
    return {
        "install_path": str(path),
        "first_seen_at": isoformat(first_seen),
        "first_seen_source": first_seen_source,
        "last_modified_at": isoformat(modified),
    }


def load_json(text: str, default: Any) -> Any:
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return default


def normalize_package(
    *,
    manager: str,
    name: str,
    version: str | None,
    package_type: str,
    path_value: str | Path | None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload = {
        "name": name,
        "version": version,
        "manager": manager,
        "package_type": package_type,
    }
    payload.update(stat_dates(path_value))
    if extra:
        payload.update(extra)
    return payload


def collect_brew() -> tuple[dict[str, Any], dict[str, Any]]:
    manager_path = which("brew")
    base_formula = {"key": "brew_formula", "label": "Homebrew Formulae", "available": bool(manager_path), "packages": [], "errors": []}
    base_cask = {"key": "brew_cask", "label": "Homebrew Casks", "available": bool(manager_path), "packages": [], "errors": []}
    if not manager_path:
        return base_formula, base_cask

    info_result = run_command(["brew", "info", "--json=v2", "--installed"])
    prefix_result = run_command(["brew", "--prefix"])
    cellar_result = run_command(["brew", "--cellar"])
    prefix = prefix_result.stdout.strip() if prefix_result.ok else "/opt/homebrew"
    cellar = cellar_result.stdout.strip() if cellar_result.ok else os.path.join(prefix, "Cellar")

    if not info_result.ok:
        error = info_result.stderr.strip() or info_result.error or "brew info failed"
        base_formula["errors"].append(error)
        base_cask["errors"].append(error)
        return base_formula, base_cask

    payload = load_json(info_result.stdout, {})
    for formula in payload.get("formulae", []):
        installed = formula.get("installed", [])
        version = installed[-1].get("version") if installed else formula.get("versions", {}).get("stable")
        package_path = Path(cellar) / formula["name"]
        base_formula["packages"].append(
            normalize_package(
                manager="brew_formula",
                name=formula["name"],
                version=version,
                package_type="formula",
                path_value=package_path,
                extra={
                    "tap": formula.get("tap"),
                    "desc": formula.get("desc"),
                    "installed_count": len(installed),
                },
            )
        )

    for cask in payload.get("casks", []):
        package_path = Path(prefix) / "Caskroom" / cask["token"]
        base_cask["packages"].append(
            normalize_package(
                manager="brew_cask",
                name=cask["token"],
                version=cask.get("version"),
                package_type="cask",
                path_value=package_path,
                extra={"desc": cask.get("desc"), "full_name": cask.get("full_name")},
            )
        )

    return base_formula, base_cask


def collect_npm_like(manager_key: str, label: str, exec_name: str, root_args: list[str], list_args: list[str]) -> dict[str, Any]:
    manager = {"key": manager_key, "label": label, "available": bool(which(exec_name)), "packages": [], "errors": []}
    if not manager["available"]:
        return manager

    root_result = run_command(root_args)
    list_result = run_command(list_args)
    root_path = root_result.stdout.strip() if root_result.ok else None

    if not list_result.ok:
        manager["errors"].append(list_result.stderr.strip() or list_result.error or f"{exec_name} list failed")
        return manager

    payload = load_json(list_result.stdout, {})
    dependencies = payload.get("dependencies", {}) if isinstance(payload, dict) else {}
    for name, meta in sorted(dependencies.items()):
        package_path = Path(root_path) / name if root_path else None
        manager["packages"].append(
            normalize_package(
                manager=manager_key,
                name=name,
                version=meta.get("version"),
                package_type="global",
                path_value=package_path,
            )
        )
    return manager


def collect_yarn() -> dict[str, Any]:
    manager = {"key": "yarn_global", "label": "Yarn Global", "available": bool(which("yarn")), "packages": [], "errors": []}
    if not manager["available"]:
        return manager

    dir_result = run_command(["yarn", "global", "dir"])
    if not dir_result.ok:
        manager["errors"].append(dir_result.stderr.strip() or dir_result.error or "yarn global dir failed")
        return manager

    node_modules_dir = Path(dir_result.stdout.strip()) / "node_modules"
    if not node_modules_dir.exists():
        return manager

    for entry in sorted(node_modules_dir.iterdir(), key=lambda item: item.name.lower()):
        if entry.name in {".bin"}:
            continue
        if entry.name.startswith("@") and entry.is_dir():
            for scoped in sorted(entry.iterdir(), key=lambda item: item.name.lower()):
                version = package_json_version(scoped / "package.json")
                manager["packages"].append(
                    normalize_package(
                        manager="yarn_global",
                        name=f"{entry.name}/{scoped.name}",
                        version=version,
                        package_type="global",
                        path_value=scoped,
                    )
                )
        else:
            version = package_json_version(entry / "package.json")
            manager["packages"].append(
                normalize_package(
                    manager="yarn_global",
                    name=entry.name,
                    version=version,
                    package_type="global",
                    path_value=entry,
                )
            )
    return manager


def package_json_version(path: Path) -> str | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text()).get("version")
    except Exception:
        return None


def collect_pip(exec_name: str, manager_key: str, label: str) -> dict[str, Any]:
    manager = {"key": manager_key, "label": label, "available": bool(which(exec_name)), "packages": [], "errors": []}
    if not manager["available"]:
        return manager

    list_result = run_command([exec_name, "list", "--format=json"])
    if not list_result.ok:
        manager["errors"].append(list_result.stderr.strip() or list_result.error or f"{exec_name} list failed")
        return manager

    packages = load_json(list_result.stdout, [])
    for item in packages:
        show_result = run_command([exec_name, "show", item["name"]])
        location = None
        if show_result.ok:
            location = parse_pip_show_location(show_result.stdout, item["name"], item["version"])
        manager["packages"].append(
            normalize_package(
                manager=manager_key,
                name=item["name"],
                version=item["version"],
                package_type="python",
                path_value=location,
            )
        )
    return manager


def parse_pip_show_location(stdout: str, package_name: str, version: str) -> str | None:
    location = None
    for line in stdout.splitlines():
        if line.startswith("Location: "):
            location = line.split(": ", 1)[1].strip()
            break
    if not location:
        return None
    candidates = [
        Path(location) / package_name,
        Path(location) / f"{package_name}.py",
        Path(location) / f"{package_name.replace('-', '_')}.py",
        Path(location) / package_name.replace("-", "_"),
        Path(location) / f"{package_name}-{version}.dist-info",
        Path(location) / f"{package_name.replace('-', '_')}-{version}.dist-info",
    ]
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return location


def collect_uv_tools() -> dict[str, Any]:
    manager = {"key": "uv_tools", "label": "uv Tools", "available": bool(which("uv")), "packages": [], "errors": []}
    if not manager["available"]:
        return manager

    result = run_command(["uv", "tool", "list"])
    if not result.ok:
        manager["errors"].append(result.stderr.strip() or result.error or "uv tool list failed")
        return manager

    for raw_line in result.stdout.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("-") or line.startswith("Tools"):
            continue
        name = line.split()[0]
        version = None
        for part in line.split():
            if part.startswith("v") and len(part) > 1 and part[1].isdigit():
                version = part[1:]
                break
        tool_path = Path.home() / ".local" / "bin" / name
        manager["packages"].append(
            normalize_package(
                manager="uv_tools",
                name=name,
                version=version,
                package_type="tool",
                path_value=tool_path,
            )
        )
    return manager


def collect_gem() -> dict[str, Any]:
    manager = {"key": "gem", "label": "RubyGems", "available": bool(which("gem")), "packages": [], "errors": []}
    if not manager["available"]:
        return manager

    gemdir_result = run_command(["gem", "env", "gemdir"])
    list_result = run_command(["gem", "list", "--local"])
    gemdir = gemdir_result.stdout.strip() if gemdir_result.ok else None
    if not list_result.ok:
        manager["errors"].append(list_result.stderr.strip() or list_result.error or "gem list failed")
        return manager

    for line in list_result.stdout.splitlines():
        if " (" not in line:
            continue
        name, version_blob = line.split(" (", 1)
        version = version_blob.rstrip(")").split(",")[0].strip()
        package_path = None
        if gemdir and not version.startswith("default:"):
            package_path = Path(gemdir) / "gems" / f"{name}-{version}"
        manager["packages"].append(
            normalize_package(
                manager="gem",
                name=name.strip(),
                version=version,
                package_type="gem",
                path_value=package_path,
            )
        )
    return manager


def collect_cargo() -> dict[str, Any]:
    manager = {"key": "cargo", "label": "Cargo Installs", "available": bool(which("cargo")), "packages": [], "errors": []}
    if not manager["available"]:
        return manager

    result = run_command(["cargo", "install", "--list"])
    if not result.ok:
        manager["errors"].append(result.stderr.strip() or result.error or "cargo install --list failed")
        return manager

    cargo_bin = Path.home() / ".cargo" / "bin"
    for raw_line in result.stdout.splitlines():
        line = raw_line.rstrip()
        if not line or line.startswith(" "):
            continue
        if " v" not in line:
            continue
        name_version = line.rstrip(":")
        name, version = name_version.split(" v", 1)
        package_path = cargo_bin / name
        manager["packages"].append(
            normalize_package(
                manager="cargo",
                name=name.strip(),
                version=version.strip(),
                package_type="binary",
                path_value=package_path,
            )
        )
    return manager


def collect_go_binaries() -> dict[str, Any]:
    manager = {"key": "go_binaries", "label": "Go Binaries", "available": bool(which("go")), "packages": [], "errors": []}
    if not manager["available"]:
        return manager

    gopath_result = run_command(["go", "env", "GOPATH"])
    if not gopath_result.ok:
        manager["errors"].append(gopath_result.stderr.strip() or gopath_result.error or "go env GOPATH failed")
        return manager

    bin_dir = Path(gopath_result.stdout.strip()) / "bin"
    if not bin_dir.exists():
        return manager

    for entry in sorted(bin_dir.iterdir(), key=lambda item: item.name.lower()):
        if entry.is_file() and os.access(entry, os.X_OK):
            manager["packages"].append(
                normalize_package(
                    manager="go_binaries",
                    name=entry.name,
                    version=None,
                    package_type="binary",
                    path_value=entry,
                )
            )
    return manager


def collect_mas() -> dict[str, Any]:
    manager = {"key": "mas", "label": "Mac App Store (mas)", "available": bool(which("mas")), "packages": [], "errors": []}
    if not manager["available"]:
        return manager

    result = run_command(["mas", "list"])
    if not result.ok:
        manager["errors"].append(result.stderr.strip() or result.error or "mas list failed")
        return manager

    for raw_line in result.stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split(" ", 1)
        if len(parts) != 2:
            continue
        app_id, rest = parts
        if " (" in rest:
            name, version_blob = rest.rsplit(" (", 1)
            version = version_blob.rstrip(")")
        else:
            name, version = rest, None
        manager["packages"].append(
            normalize_package(
                manager="mas",
                name=name,
                version=version,
                package_type="app",
                path_value=None,
                extra={"app_store_id": app_id},
            )
        )
    return manager


def collect_all_managers() -> list[dict[str, Any]]:
    managers: list[dict[str, Any]] = []
    brew_formula, brew_cask = collect_brew()
    managers.extend([brew_formula, brew_cask])
    managers.append(collect_npm_like("npm_global", "npm Global", "npm", ["npm", "root", "-g"], ["npm", "ls", "-g", "--depth=0", "--json"]))
    managers.append(collect_npm_like("pnpm_global", "pnpm Global", "pnpm", ["pnpm", "root", "-g"], ["pnpm", "ls", "-g", "--depth=-1", "--json"]))
    managers.append(collect_yarn())
    managers.append(collect_pip("pip3", "pip3", "pip3 Packages"))
    managers.append(collect_pip("pip", "pip", "pip Packages"))
    managers.append(collect_uv_tools())
    managers.append(collect_gem())
    managers.append(collect_cargo())
    managers.append(collect_go_binaries())
    managers.append(collect_mas())

    for manager in managers:
        manager["count"] = len(manager["packages"])
        manager["status"] = "available" if manager["available"] else "not_installed"
        if manager["available"] and manager["errors"]:
            manager["status"] = "error"
        manager["packages"] = sorted(manager["packages"], key=lambda item: item["name"].lower())
    return managers


def compare_snapshots(previous: dict[str, Any] | None, current: dict[str, Any]) -> dict[str, Any]:
    if not previous:
        return {
            "previous_snapshot": None,
            "added_count": 0,
            "removed_count": 0,
            "version_changed_count": 0,
            "by_manager": {},
        }

    previous_managers = {item["key"]: item for item in previous.get("managers", [])}
    current_managers = {item["key"]: item for item in current.get("managers", [])}
    by_manager: dict[str, Any] = {}
    added_total = 0
    removed_total = 0
    version_changed_total = 0

    for manager_key in sorted(set(previous_managers) | set(current_managers)):
        previous_packages = {pkg["name"]: pkg for pkg in previous_managers.get(manager_key, {}).get("packages", [])}
        current_packages = {pkg["name"]: pkg for pkg in current_managers.get(manager_key, {}).get("packages", [])}
        added_names = sorted(set(current_packages) - set(previous_packages))
        removed_names = sorted(set(previous_packages) - set(current_packages))
        common_names = sorted(set(current_packages) & set(previous_packages))
        version_changed = []
        for name in common_names:
            previous_version = previous_packages[name].get("version")
            current_version = current_packages[name].get("version")
            if previous_version != current_version:
                version_changed.append(
                    {
                        "name": name,
                        "previous_version": previous_version,
                        "current_version": current_version,
                    }
                )

        by_manager[manager_key] = {
            "added": [current_packages[name] for name in added_names],
            "removed": [previous_packages[name] for name in removed_names],
            "version_changed": version_changed,
        }
        added_total += len(added_names)
        removed_total += len(removed_names)
        version_changed_total += len(version_changed)

    return {
        "previous_snapshot": previous.get("snapshot_file"),
        "added_count": added_total,
        "removed_count": removed_total,
        "version_changed_count": version_changed_total,
        "by_manager": by_manager,
    }


def load_previous_snapshot(output_dir: Path) -> dict[str, Any] | None:
    snapshot_files = sorted(output_dir.glob("*/snapshot_*.json"))
    if not snapshot_files:
        snapshot_files = sorted(output_dir.glob("snapshot_*.json"))
    if not snapshot_files:
        return None
    latest = snapshot_files[-1]
    try:
        return json.loads(latest.read_text())
    except Exception:
        return None


def build_snapshot(managers: list[dict[str, Any]], output_dir: Path) -> dict[str, Any]:
    generated_at = now_utc()
    snapshot = {
        "generated_at": isoformat(generated_at),
        "snapshot_file": None,
        "host": {
            "hostname": socket.gethostname(),
            "platform": platform.platform(),
            "python_version": sys.version.split()[0],
        },
        "summary": {
            "manager_count": len(managers),
            "available_manager_count": sum(1 for manager in managers if manager["available"]),
            "total_package_count": sum(manager["count"] for manager in managers),
        },
        "managers": managers,
    }
    previous = load_previous_snapshot(output_dir)
    snapshot["comparison_to_previous"] = compare_snapshots(previous, snapshot)
    return snapshot


def flatten_packages(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for manager in snapshot["managers"]:
        for package in manager["packages"]:
            rows.append(
                {
                    "generated_at": snapshot["generated_at"],
                    "manager_key": manager["key"],
                    "manager_label": manager["label"],
                    "manager_status": manager["status"],
                    "name": package.get("name"),
                    "version": package.get("version"),
                    "package_type": package.get("package_type"),
                    "install_path": package.get("install_path"),
                    "first_seen_at": package.get("first_seen_at"),
                    "first_seen_source": package.get("first_seen_source"),
                    "last_modified_at": package.get("last_modified_at"),
                }
            )
    return rows


def flatten_changes(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    comparison = snapshot["comparison_to_previous"]
    for manager_key, delta in comparison["by_manager"].items():
        for package in delta["added"]:
            rows.append(
                {
                    "generated_at": snapshot["generated_at"],
                    "manager_key": manager_key,
                    "change_type": "added",
                    "name": package.get("name"),
                    "previous_version": None,
                    "current_version": package.get("version"),
                    "install_path": package.get("install_path"),
                    "first_seen_at": package.get("first_seen_at"),
                }
            )
        for package in delta["removed"]:
            rows.append(
                {
                    "generated_at": snapshot["generated_at"],
                    "manager_key": manager_key,
                    "change_type": "removed",
                    "name": package.get("name"),
                    "previous_version": package.get("version"),
                    "current_version": None,
                    "install_path": package.get("install_path"),
                    "first_seen_at": package.get("first_seen_at"),
                }
            )
        for item in delta["version_changed"]:
            rows.append(
                {
                    "generated_at": snapshot["generated_at"],
                    "manager_key": manager_key,
                    "change_type": "version_changed",
                    "name": item.get("name"),
                    "previous_version": item.get("previous_version"),
                    "current_version": item.get("current_version"),
                    "install_path": None,
                    "first_seen_at": None,
                }
            )
    return rows


def summarize_date_extremes(snapshot: dict[str, Any]) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    dated_packages = []
    for manager in snapshot["managers"]:
        for package in manager["packages"]:
            first_seen = package.get("first_seen_at")
            if first_seen:
                dated_packages.append(
                    {
                        "manager_key": manager["key"],
                        "manager_label": manager["label"],
                        "name": package.get("name"),
                        "version": package.get("version"),
                        "first_seen_at": first_seen,
                    }
                )
    if not dated_packages:
        return None, None
    sorted_packages = sorted(dated_packages, key=lambda item: item["first_seen_at"])
    return sorted_packages[0], sorted_packages[-1]


def summarize_dated_packages(snapshot: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    dated_packages = []
    for manager in snapshot["managers"]:
        for package in manager["packages"]:
            first_seen = package.get("first_seen_at")
            if first_seen:
                dated_packages.append(
                    {
                        "manager_key": manager["key"],
                        "manager_label": manager["label"],
                        "name": package.get("name"),
                        "version": package.get("version"),
                        "first_seen_at": first_seen,
                    }
                )
    sorted_packages = sorted(dated_packages, key=lambda item: item["first_seen_at"])
    oldest = sorted_packages[:MAX_DATED_PACKAGES_IN_SUMMARY]
    newest = list(reversed(sorted_packages[-MAX_DATED_PACKAGES_IN_SUMMARY:]))
    return oldest, newest


def render_summary_text(snapshot: dict[str, Any]) -> str:
    lines: list[str] = []
    comparison = snapshot["comparison_to_previous"]
    oldest, newest = summarize_date_extremes(snapshot)
    oldest_packages, newest_packages = summarize_dated_packages(snapshot)

    lines.append("Package Inventory Snapshot")
    lines.append(f"Generated at: {snapshot['generated_at']}")
    lines.append(f"Hostname: {snapshot['host']['hostname']}")
    lines.append(f"Platform: {snapshot['host']['platform']}")
    lines.append("")
    lines.append("Totals")
    lines.append(f"- Package managers tracked: {snapshot['summary']['manager_count']}")
    lines.append(f"- Package managers available: {snapshot['summary']['available_manager_count']}")
    lines.append(f"- Total packages found: {snapshot['summary']['total_package_count']}")
    lines.append("")
    lines.append("Managers")
    for manager in snapshot["managers"]:
        error_suffix = f" | errors={len(manager['errors'])}" if manager["errors"] else ""
        lines.append(f"- {manager['label']}: status={manager['status']}, count={manager['count']}{error_suffix}")

    lines.append("")
    lines.append("Comparison to Previous Snapshot")
    lines.append(f"- Previous snapshot: {comparison['previous_snapshot'] or 'none'}")
    lines.append(f"- Added packages: {comparison['added_count']}")
    lines.append(f"- Removed packages: {comparison['removed_count']}")
    lines.append(f"- Version changes: {comparison['version_changed_count']}")
    for manager_key, delta in comparison["by_manager"].items():
        if not (delta["added"] or delta["removed"] or delta["version_changed"]):
            continue
        lines.append(
            f"- {manager_key}: added={len(delta['added'])}, removed={len(delta['removed'])}, version_changed={len(delta['version_changed'])}"
        )

    lines.append("")
    lines.append("Date Snapshot")
    if oldest:
        lines.append(
            f"- Oldest inferred package: {oldest['name']} ({oldest['version']}) via {oldest['manager_label']} at {oldest['first_seen_at']}"
        )
    else:
        lines.append("- Oldest inferred package: none")
    if newest:
        lines.append(
            f"- Newest inferred package: {newest['name']} ({newest['version']}) via {newest['manager_label']} at {newest['first_seen_at']}"
        )
    else:
        lines.append("- Newest inferred package: none")

    lines.append("")
    lines.append(f"Oldest Inferred Packages ({len(oldest_packages)} shown)")
    if oldest_packages:
        for item in oldest_packages:
            lines.append(
                f"- {item['first_seen_at']} | {item['manager_label']} | {item['name']} | version={item['version']}"
            )
    else:
        lines.append("- none")

    lines.append("")
    lines.append(f"Newest Inferred Packages ({len(newest_packages)} shown)")
    if newest_packages:
        for item in newest_packages:
            lines.append(
                f"- {item['first_seen_at']} | {item['manager_label']} | {item['name']} | version={item['version']}"
            )
    else:
        lines.append("- none")

    if comparison["added_count"] or comparison["removed_count"] or comparison["version_changed_count"]:
        lines.append("")
        lines.append("Change Details")
        for manager_key, delta in comparison["by_manager"].items():
            if not (delta["added"] or delta["removed"] or delta["version_changed"]):
                continue
            if delta["added"]:
                added_names = ", ".join(pkg["name"] for pkg in delta["added"][:MAX_CHANGE_NAMES_IN_SUMMARY])
                suffix = " ..." if len(delta["added"]) > MAX_CHANGE_NAMES_IN_SUMMARY else ""
                lines.append(f"- {manager_key} added: {added_names}{suffix}")
            if delta["removed"]:
                removed_names = ", ".join(pkg["name"] for pkg in delta["removed"][:MAX_CHANGE_NAMES_IN_SUMMARY])
                suffix = " ..." if len(delta["removed"]) > MAX_CHANGE_NAMES_IN_SUMMARY else ""
                lines.append(f"- {manager_key} removed: {removed_names}{suffix}")
            if delta["version_changed"]:
                changed_names = ", ".join(item["name"] for item in delta["version_changed"][:MAX_CHANGE_NAMES_IN_SUMMARY])
                suffix = " ..." if len(delta["version_changed"]) > MAX_CHANGE_NAMES_IN_SUMMARY else ""
                lines.append(f"- {manager_key} version changed: {changed_names}{suffix}")

    return "\n".join(lines) + "\n"


def write_csv(path: Path, rows: list[dict[str, Any]], fieldnames: list[str]) -> None:
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def write_exports(snapshot: dict[str, Any], output_dir: Path) -> dict[str, Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = now_utc().strftime(TIMESTAMP_FORMAT)
    export_dir = output_dir / f"export_{timestamp}"
    export_dir.mkdir(parents=True, exist_ok=True)

    json_path = export_dir / f"snapshot_{timestamp}.json"
    txt_path = export_dir / f"summary_{timestamp}.txt"
    packages_csv_path = export_dir / f"packages_{timestamp}.csv"
    changes_csv_path = export_dir / f"changes_{timestamp}.csv"

    snapshot["snapshot_file"] = str(json_path)
    json_path.write_text(json.dumps(snapshot, indent=2, sort_keys=False))
    txt_path.write_text(render_summary_text(snapshot))

    package_rows = flatten_packages(snapshot)
    change_rows = flatten_changes(snapshot)
    write_csv(
        packages_csv_path,
        package_rows,
        [
            "generated_at",
            "manager_key",
            "manager_label",
            "manager_status",
            "name",
            "version",
            "package_type",
            "install_path",
            "first_seen_at",
            "first_seen_source",
            "last_modified_at",
        ],
    )
    write_csv(
        changes_csv_path,
        change_rows,
        [
            "generated_at",
            "manager_key",
            "change_type",
            "name",
            "previous_version",
            "current_version",
            "install_path",
            "first_seen_at",
        ],
    )
    return {
        "export_dir": export_dir,
        "json": json_path,
        "txt": txt_path,
        "packages_csv": packages_csv_path,
        "changes_csv": changes_csv_path,
    }


def print_terminal_summary(snapshot: dict[str, Any]) -> None:
    print(render_summary_text(snapshot), end="")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Inventory common package managers and write a snapshot JSON report.")
    parser.add_argument(
        "--output-dir",
        default=str(DEFAULT_OUTPUT_DIR),
        help="Directory where JSON snapshots are written.",
    )
    parser.add_argument(
        "--no-write",
        action="store_true",
        help="Collect and print the snapshot without writing a JSON file.",
    )
    parser.add_argument(
        "--print-json",
        action="store_true",
        help="Also print the full snapshot JSON to stdout.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    output_dir = Path(args.output_dir).expanduser()
    managers = collect_all_managers()
    snapshot = build_snapshot(managers, output_dir)

    if args.no_write:
        print_terminal_summary(snapshot)
        if args.print_json:
            print("")
            print(json.dumps(snapshot, indent=2, sort_keys=False))
        return 0

    export_paths = write_exports(snapshot, output_dir)
    print_terminal_summary(snapshot)
    if args.print_json:
        print("")
        print(json.dumps(snapshot, indent=2, sort_keys=False))
    print("")
    print(f"Export folder written to: {export_paths['export_dir']}")
    print(f"Snapshot written to: {export_paths['json']}")
    print(f"Summary written to: {export_paths['txt']}")
    print(f"Package CSV written to: {export_paths['packages_csv']}")
    print(f"Change CSV written to: {export_paths['changes_csv']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
