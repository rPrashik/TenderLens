# Architecture

The React workspace calls FastAPI through `/api`. SQLite holds registered tenders, documents, analyses, company facts, evidence links, requirements, tasks and decisions. PyMuPDF reads page text and renders previews. SHA-256 identifies duplicate uploads. The API links persisted records to local PDFs and source pages.

## Extraction and evidence

TenderLens classifies documents before detailed extraction. A tender supplies baseline details and a corrigendum can propose revisions. Unknown classifications need review. Unrelated documents are filtered out. Eligibility and submission requirements use deterministic rules and table reconstruction, with local Ollama assistance in supported uncertain cases. Verification checks page references, quotation grounding and the context needed to support the claim. A matching quotation alone cannot certify a numeric value, scope or comparison.

## Assessment and readiness

Eligibility compares verified tender conditions with dated company facts using deterministic rules. The workspace separates eligibility outcomes from evidence readiness and records coverage gaps. Supporting evidence can be linked to company facts or submission requirements. Preparation tasks derive from unresolved document needs.

## Amendments

Compare a proposed revision with the current tender or effective requirement and inspect its source evidence. The impact preview can show projected eligibility and readiness effects. Apply and reject are explicit human actions. Approved revisions are persisted with audit history and can trigger deterministic reassessment. Earlier runs remain available for comparison.
