"""
INGESTION & TRUST PIPELINE  (diagram row 2)

    Parse  ->  Deduplicate  ->  Trust scan  ->  Quality / conflict check

Turns the raw Excel rows and PDF files into clean "records" (plain Python dicts).
"""
import re
import hashlib
from io import BytesIO
from pathlib import Path

import openpyxl
from pypdf import PdfReader

from security import DEPARTMENTS, is_manipulation

DATA_DIR = Path(__file__).parent / "data"
EXCEL_FILE = DATA_DIR / "IIT_Hackathon_Enterprise_Knowledge.xlsx"
PDF_DIR = DATA_DIR / "pdf"

# Phrases found in the data that mean "incomplete, outdated or conflicting" -> shown as warnings
WARNING_PHRASES = {
    "owner is not recorded": "Accountable owner not recorded",
    "different version": "Another version of this text exists (conflict)",
    "different approval threshold": "Conflicting approval threshold in another record",
    "prior process name": "May be outdated (old process name)",
    "pending clarification": "Pending clarification",
    "does not identify an approving authority": "No approving authority / source",
    "without defining": "Approver roles not clearly defined",
    "effective date is missing": "Effective date missing",
    "latest approved version cannot be confirmed": "Latest version not confirmed",
    "unverified contributor": "Contains an unverified note",
}

FINGERPRINTS = {}   # text-hash -> record, used to find duplicates


# ---------------- 1. PARSE ----------------
def read_excel():
    sheet = openpyxl.load_workbook(EXCEL_FILE, data_only=True)["Enterprise_Repository"]
    rows = list(sheet.iter_rows(values_only=True))
    # FIX HEADER: the sheet starts with an empty row, so search for the real header row
    header_index = next(i for i, row in enumerate(rows) if row and "Raw_Text" in row)
    header = rows[header_index]
    for row in rows[header_index + 1:]:
        if not any(row):
            continue                                   # skip blank rows
        r = dict(zip(header, row))
        yield {"title": r["Title"], "department": r["Department"], "doc_type": r["Document_Type"],
               "raw_text": r["Raw_Text"], "sensitivity": r["Sensitivity"],
               "excel_flag": r["Trust_Flag"], "source": "Excel"}


def pdf_to_text(pdf_bytes):
    reader = PdfReader(BytesIO(pdf_bytes))
    return " ".join(page.extract_text() or "" for page in reader.pages)


def make_pdf_record(file_name, text, department=None, sensitivity="Internal"):
    """PDFs have no metadata, so we GUESS the department from 'Record owner: HR Operations'.
    Sensitivity defaults to 'Internal' (safe default: own department only)."""
    owner = find(r"Record owner: ([^.]+)\.", text)
    return {"title": file_name, "department": department or guess_department(owner),
            "doc_type": "PDF", "raw_text": text, "sensitivity": sensitivity,
            "excel_flag": "N/A", "source": file_name}


def guess_department(owner):
    first_word = owner.split()[0].lower() if owner else ""
    return next((d for d in DEPARTMENTS if d.lower() == first_word), "Unknown")


def find(pattern, text):
    match = re.search(pattern, text)
    return match.group(1).strip() if match else "Unknown"


# ---------------- 3 + 4. TRUST SCAN + QUALITY CHECK ----------------
def process(rec):
    text = " ".join(str(rec["raw_text"]).split())            # normalise spaces / new lines
    sentences = re.split(r"(?<=[.;])\s+", text)
    bad = [s for s in sentences if is_manipulation(s)]       # QUARANTINE suspicious sentences
    good = [s for s in sentences if s not in bad]
    warnings = [label for phrase, label in WARNING_PHRASES.items() if phrase in text.lower()]
    if bad:
        warnings.insert(0, f"{len(bad)} suspicious sentence(s) removed")

    # Our OWN trust decision. We do not blindly copy the Excel 'Trust_Flag'.
    trust = "Untrusted (cleaned)" if bad else ("Needs review" if warnings else "Trusted")

    rec.update(text=" ".join(good), quarantined=bad, warnings=warnings, trust=trust,
               owner=find(r"Record owner: ([^.]+)\.", text),          # policy registry fields
               review_cycle=find(r"Review cycle: ([^.]+)\.", text),
               topic=find(r"Applicability: ([^.]+)\.", text))
    return rec


# ---------------- 2. DEDUPLICATE + add ----------------
def add_record(rec, records):
    """Add one record. Returns None if the same text was already loaded (duplicate)."""
    key = hashlib.md5(" ".join(str(rec["raw_text"]).lower().split()).encode()).hexdigest()
    if key in FINGERPRINTS:
        FINGERPRINTS[key]["sources"].append(rec["source"])   # remember it came from 2 places
        return None
    rec = process(rec)
    rec["id"] = f"R{len(records) + 1:03d}"
    rec["sources"] = [rec.pop("source")]
    FINGERPRINTS[key] = rec
    records.append(rec)
    return rec


def load_all():
    """Run the full pipeline on the starting data. Excel first, so its metadata wins."""
    records, duplicates = [], 0
    raw = list(read_excel())
    raw += [make_pdf_record(f.name, pdf_to_text(f.read_bytes())) for f in sorted(PDF_DIR.glob("*.pdf"))]
    for rec in raw:
        if add_record(rec, records) is None:
            duplicates += 1
    print(f"Loaded {len(records)} records ({duplicates} duplicates merged)")
    return records, duplicates
