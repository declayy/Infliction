from __future__ import annotations

import json
import re
from urllib.parse import quote, urlparse

import httpx

MAX_RESPONSE_BYTES = 6 * 1024 * 1024
TIMEOUT_SECONDS = 12.0
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,213}$")
SCOPED_NPM_RE = re.compile(r"^@[A-Za-z0-9][A-Za-z0-9._-]{0,99}/[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
REGISTRIES = {
    "pypi": "https://pypi.org/pypi/",
    "npm": "https://registry.npmjs.org/",
    "crates": "https://crates.io/api/v1/crates/",
    "nuget": "https://api.nuget.org/v3/registration5-gz-semver2/",
}


def _valid_name(ecosystem: str, package: str) -> bool:
    if ecosystem == "npm" and SCOPED_NPM_RE.fullmatch(package):
        return True
    return bool(NAME_RE.fullmatch(package)) and package not in {".", ".."}


def _fetch_json(url: str, ecosystem: str) -> dict:
    expected_host = urlparse(REGISTRIES[ecosystem]).hostname
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != expected_host:
        raise ValueError("Registry returned a URL outside its official HTTPS host.")
    response = httpx.get(
        url,
        headers={
            "Accept": "application/vnd.npm.install-v1+json, application/json",
            "User-Agent": "Infliction-Package-Metadata/1.0",
        },
        timeout=TIMEOUT_SECONDS,
        follow_redirects=False,
    )
    response.raise_for_status()
    length = response.headers.get("content-length")
    if length and int(length) > MAX_RESPONSE_BYTES:
        raise ValueError("Registry metadata exceeded the 6 MiB response limit.")
    if len(response.content) > MAX_RESPONSE_BYTES:
        raise ValueError("Registry metadata exceeded the 6 MiB response limit.")
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("Registry returned an unexpected JSON shape.")
    return payload


def _result(ecosystem: str, package: str, endpoint: str, latest: str, **metadata: object) -> dict:
    return {
        "success": True,
        "ecosystem": ecosystem,
        "package": package,
        "latest": latest or None,
        "registry_url": endpoint,
        "source": endpoint,
        **metadata,
    }


def lookup_package(ecosystem: str, package: str) -> dict:
    ecosystem = str(ecosystem or "").strip().lower()
    package = str(package or "").strip()
    if ecosystem not in REGISTRIES:
        raise ValueError(f"Unsupported registry '{ecosystem}'. Choose pypi, npm, crates, or nuget.")
    if not _valid_name(ecosystem, package):
        raise ValueError("Invalid package name for the selected registry.")

    try:
        if ecosystem == "pypi":
            endpoint = f"https://pypi.org/pypi/{quote(package, safe='')}/json"
            payload = _fetch_json(endpoint, ecosystem)
            info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
            urls = info.get("project_urls") if isinstance(info.get("project_urls"), dict) else {}
            releases = payload.get("releases") if isinstance(payload.get("releases"), dict) else {}
            return _result(ecosystem, package, endpoint, str(info.get("version") or ""),
                           summary=info.get("summary"), license=info.get("license"),
                           project_url=info.get("home_page"), repository_url=urls.get("Source") or urls.get("Repository"),
                           versions_count=len(releases), published_files=len(payload.get("urls") or []))

        if ecosystem == "npm":
            endpoint = f"https://registry.npmjs.org/{quote(package, safe='@')}"
            payload = _fetch_json(endpoint, ecosystem)
            tags = payload.get("dist-tags") if isinstance(payload.get("dist-tags"), dict) else {}
            latest = str(tags.get("latest") or "")
            versions = payload.get("versions") if isinstance(payload.get("versions"), dict) else {}
            details = versions.get(latest) if isinstance(versions.get(latest), dict) else {}
            repository = details.get("repository") if isinstance(details.get("repository"), dict) else {}
            return _result(ecosystem, package, endpoint, latest,
                           summary=details.get("description"), license=details.get("license"),
                           project_url=details.get("homepage"), repository_url=repository.get("url"),
                           versions_count=len(versions), deprecated=details.get("deprecated"))

        if ecosystem == "crates":
            endpoint = f"https://crates.io/api/v1/crates/{quote(package, safe='')}"
            payload = _fetch_json(endpoint, ecosystem)
            crate = payload.get("crate") if isinstance(payload.get("crate"), dict) else {}
            versions = payload.get("versions") if isinstance(payload.get("versions"), list) else []
            return _result(ecosystem, package, endpoint,
                           str(crate.get("max_stable_version") or crate.get("max_version") or ""),
                           summary=crate.get("description"), license=crate.get("license"),
                           project_url=crate.get("homepage"), repository_url=crate.get("repository"),
                           versions_count=len(versions), updated_at=crate.get("updated_at"))

        endpoint = f"https://api.nuget.org/v3/registration5-gz-semver2/{quote(package.lower(), safe='')}/index.json"
        payload = _fetch_json(endpoint, ecosystem)
        pages = payload.get("items") if isinstance(payload.get("items"), list) else []
        version_count = sum(int(page.get("count") or len(page.get("items") or []))
                            for page in pages if isinstance(page, dict))
        newest_version = ""
        newest_catalog = {}
        newest_stable_catalog = {}
        latest_page = pages[-1] if pages and isinstance(pages[-1], dict) else {}
        for page in reversed(pages):
            if not isinstance(page, dict):
                continue
            leaves = page.get("items") if isinstance(page.get("items"), list) else []
            if not leaves and page.get("@id"):
                page = _fetch_json(str(page["@id"]), ecosystem)
                leaves = page.get("items") if isinstance(page.get("items"), list) else []
            for leaf in reversed(leaves):
                catalog = leaf.get("catalogEntry") if isinstance(leaf, dict) and isinstance(leaf.get("catalogEntry"), dict) else {}
                candidate = str(catalog.get("version") or "")
                if candidate:
                    newest_version = newest_version or candidate
                    newest_catalog = newest_catalog or catalog
                    if "-" not in candidate.split("+", 1)[0] and catalog.get("listed", True) is not False:
                        newest_stable_catalog = catalog
                        break
            if newest_stable_catalog:
                break
        selected_catalog = newest_stable_catalog or newest_catalog
        selected_version = str(selected_catalog.get("version") or newest_version or latest_page.get("upper") or "")
        latest_prerelease = newest_version if "-" in newest_version.split("+", 1)[0] else None
        return _result(ecosystem, package, endpoint, selected_version,
                       latest_prerelease=latest_prerelease,
                       summary=selected_catalog.get("description"), license=selected_catalog.get("licenseExpression"),
                       project_url=selected_catalog.get("projectUrl"), repository_url=selected_catalog.get("repositoryUrl"),
                       versions_count=version_count, published_at=selected_catalog.get("published"),
                       listed=selected_catalog.get("listed"))
    except (httpx.HTTPError, ValueError, TypeError, json.JSONDecodeError) as exc:
        return {"success": False, "ecosystem": ecosystem, "package": package,
                "error": f"{type(exc).__name__}: {exc}", "registry_url": REGISTRIES[ecosystem]}
