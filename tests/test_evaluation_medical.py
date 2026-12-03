"""Offline integration tests for the medical benchmark."""

import copy
import importlib
import json
import socket
from decimal import Decimal
from types import SimpleNamespace

import openai
import pymupdf
import pytest
import requests
from openpyxl import load_workbook

from evaluation.medical import check_medical_quotes as quotes
from evaluation.medical import fetch_medical_benchmark as fetcher
from evaluation.medical import make_blind_review_sheet as blind
from evaluation.medical import run_medical_eval as runner
from evaluation.medical import score_medical_eval as scoring


DESIGN = "This was a randomized parallel group clinical trial."
POPULATION = "The trial randomized sixty adult participants with the condition."
INTERVENTION = "The intervention group received education and the control received usual care."
OUTCOMES = "The investigators measured symptoms at the twelve-week follow-up visit."
RATES = {key: Decimal(value) for key, value in zip(runner.RATE_NAMES, ("1", "2", "2", "4"))}


@pytest.fixture
def dataset(tmp_path):
    directory = tmp_path / "dataset"
    pdfs = directory / "pdfs"
    pdfs.mkdir(parents=True)
    rows = []
    for number in (1, 2):
        name = f"trial{number}.pdf"
        with pymupdf.open() as doc:
            page = doc.new_page()
            for y, text in ((74, DESIGN), (116, POPULATION)):
                page.insert_text((72, y), text, fontsize=11)
            page = doc.new_page()
            for y, text in ((74, INTERVENTION), (116, OUTCOMES)):
                page.insert_text((72, y), text, fontsize=11)
            doc.save(pdfs / name)
        rows.append({
            "paper_id": f"P{number:03}", "pdf_filename": name,
            **dict(zip(runner.GOLD.values(), (DESIGN, POPULATION, INTERVENTION, OUTCOMES))),
        })
    runner.write_csv(directory / "gold_standard.csv", list(rows[0]), rows)
    return directory


@pytest.fixture
def transports(monkeypatch):
    sent = []

    def offline(*args, **kwargs):
        raise AssertionError("Network disabled for the offline benchmark test")

    monkeypatch.setattr(socket.socket, "connect", offline)

    def data(payload):
        assert payload["model"] == runner.DEFAULT_MODEL
        assert payload["temperature"] == .05
        assert payload["max_tokens"] == 4000
        assert payload["thinking"] == {"type": "disabled"}
        structured = "tools" in payload
        sent.append((structured, payload["messages"]))
        fields = dict(zip(runner.FIELDS, ("parallel randomization", "sixty adults",
                                         "education versus usual care", "symptoms at twelve weeks")))
        message = {"role": "assistant", "content": json.dumps(fields)}
        if structured:
            fields.update(dict(zip((f"{f}_quote" for f in runner.FIELDS),
                                   (DESIGN, POPULATION, INTERVENTION, OUTCOMES))))
            message.update(content=None, tool_calls=[{
                "id": "mock_tool", "type": "function", "function": {
                    "name": payload["tools"][0]["function"]["name"],
                    "arguments": json.dumps(fields),
                },
            }])
        return {
            "id": "offline", "object": "chat.completion", "created": 1,
            "model": runner.DEFAULT_MODEL, "choices": [{"index": 0, "message": message,
                                                        "finish_reason": "tool_calls" if structured else "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
        }

    def plain(client, request, **kwargs):
        assert kwargs["allow_redirects"] is False
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps(data(json.loads(request.body))).encode()
        return response

    def sdk(client, request, **kwargs):
        assert kwargs["follow_redirects"] is False
        http = importlib.import_module(type(request).__module__.split(".")[0])
        return http.Response(200, json=data(json.loads(request.content)), request=request)

    monkeypatch.setattr(requests.Session, "send", plain)
    monkeypatch.setattr(openai.DefaultHttpxClient, "send", sdk)
    return sent


def live(dataset, output, **kwargs):
    return runner.run(dataset, output, rates=RATES, api_key="mock-test-key", **kwargs)


def test_full_offline_pipeline_and_resume(dataset, transports, tmp_path):
    output = tmp_path / "run"
    dry = runner.run(dataset, output, dry_run=True)
    assert (dry["converted"], dry["errors"], dry["truncated"]) == (2, 0, 0)
    assert not transports

    smoke = live(dataset, output, limit=1)
    assert [structured for structured, _ in transports] == [False, True]
    assert smoke["groups"]["G2"]["parse_success_rate"] == 1
    assert smoke["groups"]["G1"]["total_tokens"] == 120
    raw, structured = (list(messages) for _, messages in transports)
    assert any(OUTCOMES in msg["content"] for msg in raw if msg.get("content"))
    assert any(OUTCOMES in msg["content"] for msg in structured if msg.get("content"))

    complete = live(dataset, output)
    assert [structured for structured, _ in transports] == [False, True, False, True]
    assert complete["reserved_or_spent_peak_cny"] == pytest.approx(.00112)
    for group in runner.GROUPS:
        assert complete["groups"][group]["prompt_tokens"] == 200
        assert complete["groups"][group]["per_100"]["total_tokens"] == 12000
        assert complete["groups"][group]["per_100"]["offpeak_cny"] == pytest.approx(.014)
        assert complete["groups"][group]["per_100"]["peak_cny"] == pytest.approx(.028)
    assert "mock-test-key" not in (output / "resume_state.json").read_text(encoding="utf-8")
    assert len(transports) == 4

    l1 = quotes.check(dataset, output)
    assert l1["groups"]["G2"]["strict_pass"]["count"] == 8
    assert l1["groups"]["G1"]["verbatim_match"]["rate"] is None
    detail = runner.read_csv(output / "l1_quotes.csv")
    first_opt = next(row for row in detail if row["group"] == "G2")
    assert first_opt["study_design_matched_pages"] == "1"
    assert first_opt["outcomes_measured_matched_pages"] == "2"

    assert blind.create(dataset, output, seed=9) == 16
    workbook = output / "blind_review_sheet.xlsx"
    wb = load_workbook(workbook)
    accuracy = wb[blind.ACCURACY_TAB]
    evidence = wb[blind.EVIDENCE_TAB]
    assert next(accuracy.values) == blind.ACCURACY_HEADERS
    assert not {"quote", "matched_pages", "evidence_grade"} & set(next(accuracy.values))
    assert next(evidence.values) == blind.EVIDENCE_HEADERS
    assert evidence.sheet_state == "hidden"
    assert {str(item.sqref) for item in accuracy.data_validations.dataValidation} == {"F2:F17"}
    assert {str(item.sqref) for item in evidence.data_validations.dataValidation} == {"G2:G9"}
    assert evidence.data_validations.dataValidation[0].formula1 == '"Supported,Weak,Unsupported"'
    assert {row[1] for row in accuracy.iter_rows(min_row=2, values_only=True)} == set(blind.SYSTEMS)
    assert all(case in " ".join(str(row) for row in wb["评分说明"].values)
               for case in ("P003", "P009", "P017"))
    with pytest.raises(ValueError, match="Fill the accuracy grade"):
        scoring.score(output, workbook)
    mapping = {(r["paper_id"], r["system"]): r["group"]
               for r in runner.read_csv(output / "blind_key.csv")}
    for row in accuracy.iter_rows(min_row=2):
        row[5].value = "Exact" if mapping[row[0].value, row[1].value] == "G2" else "Wrong"
    wb.save(workbook)
    with pytest.raises(ValueError, match="Fill the evidence grade"):
        scoring.score(output, workbook)
    for row in evidence.iter_rows(min_row=2):
        assert quotes.has_quote(row[4].value)
        row[6].value = "Supported"
    original = evidence["E2"].value
    evidence["E2"] = "Modified quote"
    wb.save(workbook)
    with pytest.raises(ValueError, match="Evidence quote differs"):
        scoring.score(output, workbook)
    evidence["E2"] = original
    wb.save(workbook)
    wb.close()
    verdict, passed, redlines, operational = scoring.score(output, workbook)
    assert verdict == "PROVISIONAL"  # A smoke subset cannot certify the full run.
    assert all(passed.values()) and all(operational.values()) and not any(redlines.values())
    report = (output / "medical_eval_report.md").read_text(encoding="utf-8")
    assert "Wilson" in report and "Per 100 papers" in report and "hallucination" in report
    assert "| L2 · No_Quote | 8 | 0 |" in report
    for label in ("quote coverage", "strict pass", "fragmented pass", "verbatim match",
                  "physical PDF page", "abstention consistency"):
        assert f"| L1 · {label} |" in report
    _, decision = report.split("## Version 2 decision rules", 1)
    rules, observations = decision.split("## Auxiliary L1 traceability observations (non-gating)", 1)
    assert "\n- PASS · G2 human evidence support ≥85%" in rules
    assert "\n- NOT TRIGGERED · G2 verbatim quote match ≥80%, but human evidence support <65%" in rules
    for label in ("verbatim quote match", "physical PDF page"):
        assert f"\n- INFO · G2 {label}: 8/8 (100.0%)" in observations


def test_partial_medical_quote_keeps_pages_without_increasing_strict_counts(dataset, transports, tmp_path):
    output = tmp_path / "partial"
    live(dataset, output, limit=1)
    path = output / "G2_extraction.csv"
    row, = runner.read_csv(path)
    row["intervention_and_comparator_quote"] = (
        f"{INTERVENTION} ... The trial was repeated at an unreported clinic. ... {DESIGN}"
    )
    runner.write_csv(path, runner.OUTPUT_COLUMNS, [row])

    stats = quotes.check(dataset, output)["groups"]["G2"]
    detail = next(row for row in runner.read_csv(output / "l1_quotes.csv") if row["group"] == "G2")
    assert detail["intervention_and_comparator_status"] == "partial"
    assert detail["intervention_and_comparator_matched_pages"] == "1,2"
    assert stats["verbatim_match"] == stats["physical_page"] == quotes.metric(3, 4)


def test_prompt_file_changes_only_optimized_prompt_and_run_id(dataset, transports, tmp_path):
    v2_prompt = runner.PROMPTS / "medical_extraction_prompt_opt_v2.txt"
    old_output = tmp_path / "v1"
    old = live(dataset, old_output, limit=1)
    new = live(dataset, tmp_path / "v2", limit=1, prompt_file=v2_prompt)
    assert old["prompt_file"] == runner.DEFAULT_PROMPT_FILE.name
    assert new["prompt_file"] == v2_prompt.name
    assert old["run_id"] != new["run_id"]
    assert transports[0] == transports[2]
    assert "Never treat a subgroup row" in transports[3][1][-1]["content"]

    preflight = old_output / "dry_run_summary.json"
    original = preflight.read_bytes()
    with pytest.raises(ValueError, match="Use a new --output directory"):
        live(dataset, old_output, limit=1, prompt_file=v2_prompt)
    assert preflight.read_bytes() == original
    assert len(transports) == 4

    empty_prompt = tmp_path / "empty.txt"
    empty_prompt.write_text(" \n", encoding="utf-8")
    with pytest.raises(ValueError, match="prompt file is empty"):
        runner.run(dataset, tmp_path / "dry", dry_run=True, prompt_file=empty_prompt)


def test_full_size_blind_workbook_has_160_tasks(tmp_path, monkeypatch):
    ids = [f"P{number:03}" for number in range(1, 21)]
    gold = [{"paper_id": pid, "pdf_filename": f"{pid}.pdf",
             **dict.fromkeys(runner.GOLD.values(), "expert value")} for pid in ids]
    runner.write_csv(tmp_path / "gold_standard.csv", list(gold[0]), gold)
    run = {"run_id": "offline", "selected_ids": ids,
           "gold_sha256": runner.sha256(tmp_path / "gold_standard.csv")}
    groups = {group: {pid: {column: ("Not reported" if group == "G1" and column.endswith("_quote")
                                   else "sample value") for column in runner.OUTPUT_COLUMNS[3:]}
                      for pid in ids} for group in runner.GROUPS}
    monkeypatch.setattr(blind, "load_run", lambda output: (run, groups))
    pages = {f"{field}_matched_pages": "2" for field in runner.FIELDS}
    l1 = [{"run_id": "offline", "paper_id": pid, "group": group, **pages}
          for pid in ids for group in runner.GROUPS]
    runner.write_csv(tmp_path / "l1_quotes.csv", list(l1[0]), l1)
    assert blind.create(tmp_path, tmp_path, seed=9) == 160
    workbook = load_workbook(tmp_path / "blind_review_sheet.xlsx")
    try:
        assert workbook.sheetnames == [blind.ACCURACY_TAB, blind.EVIDENCE_TAB, "评分说明"]
        accuracy, evidence = workbook[blind.ACCURACY_TAB], workbook[blind.EVIDENCE_TAB]
        assert accuracy.max_row == 161
        assert evidence.max_row == 81
        assert {str(rule.sqref) for rule in accuracy.data_validations.dataValidation} == {"F2:F161"}
        assert {str(rule.sqref) for rule in evidence.data_validations.dataValidation} == {"G2:G81"}
    finally:
        workbook.close()


def test_budget_rejects_before_http_and_resume_keeps_paid_rows(dataset, transports, tmp_path):
    output = tmp_path / "blocked"
    sample = tmp_path / "reservation_sample"
    live(dataset, sample, limit=1)
    requests_log = json.loads((sample / "resume_state.json").read_text(encoding="utf-8"))["requests"]
    raw, optimized = requests_log
    assert raw["reserved_prompt_tokens"] < optimized["reserved_prompt_tokens"]
    reservation = runner.cost(optimized["reserved_prompt_tokens"], 4000, Decimal("2"), Decimal("4"))
    transports.clear()
    blocked = live(dataset, output, limit=1, budget_cny=reservation + Decimal(".0001"))
    # Only G1 is admitted. Its settled cost plus the next reservation exceeds the limit.
    assert len(transports) == 1
    assert blocked["stop_reason"] and blocked["reserved_or_spent_peak_cny"] == pytest.approx(.00028)
    assert blocked["groups"]["G2"]["attempted"] == 0
    assert len(runner.read_csv(output / "G1_extraction.csv")) == 1
    with pytest.raises(ValueError, match="missing"):
        quotes.check(dataset, output)
    resumed = live(dataset, output, limit=1)
    assert len(transports) == 2 and transports[-1][0]
    assert resumed["stop_reason"] is None


@pytest.mark.parametrize("as_bytes", [False, True])
def test_missing_usage_keeps_exact_utf8_reservation(tmp_path, as_bytes):
    state = {"requests": []}
    path = tmp_path / "state.json"
    body = json.dumps({"model": runner.DEFAULT_MODEL, "max_tokens": 4000,
                       "thinking": {"type": "disabled"},
                       "messages": [{"role": "user", "content": "临床试验" * 5000}]},
                      ensure_ascii=False)
    encoded = body.encode("utf-8")
    expected_prompt = len(encoded) + 4096
    peak = runner.cost(expected_prompt, 4000, Decimal("2"), Decimal("4"))
    offpeak = runner.cost(expected_prompt, 4000, Decimal("1"), Decimal("2"))
    budget = runner.Budget(state, lambda: runner.write_json(path, state), RATES, peak, runner.DEFAULT_MODEL)
    budget.current = "G1", "P001"
    request = requests.Request("POST", "https://api.deepseek.com/chat/completions", data=encoded).prepare()
    response = requests.Response()
    response._content = b'{"error":"an error without usage"}'

    def send(client, prepared, **kwargs):
        row, = json.loads(path.read_text(encoding="utf-8"))["requests"]
        assert row["status"] == "unsettled"
        assert row["body_bytes"] == len(encoded)
        assert row["reserved_prompt_tokens"] == expected_prompt
        assert Decimal(row["peak_cny"]) == peak
        assert Decimal(row["offpeak_cny"]) == offpeak
        return response

    assert budget.send(send, None, request, {}, encoded if as_bytes else body) is response
    assert budget.spent == peak
    with pytest.raises(runner.BudgetStop, match="would exceed"):
        budget.send(send, None, request, {}, body)


def test_abstention_and_nonverbatim_quotes_do_not_raise_match_rate(dataset, transports, tmp_path):
    output = tmp_path / "abstention"
    live(dataset, output, limit=1)
    path = output / "G2_extraction.csv"
    row, = runner.read_csv(path)
    row["study_design"] = row["study_design_quote"] = "Not reported"
    row["population_and_sample_size"] = "Not reported"
    row["population_and_sample_size_quote"] = "Not found"
    row["intervention_and_comparator_quote"] = INTERVENTION.replace("education", "medication")
    runner.write_csv(path, runner.OUTPUT_COLUMNS, [row])
    result = quotes.check(dataset, output)["groups"]["G2"]
    assert result["abstention_consistency"]["count"] == 1
    assert result["abstention_consistency"]["denominator"] == 2
    assert result["verbatim_match"]["count"] == 1
    assert result["verbatim_match"]["denominator"] == 2


def test_typographic_quotes_are_strict_matches_on_the_correct_pdf_page(dataset, monkeypatch, tmp_path):
    pdf = dataset / "pdfs" / "trial1.pdf"
    original = "The participant’s response was recorded as “blue” at the ‘baseline’ visit."
    quote = "The participant's response was recorded as \"blue\" at the 'baseline' visit."
    with pymupdf.open() as document:
        document.new_page().insert_text((72, 72), DESIGN)
        document.new_page().insert_htmlbox(pymupdf.Rect(72, 72, 530, 145), original)
        document.save(pdf)
    text, pages = quotes.load_pages(pdf)
    assert original in pages[1][1]
    assert quotes.check_excerpt_with_pages(text, quote, pages, near=1.0)[0] != "pass"

    run = {
        "run_id": "typographic-quotes", "selected_ids": ["P001"],
        "gold_sha256": runner.sha256(dataset / "gold_standard.csv"),
        "pdf_sha256": {"P001": runner.sha256(pdf)},
    }
    prediction = dict.fromkeys(runner.OUTPUT_COLUMNS[3:], "")
    prediction.update(outcomes_measured="Response at baseline", outcomes_measured_quote=quote)
    monkeypatch.setattr(quotes, "load_run", lambda _: (run, {"G2": {"P001": prediction}}))

    summary = quotes.check(dataset, tmp_path)
    assert summary["groups"]["G2"]["strict_pass"] == quotes.metric(1, 1)
    detail, = runner.read_csv(tmp_path / "l1_quotes.csv")
    assert detail["outcomes_measured_matched_pages"] == "2"


def test_fragmented_pass_contributes_to_verbatim_and_page_metrics():
    rows = [
        {"status": status, "matched_pages": pages, "has_quote": True, "abstention": "n/a"}
        for status, pages in (("pass", "1"), ("pass_fragmented", "2,3"),
                              ("pass_fragmented", ""), ("fail", "4"))
    ]
    stats = quotes.quote_metrics(rows)
    assert stats["strict_pass"] == quotes.metric(1, 4)
    assert stats["fragmented_pass"] == quotes.metric(2, 4)
    assert stats["verbatim_match"] == quotes.metric(3, 4)
    assert stats["physical_page"] == quotes.metric(2, 4)


def test_frozen_pass_and_stop_boundaries():
    def group(exact, wrong, supported):
        return {"accuracy": {"Exact": quotes.metric(exact, 80), "Wrong": quotes.metric(wrong, 80)},
                "evidence": {"Supported": quotes.metric(supported, 80)}}

    run_group = {"parsed": 20, "requested": 20, "peak_cny": .5,
                 "elapsed_seconds": 20, "usage_complete": True}
    run = {"selected_ids": list(range(20)), "dataset_size": 20,
           "reserved_or_spent_peak_cny": 1, "stop_reason": None,
           "groups": {"G1": dict(run_group), "G2": dict(run_group)}}
    l1 = {"groups": {"G2": {"verbatim_match": quotes.metric(52, 80),
                           "physical_page": quotes.metric(52, 80)}}}
    scores = {"G1": group(45, 8, 0), "G2": group(45, 4, 68)}
    gate = "G2 Wrong rate does not worsen, and improves ≥5 pp or reaches ≤3%"
    support_gate = "G2 human evidence support ≥85%"
    verdict, passed, redlines, operational = scoring.evaluate_gates(run, l1, scores)
    assert verdict == "PASS"
    assert passed == {gate: True, "Exact rate does not decline": True, support_gate: True}
    assert len(redlines) == len(operational) == 3
    assert not any(redlines.values()) and all(operational.values())
    verdict, passed, _, _ = scoring.evaluate_gates(run, l1, {**scores, "G2": group(45, 4, 64)})
    assert verdict == "NOT PASSED"
    assert passed == {gate: True, "Exact rate does not decline": True, support_gate: False}
    for wrong1, wrong2, expected in [(3, 1, True), (3, 2, True), (3, 3, False), (2, 3, False)]:
        trial = {"G1": group(45, wrong1, 0), "G2": group(45, wrong2, 68)}
        assert scoring.evaluate_gates(run, l1, trial)[1][gate] is expected
    weak_support = {**scores, "G2": group(45, 4, 51)}
    assert scoring.evaluate_gates(run, l1, weak_support)[0] == "NOT PASSED"
    l1["groups"]["G2"]["verbatim_match"] = quotes.metric(64, 80)
    verdict, _, redlines, _ = scoring.evaluate_gates(run, l1, weak_support)
    assert verdict == "STOP"
    assert redlines["G2 verbatim quote match ≥80%, but human evidence support <65%"]
    assert scoring.evaluate_gates(run, l1, {**scores, "G2": group(45, 4, 52)})[0] == "NOT PASSED"
    verdict, _, redlines, _ = scoring.evaluate_gates(run, l1, {**scores, "G2": group(44, 4, 68)})
    assert verdict == "STOP"
    assert redlines["G2 Exact rate declines or parsing failures exceed 10%"]
    slow = copy.deepcopy(run)
    slow["groups"]["G2"]["elapsed_seconds"] = 50.1
    low_gain = {"G1": group(45, 2, 0), "G2": group(46, 1, 68)}
    assert scoring.evaluate_gates(run, l1, low_gain)[0] == "PASS"  # Baseline ≤3%.
    verdict, _, redlines, _ = scoring.evaluate_gates(slow, l1, low_gain)
    assert verdict == "STOP"
    assert redlines["G2 peak cost or time exceeds 2.5× and both improvements are <3 pp"]
    run["groups"]["G2"]["parsed"] = 19
    run["reserved_or_spent_peak_cny"] = 8
    assert scoring.evaluate_gates(run, l1, scores)[0] == "PASS"
    for updates, expected_gate in (
        ({"groups": {**run["groups"], "G2": {**run_group, "parsed": 18}}},
         "Both parse success rates ≥95%"),
        ({"reserved_or_spent_peak_cny": 8.01}, "Peak reservation/spend ≤¥8 without a budget stop"),
        ({"stop_reason": "budget"}, "Peak reservation/spend ≤¥8 without a budget stop"),
        ({"groups": {**run["groups"], "G2": {**run_group, "usage_complete": False}}},
         "Every request has complete usage metadata"),
    ):
        verdict, _, redlines, operational = scoring.evaluate_gates({**run, **updates}, l1, scores)
        assert verdict == "NOT PASSED"
        assert not any(redlines.values())
        assert [name for name, met in operational.items() if not met] == [expected_gate]
    run["groups"]["G2"]["parsed"] = 17
    assert scoring.evaluate_gates(run, l1, scores)[0] == "STOP"


@pytest.fixture
def block_benchmark_http(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Unexpected HTTP request in the offline benchmark fetcher test")

    monkeypatch.setattr(requests.Session, "get", unexpected)


def test_benchmark_fetcher_default_arguments():
    assert vars(fetcher.argument_parser().parse_args([])) == {
        "output": fetcher.ROOT / "test_output" / "medical_eval_v1",
        "target": 20, "per_review": 8, "review_limit": 8, "id_prefix": "P",
        "exclude_dataset": [], "discover_reviews": False, "max_chars": 100_000,
    }


@pytest.mark.parametrize(("flag", "value"), [
    ("--target", "0"), ("--per-review", "-1"), ("--review-limit", "0"),
    ("--max-chars", "0"), ("--id-prefix", ""), ("--id-prefix", "H2"), ("--id-prefix", "É"),
])
def test_benchmark_fetcher_rejects_invalid_arguments(flag, value):
    with pytest.raises(SystemExit) as exc:
        fetcher.argument_parser().parse_args([flag, value])
    assert exc.value.code == 2


@pytest.mark.parametrize("directory_exists", [False, True])
@pytest.mark.usefixtures("block_benchmark_http")
def test_benchmark_fetcher_rejects_missing_exclusion_csv(tmp_path, capsys, directory_exists):
    dataset = tmp_path / "excluded"
    output = tmp_path / "held-out"
    if directory_exists:
        dataset.mkdir()
    with pytest.raises(SystemExit) as exc:
        fetcher.main(["--output", str(output), "--exclude-dataset", str(dataset)])
    assert exc.value.code == 2
    assert f"Excluded dataset is missing {dataset / 'gold_standard.csv'}" in capsys.readouterr().err
    assert not output.exists()


@pytest.mark.usefixtures("block_benchmark_http")
def test_benchmark_fetcher_builds_independent_holdout(tmp_path, monkeypatch):
    excluded_a = tmp_path / "development_a"
    excluded_z = tmp_path / "development_z"
    columns = ["source_review_pmcid", "pmcid", "doi"]
    for directory, rows in [
        (excluded_z, [
            dict(zip(columns, ["PMC902", "PMC802", "DoI: 10.1234/METADATA"])),
            dict(zip(columns, ["PMC902", "PMC800", "10.1234/Index"])),
        ]),
        (excluded_a, [
            dict(zip(columns, ["pmc901", " https://pmc.ncbi.nlm.nih.gov/articles/PMC400/ ",
                               " HTTPS://DX.DOI.ORG/10.1234/Ref "])),
        ]),
    ]:
        directory.mkdir()
        runner.write_csv(directory / "gold_standard.csv", columns, rows)

    def work(pid, title, topic=None):
        return {"id": f"W{pid}", "ids": {"pmcid": f"PMC{pid}"}, "doi": None,
                "display_name": title, "primary_topic": {"display_name": topic} if topic else None}

    builtin = work(100, "Built-in intervention review")
    excluded = work(902, "Development review")
    new_review = work(200, "New intervention review", "A new clinical topic")
    fallback_review = work(300, "Second intervention review")
    indexed_trial = work(402, "Previously included trial")
    indexed_trial["ids"].update(pmid="10402", doi="https://doi.org/10.1234/INDEX")
    discovery_pages = {
        1: [builtin, excluded, work(999, "Intervention for a condition (Protocol)"), new_review],
        2: [new_review, fallback_review],
    }
    calls = []

    def fake_fetch(http, url, params=None):
        assert url == fetcher.OPENALEX
        filter_value = params["filter"]
        if filter_value == f"{fetcher.REVIEW_FILTER},pmcid:100":
            assert calls == []
            calls.append("built-in")
            return SimpleNamespace(json=lambda: {"results": [builtin]})
        if filter_value == fetcher.REVIEW_FILTER:
            assert params["sort"] == "cited_by_count:desc"
            assert "primary_topic" in params["select"].split(",")
            assert params["per_page"] == 100
            page = params["page"]
            calls.append(page)
            return SimpleNamespace(json=lambda: {"results": discovery_pages[page]})
        assert filter_value.startswith("pmid:")
        return SimpleNamespace(json=lambda: {"results": [indexed_trial] if "10402" in filter_value else []})

    def study(pid, ref_doi=""):
        return {"study_id": f"Study {pid}", "table_id": f"T{pid}",
                "gold": dict.fromkeys(fetcher.FIELD_NAMES.values(), "Synthetic trial information"),
                "references": [{"pmcid": f"PMC{pid}", "pmid": str(10_000 + pid), "doi": ref_doi}]}

    review_studies = {
        "PMC100": [study(400), study(401, "10.1234/ref"), study(402), study(403), study(404), study(405)],
        "PMC200": [study(501)],
        "PMC300": [study(601)],
    }
    downloaded_pdfs = []

    def authorized_versions(http, pid, extension):
        keys = {extension: f"{pid}.{extension}", "json": f"{pid}.json"}
        meta = {"pmcid": pid, "pmid": str(10_000 + int(pid.removeprefix("PMC"))),
                "license_code": "CC BY"}
        if pid == "PMC403":
            meta["doi"] = "https://doi.org/10.1234/METADATA"
        return [(1, keys, meta)]

    def article_file(http, keys, meta, extension):
        pid = meta["pmcid"]
        if extension == "xml":
            assert pid in review_studies
            return f'<article id="{pid}"/>'.encode()
        downloaded_pdfs.append(pid)
        return b"%PDF-mock"

    def parse_studies(root):
        studies = review_studies[root.get("id")]
        return len(studies), studies

    def pdf_stats(payload, max_chars):
        assert payload == b"%PDF-mock"
        assert max_chars == 55_000
        return 7000, 2

    monkeypatch.setattr(fetcher, "TOPICS", {"PMC901": "Excluded topic", "PMC100": "Built-in topic"})
    monkeypatch.setattr(fetcher, "fetch", fake_fetch)
    monkeypatch.setattr(fetcher, "versions", lambda http, pid: pid)
    monkeypatch.setattr(fetcher, "authorized_versions", authorized_versions)
    monkeypatch.setattr(fetcher, "article_file", article_file)
    monkeypatch.setattr(fetcher, "parse_studies", parse_studies)
    monkeypatch.setattr(fetcher, "pdf_stats", pdf_stats)

    output = tmp_path / "held-out"
    assert fetcher.main([
        "--output", str(output), "--target", "3", "--per-review", "1", "--review-limit", "3",
        "--id-prefix", "H", "--exclude-dataset", str(excluded_z), "--exclude-dataset", str(excluded_a),
        "--discover-reviews", "--max-chars", "55000",
    ]) == 0
    assert calls == ["built-in", 1, 2]
    assert downloaded_pdfs == ["PMC404", "PMC501", "PMC601"]
    rows = runner.read_csv(output / "gold_standard.csv")
    assert [(row["paper_id"], row["pmcid"], row["source_review_pmcid"]) for row in rows] == [
        ("H001", "PMC404", "PMC100"), ("H002", "PMC501", "PMC200"), ("H003", "PMC601", "PMC300"),
    ]
    assert {path.name for path in (output / "pdfs").iterdir()} == {
        "PMC404.pdf", "PMC501.pdf", "PMC601.pdf",
    }
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["id_prefix"] == "H"
    assert manifest["discover_reviews"] is True
    assert manifest["max_chars"] == 55_000
    assert manifest["excluded_datasets"] == [str(excluded_a), str(excluded_z)]
    assert manifest["excluded_review_pmcids"] == ["PMC901", "PMC902"]
    assert manifest["excluded_paper_pmcids"] == ["PMC400", "PMC800", "PMC802"]
    assert manifest["review_limit"] == manifest["reviews_scanned"] == manifest["target_papers"] == 3
    assert manifest["per_review_limit"] == 1
    assert [review["pmcid"] for review in manifest["reviews"]] == ["PMC100", "PMC200", "PMC300"]
    assert [review["topic"] for review in manifest["reviews"]] == [
        "Built-in topic", "A new clinical topic", "Second intervention review",
    ]
    assert [trial["status"] for trial in manifest["reviews"][0]["trials"]] == [
        "duplicate_trial_paper", "duplicate_trial_paper", "duplicate_trial_paper",
        "duplicate_trial_paper", "accepted",
    ]


@pytest.mark.usefixtures("block_benchmark_http")
def test_benchmark_review_discovery_has_a_page_limit(monkeypatch):
    pages = []

    def works(http, filter_value, fields, **params):
        pages.append(params["page"])
        return [{"display_name": "Review protocol", "ids": {"pmcid": "PMC123"}}]

    monkeypatch.setattr(fetcher, "works", works)
    assert list(fetcher.discovered_review_candidates(None, set())) == []
    assert pages == [1, 2, 3, 4, 5]


@pytest.mark.usefixtures("block_benchmark_http")
def test_benchmark_review_limit_stops_before_discovery(tmp_path, monkeypatch):
    work = {"id": "W100", "display_name": "Built-in intervention review", "doi": None}
    monkeypatch.setattr(fetcher, "review_candidates",
                        lambda http, excluded: [("PMC100", "Built-in topic", work)])

    def collect_review(http, source, *args, **kwargs):
        source.update(parsed=True, status="processed")

    monkeypatch.setattr(fetcher, "collect_review", collect_review)
    assert fetcher.main(["--output", str(tmp_path), "--review-limit", "1", "--discover-reviews"]) == 2
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["reviews_scanned"] == 1
    assert manifest["status"] == "insufficient_samples"


def test_benchmark_pdf_limit_counts_full_text_after_reference_removal(monkeypatch):
    with pymupdf.open() as document:
        page = document.new_page()
        for line in range(48):
            page.insert_text((40, 40 + 15 * line), DESIGN, fontsize=9)
            page.insert_text((310, 40 + 15 * line), DESIGN, fontsize=9)
        payload = document.tobytes()

    body = f"## Introduction\n\n{(DESIGN + ' ') * 100}".rstrip()
    references = f"\n\n## 5. References\n\n{(DESIGN + ' ') * 10_000}"
    markdown = body + references
    monkeypatch.setattr(fetcher.pymupdf4llm, "to_markdown", lambda *args, **kwargs: markdown)
    body_chars, pages = fetcher.pdf_stats(payload, max_chars=len(body))
    assert 5000 <= body_chars < len(references)
    assert pages == 1
    with pytest.raises(ValueError, match="text after reference removal exceeds"):
        fetcher.pdf_stats(payload, max_chars=len(body) - 1)

    markdown = f"{(POPULATION + ' ') * 1600}\n\n{body}{references}"
    assert len(runner.strip_reference_text(markdown)) > 100_000
    with pytest.raises(ValueError, match="text after reference removal exceeds 100000"):
        fetcher.pdf_stats(payload)
