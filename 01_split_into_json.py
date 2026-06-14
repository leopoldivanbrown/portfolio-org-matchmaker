import argparse
import csv
from pathlib import Path
from typing import Dict, List

from pipeline_utils import (
    canonicalize_headers,
    dedupe_name,
    parse_support_types,
    pick_first_present,
    slugify_filename,
    write_json,
)


def load_structured_csv(path: Path) -> List[Dict[str, str]]:
    with path.open("r", encoding="utf-8", newline="") as f:
        raw_rows = list(csv.reader(f))
    if not raw_rows:
        return []

    header_idx = None
    normalized_header: List[str] = []
    for idx, row in enumerate(raw_rows):
        maybe_header = canonicalize_headers(row)
        has_support_type = "support_type" in maybe_header
        has_identity = "name" in maybe_header or "organization" in maybe_header
        if has_support_type and has_identity:
            header_idx = idx
            normalized_header = maybe_header
            break

    if header_idx is None:
        raise RuntimeError(f"Could not detect header row in {path}")

    keep_indexes = [i for i, key in enumerate(normalized_header) if not key.startswith("field")]
    filtered_header = [normalized_header[i] for i in keep_indexes]

    records: List[Dict[str, str]] = []
    for row in raw_rows[header_idx + 1 :]:
        padded = row + [""] * (len(normalized_header) - len(row))
        record = {key: (padded[idx] or "").strip() for key, idx in zip(filtered_header, keep_indexes)}
        if any(str(value).strip() for value in record.values()):
            records.append(record)
    return records


def normalize_row(raw_row: Dict[str, str], raw_headers: List[str], source_sheet: str, source_index: int) -> Dict[str, object]:
    normalized_headers = canonicalize_headers(raw_headers)
    out: Dict[str, object] = {}
    for raw_key, normalized_key in zip(raw_headers, normalized_headers):
        out[normalized_key] = (raw_row.get(raw_key) or "").strip()

    if "support_type" in out:
        out["support_type"] = parse_support_types(out.get("support_type"))
    else:
        out["support_type"] = []

    out["source_sheet"] = source_sheet
    out["source_row_index"] = source_index

    if "updated_date" not in out:
        updated_guess = pick_first_present(out, ["date_updated", "updated", "last_updated"], "")
        if updated_guess:
            out["updated_date"] = updated_guess

    if source_sheet == "Offering Support":
        out["name"] = pick_first_present(out, ["name", "full_name", "record_name"], "")
        out["linkedin_profile"] = pick_first_present(out, ["linkedin_cv", "linkedin", "cv", "linkedin_profile"], "")
        out["description"] = pick_first_present(out, ["skills_expertise", "description", "additional_notes"], "")
        out["availability"] = pick_first_present(
            out, ["volunteering_hours_timezone", "time_commitment", "availability"], ""
        )
    else:
        out["organization_name"] = pick_first_present(out, ["organization", "organization_name", "org_name"], "")

    out["updated_date"] = pick_first_present(
        out,
        ["updated_date", "date_updated", "date_updated_yyyy_mm_dd", "date_updated_yyyy_mm_dd_01"],
        "",
    )

    return out


def write_rows(rows: List[Dict[str, str]], target_dir: Path, row_kind: str, source_sheet: str) -> None:
    target_dir.mkdir(parents=True, exist_ok=True)
    raw_headers = list(rows[0].keys()) if rows else []
    all_bases: List[str] = []
    base_counts: Dict[str, int] = {}

    prepared_rows = []
    for idx, row in enumerate(rows, start=2):
        payload = normalize_row(row, raw_headers, source_sheet, idx)
        display_name = pick_first_present(
            payload, ["full_name", "name", "organization_name", "org_name"], f"{row_kind}-{idx}"
        )
        base = slugify_filename(display_name)
        all_bases.append(base)
        base_counts[base] = base_counts.get(base, 0) + 1
        prepared_rows.append((payload, display_name, base))

    seen_per_base: Dict[str, int] = {}
    planned_filenames = set()
    used_names = set()
    for payload, display_name, base in prepared_rows:
        if base_counts.get(base, 0) > 1:
            seen_per_base[base] = seen_per_base.get(base, 0) + 1
            file_base = f"{base}-{seen_per_base[base]:02d}"
        else:
            file_base = dedupe_name(base, used_names)
        planned_filenames.add(f"{file_base}.json")
        payload["record_name"] = display_name
        write_json(target_dir / f"{file_base}.json", payload)

    for existing in target_dir.glob("*.json"):
        if existing.name.endswith("_grading.json"):
            continue
        if existing.name not in planned_filenames:
            existing.unlink()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--volunteers-csv", default="data/raw_csv/offering_support.csv")
    parser.add_argument("--organizations-csv", default="data/raw_csv/seeking_support.csv")
    parser.add_argument("--data-root", default="data")
    args = parser.parse_args()

    data_dir = Path(args.data_root)
    volunteers_dir = data_dir / "volunteers"
    organizations_dir = data_dir / "organizations"

    volunteers_rows = load_structured_csv(Path(args.volunteers_csv))
    organizations_rows = load_structured_csv(Path(args.organizations_csv))

    if volunteers_rows:
        write_rows(volunteers_rows, volunteers_dir, "volunteer", "Offering Support")
    if organizations_rows:
        write_rows(organizations_rows, organizations_dir, "organization", "Seeking Support")

    print(f"volunteers: {len(volunteers_rows)} -> {volunteers_dir}")
    print(f"organizations: {len(organizations_rows)} -> {organizations_dir}")


if __name__ == "__main__":
    main()

