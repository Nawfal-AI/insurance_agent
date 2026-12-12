# Corpus (SYNTHETIC)

Every file here is invented demo text, **not** real KVG/LAMal or policy language. One Markdown file per
clause with a short header (`id`, `title` and `lang` lines, then a blank line). `id` + chunk number form the citation key, e.g.
`[policy_003_claim_process#0]`.

Replace with real, anonymised documents (`.md`, `.txt`, `.pdf`, PDF needs `pypdf`), then rebuild:

    python -m insurance_agent.rag.ingest

Sources of real Swiss material: BAG (bag.admin.ch), FINMA (finma.ch), Fedlex (fedlex.admin.ch).
The persisted index (`data/index/`) is derived data: treat it with the same confidentiality as the corpus.
