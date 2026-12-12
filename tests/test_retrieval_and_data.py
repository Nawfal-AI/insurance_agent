import json
import tempfile
from pathlib import Path

from insurance_agent.config import load_config
from insurance_agent.rag.chunking import Document, chunk_document, load_documents
from insurance_agent.rag.embeddings import HashingEmbedder
from insurance_agent.rag.retriever import Retriever
from insurance_agent.security.pii import detect_pii, redact
from insurance_agent.structured import CLAIMS_SCHEMA, load_csv
from tests.helpers import raises, retriever


def top(q, **kw):
    r = retriever()
    r.min_dense, r.min_bm25 = 0.0, 0.0
    return [h.chunk.chunk_id for h in r.search(q, k=3, **kw)]


def test_chunking_overlap_and_ids():
    d = Document("x", "T", " ".join(f"w{i}" for i in range(300)), "s")
    cs = chunk_document(d, 100, 20)
    assert [c.chunk_id for c in cs] == ["x#0", "x#1", "x#2", "x#3"]
    assert cs[0].text.split()[-20:] == cs[1].text.split()[:20]
    with raises(ValueError):
        chunk_document(d, 10, 10)


def test_corpus_loads_and_has_multilingual_docs():
    docs = load_documents(load_config().resolve_path("retrieval.corpus_dir"))
    assert len(docs) >= 12 and {"en", "de", "fr"} <= {d.lang for d in docs}


def test_retrieval_finds_right_clause_in_three_languages():
    assert top("what happens if I file a claim late")[0] == "policy_003_claim_process#0"
    assert top("What is Standard Liability Coverage")[0] == "policy_001_liability#0"   # title-embedding regression
    assert top("Was ist der Selbstbehalt bei drei Schadenfällen?")[0] == "policy_011_premium_de#0"
    assert top("Quel est le délai pour un recours interne ?")[0] == "policy_012_dispute_fr#0"
    assert top("waiting period for legal defense")[0] == "policy_007_waiting_period#0"


def test_thresholds_can_yield_no_results():
    r = retriever()
    r.min_dense, r.min_bm25 = 0.99, 999
    assert r.search("pizza recipe") == []
    r.min_dense, r.min_bm25 = 0.30, 3.0


def test_index_is_persisted_and_invalidated_on_corpus_change():
    cfg = load_config()
    with tempfile.TemporaryDirectory() as tmp:
        corpus, idx = Path(tmp) / "c", Path(tmp) / "i"
        corpus.mkdir()
        (corpus / "a.md").write_text("---\nid: a\ntitle: A\n---\nalpha beta gamma delta")
        emb = HashingEmbedder(64)
        Retriever.build(cfg, emb, corpus, idx)
        fp1 = json.loads((idx / "manifest.json").read_text())["fingerprint"]
        Retriever.build(cfg, emb, corpus, idx)
        assert json.loads((idx / "manifest.json").read_text())["fingerprint"] == fp1
        (corpus / "b.md").write_text("---\nid: b\ntitle: B\n---\nepsilon zeta eta theta")
        Retriever.build(cfg, emb, corpus, idx)
        assert json.loads((idx / "manifest.json").read_text())["fingerprint"] != fp1
        assert json.loads((idx / "manifest.json").read_text())["chunks"] == 2


def test_duplicate_doc_ids_rejected():
    with tempfile.TemporaryDirectory() as tmp:
        for n in ("a", "b"):
            (Path(tmp) / f"{n}.md").write_text("---\nid: same\ntitle: T\n---\ntext")
        with raises(ValueError, "duplicate"):
            load_documents(tmp)


def test_structured_csv_validation_reports_bad_rows():
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "c.csv"
        p.write_text(
            "claim_id,policy_ref,coverage,incident_date,filed_date,status,amount_chf\n"
            "CLM-2026-0001,P-100001,liability,2026-01-10,2026-01-20,paid,10.5\n"        # ok
            "BAD-ID,P-100001,liability,2026-01-10,2026-01-20,paid,10\n"                 # bad id
            "CLM-2026-0003,P-100001,liability,2026-02-10,2026-01-20,paid,10\n"          # filed before incident
            "CLM-2026-0004,P-100001,crypto,2026-01-10,2026-01-20,paid,10\n"             # bad enum
            "CLM-2026-0005,P-100001,liability,2026-13-40,2026-01-20,paid,10\n"          # bad date
            "CLM-2026-0006,P-100001,liability,2026-01-10,2026-01-20,paid,-5\n"          # negative
            "CLM-2026-0001,P-100001,liability,2026-01-10,2026-01-20,paid,10\n")         # duplicate
        rep = load_csv(p, CLAIMS_SCHEMA, unique="claim_id")
        assert rep.rows_read == 7 and len(rep.rows) == 1 and rep.rejected == 6


def test_shipped_claims_data_is_clean():
    rep = load_csv(load_config().resolve_path("retrieval.corpus_dir").parent / "structured" / "claims.csv",
                   CLAIMS_SCHEMA, unique="claim_id")
    assert not rep.errors and len(rep.rows) == 6


def test_pii_redaction():
    t = "AHV 756.1234.5678.97, mail a.b@example.ch, IBAN CH93 0076 2011 6238 5295 7, tel +41 76 438 0265"
    assert set(detect_pii(t)) >= {"ahv", "email", "iban", "phone"}
    r = redact(t)
    assert "756.1234" not in r and "example.ch" not in r and "0076 2011" not in r and "438 0265" not in r
