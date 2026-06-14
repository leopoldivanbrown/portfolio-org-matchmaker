import argparse
from pathlib import Path
from typing import List, Tuple

from google.oauth2 import service_account
from googleapiclient.discovery import build

from pipeline_utils import non_empty, write_csv


SPREADSHEET_ID = "YOUR_SPREADSHEET_ID"
SHEET_CONFIG = [
    ("Offering Support", "offering_support.csv"),
    ("Seeking Support", "seeking_support.csv"),
]
SCOPES = ["https://www.googleapis.com/auth/spreadsheets.readonly"]


def trim_matrix(values: List[List[str]]) -> Tuple[List[str], List[List[str]], Tuple[int, int], Tuple[int, int]]:
    if not values:
        return [], [], (0, 0), (0, 0)
    raw_rows = len(values) - 1
    raw_cols = max((len(row) for row in values), default=0)

    headers = values[0]
    body = values[1:]
    max_cols = max((len(r) for r in values), default=0)
    normalized = [row + [""] * (max_cols - len(row)) for row in body]

    kept_rows = [row for row in normalized if any(non_empty(cell) for cell in row)]
    if not kept_rows:
        return headers[:], [], (raw_rows, raw_cols), (0, len(headers))

    keep_indexes = []
    for i in range(max_cols):
        header_text = headers[i].strip() if i < len(headers) else ""
        has_data = any(non_empty(row[i]) for row in kept_rows)
        if has_data or header_text:
            keep_indexes.append(i)

    trimmed_headers = [(headers[i] if i < len(headers) else "").strip() for i in keep_indexes]
    trimmed_rows = [[row[i] for i in keep_indexes] for row in kept_rows]
    return trimmed_headers, trimmed_rows, (raw_rows, raw_cols), (len(trimmed_rows), len(trimmed_headers))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--credentials",
        default="service-account-credentials.json",
        help="Service account credentials json path",
    )
    parser.add_argument(
        "--out-dir",
        default="data/raw_csv",
        help="Output directory for csv files",
    )
    args = parser.parse_args()

    creds = service_account.Credentials.from_service_account_file(args.credentials, scopes=SCOPES)
    service = build("sheets", "v4", credentials=creds)

    out_dir = Path(args.out_dir)
    for sheet_name, output_name in SHEET_CONFIG:
        result = (
            service.spreadsheets()
            .values()
            .get(spreadsheetId=SPREADSHEET_ID, range=f"'{sheet_name}'")
            .execute()
        )
        values = result.get("values", [])
        headers, rows, raw_shape, trimmed_shape = trim_matrix(values)
        if not headers:
            raise RuntimeError(f"Sheet '{sheet_name}' returned no headers.")

        output_path = out_dir / output_name
        write_csv(output_path, headers, rows)
        print(
            f"{sheet_name}: raw rows/cols={raw_shape[0]}/{raw_shape[1]}, "
            f"trimmed rows/cols={trimmed_shape[0]}/{trimmed_shape[1]} -> {output_path}"
        )


if __name__ == "__main__":
    main()

