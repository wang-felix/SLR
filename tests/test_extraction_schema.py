import json
from collections import UserDict
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from extraction_schema import (
    build_field_guidance_messages,
    compile_extraction_prompt,
    extract_field_names,
    generate_field_guidance,
    normalize_field_specs,
    parse_field_guidance_response,
    sanitize_screening_scope,
)
from housing_enhanced import SystematicReviewAutomation, _render_paper_prompt


SPECS = [
    {"name": "Group Label", "include": "Copy the reported group name.", "exclude": "Omit the group size."},
    {"name": "Measured-Value", "include": "Record the value, unit, and time point.", "exclude": ""},
]


def test_normalize_field_specs_trims_and_fills_optional_boundaries():
    draft = (UserDict(name="  Group Label\n", include="  Reported name  ", exclude=" Size "), {"name": " Value  "})
    assert normalize_field_specs(draft) == [
        {"name": "Group Label", "include": "Reported name", "exclude": "Size"},
        {"name": "Value", "include": "", "exclude": ""},
    ]
    assert normalize_field_specs(draft[:1], require_include=True)[0]["exclude"] == "Size"
    assert normalize_field_specs([{"name": "Value", "include": "Record the unit."}], require_include=True) == [
        {"name": "Value", "include": "Record the unit.", "exclude": ""},
    ]
    assert extract_field_names(draft) == ["Group Label", "Value"]
    assert draft[0]["name"] == "  Group Label\n"


@pytest.mark.parametrize(("specs", "message"), [
    (None, "non-empty sequence"),
    ([], "non-empty sequence"),
    (["Group Label"], "must be a mapping"),
    ([{}], "non-empty name"),
    ([{"name": " \n "}], "non-empty name"),
    ([{"name": 17}], "non-empty name"),
    ([{"name": "Group Label"}, {"name": "group-label"}], "Duplicate field name"),
    ([{"name": "Group Label"}, {"name": "GROUP_LABEL"}], "Duplicate field name"),
    ([{"name": "Group Label", "include": 17}], "must be strings"),
    ([{"name": "Group Label", "exclude": None}], "must be strings"),
])
def test_normalize_field_specs_rejects_invalid_definitions(specs, message):
    with pytest.raises(ValueError, match=message):
        normalize_field_specs(specs)


@pytest.mark.parametrize("spec", [{"name": "Value"}, {"name": "Value", "include": " \n "}])
def test_normalize_field_specs_requires_nonempty_include_when_requested(spec):
    with pytest.raises(ValueError, match="non-empty include"):
        normalize_field_specs([spec], require_include=True)


@pytest.mark.parametrize("tail", [
    "Paper text:\n{text}\nReturn ONLY a valid JSON object: {{}}",
    "{text}\nTemplate noise",
    "{{text}}\nTemplate noise",
    "Return ONLY a valid JSON object: {}\nPaper text:",
    "Output only JSON: {}",
])
def test_sanitize_screening_scope_cuts_template_tail(tail):
    scope = "Include reported comparisons.\nExclude summaries."
    assert sanitize_screening_scope(f"  {scope}\n\n{tail}") == scope


def test_sanitize_screening_scope_limits_length():
    assert sanitize_screening_scope("  abcdefghij\n{text}", max_chars=5) == "abcde"
    assert sanitize_screening_scope("Paper text:\n{text}") == ""


def test_compile_extraction_prompt_renders_paper_and_valid_json():
    prompt = compile_extraction_prompt(SPECS, screening_criteria="Use direct reports.\nPaper text:\n{text}")
    assert "Review scope:\nUse direct reports." in prompt
    assert "Group Label\nInclude: Copy the reported group name.\nExclude: Omit the group size." in prompt
    assert "Measured-Value\nInclude: Record the value, unit, and time point.\n\nPaper text:" in prompt
    assert prompt.count("{text}") == 1
    assert "\n{{\n" in prompt and prompt.endswith("\n}}")
    assert "Not reported" in prompt
    assert "only the supported elements" in prompt
    for unwanted in (
        "mutually exclusive", "avoid overlap", "do not repeat", "quote more broadly", "answer narrowly",
        "do not extract from cited", "do not extract cited", "exclude cited references", "quote-then-answer",
    ):
        assert unwanted not in prompt.lower()

    paper_text = "The source records {a label} and {{a verbatim detail}}."
    rendered = _render_paper_prompt(prompt, paper_text)
    assert f"Paper text:\n{paper_text}\n" in rendered
    example = json.loads(rendered.split("Return ONLY a valid JSON object (no prose, no markdown):\n")[1])
    assert example == {
        "Group Label": "extracted value or Not reported",
        "Measured-Value": "extracted value or Not reported",
    }
    assert compile_extraction_prompt(SPECS, screening_criteria="Use direct reports.\nPaper text:\n{text}") == prompt


def test_compile_extraction_prompt_escapes_values_and_keeps_a_single_paper_placeholder():
    name = 'Label "A" {text}'
    specs = [{"name": name, "include": 'Keep {literal} and "quoted" labels.'}]
    prompt = compile_extraction_prompt(specs)
    rendered = _render_paper_prompt(prompt, "Source contents")
    assert rendered.count("Source contents") == 1
    assert 'Keep {literal} and "quoted" labels.' in rendered
    assert "Review scope:" not in rendered
    assert list(json.loads(rendered.split("(no prose, no markdown):\n")[1])) == [name]

    with pytest.raises(ValueError, match="non-empty include"):
        compile_extraction_prompt([{"name": name}])
    assert "Include:" in compile_extraction_prompt([{"name": name}], require_include=False)


def test_build_field_guidance_messages_keeps_system_domain_agnostic_and_passes_full_context():
    screening = "纳入报告分组数据的论文。\n排除摘要。\nPaper text:\n{text}"
    question = "不同条件下的测量值如何变化？"
    specs = [{"name": "分组标签", "include": "记录每个分组名称", "exclude": "排除分组数量"}]
    system, user = build_field_guidance_messages(specs, screening_criteria=screening, review_question=question)
    assert (system["role"], user["role"]) == ("system", "user")
    for word in (
        "cochrane", "rct", "randomization", "blinding", "p-value", "clinical",
        "ceramic", "coating", "substrate", "electrolyte", "peo", "xrd",
    ):
        assert word not in system["content"].lower()
    assert json.loads(user["content"]) == {
        "screening_criteria": "纳入报告分组数据的论文。\n排除摘要。",
        "review_question": question,
        "fields": specs,
    }


@pytest.mark.parametrize("wrapper", ["{}", "```json\n{}\n```", "Draft {{pending}}.\n{}\nReview complete."])
def test_parse_field_guidance_response_accepts_wrapped_and_unwrapped_json(wrapper):
    payload = {"fields": SPECS, "warnings": [" Check units. ", "", None]}
    assert parse_field_guidance_response(wrapper.format(json.dumps(payload)), SPECS) == {
        "fields": SPECS, "warnings": ["Check units."],
    }


def test_parse_field_guidance_response_preserves_original_names_order_and_fallback():
    original = [*SPECS, {"name": " Original Timing ", "include": " Keep draft. ", "exclude": ""}]
    payload = {
        "fields": [
            {"name": "measured_value", "include": " Value, original scale and time point. ", "exclude": ""},
            {"name": "Unrequested", "include": "Ignore this field.", "exclude": ""},
            {"name": "group_label", "include": "Normalized duplicate.", "exclude": ""},
            {"name": "Group Label", "include": "Exact name takes priority.", "exclude": "   "},
            {"name": "Incomplete field"},
        ],
        "warnings": [None, " ", 3, " first ", "second", "third", "fourth", "fifth", "sixth"],
    }
    result = parse_field_guidance_response(json.dumps(payload), original)
    assert result == {
        "fields": [
            {**SPECS[0], "include": "Exact name takes priority."},
            {**SPECS[1], "include": "Value, original scale and time point."},
            {"name": "Original Timing", "include": "Keep draft.", "exclude": ""},
        ],
        "warnings": ["first", "second", "third", "fourth", "fifth"],
    }


@pytest.mark.parametrize("raw", [
    "not JSON", "```json\n{}\n```", '{"fields": []}', '{"fields": {"Group Label": "value"}}',
    '{"fields": [null, {"include": "missing name"}, {"name": "missing boundaries"}]}',
])
def test_parse_field_guidance_response_rejects_text_without_valid_fields(raw):
    with pytest.raises(ValueError, match="JSON object with valid fields"):
        parse_field_guidance_response(raw, SPECS)


def test_generate_field_guidance_passes_model_options_and_returns_usage():
    payload = {"fields": SPECS, "warnings": ["Check the original units."]}
    metadata = {"prompt_tokens": 80, "completion_tokens": 20, "total_tokens": 100}
    manager = Mock()
    manager.chat_completion_with_tokens.return_value = (json.dumps(payload), 100)
    manager.get_last_call_metadata.return_value = metadata

    result = generate_field_guidance(
        manager, SPECS, screening_criteria="Include primary reports.", review_question="What changed?",
        temperature=0.12, max_tokens=512, extra_llm_kwargs={"retry_max_attempts": 2},
    )

    manager.chat_completion_with_tokens.assert_called_once_with(
        build_field_guidance_messages(
            SPECS, screening_criteria="Include primary reports.", review_question="What changed?",
        ),
        temperature=0.12, max_tokens=512, retry_max_attempts=2,
    )
    manager.get_last_call_metadata.assert_called_once_with()
    assert result == {**payload, "tokens": 100, "usage": metadata}


def test_generate_field_guidance_supports_manager_without_metadata_accessor():
    chat = Mock(return_value=(json.dumps({"fields": SPECS, "warnings": "Ignore scalar warnings."}), 17))
    draft = [{**SPECS[0], "name": " Group Label "}, SPECS[1]]
    assert generate_field_guidance(SimpleNamespace(chat_completion_with_tokens=chat), draft) == {
        "fields": SPECS, "warnings": [], "tokens": 17, "usage": {},
    }
    chat.assert_called_once_with(build_field_guidance_messages(SPECS), temperature=0.2, max_tokens=2000)


@pytest.fixture
def build_automation(monkeypatch, tmp_path):
    manager = Mock()
    monkeypatch.setattr(SystematicReviewAutomation, "_init_llm", lambda self: manager)
    instances = []

    def create(**options):
        auto = SystematicReviewAutomation(
            api_key="fixture-key", pdf_folder=str(tmp_path / "pdfs"),
            output_folder=str(tmp_path / "output"), llm_model="fixture-model", **options,
        )
        instances.append(auto)
        return auto

    yield create
    for auto in instances:
        auto.close()


def _answer_description(name):
    return (
        f"Extracted value for '{name}'. "
        "Use the evidence fragments to report all supported elements accurately. "
        "Do not invent unreported facts. Use 'Not reported' if the source contains no relevant evidence."
    )


def _cache_key(auto, prompt=None):
    if prompt is None:
        prompt = auto._extraction_prompt_fingerprint_source()
    return auto._cache_key_context(kind="extraction", text="fixture paper", prompt=prompt)["cache_key"]


@pytest.mark.parametrize(("mode", "quote_then_answer"), [("optimized", "v2"), ("raw", False)])
def test_legacy_extraction_keeps_prompt_schema_and_cache_identity(build_automation, mode, quote_then_answer):
    auto = build_automation(extraction_fields=["Group Label"], advanced_config={"extraction_mode": mode})
    legacy_prompt = (
        "You are an expert data extractor for academic systematic/scoping reviews.\n"
        "Extract the information below from the research paper.\n"
        "Use 'Not reported' when a field cannot be determined from the text.\n\n"
        "Paper text:\n{text}\n\n"
        "Return ONLY a valid JSON object (no prose, no markdown):\n"
        '{{\n    "Group Label": "extracted value or Not reported",\n}}'
    )
    legacy_source = {"prompt": legacy_prompt, "quote_then_answer": quote_then_answer, "fields": ["Group Label"]}
    assert auto.extraction_field_specs == []
    assert auto.extraction_fields == ["Group Label"]
    assert auto.extraction_prompt == legacy_prompt
    assert auto._extraction_prompt_fingerprint_source() == legacy_source
    assert _cache_key(auto) == _cache_key(auto, legacy_source)
    properties = auto._generate_dynamic_schema().model_fields
    assert list(properties) == ["group_label_quote", "group_label"]
    assert properties["group_label"].description == _answer_description("Group Label")
    assert properties["group_label_quote"].description == (
        "For each reported element of 'Group Label', copy the shortest continuous passage verbatim. "
        "Join nonadjacent fragments with ' ... '. Preserve punctuation and inline citations. "
        "Split at headers or layout interruptions instead of rewriting. For table-only evidence, "
        "copy the header and data rows verbatim, separated by ' ... '. "
        "Use 'Not reported' if the source contains no relevant evidence."
    )


def test_structured_specs_set_fields_and_compile_prompt_and_schema(build_automation):
    specs = [{**SPECS[0], "name": " Group Label ", "include": f" {SPECS[0]['include']} "}, SPECS[1]]
    screening = "Include comparative reports.\nPaper text:\n{text}"
    auto = build_automation(extraction_field_specs=specs, screening_prompt=screening)
    assert auto.extraction_field_specs == SPECS
    assert auto.extraction_fields == ["Group Label", "Measured-Value"]
    assert auto.extraction_prompt == compile_extraction_prompt(SPECS, screening_criteria=screening)
    assert auto._extraction_prompt_fingerprint_source()["field_specs"] == SPECS
    assert auto._extraction_prompt_fingerprint_source()["quote_then_answer"] == "v2"

    schema = auto._generate_dynamic_schema().model_fields
    legacy = build_automation(extraction_fields=auto.extraction_fields)._generate_dynamic_schema().model_fields
    assert list(schema) == ["group_label_quote", "group_label", "measured_value_quote", "measured_value"]
    assert schema["group_label"].description == (
        _answer_description("Group Label") + "\nInclude: Copy the reported group name.\nExclude: Omit the group size."
    )
    assert schema["measured_value"].description == (
        _answer_description("Measured-Value") + "\nInclude: Record the value, unit, and time point."
    )
    for name in ("group_label_quote", "measured_value_quote"):
        assert schema[name].description == legacy[name].description


@pytest.mark.parametrize("boundary", ["include", "exclude"])
def test_changed_structured_boundary_refreshes_cache_with_same_explicit_prompt(build_automation, boundary):
    fields = ["Group Label", "Measured-Value"]
    prompt = "Explicit extraction prompt\n{text}"
    original = build_automation(extraction_field_specs=SPECS, extraction_fields=fields, extraction_prompt=prompt)
    changed_specs = [{**SPECS[0], boundary: "Changed definition."}, SPECS[1]]
    changed = build_automation(extraction_field_specs=changed_specs, extraction_fields=fields, extraction_prompt=prompt)
    legacy = build_automation(extraction_fields=fields, extraction_prompt=prompt)
    assert original.extraction_prompt == changed.extraction_prompt == legacy.extraction_prompt == prompt
    assert original.extraction_fields == changed.extraction_fields == legacy.extraction_fields == fields
    assert len({_cache_key(original), _cache_key(changed), _cache_key(legacy)}) == 3


@pytest.mark.parametrize("fields", [[], ["Measured-Value", "Group Label"], ["group_label", "Measured-Value"]])
def test_structured_specs_reject_mismatching_explicit_fields(build_automation, fields):
    with pytest.raises(ValueError, match="must match extraction_field_specs names in order"):
        build_automation(extraction_fields=fields, extraction_field_specs=SPECS)


def test_structured_specs_reject_missing_include_even_with_explicit_prompt(build_automation):
    with pytest.raises(ValueError, match="non-empty include"):
        build_automation(extraction_field_specs=[{"name": "Group Label", "include": " "}], extraction_prompt="Custom")


def test_structured_specs_compile_when_extraction_prompt_is_empty_string(build_automation):
    auto = build_automation(extraction_field_specs=SPECS, extraction_prompt="")
    assert auto.extraction_prompt == compile_extraction_prompt(SPECS)
