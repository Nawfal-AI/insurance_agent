"""Validated ingestion of structured data (CSV) with a row-level data-quality report.
Bad rows are rejected and reported, never silently coerced."""
from __future__ import annotations

import csv
import re
import sys
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path


@dataclass
class Field_:
    kind: str = "str"                     # str | date | decimal | enum
    pattern: str | None = None
    choices: tuple = ()
    minimum: Decimal | None = None
    required: bool = True


CLAIMS_SCHEMA = {
    "claim_id": Field_(pattern=r"CLM-\d{4}-\d{4}"),
    "policy_ref": Field_(pattern=r"P-\d{6}"),
    "coverage": Field_("enum", choices=("liability", "legal_defense", "foreign_treatment")),
    "incident_date": Field_("date"),
    "filed_date": Field_("date"),
    "status": Field_("enum", choices=("received", "in_review", "approved", "denied", "paid")),
    "amount_chf": Field_("decimal", minimum=Decimal("0")),
}


@dataclass
class LoadReport:
    path: str
    rows_read: int = 0
    rows: list[dict] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)

    @property
    def rejected(self) -> int:
        return len({e["line"] for e in self.errors})

    def summary(self) -> str:
        return f"{self.path}: {self.rows_read} rows read, {len(self.rows)} valid, {self.rejected} rejected"


def _convert(name: str, spec: Field_, raw: str):
    raw = (raw or "").strip()
    if not raw:
        if spec.required:
            raise ValueError("missing value")
        return None
    if spec.pattern and not re.fullmatch(spec.pattern, raw):
        raise ValueError(f"does not match {spec.pattern}")
    if spec.kind == "date":
        return date.fromisoformat(raw)
    if spec.kind == "decimal":
        try:
            val = Decimal(raw)
        except InvalidOperation as exc:
            raise ValueError("not a number") from exc
        if spec.minimum is not None and val < spec.minimum:
            raise ValueError(f"below minimum {spec.minimum}")
        return val
    if spec.kind == "enum" and raw not in spec.choices:
        raise ValueError(f"not one of {spec.choices}")
    return raw


def load_csv(path: str | Path, schema: dict[str, Field_], unique: str | None = None) -> LoadReport:
    report = LoadReport(str(path))
    seen: set = set()
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        missing_cols = set(schema) - set(reader.fieldnames or [])
        if missing_cols:
            report.errors.append({"line": 1, "field": "*", "error": f"missing columns {sorted(missing_cols)}"})
            return report
        for line, raw in enumerate(reader, start=2):
            report.rows_read += 1
            row, bad = {}, False
            for name, spec in schema.items():
                try:
                    row[name] = _convert(name, spec, raw.get(name, ""))
                except ValueError as exc:
                    report.errors.append({"line": line, "field": name, "error": str(exc)})
                    bad = True
            if not bad and "incident_date" in row and "filed_date" in row and row["filed_date"] < row["incident_date"]:
                report.errors.append({"line": line, "field": "filed_date", "error": "filed before incident"})
                bad = True
            if not bad and unique:
                if row[unique] in seen:
                    report.errors.append({"line": line, "field": unique, "error": "duplicate key"})
                    bad = True
                seen.add(row[unique])
            if not bad:
                report.rows.append(row)
    return report


if __name__ == "__main__":   # python -m insurance_agent.structured data/structured/claims.csv
    rep = load_csv(sys.argv[1], CLAIMS_SCHEMA, unique="claim_id")
    print(rep.summary())
    for e in rep.errors:
        print(f"  line {e['line']}: {e['field']}: {e['error']}")
    sys.exit(1 if rep.errors else 0)
