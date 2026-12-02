"""Validate extraction fields and prepare prompts for extraction and field review."""

import json
import re
from collections.abc import Mapping, Sequence


_SCREENING_TEMPLATE_TAIL = re.compile(
    r"\{\{?text\}\}?|\bpaper[ \t]+text[ \t]*:|"
    r"\b(?:return|output|respond\s+with)\s+(?:only\s+)?(?:a\s+)?(?:valid\s+)?json\b",
    re.IGNORECASE,
)

_FIELD_GUIDANCE_SYSTEM = (
    "Review and refine every extraction field, including fields with detailed drafts. "
    "Turn vague requests into criteria that can be checked against a paper. Explain what "
    "passages to look for and what elements to extract. Use the review scope and question "
    "to refine the draft while preserving the user's explicit include and exclude requirements.\n\n"
    "Keep every field name exactly as provided and in the same order. Do not rename, add, "
    "merge, or remove any fields. For each field, write an actionable include definition "
    "covering relevant sub-elements, operational definitions, values and units, stages or "
    "time points, and how results map to groups or conditions. Write an exclude definition "
    "that identifies easily confused concepts, content belonging to neighboring fields, "
    "and out-of-scope derived items. Fill gaps and resolve ambiguity without dropping "
    "any explicit requirements.\n\n"
    "Provide zero to three short warnings about overlapping fields, definitions that are too "
    "broad, or gaps that could lead to content in the wrong field. Use the language of the "
    "user's screening criteria and field descriptions. Return only a valid JSON object "
    'with this structure: {"fields": [{"name": "...", "include": "...", "exclude": "..."}], '
    '"warnings": ["..."]}'
)


def _field_key(name: str) -> str:
    return name.strip().lower().replace(" ", "_").replace("-", "_")


def normalize_field_specs(field_specs, *, require_include: bool = False) -> list[dict[str, str]]:
    """Validate field definitions and trim their names and boundaries."""
    if isinstance(field_specs, (str, bytes)) or not isinstance(field_specs, Sequence) or not field_specs:
        raise ValueError("Field specifications must be a non-empty sequence of mappings")

    normalized = []
    seen = set()
    for index, spec in enumerate(field_specs, start=1):
        if not isinstance(spec, Mapping):
            raise ValueError(f"Field specification {index} must be a mapping")
        name = spec.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"Field specification {index} needs a non-empty name")
        name = name.strip()
        key = _field_key(name)
        if key in seen:
            raise ValueError(f"Duplicate field name: {name}")
        seen.add(key)

        include = spec.get("include", "")
        exclude = spec.get("exclude", "")
        if not isinstance(include, str) or not isinstance(exclude, str):
            raise ValueError(f"Include and exclude for field {name!r} must be strings")
        if require_include and not include.strip():
            raise ValueError(f"Field {name!r} needs a non-empty include definition")
        normalized.append({"name": name, "include": include.strip(), "exclude": exclude.strip()})

    return normalized


def extract_field_names(field_specs) -> list[str]:
    """Return the validated field names in their original order."""
    return [spec["name"] for spec in normalize_field_specs(field_specs)]


def sanitize_screening_scope(screening_criteria: str, *, max_chars: int = 1200) -> str:
    """Keep the screening context before any paper or response template."""
    if not screening_criteria:
        return ""
    scope = _SCREENING_TEMPLATE_TAIL.split(screening_criteria, maxsplit=1)[0]
    return scope.strip()[:max(0, max_chars)].rstrip()


def compile_extraction_prompt(
    field_specs, *, screening_criteria: str = "", require_include: bool = True,
) -> str:
    """Compile field boundaries and a JSON example for the paper prompt renderer."""
    specs = normalize_field_specs(field_specs, require_include=require_include)
    scope = sanitize_screening_scope(screening_criteria)
    sections = [
        "Extract information from the given paper using the field definitions below. "
        "Preserve the exact values, units, group or condition labels, and time points "
        "reported in the paper. Use 'Not reported' when the paper provides no evidence "
        "for a field. If a field is only partially supported, extract only the supported "
        "elements without guessing.",
    ]
    if scope:
        sections.append(f"Review scope:\n{scope}")

    field_definitions = []
    for spec in specs:
        definition = f"{spec['name']}\nInclude: {spec['include']}"
        if spec["exclude"]:
            definition += f"\nExclude: {spec['exclude']}"
        field_definitions.append(definition)
    sections.append("Field definitions:\n" + "\n\n".join(field_definitions))

    example = {spec["name"]: "extracted value or Not reported" for spec in specs}
    output_template = json.dumps(example, ensure_ascii=False, indent=4)
    # Reserve the literal placeholder for the paper, including when a field name contains it.
    instructions = "\n\n".join(sections).replace("{text}", r"\u007btext\u007d")
    output_template = output_template.replace("{text}", r"\u007btext\u007d")
    instructions = instructions.replace("{", "{{").replace("}", "}}")
    output_template = output_template.replace("{", "{{").replace("}", "}}")
    return (
        f"{instructions}\n\nPaper text:\n{{text}}\n\n"
        "Return ONLY a valid JSON object (no prose, no markdown):\n"
        f"{output_template}"
    )


def build_field_guidance_messages(
    field_specs, *, screening_criteria: str = "", review_question: str = "",
) -> list[dict[str, str]]:
    """Prepare the review context and the user's draft for field refinement."""
    draft = {
        "screening_criteria": sanitize_screening_scope(screening_criteria or ""),
        "review_question": (review_question or "").strip(),
        "fields": normalize_field_specs(field_specs),
    }
    return [
        {"role": "system", "content": _FIELD_GUIDANCE_SYSTEM},
        {"role": "user", "content": json.dumps(draft, ensure_ascii=False, indent=2)},
    ]


def _decode_guidance(raw_text: str) -> tuple[dict, list[dict]]:
    decoder = json.JSONDecoder()
    for start in re.finditer(r"\{", raw_text):
        try:
            payload, _ = decoder.raw_decode(raw_text, start.start())
        except json.JSONDecodeError:
            continue

        fields = payload.get("fields")
        if not isinstance(fields, list):
            continue
        valid_fields = [
            field for field in fields
            if isinstance(field, dict)
            and isinstance(field.get("name"), str) and field["name"].strip()
            and (isinstance(field.get("include"), str) or isinstance(field.get("exclude"), str))
        ]
        if valid_fields:
            return payload, valid_fields
    raise ValueError("Field guidance response must contain a JSON object with valid fields")


def parse_field_guidance_response(raw_text: str, original_specs: list[dict[str, str]]) -> dict:
    """Reconcile the model response with the user's original field names and order."""
    normalized_originals = normalize_field_specs(original_specs)
    payload, fields = _decode_guidance(raw_text)
    by_name = {}
    by_key = {}
    for field in fields:
        name = field["name"].strip()
        by_name.setdefault(name, field)
        by_key.setdefault(_field_key(name), field)

    result_fields = []
    for original in normalized_originals:
        name = original["name"]
        suggested = by_name.get(name) or by_key.get(_field_key(name), {})
        result_field = {"name": name}
        for boundary in ("include", "exclude"):
            value = suggested.get(boundary)
            cleaned = value.strip() if isinstance(value, str) else ""
            result_field[boundary] = cleaned or original.get(boundary, "")
        result_fields.append(result_field)

    warnings = payload.get("warnings")
    if not isinstance(warnings, list):
        warnings = []
    return {
        "fields": result_fields,
        "warnings": [warning.strip() for warning in warnings if isinstance(warning, str) and warning.strip()][:5],
    }


def generate_field_guidance(
    llm_manager, field_specs, *, screening_criteria: str = "", review_question: str = "",
    temperature: float = 0.2, max_tokens: int = 2000, extra_llm_kwargs: dict | None = None,
) -> dict:
    """Request field guidance with the configured model manager and report usage."""
    messages = build_field_guidance_messages(
        field_specs, screening_criteria=screening_criteria, review_question=review_question,
    )
    raw_text, tokens = llm_manager.chat_completion_with_tokens(
        messages, temperature=temperature, max_tokens=max_tokens, **(extra_llm_kwargs or {}),
    )
    metadata_getter = getattr(llm_manager, "get_last_call_metadata", None)
    usage = metadata_getter() if callable(metadata_getter) else {}
    return {
        **parse_field_guidance_response(raw_text, field_specs),
        "tokens": tokens,
        "usage": dict(usage) if isinstance(usage, Mapping) else {},
    }
