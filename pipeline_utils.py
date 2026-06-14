import csv
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


CANONICAL_SUPPORT_TYPES = {
    "strategy": "Strategy",
    "operations": "Operations",
    "fundraising": "Fundraising",
    "project management": "Project Management",
    "technology": "Technology",
    "research": "Research",
    "personnel support": "Personnel Support",
    "other": "Other",
}


def load_dotenv(dotenv_path: Path) -> None:
    if not dotenv_path.exists():
        return
    for line in dotenv_path.read_text(encoding="utf-8").splitlines():
        raw = line.strip()
        if not raw or raw.startswith("#") or "=" not in raw:
            continue
        key, value = raw.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def normalize_header(header: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", (header or "").strip().lower()).strip("_")
    return cleaned or "field"


def canonicalize_headers(headers: Iterable[str]) -> List[str]:
    canonical = []
    seen: Dict[str, int] = {}
    for header in headers:
        key = normalize_header(header)
        if "support" in key and "type" in key:
            key = "support_type"
        if key in seen:
            seen[key] += 1
            key = f"{key}_{seen[key]:02d}"
        else:
            seen[key] = 0
        canonical.append(key)
    return canonical


def parse_support_types(value: Any) -> List[str]:
    if value is None:
        return []
    text = str(value).strip()
    if not text:
        return []
    chunks = re.split(r"[,;/\n|]+", text)
    parsed = []
    for chunk in chunks:
        raw = chunk.strip()
        if not raw:
            continue
        lowered = raw.lower()
        mapped = CANONICAL_SUPPORT_TYPES.get(lowered, raw.title())
        if mapped not in parsed:
            parsed.append(mapped)
    return parsed


def slugify_filename(name: str) -> str:
    safe = re.sub(r"[^a-zA-Z0-9]+", "-", (name or "").strip().lower()).strip("-")
    return safe or "unnamed"


def dedupe_name(base_name: str, existing_names: set) -> str:
    if base_name not in existing_names:
        existing_names.add(base_name)
        return base_name
    i = 1
    while True:
        candidate = f"{base_name}-{i:02d}"
        if candidate not in existing_names:
            existing_names.add(candidate)
            return candidate
        i += 1


def read_csv(path: Path) -> List[Dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path: Path, headers: List[str], rows: List[List[str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        writer.writerows(rows)


def read_json(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, payload: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")


def non_empty(value: Any) -> bool:
    return value is not None and str(value).strip() != ""


def pick_first_present(row: Dict[str, Any], keys: Iterable[str], default: str = "") -> str:
    for key in keys:
        value = row.get(key)
        if non_empty(value):
            return str(value).strip()
    return default


def _anthropic_request(method: str, endpoint: str, api_key: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    url = f"https://api.anthropic.com{endpoint}"
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url=url,
        data=body,
        method=method,
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Anthropic API error {exc.code}: {raw}") from exc


def anthropic_batch_create(api_key: str, requests_payload: List[Dict[str, Any]]) -> str:
    response = _anthropic_request(
        "POST",
        "/v1/messages/batches",
        api_key,
        {"requests": requests_payload},
    )
    batch_id = response.get("id")
    if not batch_id:
        raise RuntimeError(f"Missing batch id in response: {response}")
    return batch_id


def anthropic_batch_wait(api_key: str, batch_id: str, poll_seconds: int = 10) -> Dict[str, Any]:
    while True:
        status = _anthropic_request("GET", f"/v1/messages/batches/{batch_id}", api_key)
        processing = status.get("processing_status")
        if processing in {"ended", "canceled", "expired"}:
            return status
        time.sleep(poll_seconds)


def anthropic_batch_results(api_key: str, batch_id: str) -> Dict[str, Dict[str, Any]]:
    req = urllib.request.Request(
        url=f"https://api.anthropic.com/v1/messages/batches/{batch_id}/results",
        method="GET",
        headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Anthropic API error {exc.code}: {raw}") from exc

    try:
        rows = json.loads(raw)
        data_rows = rows.get("data", []) if isinstance(rows, dict) else rows
    except json.JSONDecodeError:
        data_rows = []
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                data_rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue

    result_map: Dict[str, Dict[str, Any]] = {}
    for row in data_rows:
        if not isinstance(row, dict):
            continue
        custom_id = row.get("custom_id")
        result_map[custom_id] = row
    return result_map


def extract_text_from_result(result_row: Dict[str, Any]) -> str:
    result_type = result_row.get("result", {}).get("type")
    if result_type != "succeeded":
        return ""
    content = result_row.get("result", {}).get("message", {}).get("content", [])
    chunks = []
    for block in content:
        if block.get("type") == "text":
            chunks.append(block.get("text", ""))
    return "\n".join(chunks).strip()


def parse_json_block(text: str) -> Optional[Dict[str, Any]]:
    if not text:
        return None
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n", "", text)
        text = re.sub(r"\n```$", "", text)
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
        return None
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not match:
            return None
        try:
            parsed = json.loads(match.group(0))
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None


def validate_rubric_json(payload: Dict[str, Any]) -> bool:
    sections = payload.get("sections")
    if not isinstance(sections, list) or not sections:
        return False
    total = 0.0
    for section in sections:
        if not isinstance(section, dict):
            return False
        if not isinstance(section.get("title"), str) or not section.get("title").strip():
            return False
        try:
            weight = float(section.get("weight"))
        except (TypeError, ValueError):
            return False
        total += weight
    return abs(total - 10.0) < 0.0001


def validate_candidate_grade(payload: Dict[str, Any]) -> bool:
    try:
        score = float(payload.get("score"))
    except (TypeError, ValueError):
        return False
    if score < 0 or score > 10:
        return False
    explanation = payload.get("explanation")
    return isinstance(explanation, str) and explanation.strip() != ""


def overlap_support_types(org_types: List[str], volunteer_types: List[str]) -> List[str]:
    org_set = {t.lower(): t for t in org_types}
    overlaps = []
    for volunteer_type in volunteer_types:
        key = volunteer_type.lower()
        if key in org_set and org_set[key] not in overlaps:
            overlaps.append(org_set[key])
    return overlaps

