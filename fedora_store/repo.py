"""Real Fedora package-source integration through dnf5 and the Copr API.

All ``dnf`` queries run ``dnf -C`` (cache-only) so the interface never blocks
on the network; results come as plain dicts with the JSON keys dnf5 emits
(keys are locale-dependent, so we treat the top-level dict as a single unnamed
list).

COPR discovery uses the public Copr APIv3 (no authentication required):
projects are searched via ``/project/search`` and their packages/maintainer
data via ``/package/list`` and ``/project/``.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

SEARCH_LINE = re.compile(r"^([\w.+-]+)\.([\w.]+)\t(.*)$")

COPR_API = "https://copr.fedorainfracloud.org/api_3"
COPR_AGENT = "fedora-store/1.0 (+https://github.com/fedastore)"
FLATHUB_API = "https://flathub.org/api/v2"
FLATHUB_REPO_URL = "https://dl.flathub.org/repo/flathub.flatpakrepo"
GITHUB_RELEASES_URL = "https://api.github.com/repos/InacioPS/fedora-store/releases/latest"
TERRA_REPO_FILE = Path("/etc/yum.repos.d/terra.repo")
TERRA_REPO_DIRS = (
    Path("/etc/yum.repos.d"),
    Path("/etc/dnf/repos.override.d"),
)
TERRA_SECTION = re.compile(r"^\s*\[terra(?:-source|-debuginfo)?\]", re.M)
_APPSTREAM_CACHE_TTL = 300
_appstream_cache: dict[str, tuple[float, list[str]]] = {}


def available_on_system() -> bool:
    return Path("/etc/fedora-release").exists() and shutil.which("dnf") is not None


def terra_configured() -> bool:
    """Whether Terra's repository definition already exists on this system.

    DNF5 ``config-manager addrepo`` may write under ``/etc/dnf/repos.override.d``
    instead of ``/etc/yum.repos.d/terra.repo``; scan both layouts.
    """
    if TERRA_REPO_FILE.exists():
        return True
    for directory in TERRA_REPO_DIRS:
        if not directory.is_dir():
            continue
        for path in sorted(directory.glob("*.repo")):
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if TERRA_SECTION.search(text):
                return True
    return False


def _run(args: list[str], timeout: int = 180) -> list:
    process = subprocess_(["dnf", "-C", *args], timeout)
    return _list_from(process.stdout)


def subprocess_(
    args: list[str],
    timeout: int = 180,
    *,
    text: bool = True,
    stdin: bytes | None = None,
    handle: dict | None = None,
):
    """Common wrapper for every external command, optionally cancellable."""
    if handle is not None:
        process = subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=text,
        )
        handle["process"] = process
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate()
        return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)
    return subprocess.run(args, capture_output=True, text=text, input=stdin, timeout=timeout)


def _list_from(stdout: str) -> list:
    data = json.loads(stdout)
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for value in data.values():
            if isinstance(value, list):
                return value
    return []


def installed() -> list[dict]:
    return _run(["list", "--installed", "--json"])


def upgrades() -> list[dict]:
    return _run(["list", "--upgrades", "--json"])


def refresh_upgrades() -> list[dict]:
    """Refresh DNF metadata and return currently available package upgrades."""
    process = subprocess_(["dnf", "--refresh", "list", "--upgrades", "--json"], timeout=300)
    rows = _list_from(process.stdout)
    if process.returncode not in (0, 100) and not rows:
        message = (process.stderr or process.stdout or "").strip()
        raise RuntimeError(message or f"dnf returned {process.returncode}")
    return rows


def makecache_command() -> list[str]:
    """Privileged command that refreshes DNF metadata for newly enabled repos."""
    return ["pkexec", "dnf", "makecache"]


def transaction_plan(operation: str, names: list[str]) -> str:
    """Return DNF's proposed transaction as text, raising on a failed dry run."""
    if not names:
        return ""
    process = subprocess_(["dnf", "-C", operation, "--assumeno", *names], timeout=180)
    text = (process.stdout or "").strip()
    markers = (
        "Transaction Summary", "Sumário da Transação", "Resumo da transação",
        "Dependencies resolved", "Resolvendo dependências",
        "Nothing to do", "Nada para fazer", "Nada a fazer",
    )
    if not any(marker in text for marker in markers):
        stderr = (process.stderr or "").strip()
        if process.returncode != 0:
            lines = (stderr or text).splitlines()
            raise RuntimeError(lines[-1][:160] if lines else f"dnf retornou {process.returncode}")
        return ""
    if _is_noop_text(text):
        return ""
    # DNF prints the size/accounting sentences on stderr; keep the useful
    # ones (repository chatter and --assumeno noise are dropped).
    notes = [
        line.rstrip() for line in (process.stderr or "").splitlines()
        if line.strip() and not _is_noise_text(line) and not _is_aborted_text(line)
    ]
    if notes:
        text = f"{text}\n" + "\n".join(notes)
    return _plan_tail(_trim_plan_noise(text), 12000)


def _plan_tail(text: str, limit: int) -> str:
    """Cut text to its last ``limit`` characters on a line boundary."""
    if len(text) <= limit:
        return text
    tail = text[-limit:]
    newline = tail.find("\n")
    return tail[newline + 1:] if newline != -1 else tail


# Words that mark repository/lock chatter rather than a package section.
_PLAN_NOISE = (
    "reposit", "verifica", "aguardando", "waiting", "bloqueio", "lock",
    "checking", "carregando", "loading", "resolvendo", "resolving",
)


def _is_noise_text(text: str) -> bool:
    folded = text.casefold()
    return any(word in folded for word in _PLAN_NOISE)


def _is_summary_header(line: str) -> bool:
    text = line.rstrip(":").strip().casefold()
    return text.startswith(("sumário", "resumo da transação", "transaction summary"))


def _is_noop_marker(line: str) -> bool:
    text = line.rstrip(".").strip().casefold()
    return text in ("nada para fazer", "nada a fazer", "nothing to do", "dependencies resolved")


def _is_noop_text(text: str) -> bool:
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped and _is_noop_marker(stripped):
            return True
    return False


def _trim_plan_noise(text: str) -> str:
    """Drop repository/lock chatter before DNF's package table, and the
    ``--assumeno`` cancellation line after it."""
    lines = text.splitlines()
    start = 0
    for index, line in enumerate(lines):
        stripped = line.strip()
        if (_is_plan_table_header(stripped) or _section_key(stripped)
                or _is_summary_header(stripped) or _is_noop_marker(stripped)):
            start = index
            break
    kept = [
        line for line in lines[start:]
        if "abortada" not in line.casefold() and "aborted" not in line.casefold()
    ]
    return "\n".join(kept).strip()


_PLAN_UNITS = {
    "b": 1,
    "k": 1000,
    "kb": 1000,
    "m": 1000 ** 2,
    "mb": 1000 ** 2,
    "g": 1000 ** 3,
    "gb": 1000 ** 3,
    "kib": 1024,
    "mib": 1024 ** 2,
    "gib": 1024 ** 3,
    "tib": 1024 ** 4,
}


@dataclass
class PlanRow:
    name: str
    version: str
    repo: str
    size: str = ""
    size_bytes: int | None = None


@dataclass
class PlanSection:
    key: str
    title: str
    rows: list[PlanRow] = field(default_factory=list)


@dataclass
class Plan:
    sections: list[PlanSection] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def total_count(self) -> int:
        return sum(len(section.rows) for section in self.sections)

    @property
    def total_bytes(self) -> int:
        return sum(row.size_bytes or 0 for section in self.sections for row in section.rows)


def _is_plan_table_header(line: str) -> bool:
    return line.startswith(("Pacote", "Package")) and ("Tamanho" in line or "Size" in line)


def _section_key(header: str) -> str | None:
    """Map a DNF section header (English or Portuguese) to a stable key."""
    text = header.rstrip(":").strip().casefold()
    if _is_noise_text(text):
        return None
    if text.startswith(("install", "instal")):
        base = "install"
    elif text.startswith(("upgrad", "atualiz")):
        base = "upgrade"
    elif text.startswith("remov"):
        base = "remove"
    elif text.startswith(("replac", "substitu")):
        base = "replace"
    else:
        return None
    return f"{base}_deps" if "depend" in text else base


def _parse_plan_row(line: str) -> PlanRow | None:
    parts = line.split()
    if len(parts) < 4 or not line[:1].isspace():
        return None
    # Expected shape: ``name arch evr repository [size unit]``.
    if not re.fullmatch(r"[\w.+~-]+", parts[1]) or ":" not in parts[2]:
        return None
    if not re.fullmatch(r"[\w.+~-]+", parts[0]):
        return None
    size = ""
    size_bytes: int | None = None
    rest = parts[4:]
    if len(rest) >= 2 and _is_number(rest[0]) and rest[1].casefold() in _PLAN_UNITS:
        size = f"{rest[0]} {rest[1]}"
        size_bytes = round(float(rest[0]) * _PLAN_UNITS[rest[1].casefold()])
    elif len(rest) == 1 and _is_number(rest[0]):
        size = f"{rest[0]} B"
        size_bytes = int(float(rest[0]))
    return PlanRow(name=parts[0], version=parts[2], repo=parts[3], size=size,
                   size_bytes=size_bytes)


def _is_number(token: str) -> bool:
    try:
        float(token)
    except ValueError:
        return False
    return True


def parse_transaction_plan(text: str) -> Plan:
    """Turn DNF's dry-run output into sections, rows and summary notes."""
    plan = Plan()
    current: PlanSection | None = None
    seen_summary = False
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped or _is_plan_table_header(stripped):
            continue
        if stripped.endswith(":"):
            if _is_summary_header(stripped):
                seen_summary = True
                current = None
                continue
            key = _section_key(stripped)
            current = PlanSection(key=key, title=stripped.rstrip(":").strip()) if key else None
            if current is not None:
                plan.sections.append(current)
            continue
        row = _parse_plan_row(line)
        if row is not None:
            if current is None:
                current = PlanSection(key="other", title="")
                plan.sections.append(current)
            current.rows.append(row)
            continue
        # Summary sentences ("… 3 GiB adicionais serão utilizados."); count
        # lines such as ``Instalando: 12 pacotes`` do not end a sentence.
        if seen_summary and stripped.endswith(".") and not _is_noise_text(stripped) \
                and not _is_aborted_text(stripped):
            plan.notes.append(stripped)
    if not plan.sections and not plan.notes:
        # Nothing to do: the whole (already trimmed) text is the message.
        for line in reversed((text or "").splitlines()):
            stripped = line.strip()
            if stripped.endswith(".") and not _is_noise_text(stripped) \
                    and not _is_aborted_text(stripped):
                plan.notes.append(stripped)
                break
    plan.sections = [section for section in plan.sections if section.rows]
    return plan


def _is_aborted_text(text: str) -> bool:
    folded = text.casefold()
    return "abortada" in folded or "aborted" in folded


def available_all() -> list[dict]:
    return _run(["list", "--available", "--json"], timeout=300)


def repos() -> list[dict]:
    return _run(["repolist", "--json"])

def _local_rpm_icon(archive: Path) -> str:
    files = subprocess_(["rpm", "-qlp", str(archive)], timeout=30)
    candidates = [line.strip() for line in files.stdout.splitlines()
                  if re.search(r"/(?:icons/hicolor/.+/apps|pixmaps)/.+\.(?:png|svg)$", line, re.I)]
    if not candidates:
        return ""
    member = candidates[0]
    cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "fedora-store" / "rpm-icons"
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / f"{hashlib.sha256((str(archive) + member).encode()).hexdigest()}{Path(member).suffix}"
    if not target.exists():
        source = subprocess_(["rpm2cpio", str(archive)], timeout=30, text=False)
        extracted = subprocess_(["cpio", "--quiet", "-i", "--to-stdout", f".{member}"],
                                timeout=30, text=False, stdin=source.stdout)
        if extracted.returncode or not extracted.stdout:
            return ""
        target.write_bytes(extracted.stdout)
    return str(target)


def local_rpm_metadata(path: str | Path) -> dict[str, str]:
    """Read non-installing metadata and an embedded icon from one RPM archive."""
    archive = Path(path).expanduser().resolve()
    if archive.suffix.casefold() != ".rpm" or not archive.is_file():
        raise ValueError("Selecione um arquivo .rpm existente.")
    fields = "%{NAME}\n%{VERSION}-%{RELEASE}\n%{ARCH}\n%{SIZE}\n%{SUMMARY}\n"
    result = subprocess_(["rpm", "-qp", "--qf", fields, str(archive)], timeout=30)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "RPM inválido.").strip())
    name, version, arch, size, summary = (result.stdout.splitlines() + [""] * 5)[:5]
    return {"path": str(archive), "name": name, "version": version, "arch": arch, "size": size,
            "summary": summary, "icon": _local_rpm_icon(archive)}


def search(term: str, handle: dict | None = None) -> list[dict]:
    """Search DNF packages by name/summary, attaching repository when known.

    ``dnf search`` omits the repository column, so matched names are enriched
    via ``dnf list --available --json`` (cache-only). One row is emitted per
    ``(name, origin label)`` so a package present in Fedora and COPR/Terra is
    not collapsed to a single origin (source chips filter on that label).
    """
    process = subprocess_(["dnf", "-C", "search", term], handle=handle)
    if process.returncode not in (0, 1):
        raise RuntimeError((process.stderr or process.stdout or "dnf search falhou").strip())
    lines = (process.stdout or "").splitlines()
    results: list[dict] = []
    seen: set[str] = set()
    for line in lines:
        match = SEARCH_LINE.match(line.strip())
        if not match:
            continue
        name, _arch, summary = match.groups()
        if name in seen:
            continue
        seen.add(name)
        results.append({"name": name, "summary": summary.strip()})
    if not results:
        return results
    try:
        names = sorted(seen)
        list_process = subprocess_(
            ["dnf", "-C", "list", "--available", "--json", *names], timeout=60)
        available = _list_from(list_process.stdout) if list_process.returncode in (0, 1) else []
    except Exception:
        available = []
    # Best row per (name, origin label): prefer x86_64/noarch, skip pure src.
    best: dict[tuple[str, str], dict] = {}
    for row in available:
        name = row.get("name")
        if name not in seen:
            continue
        arch = str(row.get("arch", ""))
        if arch == "src":
            continue
        repo_id = str(row.get("repository", ""))
        label = repo_label(repo_id)
        arch_score = 0 if arch in ("x86_64", "noarch") else 1
        src_score = 0 if not repo_id.endswith(("-source", "-debuginfo")) else 1
        score = (arch_score, src_score)
        key = (name, label)
        current = best.get(key)
        if current is None or score < current["_score"]:
            best[key] = {**row, "_score": score}
    expanded: list[dict] = []
    for result in results:
        name = result["name"]
        matches = [row for (n, _label), row in best.items() if n == name]
        if not matches:
            expanded.append(result)
            continue
        matches.sort(key=lambda r: (0 if str(r.get("arch")) in ("x86_64", "noarch") else 1,
                                   str(r.get("repository", ""))))
        for match_row in matches:
            expanded.append({
                "name": name,
                "summary": result["summary"],
                "repository": match_row.get("repository", ""),
                "evr": match_row.get("evr", ""),
                "arch": match_row.get("arch", ""),
            })
    return expanded


# ---------- Copr APIv3 (public, no authentication) ----------


def _copr_get(path: str, params: dict, timeout: int = 30):
    query = urllib.parse.urlencode(params)
    request = urllib.request.Request(
        f"{COPR_API}{path}?{query}",
        headers={"Accept": "application/json", "User-Agent": COPR_AGENT},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _flathub_get(path: str, params: dict | None = None, timeout: int = 15):
    query = urllib.parse.urlencode(params or {})
    suffix = f"?{query}" if query else ""
    request = urllib.request.Request(
        f"{FLATHUB_API}{path}{suffix}",
        headers={"Accept": "application/json", "User-Agent": COPR_AGENT},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _flathub_metadata(app_ids: list[str], limit: int, locale: str) -> list[dict]:
    """Fetch display metadata for a bounded set of Flathub application IDs."""
    def fetch(app_id: str) -> dict | None:
        if not isinstance(app_id, str):
            return None
        try:
            metadata = _flathub_get(f"/appstream/{urllib.parse.quote(app_id, safe='.')}", {"locale": locale})
        except Exception:
            return None
        if not isinstance(metadata, dict) or metadata.get("is_eol"):
            return None
        release = next(iter(metadata.get("releases") or []), {})
        return {
            "flatpak_id": app_id,
            "name": str(metadata.get("name") or app_id),
            "summary": str(metadata.get("summary") or ""),
            "description": str(metadata.get("description") or ""),
            "version": str(release.get("version") or ""),
            "icon": str(metadata.get("icon") or "application-x-executable-symbolic"),
        }

    with ThreadPoolExecutor(max_workers=8) as executor:
        return [row for row in executor.map(fetch, app_ids[:limit]) if row is not None]


def _flathub_appstream_ids(sort: str) -> list[str]:
    now = time.monotonic()
    cached = _appstream_cache.get(sort)
    if cached and now - cached[0] < _APPSTREAM_CACHE_TTL:
        return cached[1]
    data = _flathub_get("/appstream", {"filter": "apps", "sort": sort})
    app_ids = [item for item in data if isinstance(item, str)] if isinstance(data, list) else []
    _appstream_cache[sort] = (now, app_ids)
    return app_ids


def flathub_catalog(limit: int = 48, locale: str = "pt-BR") -> list[dict]:
    """Return a bounded, recently updated set of Flathub application metadata."""
    return _flathub_metadata(_flathub_appstream_ids("last-updated-at"), limit, locale)


def _flathub_search_api(query: str, limit: int, locale: str) -> list[str]:
    needle = query.strip()
    if not needle:
        return []
    try:
        body = json.dumps({"query": needle, "hits_per_page": limit}).encode()
        request = urllib.request.Request(
            "https://flathub.org/api/v2/search",
            data=body,
            headers={"User-Agent": COPR_AGENT, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=15) as response:
            data = json.load(response)
    except (OSError, urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError):
        return []
    hits = data.get("hits") or data.get("results") or []
    app_ids: list[str] = []
    for hit in hits if isinstance(hits, list) else []:
        if not isinstance(hit, dict):
            continue
        app_id = str(hit.get("app_id") or hit.get("id") or "").strip()
        if app_id and app_id not in app_ids:
            app_ids.append(app_id)
        if len(app_ids) >= limit:
            break
    return app_ids


def flathub_search(query: str, limit: int = 48, locale: str = "pt-BR") -> list[dict]:
    """Find Flathub apps by text, then fetch their display metadata."""
    needle = query.casefold().strip()
    if not needle:
        return []
    app_ids = _flathub_search_api(needle, limit, locale)
    if not app_ids:
        catalog = flathub_catalog(limit=200, locale=locale)
        terms = [t for t in needle.split() if t]
        for app in catalog:
            app_id = str(app.get("app_id") or "")
            name = str(app.get("name") or "").casefold()
            summary = str(app.get("summary") or "").casefold()
            haystack = " ".join((app_id.casefold(), name, summary))
            if needle in haystack or (terms and all(t in haystack for t in terms)):
                if app_id and app_id not in app_ids:
                    app_ids.append(app_id)
            if len(app_ids) >= limit:
                break
    return _flathub_metadata(app_ids, limit, locale)


def download_icon(url: str, timeout: int = 15) -> bytes:
    """Download one remote AppStream icon for display on the GTK main thread."""
    request = urllib.request.Request(url, headers={"User-Agent": COPR_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def flatpak_installed() -> dict[str, dict]:
    """Return installed Flatpak applications keyed by application ID."""
    try:
        process = subprocess_(["flatpak", "list", "--app", "--columns=application,version,origin"], timeout=30)
    except Exception:
        return {}
    rows = {}
    for line in (process.stdout or "").splitlines():
        app_id, *values = line.split("\t")
        if not app_id:
            continue
        rows[app_id] = {
            "version": values[0] if values else "",
            "origin": values[1] if len(values) > 1 else "",
        }
    return rows


def latest_release(timeout: int = 10) -> dict[str, str] | None:
    """Return the latest public GitHub release without blocking the GTK thread."""
    request = urllib.request.Request(
        GITHUB_RELEASES_URL,
        headers={"Accept": "application/vnd.github+json", "User-Agent": COPR_AGENT},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.URLError):
        return None
    tag = str(data.get("tag_name") or "").strip()
    if not tag or data.get("draft") or data.get("prerelease"):
        return None
    rpm_url = ""
    for asset in data.get("assets") or []:
        name = str(asset.get("name") or "")
        if not name.endswith(".rpm") or name.endswith(".src.rpm"):
            continue
        url = str(asset.get("browser_download_url") or "")
        if url and (name.endswith(".noarch.rpm") or not rpm_url):
            rpm_url = url
            if name.endswith(".noarch.rpm"):
                break
    return {
        "tag": tag,
        "version": tag.removeprefix("v"),
        "url": str(data.get("html_url") or ""),
        "rpm_url": rpm_url,
    }


def download_release_rpm(rpm_url: str, dest: Path, timeout: int = 300) -> Path:
    """Download a GitHub release RPM asset to ``dest`` and return its path."""
    request = urllib.request.Request(rpm_url, headers={"User-Agent": COPR_AGENT})
    with (
        urllib.request.urlopen(request, timeout=timeout) as response,
        dest.open("wb") as handle,
    ):
        shutil.copyfileobj(response, handle)
    return dest


def copr_search_projects(query: str, limit: int = 6) -> list[dict]:
    """Search COPR projects by keyword (``GET /project/search``)."""
    data = _copr_get("/project/search", {"query": query, "limit": limit})
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = data.get("items") or []
    else:
        items = []
    return [item for item in items if isinstance(item, dict)][:limit]


def copr_project(owner: str, name: str) -> dict:
    """Fetch one project's metadata including maintainer contact (``GET /project/``)."""
    data = _copr_get("/project/", {"ownername": owner, "projectname": name})
    return data if isinstance(data, dict) else {}


def copr_packages(
    owner: str, name: str, limit: int = 60, include_builds: bool = False
) -> list[dict]:
    """List project packages, optionally enriched with their latest build."""
    data = _copr_get("/package/list", {"ownername": owner, "projectname": name})
    items = data.get("items") if isinstance(data, dict) else None
    if items is None:
        items = data if isinstance(data, list) else []
    packages = [item for item in items if isinstance(item, dict)][:limit]
    if not include_builds:
        return packages
    try:
        builds_data = _copr_get("/build/list", {"ownername": owner, "projectname": name})
    except Exception:
        return packages
    builds = builds_data.get("items") if isinstance(builds_data, dict) else builds_data
    latest: dict[str, dict] = {}
    for build in builds if isinstance(builds, list) else []:
        if not isinstance(build, dict):
            continue
        source = build.get("source_package")
        package_name = source.get("name") if isinstance(source, dict) else None
        if not package_name:
            continue
        if package_name not in latest or build.get("submitted_on", 0) > latest[package_name].get("submitted_on", 0):
            latest[package_name] = build
    for package in packages:
        build = latest.get(str(package.get("name") or ""))
        if build:
            package["latest_build"] = build
    return packages




def info_rows(name: str) -> list[tuple[str, str, str]]:
    """Return [(evr, repository, arch)] entries for a package via ``dnf info``."""
    process = subprocess_(["dnf", "-C", "info", name, "--json"])
    try:
        data = json.loads(process.stdout or "{}")
    except Exception:
        return []
    rows: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    if isinstance(data, dict):
        for value in data.values():
            if not isinstance(value, list):
                continue
            for row in value:
                if row.get("arch") == "src":
                    continue
                key = (row.get("evr", ""), row.get("repository", ""), row.get("arch", ""))
                if not key[0] or key in seen:
                    continue
                seen.add(key)
                rows.append(key)
    return rows


FEDORA_REPOS = {
    "fedora", "fedora-source", "fedora-debuginfo", "updates", "updates-source",
    "updates-debuginfo", "updates-testing", "updates-testing-source", "rawhide", "rawhide-source",
}


def repo_label(repo_id: str) -> str:
    text = str(repo_id).strip()
    if not text or text in FEDORA_REPOS:
        return "Fedora"
    if text.startswith("copr"):
        return "COPR"
    if text == "terra" or text.startswith("terra-"):
        return "Terra"
    if text == "flathub":
        return "Flatpak"
    return text


def app_icon_candidates(name: str) -> list[str]:
    lowered = name.casefold()
    known = {
        "firefox": "web-browser",
        "kitty": "utilities-terminal",
        "gimp": "gimp",
        "vlc": "vlc",
        "obsidian": "obsidian",
        "code": "code",
        "inkscape": "inkscape",
        "blender": "blender",
        "thunderbird": "mail-client",
        "libreoffice": "libreoffice-main",
        "krita": "krita",
        "telegram": "org.telegram.TelegramDesktop",
        "steam": "steam",
        "dolphin": "system-file-manager",
        "alacritty": "org.alacritty.Alacritty",
        "audacity": "audacity",
        "obs-studio": "com.obsproject.Studio",
    }
    result = []
    if lowered in known:
        result.append(known[lowered])
    result.extend([name, f"{name.lower()}-symbolic", name.lower()])
    return result


def first_icon(theme_has_icon, name: str, fallback: str = "application-x-executable-symbolic") -> str:
    for candidate in app_icon_candidates(name):
        try:
            if theme_has_icon(candidate):
                return candidate
        except Exception:
            break
    return fallback


def fancy_app_filter(packages: list[dict], limit: int | None = 48) -> list[dict]:
    """Return end-user packages, optionally capped for incremental presentation.

    Groups by display name and origin label so a Terra/COPR build is never
    dropped in favour of a same-named Fedora package (origin stays explicit).
    """
    bad_suffix = re.compile(r"(-devel|-static|-doc(s)?|-langpack|-libs\d*|-data|-plugins?|-lib|"
                            r"-selinux|-debug|-source|-gtest|-gobject|-arch|-wine)$")
    boring_names = ("fonts", "kernel", "python3", "golang", "perl-", "php", "ruby",
                    "nodejs", "mesa-", "debug", "i686", "headers", "javadoc", "warzone")
    grouped: dict[tuple[str, str], dict] = {}
    for package in packages:
        name = package["name"]
        if any(signal in name.casefold() for signal in boring_names):
            continue
        base = bad_suffix.sub("", name) or name
        label = repo_label(package.get("repository", ""))
        key = (base, label)
        slot = grouped.get(key)
        if slot is None:
            grouped[key] = {
                "name": base,
                "version": package["evr"],
                "arch": package["arch"],
                "repository": package["repository"],
            }
        elif package["arch"] == "x86_64":
            slot["arch"] = "x86_64"
        elif slot["arch"] != "x86_64":
            slot["arch"] = package["arch"]
    result = list(grouped.values())
    return result if limit is None else result[:limit]


@dataclass
class CommandResult:
    """Outcome of a sequence of privileged commands."""

    errors: list[str] = field(default_factory=list)
    succeeded: int = 0
    auth_cancelled: bool = False
    auth_failed: bool = False


def run_privileged(commands: list[list[str]], timeout: int = 1800) -> CommandResult:
    """Run privileged commands, stopping at the first hard failure."""
    result = CommandResult()
    for command in commands:
        try:
            process = subprocess_(command, timeout=timeout)
        except Exception as error:
            result.errors.append(str(error)[:160])
            break
        if process.returncode == 126:
            result.auth_cancelled = True
            break
        if process.returncode == 127:
            result.auth_failed = True
            break
        if process.returncode != 0:
            lines = (process.stderr or process.stdout or "").strip().splitlines()
            result.errors.append(lines[-1][:160] if lines else f"exit {process.returncode}")
            break
        result.succeeded += 1
    return result
