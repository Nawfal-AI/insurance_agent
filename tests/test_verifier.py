from insurance_agent.agent.verifier import extract_numbers, normalize_number, verify_answer

CH = {"policy_004_premium_terms#0": "The annual premium is CHF 1,200, payable quarterly. The standard deductible is CHF 500 per claim."}


def v(answer, chunks=CH, evidence=(), users=("q",), tools=True):
    return verify_answer(answer, chunks=chunks, evidence_texts=list(evidence), user_texts=list(users), tools_used=tools)


def test_number_normalisation_handles_swiss_and_us_formats():
    assert normalize_number("1,200") == "1200"
    assert normalize_number("1'200") == "1200"
    assert normalize_number("1’200.50") == "1200.5"
    assert normalize_number("2,5") == "2.5"
    assert extract_numbers("CHF 1'200 und 500.00") == {"1200", "500"}


def test_grounded_answer_passes():
    r = v("The deductible is CHF 500 [policy_004_premium_terms#0].")
    assert r.ok and r.citations == ["policy_004_premium_terms#0"]


def test_invented_number_is_rejected():
    r = v("The deductible is CHF 750 [policy_004_premium_terms#0].")
    assert not r.ok and r.unsupported_numbers == ["750"]


def test_derived_number_needs_calculate_output():
    ans = "You are reimbursed CHF 700 [policy_004_premium_terms#0]."
    assert not v(ans, users=("claim of 1200",)).ok
    assert v(ans, evidence=["700"], users=("claim of 1200",)).ok


def test_citation_must_reference_retrieved_clause():
    r = v("Deductible is CHF 500 [policy_999_made_up#0].")
    assert not r.ok and r.invalid_citations == ["policy_999_made_up#0"]


def test_citation_required_when_clauses_retrieved():
    r = v("The deductible is CHF 500.")
    assert not r.ok and any("no citation" in i for i in r.issues)


def test_no_tool_use_allows_only_short_number_free_replies():
    assert v("Hello! Which claim do you mean?", chunks={}, tools=False).ok
    assert not v("The deductible is CHF 500.", chunks={}, tools=False).ok
    assert not v("x" * 500, chunks={}, tools=False).ok


def test_abstention_without_citations_passes_when_nothing_retrieved():
    assert v("The policy documents do not state this.", chunks={}).ok


def test_numbers_from_user_message_are_allowed():
    assert v("With a claim of 1200 and deductible 500 [policy_004_premium_terms#0].", users=("my claim is 1200",)).ok


def test_citation_digits_and_list_markers_are_not_treated_as_claims():
    r = v("1. Deductible: CHF 500 [policy_004_premium_terms#0]\n2. Premium: CHF 1,200 [policy_004_premium_terms#0]")
    assert r.ok


def test_abstention_is_valid_even_when_irrelevant_clauses_were_retrieved():
    from insurance_agent.agent.verifier import verify_answer
    chunks = {"policy_009_data_protection#0": "Claim files are retained for ten years."}
    ok = verify_answer("The policy documents do not state this.", chunks=chunks, evidence_texts=[], user_texts=[],
                       tools_used=True)
    assert ok.ok
    # but it cannot be used to smuggle uncited facts or numbers
    bad = verify_answer("The policy documents do not state this, but the deductible is CHF 900.", chunks=chunks,
                        evidence_texts=[], user_texts=[], tools_used=True)
    assert not bad.ok
