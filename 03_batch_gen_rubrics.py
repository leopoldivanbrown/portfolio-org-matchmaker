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
    parse_json_block,
    read_json,
    validate_rubric_json,
    write_json,
)


MODEL = "claude-haiku-4-5"


def rubric_context(org_payload: Dict[str, object]) -> str:
    sections = [
        ("Project Description", str(org_payload.get("project_description", "")).strip()),
        ("Other Details", str(org_payload.get("other_details", "")).strip()),
        ("Skills Required", str(org_payload.get("skills_required", "")).strip()),
        ("Time Commitment", str(org_payload.get("time_commitment", "")).strip()),
    ]
    if not any(value for _, value in sections):
        return ""
    return "\n\n".join([f"{label}:\n{value}" for label, value in sections])


def build_stage_a_prompt(context_text: str) -> str:
    return (
        "You are designing a hiring-style rubric to rank volunteer candidates for one organization.\n"
        "Primary objective: rank candidates for specific opportunity fit and specific organization fit.\n"
        "Use the organization description below.\n\n"
        f"ORGANIZATION CONTEXT:\n{context_text}\n\n"
        "Return a concise draft rubric with sections and scoring guidance."
    )


def build_stage_b_prompt(context_text: str, stage_a_text: str) -> str:
    return (
        "Convert the draft rubric into strict JSON only.\n"
        "Output must parse as JSON object with this exact structure:\n"
        '{"sections":[{"title":"Criterion","weight":3.0,"guidance":"How to score"}]}\n'
        "Rules:\n"
        "- sections is an array with >=1 objects\n"
        "- each section has title (string), weight (number), guidance (string)\n"
        "- sum of all section weights must equal 10 exactly\n"
        "- no markdown, no extra keys, JSON only\n\n"
        f"ORGANIZATION CONTEXT:\n{context_text}\n\n"
        f"DRAFT_RUBRIC:\n{stage_a_text}"
    )


def parse_or_none(result_map: Dict[str, Dict[str, object]], custom_id: str) -> Tuple[Dict[str, object], str]:
    text = extract_text_from_result(result_map.get(custom_id, {}))
    parsed = parse_json_block(text) or {}
    return parsed, text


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
    parser.add_argument("--redo", action="store_true")
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--no-batch", action="store_true")
    args = parser.parse_args()

    load_dotenv(Path(".env"))
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        raise RuntimeError("Missing ANTHROPIC_API_KEY in environment or .env")

    org_dir = Path(args.data_root) / "organizations"
    grading_dir = Path(args.data_root) / "grading"
    grading_dir.mkdir(parents=True, exist_ok=True)
    org_files = sorted(org_dir.glob("*.json"))
    if args.limit > 0:
        org_files = org_files[: args.limit]
    if args.debug:
        print(f"[debug] found {len(org_files)} organization files to inspect")

    pending: List[Tuple[Path, Dict[str, object], Path, Dict[str, object]]] = []

    for org_file in org_files:
        org_payload = read_json(org_file)
        context_text = rubric_context(org_payload)
        if not context_text:
            print(f"skip {org_file.name}: missing rubric context fields")
            continue

        grading_file = grading_dir / f"{org_file.stem}_grading.json"
        existing = read_json(grading_file)
        existing_desc = existing.get("description")
        is_outdated = bool(existing and existing_desc != context_text)
        if is_outdated:
            print(f"warning {org_file.name}: reset grading file due to outdated description")
            existing = {}

        already_ok = (
            existing.get("rubric_status") == "ok"
            and existing.get("rubric")
            and existing.get("description") == context_text
        )
        existing_status = str(existing.get("rubric_status", "none"))
        should_retry_failed = existing_status == "failed"
        if already_ok and not args.redo:
            print(f"skip {org_file.name}: rubric up to date")
            continue
        if should_retry_failed:
            print(f"retry {org_file.name}: previous rubric_status=failed")
        if args.debug:
            print(
                f"[debug] queue {org_file.name}: status={existing_status}, "
                f"redo={args.redo}, outdated={is_outdated}"
            )

        base_payload = {"description": context_text, "rubric": None, "rubric_status": "pending"}
        pending.append((org_file, org_payload, grading_file, base_payload))

    if not pending:
        print("no organizations need rubric generation")
        return

    stage_a_requests = []
    for org_file, _, _, _ in pending:
        stage_a_requests.append(
            {
                "custom_id": org_file.stem,
                "params": {
                    "model": MODEL,
                    "max_tokens": 1400,
                    "messages": [{"role": "user", "content": build_stage_a_prompt(rubric_context(read_json(org_file)))}],
                },
            }
        )

    if args.no_batch:
        if args.debug:
            print("[debug] running stage A in no-batch mode")
        stage_a_results = anthropic_single_results(api_key, stage_a_requests, debug=args.debug)
    else:
        stage_a_batch = anthropic_batch_create(api_key, stage_a_requests)
        if args.debug:
            print(f"[debug] stage A batch created: {stage_a_batch}")
        anthropic_batch_wait(api_key, stage_a_batch)
        if args.debug:
            print("[debug] stage A batch completed")
        stage_a_results = anthropic_batch_results(api_key, stage_a_batch)
    if args.debug:
        print(f"[debug] stage A results received: {len(stage_a_results)}")

    stage_b_requests = []
    stage_a_text_map: Dict[str, str] = {}
    for org_file, org_payload, _, _ in pending:
        stage_a_text = extract_text_from_result(stage_a_results.get(org_file.stem, {}))
        stage_a_text_map[org_file.stem] = stage_a_text
        stage_b_requests.append(
            {
                "custom_id": org_file.stem,
                "params": {
                    "model": MODEL,
                    "max_tokens": 1400,
                    "messages": [
                        {"role": "user", "content": build_stage_b_prompt(rubric_context(org_payload), stage_a_text)}
                    ],
                },
            }
        )

    if args.no_batch:
        if args.debug:
            print("[debug] running stage B in no-batch mode")
        stage_b_results = anthropic_single_results(api_key, stage_b_requests, debug=args.debug)
    else:
        stage_b_batch = anthropic_batch_create(api_key, stage_b_requests)
        if args.debug:
            print(f"[debug] stage B batch created: {stage_b_batch}")
        anthropic_batch_wait(api_key, stage_b_batch)
        if args.debug:
            print("[debug] stage B batch completed")
        stage_b_results = anthropic_batch_results(api_key, stage_b_batch)
    if args.debug:
        print(f"[debug] stage B results received: {len(stage_b_results)}")

    retry_requests = []
    retry_targets = {}
    for org_file, org_payload, grading_file, base_payload in pending:
        parsed, _ = parse_or_none(stage_b_results, org_file.stem)
        if validate_rubric_json(parsed):
            base_payload["rubric"] = parsed
            base_payload["rubric_status"] = "ok"
            write_json(grading_file, base_payload)
            continue

        retry_targets[org_file.stem] = (org_payload, grading_file, base_payload)
        retry_requests.append(
            {
                "custom_id": org_file.stem,
                "params": {
                    "model": MODEL,
                    "max_tokens": 1400,
                    "messages": [
                        {
                            "role": "user",
                            "content": (
                                build_stage_b_prompt(rubric_context(org_payload), stage_a_text_map.get(org_file.stem, ""))
                                + "\n\nReminder: return strict JSON object only."
                            ),
                        }
                    ],
                },
            }
        )

    if retry_requests:
        if args.debug:
            print(f"[debug] scheduling retry batch for {len(retry_requests)} organizations")
        if args.no_batch:
            if args.debug:
                print("[debug] running retry in no-batch mode")
            retry_results = anthropic_single_results(api_key, retry_requests, debug=args.debug)
        else:
            retry_batch = anthropic_batch_create(api_key, retry_requests)
            if args.debug:
                print(f"[debug] retry batch created: {retry_batch}")
            anthropic_batch_wait(api_key, retry_batch)
            if args.debug:
                print("[debug] retry batch completed")
            retry_results = anthropic_batch_results(api_key, retry_batch)
        for custom_id, (_, grading_file, base_payload) in retry_targets.items():
            parsed, _ = parse_or_none(retry_results, custom_id)
            if validate_rubric_json(parsed):
                base_payload["rubric"] = parsed
                base_payload["rubric_status"] = "ok"
            else:
                base_payload["rubric"] = None
                base_payload["rubric_status"] = "failed"
                if args.debug:
                    print(f"[debug] final parse failed for {custom_id}")
            write_json(grading_file, base_payload)
    else:
        for _, _, grading_file, base_payload in pending:
            if base_payload.get("rubric_status") != "ok":
                base_payload["rubric"] = None
                base_payload["rubric_status"] = "failed"
                write_json(grading_file, base_payload)

    print(f"rubric generation complete: {len(pending)} organizations processed")


if __name__ == "__main__":
    main()

