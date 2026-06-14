[HUMAN_NOTE] This README was written by AI using extensive context information, and has been read & edited by the designer and validated to be 100% accurate and cover the most important project elements in detail. 

# Volunteer ↔ Organization Matchmaker

An LLM-assisted pipeline that automatically matches skilled volunteers to nonprofits, scores each match against an auto-generated rubric, and emails every organization a ranked shortlist of its best-fit candidates.

> **Portfolio note.** This was a **~3-hour MVP** built to prove out the concept and handed to the organization along with a list of suggested next steps (see [Future improvements](#future-improvements)) for myself or someone else to build on. The live data sources, credentials, and any identifying details have been removed as the inputs aren't mine to share. This repo is the code and architecture only.

---

## Problem

A volunteer-matching program ran on a single shared spreadsheet with two tabs:

- **Organizations** listing the kind of help they need (labor type) and their cause area.
- **Volunteers** listing the skills they offer and the areas they want to work in.

Matching was entirely manual and pull-based: every org and every volunteer had to remember to open the sheet periodically, scan it themselves, and figure out who might be a fit. Each side was individually responsible for doing this, so good matches were easily missed.

## Solution

For enrolled organizations, the pipeline:

1. **Auto-generates a tailored scoring rubric** for each organization via an LLM call, derived from that org's own project description and requirements.
2. **Scores candidate volunteers** against that rubric (0–10) with a short rationale, after a first-pass filter on overlapping support type.
3. **Emails each organization** a nicely formatted shortlist of its top-ranked prospects, inviting them to reach out directly.

**No accounts, no new tooling.** Enrollment and delivery both run over email that organizations already use, so opting in is trivial and there's nothing new to log into.

---

## How it works

The pipeline is a sequence of small, independently runnable scripts that pass data through a local `data/` working directory. Each stage is idempotent and re-runnable.

| Stage | Script | What it does |
| ----- | ------ | ------------ |
| 0 | [00_pull_from_drive.py](00_pull_from_drive.py) | Pulls the two source tabs (volunteers "Offering Support", organizations "Seeking Support") from Google Sheets via a read-only service account, trims empty rows/columns, and writes clean CSVs. |
| 1 | [01_split_into_json.py](01_split_into_json.py) | Splits each CSV into one normalized JSON record per volunteer / organization — canonicalizing column headers, parsing support types into a controlled vocabulary, and getting stable filenames. |
| 3 | [03_batch_gen_rubrics.py](03_batch_gen_rubrics.py) | For each organization, a **two-stage LLM call** generates a scoring rubric: Stage A drafts criteria from the org's description; Stage B converts the draft into strict, validated JSON (weighted sections summing to 10). Failed parses are automatically retried. |
| 4 | [04_candidate_grading.py](04_candidate_grading.py) | For each org, filters to volunteers whose support type overlaps, then scores each one against that org's rubric (0–10 + rationale). Validates and retries malformed responses. |
| 5 | [05_send_ranked_emails.py](05_send_ranked_emails.py) | Ranks each org's graded candidates, builds a styled HTML email of the top matches (name, contact, skills, availability, score), and sends it via the Gmail API. |

Shared helpers — env loading, header/support-type normalization, CSV/JSON I/O, the Anthropic Batch API client, and JSON validation — live in [pipeline_utils.py](pipeline_utils.py).

### Design notes

- **Batch-first LLM calls.** Rubric generation and grading both use the [Anthropic Messages Batch API](https://docs.claude.com/en/docs/build-with-claude/batch-processing) (with a `--no-batch` fallback) to score many candidates per org cost-effectively, on Claude Haiku.
- **Validate, then retry.** Every model response is parsed and schema-checked (rubric weights sum to 10; scores are 0–10 with a non-empty rationale). Anything that fails validation is re-prompted with a stricter reminder before being marked failed — the pipeline degrades gracefully rather than crashing.
- **Cheap pre-filter before expensive scoring.** Candidates are first narrowed by support-type overlap so the LLM only grades plausible matches.
- **Resumable state.** Rubrics and grades are cached to disk per organization and skipped on re-run unless the source description changed (or `--redo` is passed).

---

## Future improvements

This MVP was deliberately scoped to 3 hours. Suggestions handed off with it, for whoever takes it further:

- **Run automatically every day** and incrementally pick up new volunteers/orgs as they're added.
- **Use LinkedIn data** to enrich volunteer profiles beyond the spreadsheet.
- **Email volunteers too**, each with their own list of matching organizations (currently org-facing only).
- **Factor in cause-area preferences** in matching, not just labor/support type.
- **Improve the rubric-generation prompts** for sharper, more discriminating criteria.
- **Improve the organization descriptions** to get better idea of needs.
- **Go beyond simple rubrics** — a smarter matching algorithm (embeddings, learned ranking, feedback loops).
- **Use stronger LLMs** for higher-quality rubrics and scoring.
- **Richer, longer emails** with more context and reasoning per candidate.
- **Send from an official account** rather than a personal one.

## Tech stack

- **Python** (standard library for HTTP/JSON; no heavy framework)
- **Google Sheets API** — read-only data ingestion via a service account
- **Anthropic Claude (Messages Batch API)** — rubric generation and candidate scoring
- **Gmail API** — OAuth-authenticated outbound email

## Repository layout

```
00_pull_from_drive.py     # Sheets -> raw CSV
01_split_into_json.py     # CSV  -> per-record JSON
03_batch_gen_rubrics.py   # LLM: generate per-org rubric
04_candidate_grading.py   # LLM: score candidates vs. rubric
05_send_ranked_emails.py  # rank + email top matches
pipeline_utils.py         # shared helpers (I/O, API clients, validation)
requirements.txt
data/                     # working data (gitignored)
```

All input data, credentials, OAuth tokens, and the `.env` are gitignored — see [.gitignore](.gitignore). Nothing identifying is committed.

## Running it

The stages run in order, each reading the previous stage's output from `data/`:

```bash
python 00_pull_from_drive.py        # requires a Google service-account JSON
python 01_split_into_json.py
python 03_batch_gen_rubrics.py      # requires ANTHROPIC_API_KEY (env or .env)
python 04_candidate_grading.py
python 05_send_ranked_emails.py     # requires Gmail OAuth credentials
```

Useful flags during development: `--limit` / `--limit-candidate` to process a small subset, `--no-batch` to call the LLM synchronously, `--debug` for verbose logging, and `--debug-html-output` to write an email preview to disk instead of sending.

---
