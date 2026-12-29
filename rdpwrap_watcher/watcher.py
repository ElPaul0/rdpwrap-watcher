"""Core watcher logic: version check, Seba ini, manual drop folder, PR inis."""

from __future__ import annotations

import ctypes
import hashlib
import os
import socket
import subprocess
import sys
import time
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import requests
import yaml

from .config import load_config, resolve_paths
from .ntfy import NtfyClient

MARK_OK = "(traité) "
MARK_FAIL = "(échec) "
_MARK_PREFIXES = ("(traité)", "(échec)")


@dataclass
class WatchResult:
    updated: bool
    reinstalled: bool
    message: str


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def decode_ini(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def has_section(text: str, name: str) -> bool:
    header = f"[{name}]"
    return any(line.strip() == header for line in text.splitlines())


def ini_supports(text: str, version: str) -> bool:
    return has_section(text, version) and has_section(text, f"{version}-SLInit")


def is_full_rdpwrap_ini(text: str) -> bool:
    return has_section(text, "Main") and has_section(text, "PatchCodes")


def extract_section(text: str, name: str) -> str | None:
    lines = text.splitlines()
    header = f"[{name}]"
    start = None
    for index, line in enumerate(lines):
        if line.strip() == header:
            start = index
            break
    if start is None:
        return None
    end = len(lines)
    for index in range(start + 1, len(lines)):
        stripped = lines[index].strip()
        if stripped.startswith("[") and stripped.endswith("]") and "]" not in stripped[1:-1]:
            end = index
            break
    return "\n".join(lines[start:end]).rstrip() + "\n"


def merge_sections(base_text: str, extra_text: str, version: str) -> str | None:
    """Append the version sections from a partial ini onto a full ini."""
    result = base_text
    if result and not result.endswith("\n"):
        result += "\n"
    for name in (version, f"{version}-SLInit"):
        section = extract_section(extra_text, name)
        if section is None:
            return None
        if has_section(result, name):
            continue
        if result and not result.endswith("\n"):
            result += "\n"
        result += "\n" + section
    if not ini_supports(result, version):
        return None
    return result


def candidate_bytes(base: bytes, dropped: bytes, version: str) -> bytes | None:
    """Return the ini to install from a dropped file, or None if it does not match."""
    dropped_text = decode_ini(dropped)
    if not ini_supports(dropped_text, version):
        return None
    if is_full_rdpwrap_ini(dropped_text):
        if dropped.startswith((b"\xff\xfe", b"\xfe\xff")):
            return dropped_text.encode("utf-8")
        return dropped
    if base and ini_supports(decode_ini(base), version):
        return None
    merged = merge_sections(decode_ini(base), dropped_text, version)
    if merged is None:
        return None
    return merged.encode("utf-8")


def is_marked(name: str) -> bool:
    folded = name.casefold()
    return folded.startswith(tuple(prefix.casefold() for prefix in _MARK_PREFIXES))


def list_pending_ini(folder: Path) -> list[Path]:
    if not folder.exists():
        return []
    files = [
        path
        for path in folder.iterdir()
        if path.is_file() and path.suffix.lower() == ".ini" and not is_marked(path.name)
    ]
    return sorted(files, key=lambda path: path.stat().st_mtime)


def marked_path(path: Path, prefix: str) -> Path:
    candidate = path.with_name(prefix + path.name)
    if not candidate.exists():
        return candidate
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return path.with_name(f"{prefix}{path.stem}-{stamp}{path.suffix}")


def mark_manual_file(path: Path, prefix: str) -> Path:
    target = marked_path(path, prefix)
    path.rename(target)
    return target


def should_notify_unsupported(scheduled: bool, already_notified: str | None, version: str) -> bool:
    if not scheduled:
        return True
    return already_notified != version


def download_source(url: str, timeout: float = 30.0) -> bytes:
    response = requests.get(url, timeout=timeout)
    response.raise_for_status()
    return response.content


def termsrv_fixed_version(dll_path: Path | None = None) -> str:
    """Return the numeric file version RDPWrap matches, e.g. 10.0.26100.9818."""
    if sys.platform != "win32":
        raise OSError("termsrv.dll version can only be read on Windows")
    path = dll_path or Path(os.path.expandvars(r"%SystemRoot%\System32\termsrv.dll"))
    if not path.exists():
        raise FileNotFoundError(path)
    return _fixed_file_version(str(path))


def _fixed_file_version(path: str) -> str:
    version = ctypes.windll.version
    version.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    version.GetFileVersionInfoSizeW.restype = wintypes.DWORD
    version.GetFileVersionInfoW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    version.GetFileVersionInfoW.restype = wintypes.BOOL
    version.VerQueryValueW.argtypes = [
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.UINT),
    ]
    version.VerQueryValueW.restype = wintypes.BOOL

    dummy = wintypes.DWORD(0)
    size = version.GetFileVersionInfoSizeW(path, ctypes.byref(dummy))
    if not size:
        raise OSError(f"GetFileVersionInfoSizeW failed for {path}")
    buffer = ctypes.create_string_buffer(size)
    if not version.GetFileVersionInfoW(path, 0, size, buffer):
        raise OSError(f"GetFileVersionInfoW failed for {path}")
    pointer = ctypes.c_void_p()
    length = wintypes.UINT(0)
    if not version.VerQueryValueW(buffer, "\\", ctypes.byref(pointer), ctypes.byref(length)):
        raise OSError(f"VerQueryValueW failed for {path}")

    class VS_FIXEDFILEINFO(ctypes.Structure):
        _fields_ = [
            ("dwSignature", wintypes.DWORD),
            ("dwStrucVersion", wintypes.DWORD),
            ("dwFileVersionMS", wintypes.DWORD),
            ("dwFileVersionLS", wintypes.DWORD),
            ("dwProductVersionMS", wintypes.DWORD),
            ("dwProductVersionLS", wintypes.DWORD),
            ("dwFileFlagsMask", wintypes.DWORD),
            ("dwFileFlags", wintypes.DWORD),
            ("dwFileOS", wintypes.DWORD),
            ("dwFileType", wintypes.DWORD),
            ("dwFileSubtype", wintypes.DWORD),
            ("dwFileDateMS", wintypes.DWORD),
            ("dwFileDateLS", wintypes.DWORD),
        ]

    info = ctypes.cast(pointer, ctypes.POINTER(VS_FIXEDFILEINFO)).contents
    ms = info.dwFileVersionMS
    ls = info.dwFileVersionLS
    return f"{(ms >> 16) & 0xFFFF}.{ms & 0xFFFF}.{(ls >> 16) & 0xFFFF}.{ls & 0xFFFF}"


def resolve_installed_ini(cfg: dict) -> Path:
    override = str(cfg.get("installed_ini") or "").strip()
    if override:
        return Path(os.path.expandvars(override))
    detected = _ini_beside_service_dll()
    if detected is not None:
        return detected
    return Path(os.path.expandvars(r"%ProgramFiles%\RDP Wrapper\rdpwrap.ini"))


def _ini_beside_service_dll() -> Path | None:
    if sys.platform != "win32":
        return None
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SYSTEM\CurrentControlSet\Services\TermService\Parameters",
        ) as key:
            service_dll, _ = winreg.QueryValueEx(key, "ServiceDll")
    except OSError:
        return None
    expanded = os.path.expandvars(str(service_dll))
    if "rdpwrap" not in Path(expanded).name.lower():
        return None
    return Path(expanded).parent / "rdpwrap.ini"


def load_state(path: Path) -> dict:
    if not path.exists():
        return {}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        return {}
    return data


def save_state(path: Path, data: dict) -> None:
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


GITHUB_HEADERS = {
    "Accept": "application/vnd.github+json",
    "User-Agent": "rdpwrap-watcher",
    "X-GitHub-Api-Version": "2022-11-28",
}


def github_get(url: str, timeout: float = 30.0, params: dict | None = None) -> requests.Response:
    response = requests.get(url, params=params, headers=GITHUB_HEADERS, timeout=timeout)
    response.raise_for_status()
    return response


def search_github(repo: str, version: str, timeout: float = 30.0, query_extra: str = "") -> list[dict]:
    """Open issues and pull requests that mention this termsrv version."""
    query = f"repo:{repo} {version}"
    if query_extra:
        query = f"{query} {query_extra}"
    response = github_get(
        "https://api.github.com/search/issues",
        timeout=timeout,
        params={"q": query, "per_page": 20},
    )
    items = response.json().get("items") or []
    results = []
    for item in items:
        results.append(
            {
                "number": item.get("number"),
                "title": item.get("title") or "",
                "url": item.get("html_url") or "",
                "kind": "PR" if item.get("pull_request") else "issue",
            }
        )
    return results


def search_open_prs(repo: str, version: str, timeout: float = 30.0) -> list[dict]:
    return [item for item in search_github(repo, version, timeout, "is:pr is:open") if item["kind"] == "PR"]


def fetch_pr_ini(repo: str, number: int, timeout: float = 30.0) -> tuple[bytes, str]:
    """Download rdpwrap.ini from an open pull request head commit."""
    pull = github_get(f"https://api.github.com/repos/{repo}/pulls/{number}", timeout=timeout).json()
    sha = str((pull.get("head") or {}).get("sha") or "").strip()
    if not sha:
        raise RuntimeError(f"PR #{number} has no head commit")
    head_repo = str(((pull.get("head") or {}).get("repo") or {}).get("full_name") or repo)
    errors: list[str] = []
    for candidate_repo in (head_repo, repo):
        url = f"https://raw.githubusercontent.com/{candidate_repo}/{sha}/rdpwrap.ini"
        try:
            return download_source(url, timeout=timeout), sha
        except Exception as exc:
            errors.append(f"{url}: {exc}")
    raise RuntimeError("; ".join(errors) or f"PR #{number} ini download failed")


def failed_pr_sha(state: dict, number: int) -> str | None:
    record = (state.get("failed_pr_inis") or {}).get(str(number))
    if isinstance(record, dict):
        sha = str(record.get("sha") or "").strip()
        return sha or None
    return None


def remember_failed_pr(state: dict, number: int, sha: str, reason: str) -> None:
    failed = state.setdefault("failed_pr_inis", {})
    failed[str(number)] = {"sha": sha, "reason": reason}


def pr_trace_name(number: int) -> str:
    return f"PR-{number}.ini"


def format_links(items: list[dict]) -> str:
    if not items:
        return "No open issue or pull request mentions this version."
    lines = []
    for item in items:
        lines.append(f"- {item['kind']} #{item['number']}: {item['title']}\n  {item['url']}")
    return "\n".join(lines)


def reinstall_rdpwrap(rdpwinst: Path, wait_seconds: int) -> None:
    if not rdpwinst.exists():
        raise FileNotFoundError(f"RDPWInst.exe not found: {rdpwinst}")
    _run_rdpwinst(rdpwinst, ["-u", "-k"])
    time.sleep(wait_seconds)
    _run_rdpwinst(rdpwinst, ["-i"])


def _run_rdpwinst(rdpwinst: Path, args: list[str]) -> None:
    result = subprocess.run(
        [str(rdpwinst), *args],
        cwd=rdpwinst.parent,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        output = ((result.stdout or "") + (result.stderr or "")).strip()
        raise RuntimeError(f"RDPWInst {' '.join(args)} failed ({result.returncode}): {output}")


def restart_termservice() -> None:
    subprocess.run(
        ["net", "stop", "TermService", "/y"],
        capture_output=True,
        text=True,
        check=False,
    )
    started = subprocess.run(
        ["net", "start", "TermService"],
        capture_output=True,
        text=True,
        check=False,
    )
    if started.returncode != 0:
        detail = ((started.stdout or "") + (started.stderr or "")).strip()
        raise RuntimeError(f"TermService did not start: {detail}")
    subprocess.run(
        ["net", "start", "UmRdpService"],
        capture_output=True,
        text=True,
        check=False,
    )


def wait_for_listener(port: int, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return True
        except OSError:
            time.sleep(1)
    return False


def _read_bytes(path: Path) -> bytes | None:
    if not path.exists():
        return None
    return path.read_bytes()


def _restore_bytes(path: Path, backup: bytes | None) -> None:
    if backup is None:
        if path.exists():
            path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(backup)


def apply_ini(
    content: bytes,
    *,
    installed_ini: Path,
    local_ini: Path,
    rdpwinst: Path,
    wait_seconds: int,
    listen_port: int,
    listen_timeout: float,
) -> None:
    """Install an ini, restart RDPWrap, and restore the previous ini if it does not listen."""
    backup_installed = _read_bytes(installed_ini)
    backup_local = _read_bytes(local_ini)
    try:
        local_ini.parent.mkdir(parents=True, exist_ok=True)
        local_ini.write_bytes(content)
        reinstall_rdpwrap(rdpwinst, wait_seconds)
        installed_ini.parent.mkdir(parents=True, exist_ok=True)
        installed_ini.write_bytes(content)
        restart_termservice()
        if not wait_for_listener(listen_port, listen_timeout):
            raise RuntimeError(f"TermService is not listening on port {listen_port}")
    except Exception as exc:
        _restore_bytes(local_ini, backup_local)
        restore_error = None
        try:
            reinstall_rdpwrap(rdpwinst, wait_seconds)
            _restore_bytes(installed_ini, backup_installed)
            restart_termservice()
            if not wait_for_listener(listen_port, listen_timeout):
                restore_error = f"previous ini restored but port {listen_port} is still closed"
        except Exception as restore_exc:
            restore_error = str(restore_exc)
        if restore_error:
            raise RuntimeError(f"{exc}; rollback incomplete: {restore_error}") from exc
        raise RuntimeError(f"{exc}; previous ini restored") from exc


def _notify(ntfy: NtfyClient, method: str, message: str, title: str | None = None) -> None:
    if not ntfy.configured:
        return
    try:
        if title:
            getattr(ntfy, method)(message, title=title)
        else:
            getattr(ntfy, method)(message)
    except Exception as ntfy_err:
        print(f"ntfy notification skipped: {ntfy_err}", file=sys.stderr)


def _clear_unsupported_notice(state_path: Path, state: dict) -> None:
    changed = False
    for key in ("notified_unsupported_version", "failed_seba_hash", "failed_pr_inis"):
        if key in state:
            state.pop(key, None)
            changed = True
    if changed:
        save_state(state_path, state)


def _unsupported_message(
    intro: str,
    links: str,
    pending_notes: list[str],
    extra: str | None,
    pr_notes: list[str] | None = None,
) -> str:
    lines = [
        intro,
        'Drop a matching rdpwrap.ini into the "manual update" folder.',
        "A full ini replaces the current one. A file that only contains the two version sections is merged into Seba's ini.",
        "",
        links,
    ]
    if pr_notes:
        lines.extend(["", "Pull requests tested:", *pr_notes])
    if extra:
        lines.extend(["", extra])
    if pending_notes:
        lines.extend(["", *pending_notes])
    return "\n".join(lines)


def _write_pr_trace(folder: Path, number: int, content: bytes, prefix: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / pr_trace_name(number)
    path.write_bytes(content)
    return mark_manual_file(path, prefix)


def run_check(
    base_dir: Path | None = None,
    notify: bool = True,
    scheduled: bool = False,
    force: bool = False,
) -> WatchResult:
    base = (base_dir or Path.cwd()).resolve()
    cfg = load_config(base)
    paths = resolve_paths(cfg, base)
    ntfy_cfg = cfg["ntfy"]
    ntfy = NtfyClient(ntfy_cfg["url"], ntfy_cfg["user"], ntfy_cfg["password"])

    local_ini = paths["local_ini"]
    rdpwinst = paths["rdpwinst"]
    installed_ini = resolve_installed_ini(cfg)
    manual_dir = base / str(cfg.get("manual_dir") or "manual update")
    manual_dir.mkdir(parents=True, exist_ok=True)
    pr_dir = base / str(cfg.get("pr_dir") or "pr update")
    pr_dir.mkdir(parents=True, exist_ok=True)
    state_path = base / str(cfg.get("state_file") or "state.yaml")
    state = load_state(state_path)
    listen_port = int(cfg.get("listen_port") or 3389)
    listen_timeout = float(cfg.get("listen_timeout_seconds") or 15)
    wait_seconds = int(cfg["reinstall_wait_seconds"])
    source_url = cfg["source_url"]
    github_repo = str(cfg.get("github_repo") or "sebaxakerhtc/rdpwrap.ini")

    try:
        version = termsrv_fixed_version()
        installed_bytes = _read_bytes(installed_ini) or b""
        if (
            not force
            and installed_bytes
            and ini_supports(decode_ini(installed_bytes), version)
        ):
            pending = list_pending_ini(manual_dir)
            msg = f"{version} is already in the installed ini. Nothing to do."
            if pending:
                names = ", ".join(path.name for path in pending)
                msg += f"\nUnused files still in manual update: {names}"
            _clear_unsupported_notice(state_path, state)
            if notify:
                _notify(ntfy, "ok", msg)
            return WatchResult(updated=False, reinstalled=False, message=msg)

        if force:
            changed = False
            for key in ("failed_seba_hash", "failed_pr_inis"):
                if key in state:
                    state.pop(key, None)
                    changed = True
            if changed:
                save_state(state_path, state)

        remote_bytes: bytes | None = None
        extra_note: str | None = None
        seba_has_version = False
        try:
            remote_bytes = download_source(source_url)
        except Exception as exc:
            extra_note = f"Could not download Seba's ini: {exc}"

        if remote_bytes is not None and ini_supports(decode_ini(remote_bytes), version):
            seba_has_version = True
            remote_hash = sha256_bytes(remote_bytes)
            if (not force) and state.get("failed_seba_hash") == remote_hash:
                extra_note = (
                    "Seba's ini contains this version, but the previous install failed. "
                    "It will be skipped until the file changes."
                )
            else:
                try:
                    apply_ini(
                        remote_bytes,
                        installed_ini=installed_ini,
                        local_ini=local_ini,
                        rdpwinst=rdpwinst,
                        wait_seconds=wait_seconds,
                        listen_port=listen_port,
                        listen_timeout=listen_timeout,
                    )
                except Exception as exc:
                    state["failed_seba_hash"] = remote_hash
                    save_state(state_path, state)
                    msg = (
                        f"Seba's ini for {version} failed to install.\n"
                        f"Previous ini restored.\n"
                        f"Error: {exc}"
                    )
                    if notify:
                        _notify(ntfy, "error", msg, title="RDPWrap: Seba ini failed")
                    extra_note = "Seba's ini was rolled back. A file in manual update can still be tried."
                else:
                    state.pop("failed_seba_hash", None)
                    msg = (
                        f"Seba ini applied for {version}.\n"
                        f"TermService is listening on port {listen_port}."
                    )
                    _clear_unsupported_notice(state_path, state)
                    save_state(state_path, state)
                    if notify:
                        _notify(ntfy, "updated", msg, title="RDPWrap: ini applied")
                    return WatchResult(updated=True, reinstalled=True, message=msg)

        base_for_merge = remote_bytes if remote_bytes is not None else installed_bytes
        pending_notes: list[str] = []
        for dropped in list_pending_ini(manual_dir):
            dropped_bytes = dropped.read_bytes()
            if not ini_supports(decode_ini(dropped_bytes), version):
                pending_notes.append(f"Left in place, {version} is not in this file: {dropped.name}")
                continue
            payload = candidate_bytes(base_for_merge, dropped_bytes, version)
            if payload is None:
                pending_notes.append(
                    f"Left in place, this partial file adds no section that is missing: {dropped.name}"
                )
                continue
            try:
                apply_ini(
                    payload,
                    installed_ini=installed_ini,
                    local_ini=local_ini,
                    rdpwinst=rdpwinst,
                    wait_seconds=wait_seconds,
                    listen_port=listen_port,
                    listen_timeout=listen_timeout,
                )
            except Exception as exc:
                renamed = mark_manual_file(dropped, MARK_FAIL)
                msg = (
                    f"Manual ini failed ({dropped.name}).\n"
                    f"Previous ini restored.\n"
                    f"File kept as: {renamed.name}\n"
                    f"Error: {exc}"
                )
                if notify:
                    _notify(ntfy, "error", msg, title="RDPWrap: manual ini failed")
                pending_notes.append(f"Rolled back: {renamed.name}")
                continue

            renamed = mark_manual_file(dropped, MARK_OK)
            msg = (
                f"Manual ini applied ({dropped.name}).\n"
                f"TermService is listening on port {listen_port}.\n"
                f"File kept as: {renamed.name}"
            )
            _clear_unsupported_notice(state_path, state)
            if notify:
                _notify(ntfy, "updated", msg, title="RDPWrap: manual ini applied")
            return WatchResult(updated=True, reinstalled=True, message=msg)

        pr_notes: list[str] = []
        open_prs: list[dict] = []
        try:
            open_prs = search_open_prs(github_repo, version)
        except Exception as exc:
            pr_notes.append(f"Could not list pull requests: {exc}")

        for pr in open_prs:
            number = int(pr["number"])
            title = pr.get("title") or ""
            try:
                pr_bytes, sha = fetch_pr_ini(github_repo, number)
            except Exception as exc:
                pr_notes.append(f"- PR #{number}: download failed ({exc})")
                continue

            previous_sha = failed_pr_sha(state, number)
            if previous_sha == sha:
                pr_notes.append(f"- PR #{number}: skipped, this revision already failed ({title})")
                continue

            if not ini_supports(decode_ini(pr_bytes), version):
                remember_failed_pr(state, number, sha, "missing version sections")
                save_state(state_path, state)
                traced = _write_pr_trace(pr_dir, number, pr_bytes, MARK_FAIL)
                pr_notes.append(
                    f"- PR #{number}: no [{version}] / [{version}-SLInit] in rdpwrap.ini ({traced.name})"
                )
                continue

            payload = candidate_bytes(base_for_merge, pr_bytes, version)
            if payload is None:
                remember_failed_pr(state, number, sha, "candidate ini rejected")
                save_state(state_path, state)
                traced = _write_pr_trace(pr_dir, number, pr_bytes, MARK_FAIL)
                pr_notes.append(f"- PR #{number}: ini could not be applied ({traced.name})")
                continue

            try:
                apply_ini(
                    payload,
                    installed_ini=installed_ini,
                    local_ini=local_ini,
                    rdpwinst=rdpwinst,
                    wait_seconds=wait_seconds,
                    listen_port=listen_port,
                    listen_timeout=listen_timeout,
                )
            except Exception as exc:
                remember_failed_pr(state, number, sha, str(exc))
                save_state(state_path, state)
                traced = _write_pr_trace(pr_dir, number, payload, MARK_FAIL)
                pr_notes.append(f"- PR #{number}: failed, previous ini restored ({traced.name})")
                if notify:
                    _notify(
                        ntfy,
                        "error",
                        (
                            f"PR #{number} ini failed for {version}.\n"
                            f"Previous ini restored.\n"
                            f"File kept as: {traced.name}\n"
                            f"Error: {exc}\n"
                            f"{pr.get('url') or ''}"
                        ),
                        title="RDPWrap: PR ini failed",
                    )
                continue

            traced = _write_pr_trace(pr_dir, number, payload, MARK_OK)
            msg = (
                f"PR #{number} ini applied for {version}.\n"
                f"{title}\n"
                f"TermService is listening on port {listen_port}.\n"
                f"File kept as: {traced.name}\n"
                f"{pr.get('url') or ''}"
            )
            _clear_unsupported_notice(state_path, state)
            if notify:
                _notify(ntfy, "updated", msg, title="RDPWrap: PR ini applied")
            return WatchResult(updated=True, reinstalled=True, message=msg)

        links = "GitHub search failed."
        try:
            links = format_links(search_github(github_repo, version))
        except Exception as exc:
            links = f"GitHub search failed: {exc}"
        already_installed = bool(installed_bytes) and ini_supports(
            decode_ini(installed_bytes), version
        )
        if force and already_installed:
            intro = (
                f"{version} is already in the installed ini, but --force reinstall did not apply a new file."
            )
        elif seba_has_version:
            intro = (
                f"{version} is not in the installed ini. "
                "Seba's latest ini has the two sections, but it is not the file currently installed."
            )
        elif remote_bytes is None:
            intro = f"{version} is not in the installed ini. Seba's latest ini could not be checked."
        else:
            intro = (
                f"{version} is not in the installed ini, and Seba's latest ini does not have it either."
            )
        msg = _unsupported_message(intro, links, pending_notes, extra_note, pr_notes)
        already = state.get("notified_unsupported_version")
        already_text = str(already) if already else None
        if notify and should_notify_unsupported(scheduled, already_text, version):
            _notify(ntfy, "attention", msg, title="RDPWrap: version not supported")
            state["notified_unsupported_version"] = version
            save_state(state_path, state)
        elif scheduled and already_text == version:
            msg += "\n\nntfy skipped: this version was already reported."
        return WatchResult(updated=False, reinstalled=False, message=msg)

    except Exception as exc:
        msg = f"Watcher error: {exc}"
        if notify:
            _notify(ntfy, "error", msg, title="RDPWrap: error")
        raise
