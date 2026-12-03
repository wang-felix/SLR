import csv
import json
import sys
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from openpyxl import load_workbook

import llm_interface
from housing_enhanced import SystematicReviewAutomation
from llm_interface import LLMCallError, LLMManager


MESSAGES = [{"role": "user", "content": "paper text"}]


def make_manager():
    return LLMManager(
        "DeepSeek", "fixture-key", "fixture-model",
        rate_limit_config={"min_interval": 0},
    )


@pytest.mark.parametrize("provider", ["openai", "anthropic", "gemini", "compatible"])
def test_plain_provider_token_metadata_keeps_two_value_return(monkeypatch, provider):
    with make_manager() as manager:
        usage = SimpleNamespace(prompt_tokens=11, completion_tokens=4, total_tokens=15)
        if provider == "openai":
            instance = object.__new__(llm_interface.OpenAIProvider)
            instance.client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
                create=Mock(return_value=SimpleNamespace(
                    usage=usage, choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))],
                )),
            )))
        elif provider == "anthropic":
            instance = object.__new__(llm_interface.AnthropicProvider)
            instance.client = SimpleNamespace(messages=SimpleNamespace(
                create=Mock(return_value=SimpleNamespace(
                    usage=SimpleNamespace(input_tokens=11, output_tokens=4),
                    content=[SimpleNamespace(text="ok")],
                )),
            ))
        elif provider == "gemini":
            instance = object.__new__(llm_interface.GeminiProvider)
            instance._sdk = "google-genai"
            instance.genai_types = SimpleNamespace(GenerateContentConfig=Mock())
            instance._client = SimpleNamespace(models=SimpleNamespace(
                generate_content=Mock(return_value={
                    "text": "ok",
                    "usageMetadata": {"promptTokenCount": 11, "candidatesTokenCount": 3,
                                      "thoughtsTokenCount": 1, "totalTokenCount": 15},
                }),
            ))
        else:
            instance = manager.provider
            monkeypatch.setattr(llm_interface.requests, "post", Mock(return_value=Mock(
                json=Mock(return_value={"usage": vars(usage), "choices": [{"message": {"content": "ok"}}]}),
            )))
        instance.model = "fixture-model"
        manager.provider = instance
        result = manager.chat_completion_with_tokens(MESSAGES)
        assert type(result) is tuple
        assert result == ("ok", 15)
        for metadata in (manager.last_call_metadata, manager.get_last_call_metadata()):
            assert (metadata["prompt_tokens"], metadata["completion_tokens"], metadata["total_tokens"]) == (11, 4, 15)

        # Legacy adapters/mocks that report only the total must not inherit the split.
        monkeypatch.setattr(instance, "chat_completion_with_tokens", Mock(return_value=("legacy", 9)))
        assert manager.chat_completion_with_tokens(MESSAGES) == ("legacy", 9)
        metadata = manager.get_last_call_metadata()
        assert (metadata["prompt_tokens"], metadata["completion_tokens"], metadata["total_tokens"]) == (None, None, 9)


def test_cancelled_request_does_not_reuse_previous_usage(monkeypatch):
    with make_manager() as manager:
        call = Mock(return_value=("previous response", 9))
        monkeypatch.setattr(manager.provider, "chat_completion_with_tokens", call)
        manager.chat_completion_with_tokens(MESSAGES)
        stop = Event()
        stop.set()
        with pytest.raises(InterruptedError):
            manager.chat_completion_with_tokens(MESSAGES, retry_stop_event=stop)
        assert manager.get_last_call_metadata() == {}
        call.assert_called_once()


@pytest.mark.parametrize("adapter", ["native_openai", "openai_compatible", "native_anthropic"])
def test_instructor_reports_aggregate_usage_and_keeps_legacy_return(monkeypatch, adapter):
    import anthropic
    import instructor
    import openai

    def usage(prompt, completion):
        if adapter == "native_anthropic":
            return SimpleNamespace(input_tokens=prompt, output_tokens=completion)
        return SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion, total_tokens=prompt + completion)

    parsed = SimpleNamespace(_total_usage=usage(23, 7))
    creator = Mock(return_value=(parsed, SimpleNamespace(usage=usage(13, 4))))
    api = SimpleNamespace(create_with_completion=creator)
    raw = Mock()
    monkeypatch.setattr(openai, "OpenAI", Mock(return_value=raw))
    monkeypatch.setattr(anthropic, "Anthropic", Mock(return_value=raw))
    monkeypatch.setattr(instructor, "from_openai", Mock(return_value=SimpleNamespace(
        chat=SimpleNamespace(completions=api),
    )))
    monkeypatch.setattr(instructor, "from_anthropic", Mock(return_value=SimpleNamespace(messages=api)))
    with make_manager() as manager:
        manager.profile = {**manager.profile, "adapter": adapter}
        assert manager.chat_completion_structured(MESSAGES, object) == (parsed, 17)
        metadata = manager.get_last_call_metadata()
        assert (metadata["prompt_tokens"], metadata["completion_tokens"], metadata["total_tokens"]) == (23, 7, 30)
    raw.close.assert_called_once()


@pytest.fixture
def build(monkeypatch, tmp_path):
    manager = Mock(profile={"adapter": "openai_compatible"})
    manager.get_last_call_metadata.return_value = {}
    monkeypatch.setattr(SystematicReviewAutomation, "_init_llm", lambda self: manager)
    instances = []

    def create(**config):
        auto = SystematicReviewAutomation(
            api_key="fixture-key", pdf_folder=str(tmp_path / "pdfs"),
            output_folder=str(tmp_path / "output"), cache_folder=str(tmp_path / "cache"),
            extraction_fields=["Study Design"], extraction_prompt="Extract the study design.\n{text}",
            advanced_config=config,
        )
        instances.append(auto)
        return auto, manager

    yield create
    for auto in instances:
        auto.close()


def audit(auto):
    return [json.loads(line) for line in auto.audit_ledger.read_text(encoding="utf-8").splitlines()]


def test_raw_and_optimized_use_disjoint_caches_and_export_quotes(build):
    opt, manager = build()
    raw, _ = build(extraction_mode="raw")
    optimized_prompt = opt._extraction_prompt_fingerprint_source()
    raw_prompt = raw._extraction_prompt_fingerprint_source()
    assert optimized_prompt["quote_then_answer"] == "v2"
    assert raw_prompt["quote_then_answer"] is False
    current_key = opt._cache_key_context(kind="extraction", text="paper text", prompt=optimized_prompt)
    for version in (True, "v3"):
        previous_prompt = {**optimized_prompt, "quote_then_answer": version}
        previous_key = opt._cache_key_context(kind="extraction", text="paper text", prompt=previous_prompt)
        assert current_key["cache_key"] != previous_key["cache_key"]

    schema = opt._generate_dynamic_schema()
    quote_field = schema.model_fields["study_design_quote"]
    assert quote_field.default == "Not reported"
    assert "' ... '" in quote_field.description and "Not reported" in quote_field.description
    emitted_quote = "Participants were randomly allocated."
    manager.chat_completion_structured.return_value = (
        SimpleNamespace(model_dump=lambda: {"study_design": "randomized", "study_design_quote": emitted_quote}), 15,
    )
    manager.chat_completion_with_tokens.return_value = ('{"study_design":"plain answer"}', 10)
    manager.get_last_call_metadata.side_effect = [
        {"prompt_tokens": 11, "completion_tokens": 4, "total_tokens": 15},
        {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
    ]
    optimized = opt.extract_data("paper text", "test.pdf")
    baseline = raw.extract_data("paper text", "test.pdf")
    assert optimized.fields["Study Design"] == "randomized"
    assert baseline.fields == {"study_design": "plain answer", "Study Design": "plain answer"}
    assert "Quote-Then-Answer" in manager.chat_completion_structured.call_args.args[0][1]["content"]
    assert manager.chat_completion_with_tokens.call_args.args[0][1]["content"] == "Extract the study design.\npaper text"
    assert opt.extract_data("paper text", "test.pdf").fields == optimized.fields
    assert raw.extract_data("paper text", "test.pdf").fields == baseline.fields
    manager.chat_completion_structured.assert_called_once()
    manager.chat_completion_with_tokens.assert_called_once()

    a, cached_a = audit(opt)
    b, cached_b = audit(raw)
    assert a["cache_key"] != b["cache_key"]
    assert [a["extraction_mode"], b["extraction_mode"]] == ["optimized", "raw"]
    assert [cached_a["cache_key"], cached_b["cache_key"]] == [a["cache_key"], b["cache_key"]]
    assert [a["prompt_tokens"], a["completion_tokens"], a["total_tokens"]] == [11, 4, 15]
    for row in (cached_a, cached_b):
        assert row["cache_hit"]
        assert [row[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")] == [0, 0, 0]

    for include_quotes in (True, False):
        opt.include_extraction_quotes = include_quotes
        opt.extraction_results = [optimized, baseline]
        opt.write_extraction_csv()
        opt.write_extraction_excel()
        with opt.extraction_csv.open(encoding="utf-8", newline="") as file:
            first, second = csv.DictReader(file)
        workbook = load_workbook(opt.extraction_excel, read_only=True)
        try:
            headers, first_values, second_values = workbook.active.values
        finally:
            workbook.close()
        if include_quotes:
            assert first["Study Design_quote"] == emitted_quote
            assert second["Study Design_quote"] == ""
            column = headers.index("Study Design Quote")
            assert first_values[column] == emitted_quote
            assert second_values[column] in (None, "")
        else:
            assert not {"Study Design_quote", "Study Design_page", "Study Design_quote_status"} & first.keys()
            assert not {"Study Design Quote", "Study Design Page", "Study Design Quote Status"} & set(headers)

    # A raw response can contain unexpected keys, but only user fields are exported.
    baseline.fields["Study Design_quote"] = emitted_quote
    raw.extraction_results = [baseline]
    raw.write_extraction_csv()
    raw.write_extraction_excel()
    with raw.extraction_csv.open(encoding="utf-8", newline="") as file:
        assert csv.DictReader(file).fieldnames == raw._extraction_base_headers() + list(raw._extraction_metadata_columns())
    workbook = load_workbook(raw.extraction_excel, read_only=True)
    try:
        headers = next(workbook.active.values)
        assert not {"Study Design Quote", "Study Design Page", "Study Design Quote Status"} & set(headers)
    finally:
        workbook.close()


def test_audit_counts_structured_fallback_and_parse_retry(build):
    auto, manager = build()
    manager.chat_completion_structured.side_effect = LLMCallError(
        "schema mode unsupported", category="unsupported_feature",
        retry_count=0, original_error=ValueError(),
    )
    manager.chat_completion_with_tokens.side_effect = [
        ("not JSON", 11), ('{"study_design":"randomized"}', 11),
    ]
    manager.get_last_call_metadata.side_effect = [
        {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3},
        {"prompt_tokens": 8, "completion_tokens": 3, "total_tokens": 11},
        {"prompt_tokens": 8, "completion_tokens": 3, "total_tokens": 11},
    ]
    result = auto.extract_data("paper text", "test.pdf")
    event, = audit(auto)
    assert result.fields["Study Design"] == "randomized"
    assert event["parse_retry_count"] == 1
    assert [event[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")] == [18, 7, 25]
    assert result.api_tokens_used == auto.stats["total_api_tokens"] == 25


@pytest.mark.parametrize("converter_type", ["modern", "legacy", "wrapped_layout", "wrapped_legacy"])
def test_pdf_conversion_only_passes_supported_keywords(monkeypatch, build, tmp_path, converter_type):
    import pymupdf

    page_options = {}

    def modern(path, *, use_ocr=True, show_progress=True, pages=None):
        page_options.update(use_ocr=use_ocr, show_progress=show_progress, pages=pages)
        return "fixture extracted text"

    def legacy(path, *, pages=None, show_progress=True):
        page_options.update(pages=pages, show_progress=show_progress)
        return "fixture extracted text"

    implementation = modern if converter_type in {"modern", "wrapped_layout"} else legacy

    def wrapper(*args, **kwargs):
        return implementation(*args, **kwargs)

    monkeypatch.setitem(sys.modules, "pymupdf4llm", SimpleNamespace(
        to_markdown=wrapper if converter_type.startswith("wrapped") else implementation,
        _use_layout=converter_type == "wrapped_layout",
        _layout_to_markdown=modern,
        helpers=SimpleNamespace(pymupdf_rag=SimpleNamespace(to_markdown=legacy)),
    ))
    auto, _ = build(skip_pages=1)
    path = tmp_path / "sample.pdf"
    with pymupdf.open() as doc:
        doc.new_page()
        doc.new_page()
        doc.save(path)
    assert auto.extract_text_from_pdf(path) == ("fixture extracted text", True)
    expected = {"pages": [1], "show_progress": False}
    if implementation is modern:
        expected["use_ocr"] = False
    assert page_options == expected
    result = auto._verify_extraction_quotes("fixture extracted text", path.name, {
        "Study Design_quote": "fixture extracted text",
    })
    assert result == {"Study Design": {"status": "pass", "matched_pages": ""}}


@pytest.mark.parametrize(("quote", "status", "pages"), [
    ('"Sentence one." ... "Sentence two."', "pass", "1,2"),
    ("\u201cSentence one.\u201d ... \u201cSentence two.\u201d", "pass", "1,2"),
    ('"Sentence one."', "pass", "3"),
    ('"Sentence two." ... "This sentence was invented."', "partial", "2"),
    ('"Sentence one." ... "This sentence was invented."', "partial", "3"),
    ('"This entire sentence was invented."', "fail", ""),
    ('"Sentence two." ... "fabricated"', "fail", ""),
])
def test_quote_verification_retries_outer_double_quotes_only_after_failure(build, quote, status, pages):
    auto, _ = build()
    filename = "sample.pdf"
    auto._paper_pages[filename] = [
        (1, "Sentence one.\n"),
        (2, "Sentence two.\n"),
        (3, 'The source directly quotes "Sentence one."\n'),
    ]
    text = "".join(page for _, page in auto._paper_pages[filename])
    fields = {"Study Design_quote": quote}

    assert auto._verify_extraction_quotes(text, filename, fields) == {
        "Study Design": {"status": status, "matched_pages": pages},
    }
    assert fields["Study Design_quote"] == quote


@pytest.mark.parametrize("skip_pages", [0, 1])
@pytest.mark.parametrize("status", ["pass", "partial"])
def test_quote_pages_from_real_pdf_survive_model_cache(build, tmp_path, skip_pages, status):
    import pymupdf

    auto, manager = build(skip_pages=skip_pages)
    path = tmp_path / "proof.pdf"
    first = "The report called the result 'consistent'."
    second = "The follow-up confirmed the original measurement."
    with pymupdf.open() as document:
        if skip_pages:
            document.new_page().insert_text((72, 100), "Excluded cover page.")
        for sentence in (first, second):
            document.new_page().insert_text((72, 100), sentence)
        document.save(path)

    quote = first.replace("'", "\u2019") + " ... " + second
    if status == "partial":
        quote += " ... The study included a fabricated third measurement."
    manager.chat_completion_structured.return_value = (SimpleNamespace(model_dump=lambda: {
        "study_design": "A repeat measurement",
        "study_design_quote": quote,
    }), 12)

    text, ok = auto.extract_text_from_pdf(path)
    assert ok and first in text and second in text and "Excluded cover page" not in text
    raw, _ = build(skip_pages=skip_pages, extraction_mode="raw")
    dry_run, _ = build(skip_pages=skip_pages, dry_run=True)
    assert raw.extract_text_from_pdf(path) == dry_run.extract_text_from_pdf(path) == (text, True)
    fresh = auto.extract_data(text, path.name)
    cached = auto.extract_data(text, path.name)
    pages = f"{skip_pages + 1},{skip_pages + 2}"
    assert fresh.evidence_grounding == cached.evidence_grounding == {
        "Study Design": {"status": status, "matched_pages": pages},
    }
    assert cached.fields == fresh.fields
    assert set(fresh.fields) == {"Study Design", "Study Design_quote", "study_design", "study_design_quote"}
    assert cached.api_tokens_used == 0
    manager.chat_completion_structured.assert_called_once()
    first_call, cache_hit = audit(auto)
    assert cache_hit["cache_hit"]
    cache_record = json.loads(
        (auto.cache_folder / f"extraction_{first_call['cache_key']}.json").read_text(encoding="utf-8")
    )
    assert set(cache_record) == {"fields", "api_tokens_used", "cache_metadata"}
    assert cache_record["fields"] == fresh.fields

    auto.extraction_results = [cached]
    auto.write_extraction_csv()
    auto.write_extraction_excel()
    with auto.extraction_csv.open(encoding="utf-8", newline="") as file:
        reader = csv.DictReader(file)
        assert reader.fieldnames[4:7] == ["Study Design_quote", "Study Design_page", "Study Design_quote_status"]
        row = next(reader)
        assert row["Study Design_page"] == pages
        assert row["Study Design_quote_status"] == status
    workbook = load_workbook(auto.extraction_excel)
    try:
        headers, row = workbook.active.values
        assert headers[4:7] == ("Study Design Quote", "Study Design Page", "Study Design Quote Status")
        assert row[4:7] == (quote, pages, status)
        if status == "partial":
            style = workbook.active["G2"].fill
            assert style.patternType == "solid" and style.fgColor.rgb.endswith("FFEB9C")
    finally:
        workbook.close()
    summary = auto._generate_summary()["evidence_grounding"]
    assert summary["physical_page_located_fields"] == int(status == "pass")
    assert summary["unverified_fields"] == int(status == "partial")


@pytest.mark.parametrize(("quote", "status"), [
    ("The experiment lasted exactly six weeks. ... A fabricated statement about the experiment.", "partial"),
    ("A fabricated statement about the experiment.", "fail"),
    ("\u8fd9\u6b21\u6d4b\u91cf\u5728\u7b2c\u516d\u5468\u7ed3\u675f\u5e76\u8bb0\u5f55\u7ed3\u679c", "language_mismatch"),
    ("six weeks", "too_short"),
])
def test_quote_export_flags_unverified_evidence_and_avoids_colliding_headers(build, quote, status):
    auto, manager = build()
    auto.extraction_fields += ["Study Design page", "Study Design_quote_status"]
    reported = "The experiment lasted exactly six weeks."
    data = {
        "study_design": "Six weeks",
        "study_design_quote": quote,
        "study_design_page": "user page value",
        "study_design_page_quote": "not found",
        "study_design_quote_status": "Not reported",
        "study_design_quote_status_quote": "Not reported",
    }
    manager.chat_completion_structured.return_value = (
        SimpleNamespace(model_dump=lambda: data.copy()), 10,
    )
    result = auto.extract_data(reported, "fixture.pdf")
    assert result.evidence_grounding == {
        "Study Design": {"status": status, "matched_pages": ""},
        "Study Design page": {"status": "no_excerpt", "matched_pages": ""},
        "Study Design_quote_status": {"status": "not_reported", "matched_pages": ""},
    }

    auto.extraction_results = [result]
    auto.write_extraction_csv()
    auto.write_extraction_excel()
    with auto.extraction_csv.open(encoding="utf-8", newline="") as file:
        row = next(csv.DictReader(file))
    assert row["Study Design page"] == "user page value"
    assert row["Study Design_quote_status"] == "Not reported"
    assert row["Study Design_page_2"] == ""
    assert row["Study Design_quote_status_2"] == status
    workbook = load_workbook(auto.extraction_excel)
    try:
        sheet = workbook.active
        headers = [cell.value for cell in sheet[1]]
        assert len(headers) == len(set(headers))
        assert sheet[2][headers.index("Study Design Page")].value == "user page value"
        assert sheet[2][headers.index("Study Design Page 2")].value in (None, "")
        flagged = sheet[2][headers.index("Study Design Quote Status 2")]
        assert flagged.value == status
        assert flagged.fill.fgColor.rgb.endswith("FFEB9C")
    finally:
        workbook.close()

    summary = auto._generate_summary()
    assert summary["evidence_grounding"] == {
        "quoted_fields": 1, "verified_fields": 0, "strict_pass_fields": 0,
        "fragmented_pass_fields": 0, "physical_page_located_fields": 0, "unverified_fields": 1,
    }
    summary_text = auto.summary_report.read_text(encoding="utf-8")
    assert "EVIDENCE GROUNDING" in summary_text and "Unverified fields: 1" in summary_text


@pytest.mark.parametrize("backend", ["pymupdf4llm", "pdfplumber", "pypdf2"])
def test_pdf_page_offsets_survive_reference_stripping(monkeypatch, build, tmp_path, backend):
    from contextlib import nullcontext

    import pymupdf

    auto, _ = build(skip_pages=1, strip_references=True)
    path = tmp_path / "source.pdf"
    path.touch()
    monkeypatch.setattr(pymupdf, "open", lambda _path: nullcontext(SimpleNamespace(page_count=3)))
    source_pages = [
        "An ignored cover page.",
        "A quotable sentence on the second page.",
        "The last retained sentence.\n## References\nA bibliography entry.",
    ]
    if backend == "pymupdf4llm":
        def converter(path, *, pages, page_chunks):
            assert pages == [1, 2] and page_chunks
            # One chunk has trailing blank lines, the other has no final newline.
            return [{"metadata": {"page": 2}, "text": source_pages[1] + "\n\n"},
                    {"text": source_pages[2]}]

        monkeypatch.setitem(sys.modules, "pymupdf4llm", SimpleNamespace(to_markdown=converter))
    else:
        monkeypatch.setitem(sys.modules, "pymupdf4llm", None)
        fake_pages = [SimpleNamespace(extract_text=lambda content=content: content) for content in source_pages]
        if backend == "pdfplumber":
            monkeypatch.setitem(sys.modules, "pdfplumber", SimpleNamespace(
                open=lambda _path: nullcontext(SimpleNamespace(pages=fake_pages)),
            ))
        else:
            monkeypatch.setitem(sys.modules, "pdfplumber", None)
            reader = SimpleNamespace(is_encrypted=False, pages=fake_pages)
            monkeypatch.setitem(sys.modules, "PyPDF2", SimpleNamespace(PdfReader=lambda _file: reader))

    text, ok = auto.extract_text_from_pdf(path)
    separator = "\n\n" if backend == "pymupdf4llm" else "\n"
    assert ok and text == f"{source_pages[1]}{separator}The last retained sentence."
    assert auto._last_text_extraction_metadata[path.name]["extraction_method"] == backend
    grounding = auto._verify_extraction_quotes(text, path.name, {"Study Design_quote": source_pages[1]})
    assert grounding["Study Design"] == {"status": "pass", "matched_pages": "2"}
    grounding = auto._verify_extraction_quotes(text, path.name, {"Study Design_quote": "A bibliography entry."})
    assert grounding["Study Design"] == {"status": "fail", "matched_pages": ""}

    if backend == "pypdf2":
        raw, _ = build(skip_pages=1, strip_references=True, extraction_mode="raw")
        dry_run, _ = build(skip_pages=1, strip_references=True, dry_run=True)
        assert raw.extract_text_from_pdf(path) == dry_run.extract_text_from_pdf(path) == (text, True)
        for instance in (auto, raw, dry_run):
            instance.strip_references = False
            assert instance.extract_text_from_pdf(path) == ("\n".join(source_pages[1:]), True)
