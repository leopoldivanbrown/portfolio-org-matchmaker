import argparse
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List, Tuple

from pipeline_utils import (
    anthropic_batch_create,
    anthropic_batch_results,
    anthropic_batch_wait,
    extract_text_from_result,
    load_dotenv,
    overlap_support_types,
    parse_json_block,
    read_json,
    validate_candidate_grade,
    write_json,
)


MODEL = "claude-haiku-4-5"


def build_prompt(org_name: str, org_description: str, rubric: Dict[str, object], volunteer: Dict[str, object]) -> str:
    return (
        "Score this volunteer for fit to this specific organization and specific opportunity.\n"
        "Return JSON only in this exact format:\n"
        '{"score": 0.0, "explanation": "short rationale"}\n'
        "score must be between 0 and 10.\n\n"
        f"ORGANIZATION NAME:\n{org_name}\n\n"
        f"ORGANIZATION DESCRIPTION:\n{org_description}\n\n"
        f"RUBRIC:\n{rubric}\n\n"
        f"VOLUNTEER:\n{volunteer}"
    )


def load_volunteers(volunteer_dir: Path) -> List[Tuple[str, Dict[str, object]]]:
    volunteers = []
    for vf in sorted(volunteer_dir.glob("*.json")):
        volunteers.append((vf.stem, read_json(vf)))
    return volunteers


def ensure_rubric_state(org_files: List[Path], grading_dir: Path) -> None:
    missing = []
    for org_file in org_files:
        grading_file = grading_dir / f"{org_file.stem}_grading.json"
        payload = read_json(grading_file)
        if payload.get("rubric_status") not in {"ok", "failed", "skipped"}:
            missing.append(grading_file.name)
    if missing:
        raise RuntimeError(f"Missing rubric status for files: {missing}")


def anthropic_single_results(
    api_key: str, requests_payload: List[Dict[str, object]], debug: bool = False
) -> Dict[str, Dict[str, object]]:
    result_map: Dict[str, Dict[str, object]] = {}
    for request_item in requests_payload:
        custom_id = str(request_item.get("custom_id", ""))
        params = request_item.get("params", {})
        if debug:
            print(f"[debug] single request: {custom_id}")
        req = urllib.request.Request(
            url="https://api.anthropic.com/v1/messages",
            data=json.dumps(params).encode("utf-8"),
            method="POST",
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                msg = json.loads(resp.read().decode("utf-8"))
            result_map[custom_id] = {"result": {"type": "succeeded", "message": msg}}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            if debug:
                print(f"[debug] single request failed for {custom_id}: {exc.code} {raw}")
            result_map[custom_id] = {"result": {"type": "errored", "error": {"message": raw}}}
    return result_map


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-root", default="data")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--limit-candidate", type=int, default=0)
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--no-batch", action="store_true")
    args = parser.parse_args()

    load_dotenv(Path(".env"))
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError("Missing ANTHROPIC_API_KEY in environment or .env")

    data_dir = Path(args.data_root)
    org_dir = data_dir / "organizations"
    volunteer_dir = data_dir / "volunteers"
    grading_dir = data_dir / "grading"
    org_files = sorted(org_dir.glob("*.json"))
    if args.limit > 0:
        org_files = org_files[: args.limit]
    if args.debug:
        print(f"[debug] organizations selected: {len(org_files)}")

    ensure_rubric_state(org_files, grading_dir)
    volunteers = load_volunteers(volunteer_dir)

    for org_file in org_files:
        org_payload = read_json(org_file)
        org_name = str(
            org_payload.get("record_name")
            or org_payload.get("organization_name")
            or org_payload.get("organization")
            or org_file.stem
        )
        org_types = org_payload.get("support_type") or []
        if not isinstance(org_types, list):
            org_types = []

        grading_file = grading_dir / f"{org_file.stem}_grading.json"
        grade_payload = read_json(grading_file)
        rubric_status = grade_payload.get("rubric_status")
        rubric = grade_payload.get("rubric")

        if rubric_status != "ok" or not rubric:
            grade_payload["candidate_grading_status"] = "skipped_due_to_missing_rubric"
            write_json(grading_file, grade_payload)
            continue

        candidates = []
        for volunteer_stem, volunteer_payload in volunteers:
            volunteer_types = volunteer_payload.get("support_type") or []
            if not isinstance(volunteer_types, list):
                volunteer_types = []
            overlap = overlap_support_types(org_types, volunteer_types)
            if overlap:
                candidates.append((volunteer_stem, volunteer_payload, overlap))

        if not candidates:
            grade_payload["candidate_grading_status"] = "ok"
            grade_payload["graded_candidates"] = []
            write_json(grading_file, grade_payload)
            continue
        if args.limit_candidate > 0:
            candidates = candidates[: args.limit_candidate]
        if args.debug:
            print(f"[debug] {org_file.name}: candidate count={len(candidates)}")

        requests = []
        for volunteer_stem, volunteer_payload, _ in candidates:
            custom_id = f"{org_file.stem}__{volunteer_stem}"
            requests.append(
                {
                    "custom_id": custom_id,
                    "params": {
                        "model": MODEL,
                        "max_tokens": 800,
                        "messages": [
                            {
                                "role": "user",
                                "content": build_prompt(
                                    org_name,
                                    str(grade_payload.get("description", "")),
                                    rubric,
                                    volunteer_payload,
                                ),
                            }
                        ],
                    },
                }
            )

        if args.no_batch:
            if args.debug:
                print(f"[debug] {org_file.name}: first pass using no-batch mode")
            first_results = anthropic_single_results(api_key, requests, debug=args.debug)
        else:
            batch_id = anthropic_batch_create(api_key, requests)
            if args.debug:
                print(f"[debug] {org_file.name}: first batch id={batch_id}")
            anthropic_batch_wait(api_key, batch_id)
            first_results = anthropic_batch_results(api_key, batch_id)

        retry_requests = []
        for volunteer_stem, volunteer_payload, overlap in candidates:
            custom_id = f"{org_file.stem}__{volunteer_stem}"
            output_key = f"{volunteer_stem}.json"
            text = extract_text_from_result(first_results.get(custom_id, {}))
            parsed = parse_json_block(text) or {}
            if validate_candidate_grade(parsed):
                parsed["overlap_support_type"] = overlap
                grade_payload[output_key] = parsed
            else:
                retry_requests.append(
                    {
                        "custom_id": custom_id,
                        "params": {
                            "model": MODEL,
                            "max_tokens": 800,
                            "messages": [
                                {
                                    "role": "user",
                                    "content": (
                                        build_prompt(
                                            org_name,
                                            str(grade_payload.get("description", "")),
                                            rubric,
                                            volunteer_payload,
                                        )
                                        + "\n\nReminder: return strict JSON only."
                                    ),
                                }
                            ],
                        },
                    }
                )

        retry_results = {}
        if retry_requests:
            if args.no_batch:
                if args.debug:
                    print(f"[debug] {org_file.name}: retry using no-batch mode")
                retry_results = anthropic_single_results(api_key, retry_requests, debug=args.debug)
            else:
                retry_batch = anthropic_batch_create(api_key, retry_requests)
                if args.debug:
                    print(f"[debug] {org_file.name}: retry batch id={retry_batch}")
                anthropic_batch_wait(api_key, retry_batch)
                retry_results = anthropic_batch_results(api_key, retry_batch)

        graded_keys = []
        for volunteer_stem, _, overlap in candidates:
            output_key = f"{volunteer_stem}.json"
            if output_key in grade_payload and isinstance(grade_payload[output_key], dict) and "score" in grade_payload[output_key]:
                graded_keys.append(output_key)
                continue
            custom_id = f"{org_file.stem}__{volunteer_stem}"
            parsed = parse_json_block(extract_text_from_result(retry_results.get(custom_id, {})) or "") or {}
            if validate_candidate_grade(parsed):
                parsed["overlap_support_type"] = overlap
                grade_payload[output_key] = parsed
            else:
                grade_payload[output_key] = {"score": None, "explanation": None, "status": "failed"}
            graded_keys.append(output_key)

        grade_payload["graded_candidates"] = graded_keys
        grade_payload["candidate_grading_status"] = "ok"
        write_json(grading_file, grade_payload)
        print(f"{org_file.name}: graded {len(graded_keys)} candidates")


if __name__ == "__main__":
    main()

