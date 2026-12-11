#!/usr/bin/env python3
"""One-time lossless export from the PI-agent 2026-11-25 handover package.

The handover package is treated as read-only. This script reads its CSV/JSON
snapshot, the 12 fixture HTML files, the 342 storage files and the 177 golden
conditions, then writes a self-contained data package with:

  policies.jsonl        167 policy metadata + raw_text
  files.jsonl           341 policy file metadata + extracted_text
  clauses.jsonl          19,375 clause rows with char coordinates
  conditions.jsonl      177 golden conditions
  sources.jsonl          14 ledger sources + 1 corpus source
  policy_industries.jsonl 32 fixture industry mappings (optional but needed)
  application_windows.jsonl 7 fixture windows (optional)
  dictionaries/          region_map.csv, industry_map.csv
  source_evidence/       original policy_source.csv + source ledger CSV
  files/                 every raw policy file, keyed by storage_key
  manifest.json         counts + SHA256 of every exported file
  VERIFY.json           fail-closed verification report

Exit code 0 only when all hard checks pass.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import json
import shutil
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_SOURCE = Path(
    r"E:\agent\05_PI企业政策资质预审助手-王禹翔-未完成\PI-agent交付包\PI-agent"
)
DEFAULT_OUT = Path(
    r"E:\agent\PolicyGuard-Agent\data\migration\pi_export_20261211"
)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def read_csv(path: Path) -> list[dict]:
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def read_jsonl(path: Path) -> list[dict]:
    rows = []
    with path.open("r", encoding="utf-8") as stream:
        for line in stream:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def write_jsonl(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False, sort_keys=True))
            stream.write("\n")


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def load_normalize_text(source: Path):
    module_path = source / "backend/app/domain/text_normalize.py"
    spec = importlib.util.spec_from_file_location("pi_text_normalize", module_path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"cannot load normalize_text from {module_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.normalize_text


def row_key(row: dict, columns: list[str]) -> dict:
    return {key: row.get(key) for key in columns}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args()

    source: Path = args.source.resolve()
    out: Path = args.out.resolve()
    if not source.is_dir():
        raise SystemExit(f"source package not found: {source}")
    if out.exists():
        raise SystemExit(f"output directory already exists (refusing to overwrite): {out}")

    handover = source / "handover-data"
    data = source / "data"
    normalize_text = load_normalize_text(source)

    policy_source_rows = read_csv(handover / "policy_source.csv")
    policy_docs = read_csv(handover / "policy_document.csv")
    policy_files = read_csv(handover / "policy_file.csv")
    policy_clauses = read_csv(handover / "policy_clause.csv")
    supplement = json.loads((handover / "supplement-clauses.json").read_text("utf-8"))
    fixtures = json.loads((data / "fixtures/demo_policies.json").read_text("utf-8"))["policies"]
    ledger = read_csv(data / "dictionaries/01_政策来源台账.csv")
    regions = read_csv(data / "dictionaries/region_map.csv")
    industries = read_csv(data / "dictionaries/industry_map.csv")
    conditions = read_jsonl(data / "golden/F12_conditions_v1.jsonl")
    condition_meta = json.loads((data / "golden/F12_conditions_v1.meta.json").read_text("utf-8"))

    policy_columns = list(policy_docs[0].keys())
    file_columns = list(policy_files[0].keys())
    clause_columns = list(policy_clauses[0].keys())

    problems: list[str] = []
    checks: dict[str, dict[str, int]] = {}

    def check(name: str, rows: list[tuple[bool, str]]) -> None:
        failed = [message for ok, message in rows if not ok]
        checks[name] = {"checked": len(rows), "failed": len(failed)}
        problems.extend(f"{name}: {message}" for message in failed[:50])

    out.mkdir(parents=True, exist_ok=True)
    (out / "files").mkdir(parents=True, exist_ok=True)
    (out / "dictionaries").mkdir(parents=True, exist_ok=True)
    (out / "source_evidence").mkdir(parents=True, exist_ok=True)

    # ---------------------------------------------------------------- policies
    policies: dict[str, dict] = {}
    for row in policy_docs:
        policy_row = {"origin": "liaoning_csv", **row_key(row, policy_columns)}
        policy_row["raw_text_available"] = bool(policy_row.get("raw_text"))
        if not policy_row["raw_text_available"]:
            policy_row["raw_text_sha256"] = None
        policies[row["policy_id"]] = policy_row

    fixture_raw_text: dict[str, str] = {}
    fixture_file_rows: list[dict] = []
    fixture_clause_rows: list[dict] = []
    fixture_manifest = {
        entry["policy_id"]: entry
        for entry in json.loads((data / "sources/policies_manifest.json").read_text("utf-8"))["files"]
    }

    for fixture in fixtures:
        policy_id = fixture["policy_id"]
        if policy_id in policies:
            raise SystemExit(f"duplicate policy_id across CSV and fixture: {policy_id}")
        html_path = data / "sources/policies" / f"{policy_id}.html"
        raw_html_bytes = html_path.read_bytes()
        html_sha = sha256_bytes(raw_html_bytes)
        manifest_entry = fixture_manifest.get(policy_id)
        if manifest_entry and manifest_entry.get("sha256") != html_sha:
            problems.append(f"fixture manifest SHA mismatch: {policy_id}")
        raw_text = normalize_text(raw_html_bytes.decode("utf-8", errors="ignore"))
        fixture_raw_text[policy_id] = raw_text

        policy_row = {key: None for key in policy_columns}
        policy_row.update(
            {
                "policy_id": policy_id,
                "source_id": fixture.get("source_id"),
                "title": fixture.get("title"),
                "issuer": fixture.get("issuer"),
                "document_no": fixture.get("document_no"),
                "region_code": fixture.get("region_code"),
                "region_name": fixture.get("region_name"),
                "policy_type": fixture.get("policy_type"),
                "published_at": fixture.get("published_at"),
                "effective_from": fixture.get("effective_from"),
                "effective_to": fixture.get("effective_to"),
                "status": fixture.get("status"),
                "source_url": fixture.get("source_url"),
                "deadline": fixture.get("deadline"),
                "supersedes": fixture.get("supersedes"),
                "revision_of": fixture.get("revision_of"),
                "raw_text": raw_text,
                "raw_text_sha256": sha256_text(raw_text),
                "review_status": fixture.get("review_status"),
                "last_verified_at": fixture.get("last_verified_at"),
            }
        )
        policy_row["raw_text_available"] = True
        policies[policy_id] = {"origin": "fixture", **policy_row}

        file_row = {key: None for key in file_columns}
        file_row.update(
            {
                "file_id": f"FILE-{policy_id}",
                "policy_id": policy_id,
                "source_url": fixture.get("source_url"),
                "storage_key": f"policies/{policy_id}/{html_sha}.html",
                "mime_type": "text/html",
                "sha256": html_sha,
                "byte_size": len(raw_html_bytes),
                "fetched_at": "2026-11-04T10:00:00+08:00",
                "parse_status": "parsed",
                "role": "body",
                "extracted_text": raw_text,
                "extracted_sha256": html_sha,
                "parse_error": None,
                "failure_cache_version": None,
                "failure_cache_source_sha256": None,
            }
        )
        fixture_file_rows.append({"origin": "fixture", **file_row})

        for clause in fixture.get("clauses", []):
            start = raw_text.find(clause["text"])
            if start < 0:
                problems.append(f"fixture clause not found in normalized text: {clause['clause_id']}")
                continue
            declared_start = clause.get("char_start")
            if declared_start is not None and declared_start != start:
                problems.append(
                    f"fixture clause coordinate drift: {clause['clause_id']} declared={declared_start} computed={start}"
                )
            clause_row = {key: None for key in clause_columns}
            clause_row.update(
                {
                    "clause_id": clause["clause_id"],
                    "policy_id": policy_id,
                    "seq": clause.get("seq"),
                    "clause_no": clause.get("clause_no"),
                    "path": clause.get("path"),
                    "text": clause["text"],
                    "char_start": start,
                    "char_end": start + len(clause["text"]),
                    "page_no": clause.get("page_no"),
                    "file_id": file_row["file_id"],
                    "source_sha256": html_sha,
                    "member_path": None,
                }
            )
            fixture_clause_rows.append({"origin": "fixture", **clause_row})

    policy_rows = [policies[key] for key in sorted(policies)]
    write_jsonl(out / "policies.jsonl", policy_rows)
    check(
        "policy_raw_text_sha",
        [
            (
                (
                    not row.get("raw_text_available")
                    and not row.get("raw_text_sha256")
                )
                or (
                    row.get("raw_text_available")
                    and row.get("raw_text_sha256") == sha256_text(row["raw_text"])
                ),
                f"{row['policy_id']} raw_text_sha256 mismatch",
            )
            for row in policy_rows
        ],
    )

    # ------------------------------------------------------------------- files
    files = [{"origin": "liaoning_csv", **row_key(row, file_columns)} for row in policy_files]
    files.extend(fixture_file_rows)
    seen_file_ids: set[str] = set()
    for row in files:
        if row["file_id"] in seen_file_ids:
            problems.append(f"duplicate file_id: {row['file_id']}")
        seen_file_ids.add(row["file_id"])
    write_jsonl(out / "files.jsonl", files)

    storage_root = source / "storage"
    copy_checks: list[tuple[bool, str]] = []
    for row in files:
        if row["origin"] == "fixture":
            src = data / "sources/policies" / f"{row['policy_id']}.html"
        else:
            src = storage_root / row["storage_key"]
        dst = out / "files" / row["storage_key"]
        if not src.is_file():
            copy_checks.append((False, f"{row['file_id']} source missing: {src}"))
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.exists():
            shutil.copy2(src, dst)
        digest = sha256_bytes(dst.read_bytes())
        copy_checks.append(
            (digest == row["sha256"], f"{row['file_id']} copied SHA mismatch")
        )
    check("file_sha", copy_checks)

    # ----------------------------------------------------------------- clauses
    clauses: list[dict] = []
    for row in policy_clauses:
        item = {"origin": "liaoning_csv", **row_key(row, clause_columns)}
        item["source_seq"] = item["seq"]
        clauses.append(item)
    clauses.extend(fixture_clause_rows)

    supplement_rows: list[dict] = []
    for row in supplement:
        item = {"origin": "supplement", **row_key(row, clause_columns)}
        item["source_seq"] = item["seq"]
        supplement_rows.append(item)

    # The handover bootstrap renumbers fixture anchors + archived supplements by
    # (char_start, char_end, clause_id) per file. Reproduce that exactly so the
    # exported seq is the DB seq, not the fixture's pre-merge ordinal.
    fixture_like = fixture_clause_rows + supplement_rows
    grouped: dict[str, list[dict]] = defaultdict(list)
    for row in fixture_like:
        grouped[row["file_id"]].append(row)
    for file_id, rows in grouped.items():
        ordered = sorted(
            rows,
            key=lambda item: (
                int(item["char_start"]),
                int(item["char_end"]),
                item["clause_id"],
            ),
        )
        for seq, row in enumerate(ordered, 1):
            declared = row.get("source_seq")
            if row["origin"] == "supplement" and declared is not None and int(declared) != seq:
                problems.append(
                    f"supplement seq drift: {row['clause_id']} declared={declared} computed={seq}"
                )
            row["seq"] = seq
    clauses.extend(supplement_rows)

    seen_clause_ids: dict[str, int] = Counter(row["clause_id"] for row in clauses)
    for clause_id, count in seen_clause_ids.items():
        if count > 1:
            problems.append(f"duplicate clause_id: {clause_id} x{count}")

    file_by_id = {row["file_id"]: row for row in files}
    coordinate_checks: list[tuple[bool, str]] = []
    for row in clauses:
        file_row = file_by_id.get(row["file_id"])
        if file_row is None:
            coordinate_checks.append((False, f"{row['clause_id']} file_id not found"))
            continue
        if file_row.get("sha256") != row.get("source_sha256"):
            coordinate_checks.append((False, f"{row['clause_id']} source_sha256 mismatch"))
            continue
        text = file_row.get("extracted_text")
        if not isinstance(text, str):
            coordinate_checks.append((False, f"{row['clause_id']} file has no extracted_text"))
            continue
        try:
            start = int(row["char_start"])
            end = int(row["char_end"])
        except (TypeError, ValueError):
            coordinate_checks.append((False, f"{row['clause_id']} invalid coordinates"))
            continue
        ok = 0 <= start < end <= len(text) and text[start:end] == row["text"]
        coordinate_checks.append((ok, f"{row['clause_id']} coordinate/text mismatch"))
    check("clause_coordinates", coordinate_checks)

    # clause (file_id, seq) must be unique, matching the DB constraint
    seq_pairs = Counter((row["file_id"], row["seq"]) for row in clauses)
    for (file_id, seq), count in seq_pairs.items():
        if count > 1:
            problems.append(f"duplicate (file_id, seq): {file_id} seq={seq} x{count}")

    write_jsonl(out / "clauses.jsonl", clauses)

    # -------------------------------------------------------------- conditions
    condition_checks = [
        (
            row.get("quote_sha256") == sha256_text(row.get("quote", "")),
            f"{row.get('gold_id')} quote_sha256 mismatch",
        )
        for row in conditions
    ]
    check("condition_quote_sha", condition_checks)
    write_jsonl(out / "conditions.jsonl", conditions)
    write_json(out / "conditions_meta.json", condition_meta)

    # ------------------------------------------------------------ sources etc.
    sources = [{"origin": "ledger", **row} for row in ledger]
    sources.extend({"origin": "corpus", **row} for row in policy_source_rows)
    source_ids = {row["source_id"] for row in sources}
    for row in policy_rows:
        if row.get("source_id") not in source_ids:
            problems.append(f"policy {row['policy_id']} references unknown source {row.get('source_id')}")
    write_jsonl(out / "sources.jsonl", sources)
    shutil.copy2(data / "dictionaries/01_政策来源台账.csv", out / "source_evidence/01_政策来源台账.csv")
    shutil.copy2(handover / "policy_source.csv", out / "source_evidence/policy_source.csv")
    shutil.copy2(data / "dictionaries/region_map.csv", out / "dictionaries/region_map.csv")
    shutil.copy2(data / "dictionaries/industry_map.csv", out / "dictionaries/industry_map.csv")

    # fixture industry mappings + windows are needed by matching/calendar
    policy_industries: list[dict] = []
    application_windows: list[dict] = []
    for fixture in fixtures:
        policy_id = fixture["policy_id"]
        codes = fixture.get("industry_codes") or []
        tags = fixture.get("industry_tags") or []
        for index, code in enumerate(codes):
            policy_industries.append(
                {
                    "policy_id": policy_id,
                    "industry_code": code,
                    "industry_name": tags[index] if index < len(tags) else None,
                }
            )
        for window in fixture.get("application_windows") or []:
            application_windows.append({"policy_id": policy_id, **window})
    write_jsonl(out / "policy_industries.jsonl", policy_industries)
    write_jsonl(out / "application_windows.jsonl", application_windows)

    # ----------------------------------------------------------------- manifest
    counts = {
        "policies": len(policy_rows),
        "policies_with_raw_text": sum(1 for row in policy_rows if row.get("raw_text_available")),
        "policies_without_raw_text": sum(1 for row in policy_rows if not row.get("raw_text_available")),
        "files": len(files),
        "clauses": len(clauses),
        "conditions": len(conditions),
        "sources_total": len(sources),
        "sources_ledger": len(ledger),
        "sources_corpus": len(policy_source_rows),
        "regions": len(regions),
        "industries": len(industries),
        "policy_industries": len(policy_industries),
        "application_windows": len(application_windows),
    }
    expected = {
        "policies": 167,
        "files": 341,
        "clauses": 19375,
        "conditions": 177,
        "sources_ledger": 14,
        "sources_corpus": 1,
        "regions": 6,
        "industries": 8,
    }
    for key, value in expected.items():
        if counts.get(key) != value:
            problems.append(f"count mismatch: {key} expected {value} got {counts.get(key)}")

    export_files: dict[str, str] = {}
    for path in sorted(out.rglob("*")):
        if path.is_file() and path.name not in {"manifest.json", "VERIFY.json"}:
            export_files[path.relative_to(out).as_posix()] = sha256_bytes(path.read_bytes())

    manifest = {
        "package_id": "PI-EXPORT-20261211",
        "created_at": datetime.now(timezone.utc).astimezone().isoformat(),
        "source_package": str(source),
        "source_version": "5019cd3bb2ecc965252e3009700126e163770096 (2026-11-25)",
        "counts": counts,
        "expected_counts": expected,
        "files": export_files,
    }
    write_json(out / "manifest.json", manifest)

    verify = {
        "ok": not problems,
        "counts": counts,
        "checks": checks,
        "problems": problems,
        "notes": {
            "fixture_file_id": "FILE-<policy_id>",
            "fixture_extracted_sha256": "raw HTML SHA, matching load_pi_dataset.py",
            "clause_coordinate_rule": "text == file.extracted_text[char_start:char_end]",
            "condition_coordinate_rule": "quote_sha256 is verified; char offsets retained as-is",
            "source_note": "14 ledger sources + 1 corpus source PI-SRC-LN-GXT",
        },
    }
    write_json(out / "VERIFY.json", verify)

    print(json.dumps({"ok": verify["ok"], "counts": counts, "checks": checks}, ensure_ascii=False, indent=2))
    if problems:
        print("PROBLEMS:", file=sys.stderr)
        for problem in problems[:100]:
            print(" -", problem, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
