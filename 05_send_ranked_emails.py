import argparse
import html
import importlib.util
import os
import sys
from pathlib import Path
from typing import Dict, List, Tuple

from pipeline_utils import overlap_support_types, read_json


TARGET_EMAIL = "recipient@example.com"
MATCHMAKING_ORG_NAME = "Undisclosed Matchmaking Org"


def load_auth_module(auth_module_path: Path):
    spec = importlib.util.spec_from_file_location("mass_email_auth", auth_module_path)
    if not spec or not spec.loader:
        raise RuntimeError(f"Unable to load auth module from {auth_module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["mass_email_auth"] = module
    spec.loader.exec_module(module)
    return module


def score_of(entry: Dict[str, object]) -> float:
    value = entry.get("score")
    try:
        return float(value)
    except (TypeError, ValueError):
        return -1.0


def collect_top_candidates(org_payload: Dict[str, object], grading_payload: Dict[str, object], volunteer_dir: Path) -> List[Tuple[str, Dict[str, object], Dict[str, object]]]:
    org_types = org_payload.get("support_type") or []
    if not isinstance(org_types, list):
        org_types = []
    candidates = []
    for key, grade in grading_payload.items():
        if not key.endswith(".json") or not isinstance(grade, dict):
            continue
        volunteer_file = volunteer_dir / key
        volunteer = read_json(volunteer_file)
        if not volunteer:
            continue
        volunteer_types = volunteer.get("support_type") or []
        if not isinstance(volunteer_types, list):
            volunteer_types = []
        overlap = overlap_support_types(org_types, volunteer_types)
        if not overlap:
            continue
        grade = dict(grade)
        grade["overlap_support_type"] = overlap
        candidates.append((key, volunteer, grade))
    candidates.sort(key=lambda x: score_of(x[2]), reverse=True)
    return candidates[:7]


def build_email_html(org_name: str, rows: List[Tuple[str, Dict[str, object], Dict[str, object]]]) -> str:
    parts = [
        '<div style="margin:0;padding:0;background:#f4f6f8;">'
        '<div style="max-width:760px;margin:0 auto;padding:20px;font-family:Arial,sans-serif;color:#1f2937;">'
        '<div style="background:#ffffff;border:1px solid #d9e2ec;border-radius:10px;padding:20px;">',
        f'<h2 style="margin:0 0 14px;color:#123f70;font-size:22px;line-height:1.3;">{html.escape(MATCHMAKING_ORG_NAME)} top matched Volunteers for {html.escape(org_name)}</h2>',
    ]
    if not rows:
        parts.append("<p>No overlapping support-type candidates were found.</p>")
        parts.append("</div></div></div>")
        return "\n".join(parts)

    parts.append('<ol style="margin:0;padding:0;list-style:none;">')
    for _, volunteer, grade in rows:
        name = str(volunteer.get("record_name") or volunteer.get("name") or volunteer.get("full_name") or "Unnamed Candidate")
        linkedin = str(volunteer.get("linkedin") or volunteer.get("linkedin_profile") or "").strip()
        contact_information = str(volunteer.get("contact_information") or "").strip()
        description = str(volunteer.get("description") or volunteer.get("long_description") or "")
        additional_notes = str(volunteer.get("additional_notes") or "").strip()
        hours_timezone = str(volunteer.get("volunteering_hours_timezone") or volunteer.get("availability") or "")
        updated_date = str(volunteer.get("updated_date") or volunteer.get("date_updated") or "")
        score = grade.get("score")

        name_html = html.escape(name)
        if linkedin:
            name_html = f'<a href="{html.escape(linkedin)}">{name_html}</a>'

        contact_html = html.escape(contact_information)
        if contact_information:
            if "@" in contact_information and "://" not in contact_information:
                contact_html = f'<a href="mailto:{html.escape(contact_information)}">{html.escape(contact_information)}</a>'
            elif contact_information.startswith(("http://", "https://", "www.")):
                href = contact_information if "://" in contact_information else f"https://{contact_information}"
                contact_html = f'<a href="{html.escape(href)}">{html.escape(contact_information)}</a>'
        additional_notes_html = (
            f'<p style="margin:10px 0 8px;line-height:1.45;background:#eef4fb;border:1px solid #d8e6f5;border-radius:6px;padding:8px 10px;"><strong style="color:#123f70;">Additional notes:</strong> {html.escape(additional_notes)}</p>'
            if additional_notes
            else ""
        )

        parts.append(
            '<li style="background:#f7fafc;border:1px solid #d9e2ec;border-left:4px solid #123f70;border-radius:8px;padding:14px;margin:0 0 18px;">'
            '<table role="presentation" style="width:100%;border-collapse:collapse;margin:0 0 8px;"><tr>'
            f'<td style="vertical-align:top;padding:0;"><strong style="font-size:21px;color:#123f70;line-height:1.3;">{name_html}</strong></td>'
            f'<td style="vertical-align:top;text-align:right;padding:0;"><span style="display:inline-block;background:#e6eef7;color:#123f70;border:1px solid #c0d4e7;border-radius:999px;padding:2px 10px;font-size:13px;font-weight:700;">Score: {html.escape(str(score))}/10</span></td>'
            '</tr></table>'
            f'<p style="margin:0 0 10px;line-height:1.45;font-size:14px;color:#36597c;">{contact_html}</p>'
            f'<p style="margin:8px 0;line-height:1.45;background:#eef4fb;border:1px solid #d8e6f5;border-radius:6px;padding:8px 10px;"><strong style="color:#123f70;">Description:</strong> {html.escape(description)}</p>'
            f"{additional_notes_html}"
            f'<p style="margin:10px 0 0;line-height:1.45;"><span style="display:inline-block;background:#ffffff;border:1px solid #d9e2ec;border-radius:6px;padding:4px 8px;margin-right:8px;"><strong style="color:#123f70;">Availability:</strong> {html.escape(hours_timezone)}</span><span style="display:inline-block;background:#ffffff;border:1px solid #d9e2ec;border-radius:6px;padding:4px 8px;"><strong style="color:#123f70;">Updated:</strong> {html.escape(updated_date)}</span></p>'
            "</li>"
        )
    parts.append("</ol>")
    parts.append("</div></div></div>")
    return "\n".join(parts)


def main() -> None:
    os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-root", default="data")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument(
        "--auth-module",
        default="auth.py",
    )
    parser.add_argument(
        "--credentials-file",
        default="client_secret.json",
    )
    parser.add_argument("--token-file", default="token.pickle")
    parser.add_argument("--debug-html-output", default="")
    args = parser.parse_args()

    auth_module = load_auth_module(Path(args.auth_module))
    service = auth_module.get_gmail_service(credentials_file=args.credentials_file, token_file=args.token_file)
    sender_email = auth_module.get_user_email_from_token(token_file=args.token_file) or "me"

    data_dir = Path(args.data_root)
    org_dir = data_dir / "organizations"
    volunteer_dir = data_dir / "volunteers"
    grading_dir = data_dir / "grading"

    org_files = sorted(org_dir.glob("*.json"))
    if args.limit > 0:
        org_files = org_files[: args.limit]

    sent_count = 0
    for org_file in org_files:
        org_payload = read_json(org_file)
        grading_file = grading_dir / f"{org_file.stem}_grading.json"
        grading_payload = read_json(grading_file)
        if not isinstance(grading_payload, dict):
            print(f"skipped: {org_file.name} (no grading data)")
            continue
        has_grading_candidates = any(
            key.endswith(".json") and isinstance(value, dict)
            for key, value in grading_payload.items()
        )
        if not has_grading_candidates:
            print(f"skipped: {org_file.name} (no candidates in grading data)")
            continue
        org_name = str(
            org_payload.get("record_name")
            or org_payload.get("organization_name")
            or org_payload.get("organization")
            or org_file.stem
        )
        rows = collect_top_candidates(org_payload, grading_payload, volunteer_dir)
        body_html = build_email_html(org_name, rows)
        if args.debug_html_output:
            debug_path = Path(args.debug_html_output)
            debug_path.write_text(body_html, encoding="utf-8")
            print(f"debug: wrote html preview to {debug_path}")
        subject = f"Top volunteer matches for {org_name}"
        auth_module.send_email_gmail_api(
            service=service,
            sender_email=sender_email,
            recipient_email=TARGET_EMAIL,
            subject=subject,
            body_text=body_html,
            body_is_html=True,
        )
        sent_count += 1
        print(f"sent: {org_file.name} -> {TARGET_EMAIL}")

    print(f"complete: {sent_count} emails sent to {TARGET_EMAIL}")


if __name__ == "__main__":
    main()

