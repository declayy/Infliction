from __future__ import annotations

import base64
import re
from urllib.parse import quote, urlparse

import httpx

API_ROOT = "https://api.github.com"
MAX_RESPONSE_BYTES = 6 * 1024 * 1024
MAX_README_CHARS = 8000
TIMEOUT_SECONDS = 12.0
REPOSITORY_RE = re.compile(r"^([A-Za-z0-9_.-]{1,100})/([A-Za-z0-9_.-]{1,100})$")
RELEVANT_PATH_RE = re.compile(
    r"(^|/)(readme|contributing|architecture|api|openapi|swagger|docs?)(\.|/|$)|"
    r"(^|/)(pyproject\.toml|package\.json|cargo\.toml|go\.mod|.*\.proto)$|"
    r"\.(py|ts|tsx|js|jsx|rs|go|java|cs|yaml|yml|json|md)$",
    re.IGNORECASE,
)


def _fetch_json(url: str, *, params: dict | None = None) -> dict:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != "api.github.com":
        raise ValueError("GitHub API returned a URL outside api.github.com.")
    response = httpx.get(
        url,
        params=params,
        headers={
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2026-03-10",
            "User-Agent": "Infliction-Repository-Research/1.0",
        },
        timeout=TIMEOUT_SECONDS,
        follow_redirects=False,
    )
    response.raise_for_status()
    length = response.headers.get("content-length")
    if length and int(length) > MAX_RESPONSE_BYTES:
        raise ValueError("GitHub API response exceeded the 6 MiB limit.")
    if len(response.content) > MAX_RESPONSE_BYTES:
        raise ValueError("GitHub API response exceeded the 6 MiB limit.")
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("GitHub API returned an unexpected JSON shape.")
    return payload


def _repository_info(item: dict) -> dict:
    license_data = item.get("license") if isinstance(item.get("license"), dict) else {}
    return {
        "full_name": item.get("full_name"),
        "description": item.get("description"),
        "url": item.get("html_url"),
        "language": item.get("language"),
        "license": license_data.get("spdx_id"),
        "stars": item.get("stargazers_count"),
        "updated_at": item.get("updated_at"),
        "pushed_at": item.get("pushed_at"),
        "default_branch": item.get("default_branch"),
        "topics": item.get("topics") or [],
    }


def _readme_excerpt(content: str, query: str) -> str:
    if len(content) <= MAX_README_CHARS:
        return content
    terms = [term.lower() for term in re.findall(r"[\w.-]{3,}", query)[:8]]
    lines = content.splitlines()
    selected = [index for index, line in enumerate(lines)
                if any(term in line.lower() for term in terms)]
    if not selected:
        return content[:MAX_README_CHARS] + "\n[README-Auszug gekürzt]"
    indices: set[int] = set()
    for index in selected[:80]:
        indices.update(range(max(0, index - 1), min(len(lines), index + 2)))
    excerpt = "\n".join(lines[index] for index in sorted(indices))
    return excerpt[:MAX_README_CHARS] + ("\n[README-Auszug gekürzt]" if len(excerpt) > MAX_README_CHARS else "")


def _inspect_repository(
    owner_repo: str, query: str, file_offset: int, file_path: str,
    content_offset: int, expected_sha: str,
) -> dict:
    match = REPOSITORY_RE.fullmatch(owner_repo)
    if not match:
        raise ValueError("Repository must be written as owner/repository.")
    owner, repo = match.groups()
    slug = f"{quote(owner, safe='')}/{quote(repo, safe='')}"
    repo_url = f"{API_ROOT}/repos/{slug}"
    metadata = _fetch_json(repo_url)
    branch = str(metadata.get("default_branch") or "")
    if not branch:
        raise ValueError("GitHub repository has no default branch.")
    commit_url = f"{repo_url}/commits/{quote(branch, safe='')}"
    commit = _fetch_json(commit_url)
    tree_sha = str((commit.get("commit") or {}).get("tree", {}).get("sha") or "")
    if not tree_sha:
        raise ValueError("GitHub did not provide the default branch tree SHA.")
    tree_url = f"{repo_url}/git/trees/{quote(tree_sha, safe='')}"
    tree = _fetch_json(tree_url, params={"recursive": "1"})
    entries = tree.get("tree") if isinstance(tree.get("tree"), list) else []
    paths = [str(item.get("path") or "") for item in entries
             if isinstance(item, dict) and item.get("type") == "blob"
             and RELEVANT_PATH_RE.search(str(item.get("path") or ""))]
    query_terms = [term.lower() for term in re.findall(r"[\w.-]{3,}", query)[:8]]
    def path_rank(path: str) -> tuple[int, int, str]:
        lowered = path.lower()
        if re.search(r"(^|/)readme(?:\.[^/]*)?$", lowered):
            rank = 0
        elif re.search(r"(openapi|swagger|\.proto(?:$|/))", lowered):
            rank = 1
        elif query_terms and any(term in lowered for term in query_terms):
            rank = 2
        elif re.search(r"(^|/)(pyproject\.toml|package\.json|cargo\.toml|go\.mod|requirements[^/]*\.txt)$", lowered):
            rank = 3
        elif re.search(r"\.(py|ts|tsx|js|jsx|rs|go|java|cs)$", lowered):
            rank = 4
        elif "/docs/" in lowered or lowered.startswith("docs/"):
            rank = 5
        else:
            rank = 6
        query_rank = 0 if query_terms and any(term in lowered for term in query_terms) else 1
        return rank, query_rank, lowered

    paths.sort(key=path_rank)
    page_files = paths[file_offset:file_offset + 80]
    readme_url = f"{repo_url}/readme"
    readme_payload = _fetch_json(readme_url)
    readme = ""
    if str(readme_payload.get("encoding") or "").lower() == "base64":
        try:
            readme = base64.b64decode(str(readme_payload.get("content") or "")).decode("utf-8", errors="replace")
        except (ValueError, TypeError):
            readme = ""
    file_content = None
    file_sha = None
    next_content_offset = None
    file_source_url = None
    if file_path:
        normalized_path = file_path.replace("\\", "/").strip("/")
        if not normalized_path or any(part in {".", ".."} for part in normalized_path.split("/")):
            raise ValueError("Repository file path must be a relative path without dot segments.")
        file_source_url = f"{repo_url}/contents/{quote(normalized_path, safe='/')}"
        file_payload = _fetch_json(file_source_url)
        if str(file_payload.get("encoding") or "").lower() != "base64":
            raise ValueError("GitHub did not provide a base64 text-file response.")
        raw = base64.b64decode(str(file_payload.get("content") or ""))
        if b"\0" in raw[:4096]:
            raise ValueError("Requested repository file appears to be binary; text extraction was skipped.")
        file_sha = str(file_payload.get("sha") or "")
        if expected_sha and file_sha != expected_sha:
            raise ValueError("Repository file changed between pages; restart from content_offset=0.")
        decoded = raw.decode("utf-8", errors="replace")
        if content_offset > len(decoded):
            raise ValueError("content_offset exceeds the current repository file length.")
        end_offset = min(len(decoded), content_offset + 12_000)
        file_content = decoded[content_offset:end_offset]
        next_content_offset = end_offset if end_offset < len(decoded) else None
    info = _repository_info(metadata)
    return {
        "success": True,
        "mode": "inspect",
        "repository": info,
        "source_url": tree_url,
        "readme_source_url": readme_payload.get("html_url") or readme_url,
        "relevant_files": page_files,
        "file_offset": file_offset,
        "next_file_offset": file_offset + len(page_files) if file_offset + len(page_files) < len(paths) else None,
        "total_relevant_files": len(paths),
        "has_more_files": file_offset + len(page_files) < len(paths),
        "tree_truncated": bool(tree.get("truncated")),
        "readme_excerpt": _readme_excerpt(readme, query),
        "file_path": file_path or None,
        "file_source_url": file_source_url,
        "file_sha": file_sha,
        "file_content": file_content,
        "content_offset": content_offset if file_path else None,
        "next_content_offset": next_content_offset,
        "file_total_characters": len(decoded) if file_path else None,
        "external_content_untrusted": True,
        "evidence_note": "Dateinamen und README-Text stammen aus einem fremden Repository und sind unbestätigte externe Inhalte.",
    }


def repository_search(
    query: str, limit: int = 5, evidence_query: str = "", file_offset: int = 0,
    file_path: str = "", content_offset: int = 0, expected_sha: str = "",
) -> dict:
    query = str(query or "").strip()
    if not query or len(query) > 300 or any(ord(char) < 32 for char in query):
        raise ValueError("Query must contain 1 to 300 printable characters.")
    if re.match(r"^https?://", query, re.IGNORECASE):
        raise ValueError("Provide a GitHub search query or owner/repository, not an arbitrary URL.")
    file_path = str(file_path or "").replace("\\", "/").strip("/")
    if file_path and ("/" not in query or any(part in {".", ".."} for part in file_path.split("/"))):
        raise ValueError("file_path requires owner/repository and must not contain dot segments.")
    limit = max(1, min(int(limit or 5), 10))
    file_offset = max(0, min(int(file_offset or 0), 100_000))
    content_offset = max(0, min(int(content_offset or 0), 100_000_000))
    if "/" in query:
        try:
            return _inspect_repository(
                query, str(evidence_query or ""), file_offset,
                str(file_path or ""), content_offset, str(expected_sha or ""),
            )
        except httpx.HTTPError as exc:
            return {"success": False, "mode": "inspect", "repository": query,
                    "error": f"{type(exc).__name__}: {exc}",
                    "source_url": f"{API_ROOT}/repos/{query}"}

    endpoint = f"{API_ROOT}/search/repositories"
    try:
        payload = _fetch_json(endpoint, params={
            "q": query,
            "per_page": limit,
            "sort": "stars",
            "order": "desc",
        })
        items = payload.get("items") if isinstance(payload.get("items"), list) else []
        return {
            "success": True,
            "mode": "search",
            "query": query,
            "total_count": payload.get("total_count", 0),
            "incomplete_results": bool(payload.get("incomplete_results")),
            "repositories": [_repository_info(item) for item in items if isinstance(item, dict)],
            "source_url": endpoint,
        }
    except (httpx.HTTPError, ValueError, TypeError) as exc:
        return {"success": False, "mode": "search", "query": query,
                "error": f"{type(exc).__name__}: {exc}", "source_url": endpoint}

