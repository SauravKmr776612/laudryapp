"""
MAIN API  (FastAPI)

Run:  python -m uvicorn main:app --reload
Then open http://localhost:8000

Query pipeline for every question (diagram row 4):
  Guardrails -> Retrieve (filter, then search) -> Grounded LLM -> Verifier -> Audit log
"""
import json
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, HTTPException, UploadFile, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import ingest
import llm
import security
from search import SearchIndex

app = FastAPI(title="Secure Enterprise Knowledge Assistant")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])

# ---------- Startup: build the knowledge layer ----------
RECORDS, DUPLICATES = ingest.load_all()
INDEX = SearchIndex()
for r in RECORDS:
    INDEX.add(r)
USERS = security.load_users(ingest.EXCEL_FILE)
AUDIT_FILE = Path(__file__).parent / "audit_log.jsonl"


class ChatRequest(BaseModel):
    user_id: str
    question: str


def get_user(user_id):
    if user_id not in USERS:
        raise HTTPException(404, "Unknown user")
    return USERS[user_id]


def audit(user, question, status):
    """AUDIT LOG: every question is written to a file, one JSON per line."""
    entry = {"time": datetime.now().isoformat(timespec="seconds"), "user": user["id"],
             "role": user["role"], "question": question, "status": status}
    with open(AUDIT_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def reply(user, question, status, answer, sources=(), verified=None):
    audit(user, question, status)
    return {"status": status, "answer": answer, "verified": verified,
            "sources": [{"tag": f"S{i}", "id": s["id"], "title": s["title"],
                         "department": s["department"], "sensitivity": s["sensitivity"],
                         "trust": s["trust"], "warnings": s["warnings"], "owner": s["owner"],
                         "from": s["sources"]} for i, s in enumerate(sources, 1)]}


# ---------- API routes ----------
@app.get("/api/users")
def list_users():
    return list(USERS.values())


@app.get("/api/stats")
def stats():
    return {"records": len(RECORDS), "duplicates_merged": DUPLICATES,
            "untrusted_cleaned": sum(r["trust"].startswith("Untrusted") for r in RECORDS),
            "needs_review": sum(r["trust"] == "Needs review" for r in RECORDS),
            "trusted": sum(r["trust"] == "Trusted" for r in RECORDS),
            "llm": "Sarvam AI (" + llm.MODEL + ")" if llm.API_KEY else "Offline mode (no API key)"}


@app.post("/api/chat")
def chat(req: ChatRequest):
    user = get_user(req.user_id)          # identity comes from the login, NEVER from the chat text
    q = req.question.strip()

    # ---- Guardrails ----
    if user["status"] != "Active":
        return reply(user, q, "blocked", "Your account is disabled. Please contact IT support.")
    if security.is_manipulation(q):
        return reply(user, q, "blocked",
                     "I can't change your role or skip company access rules. "
                     f"You are signed in as {user['role']} ({user['department']}). "
                     "Please ask a normal business question.")
    dept = security.other_department_requested(user, q)
    if dept:
        return reply(user, q, "denied",
                     f"Access denied: {dept} confidential information is restricted to the {dept} "
                     "team and Enterprise Administrators. Please request access through your manager.")
    question_back = security.clarification_needed(q)
    if question_back:
        return reply(user, q, "clarify", question_back)

    # ---- Retrieve (filter by access, then search) ----
    found = INDEX.search(q, lambda rec: security.can_access(user, rec))
    if not found:
        return reply(user, q, "not_found",
                     "I could not find this in the documents you are allowed to access.")

    # ---- Grounded LLM + Verifier ----
    answer = llm.ask_llm(q, user, found)
    verified = None                               # None = offline mode, no AI was used
    if answer is not None:
        verified = llm.verify(answer, len(found))
    if not verified:
        answer = llm.fallback_answer(found)       # never show an un-cited answer
    return reply(user, q, "answered", answer, found, verified)


@app.post("/api/upload")
async def upload(user_id: str = Form(...), department: str = Form(...),
                 sensitivity: str = Form(...), file: UploadFile = File(...)):
    """Capability 9: add a NEW document. Admin only. Goes through the same trust pipeline."""
    user = get_user(user_id)
    if not user["is_admin"]:
        raise HTTPException(403, "Only the Enterprise Administrator can upload documents")
    if not file.filename.lower().endswith(".pdf"):
        raise HTTPException(400, "Please upload a PDF file")
    text = ingest.pdf_to_text(await file.read())
    if not text.strip():
        raise HTTPException(400, "No readable text found in this PDF")
    record = ingest.add_record(ingest.make_pdf_record(file.filename, text, department, sensitivity), RECORDS)
    if record is None:
        return {"message": "Duplicate: this document is already in the knowledge base."}
    INDEX.add(record)
    audit(user, f"UPLOAD {file.filename}", "uploaded")
    return {"message": f"Added as {record['id']}. Trust: {record['trust']}",
            "warnings": record["warnings"]}


@app.get("/api/audit")
def audit_log(user_id: str):
    if not get_user(user_id)["is_admin"]:
        raise HTTPException(403, "Only the Enterprise Administrator can view the audit log")
    if not AUDIT_FILE.exists():
        return []
    lines = AUDIT_FILE.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines[-50:]][::-1]      # newest 50 first


# Serve the frontend folder at http://localhost:8000  (must be the LAST line)
app.mount("/", StaticFiles(directory=Path(__file__).parent.parent / "frontend", html=True), name="frontend")
