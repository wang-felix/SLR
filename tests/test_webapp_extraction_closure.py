"""Offline contracts for field guidance and extraction evidence in the WebApp."""

import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest

import WebApp.app as webapp
from housing_enhanced import ExtractionResult


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "WebApp/templates/index.html"
SCRIPT = ROOT / "WebApp/static/js/app.js"
FAKE_KEY = "fake-cloud-key-for-offline-tests"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    pdf_root = tmp_path / "pdfs"
    pdf_root.mkdir()
    output = tmp_path / "output"
    output.mkdir()
    monkeypatch.setattr(webapp, "PDF_UPLOAD_ROOT", pdf_root)
    monkeypatch.setattr(webapp, "OUTPUT_DIR", output)
    monkeypatch.setattr(webapp, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(webapp, "session", {})
    monkeypatch.setitem(webapp.app.config, "TESTING", True)
    webapp.runtime_state.initialize(webapp.session)
    return webapp.app.test_client()


def install_fake_llm(monkeypatch, reply, *, usage=None):
    instances = []
    get_profile = webapp.LLMManager.get_provider_profile

    class FakeLLM:
        get_provider_profile = staticmethod(get_profile)

        def __init__(self, provider, api_key, model, **kwargs):
            self.config = (provider, api_key, model, kwargs)
            self.closed = False
            instances.append(self)

        def chat_completion_with_tokens(self, messages, **kwargs):
            self.messages = messages
            if isinstance(reply, Exception):
                raise reply
            return json.dumps(reply), 17

        def get_last_call_metadata(self):
            return usage or {"total_tokens": 17}

        def close(self):
            self.closed = True

    monkeypatch.setattr(webapp, "LLMManager", FakeLLM)
    return instances


def test_guidance_preserves_field_order_and_returns_warnings(client, monkeypatch):
    instances = install_fake_llm(monkeypatch, {
        "fields": [
            {"name": "sample_size", "include": "Number of enrolled participants"},
            {"name": "study design", "include": "Reported study design"},
        ],
        "warnings": ["Check whether enrolled and analyzed counts differ."],
    })
    response = client.post("/api/extraction/guidance", json={
        "provider": "OpenAI",
        "api_key": FAKE_KEY,
        "model": "offline-model",
        "base_url": "https://example.invalid/v1",
        "screening_criteria": "Include adult participants.",
        "review_question": "Which designs were used?",
        "fields": [{"name": "Study Design", "exclude": "Unreported designs"}, "sample_size"],
    })
    assert response.status_code == 200
    assert response.get_json() == {
        "fields": [
            {"name": "Study Design", "include": "Reported study design", "exclude": "Unreported designs"},
            {"name": "sample_size", "include": "Number of enrolled participants", "exclude": ""},
        ],
        "warnings": ["Check whether enrolled and analyzed counts differ."],
        "tokens": 17,
        "usage": {"total_tokens": 17},
    }
    llm, = instances
    assert llm.config == ("OpenAI", FAKE_KEY, "offline-model", {"base_url": "https://example.invalid/v1"})
    prompt = llm.messages[-1]["content"]
    assert "Include adult participants." in prompt
    assert "Which designs were used?" in prompt
    assert FAKE_KEY not in prompt
    assert FAKE_KEY not in response.get_data(as_text=True)
    assert llm.closed


@pytest.mark.parametrize(("payload", "message"), [
    ({"fields": []}, "at least one field"),
    ({"fields": " \n "}, "at least one field"),
    ({"fields": ["Study Design", "study_design"]}, "unique"),
    ({"fields": [{"name": "sample", "include": 12}]}, "text definitions"),
    ({"provider": FAKE_KEY}, "supported AI provider"),
    ({"api_key": " "}, "API key"),
])
def test_guidance_rejects_invalid_input_before_creating_llm(client, monkeypatch, payload, message):
    instances = install_fake_llm(monkeypatch, {})
    response = client.post("/api/extraction/guidance", json={
        "provider": "OpenAI", "api_key": FAKE_KEY, "fields": ["sample"], **payload,
    })
    assert response.status_code == 400
    assert message in response.get_json()["error"]
    assert FAKE_KEY not in response.get_data(as_text=True)
    assert instances == []


def test_guidance_accepts_ollama_and_multiline_field_names(client, monkeypatch):
    instances = install_fake_llm(monkeypatch, {"fields": [
        {"name": "study design", "include": "Study design as described"},
        {"name": "sample_size", "include": "Number recruited"},
    ]})
    response = client.post("/api/extraction/guidance", json={
        "provider": "Ollama (Local)", "model": "fake-local-model", "fields": " study design\n\n sample_size ",
    })
    assert response.status_code == 200
    assert [spec["name"] for spec in response.get_json()["fields"]] == ["study design", "sample_size"]
    assert instances[0].config == ("Ollama (Local)", "", "fake-local-model", {})
    assert instances[0].closed


@pytest.mark.parametrize(("error", "code"), [(ValueError, 400), (RuntimeError, 500)])
def test_guidance_errors_are_sanitized_and_manager_is_closed(client, monkeypatch, error, code):
    private_path = r"D:\SLR\private\secret.json"
    instances = install_fake_llm(monkeypatch, error(f"{FAKE_KEY} was stored in {private_path}"))
    response = client.post("/api/extraction/guidance", json={
        "provider": "OpenAI", "api_key": FAKE_KEY, "fields": ["study design"],
    })
    assert response.status_code == code
    assert FAKE_KEY not in response.get_json()["error"]
    assert private_path not in response.get_json()["error"]
    assert instances[0].closed


def test_guidance_redacts_secrets_and_absolute_paths_in_returned_text(client, monkeypatch):
    private_path = r"D:\SLR\private folder\secret.json"
    install_fake_llm(monkeypatch, {
        "fields": [{"name": "sample", "include": f'Read "{private_path}"; keep units mg /dL and /day intact'}],
        "warnings": [f"Unexpected {FAKE_KEY} at /tmp/private/model.txt (not /week)"],
    }, usage={"total_tokens": 17, "api_key": FAKE_KEY, "model": private_path})
    response = client.post("/api/extraction/guidance", json={
        "provider": "OpenAI", "api_key": FAKE_KEY, "fields": ["sample"],
    })
    assert response.status_code == 200
    data = response.get_json()
    assert data["fields"][0]["include"] == "Read [local path]; keep units mg /dL and /day intact"
    assert "/tmp/private/model.txt" not in data["warnings"][0]
    assert "(not /week)" in data["warnings"][0]
    assert "api_key" not in data["usage"]
    assert data["usage"]["total_tokens"] == 17
    assert FAKE_KEY not in response.get_data(as_text=True)
    assert data["usage"]["model"] == "[local path]"


def test_processing_passes_confirmed_definitions_in_preference_to_plain_names(client, monkeypatch):
    configs = []
    monkeypatch.setattr(webapp, "SystematicReviewAutomation",
                        lambda **config: configs.append(config) or SimpleNamespace())
    monkeypatch.setattr(webapp.processing_service, "run_processing_background", lambda **kwargs: None)
    webapp.session["pdf_folder"] = str(webapp.PDF_UPLOAD_ROOT)
    response = client.post("/api/processing/start", json={
        "extraction_fields": ["ignored"],
        "extraction_field_specs": [
            {"name": " outcome ", "include": " Reported measure ", "exclude": " Proxies "},
            {"name": "sample", "include": "Sample count"},
        ],
    })
    assert response.status_code == 200
    webapp.runtime_state.processing(webapp.session).thread.join(timeout=2)
    assert configs[0]["extraction_fields"] == ["outcome", "sample"]
    assert configs[0]["extraction_field_specs"] == [
        {"name": "outcome", "include": "Reported measure", "exclude": "Proxies"},
        {"name": "sample", "include": "Sample count", "exclude": ""},
    ]

    assert client.post("/api/processing/start", json={"extraction_fields": ["plain"]}).status_code == 200
    webapp.runtime_state.processing(webapp.session).thread.join(timeout=2)
    assert configs[1]["extraction_fields"] == ["plain"]
    assert "extraction_field_specs" not in configs[1]


@pytest.mark.parametrize("specs", [
    [],
    None,
    {"name": "sample", "include": "Count"},
    [{"name": "sample", "include": " "}],
    [{"name": "Study Design", "include": "Design"}, {"name": "study-design", "include": "Reported type"}],
])
def test_malformed_confirmed_specs_do_not_replace_existing_results(client, monkeypatch, specs):
    def unexpected_automation(**kwargs):
        pytest.fail("Invalid specs reached automation")

    monkeypatch.setattr(webapp, "SystematicReviewAutomation", unexpected_automation)
    webapp.session["pdf_folder"] = str(webapp.PDF_UPLOAD_ROOT)
    state = webapp.runtime_state.processing(webapp.session)
    previous = state.automation = SimpleNamespace()
    response = client.post("/api/processing/start", json={"extraction_field_specs": specs})
    assert response.status_code == 400
    assert "Include" in response.get_json()["error"]
    assert state.automation is previous


def test_result_includes_order_and_grounding_and_uses_nested_pdf_name(client):
    assert set(client.get("/api/processing/results").get_json()) == {
        "screening", "extraction", "counters", "reports", "report_errors", "error",
    }
    folder = webapp.PDF_UPLOAD_ROOT / "Batch #1"
    folder.mkdir()
    file = folder / "Study + review.pdf"
    pdf = b"%PDF-1.4\n"
    file.write_bytes(pdf)
    filename = "Batch #1/Study + review.pdf"
    fields = {"sample": 0, "outcome": "Observed improvement", "outcome_quote": "Verbatim quote"}
    webapp.session.update(pdf_folder=str(webapp.PDF_UPLOAD_ROOT), pdf_display_names={filename: "Paper A"})
    state = webapp.runtime_state.processing(webapp.session)
    state.automation = SimpleNamespace(
        extraction_fields=["outcome", "sample"],
        extraction_results=[
            ExtractionResult(
                filename, fields, processing_time=0.124, api_tokens_used=17,
                evidence_grounding={
                    "outcome": {"status": "pass_fragmented", "matched_pages": "3,5", "private": str(file)},
                    "sample": {"status": "no_excerpt", "matched_pages": None},
                },
            ),
        ],
    )
    result, = client.get("/api/processing/results").get_json()["extraction"]
    assert result == {
        "filename": filename, "server_filename": filename, "display_filename": "Paper A",
        "processing_time": 0.12, "api_tokens_used": 17, "fields": fields,
        "field_order": ["outcome", "sample"],
        "evidence_grounding": {
            "outcome": {"status": "pass_fragmented", "matched_pages": "3,5"},
            "sample": {"status": "no_excerpt", "matched_pages": ""},
        },
    }
    response = client.get("/api/pdfs/file/" + "/".join(quote(part, safe="") for part in filename.split("/")))
    assert response.status_code == 200
    assert response.mimetype == "application/pdf"
    assert response.data == pdf


def test_legacy_extraction_records_keep_primary_field_order(client):
    state = webapp.runtime_state.processing(webapp.session)
    state.automation = SimpleNamespace(extraction_results=[{
        "filename": "paper.pdf", "processing_time": 0.123, "api_tokens_used": 0,
        "fields": {"title_quote": "Quote for title", "title": "Study", "block_quote": "Primary answer"},
    }])
    result, = client.get("/api/processing/results").get_json()["extraction"]
    assert result["field_order"] == ["title", "block_quote"]
    assert result["evidence_grounding"] == {}


def test_settings_restore_drafts_without_persisting_secrets(client):
    drafts = [{"name": "Study design", "include": " ", "exclude": "Editorials"}]
    response = client.post("/api/settings", json={"api_key": FAKE_KEY, "extraction_field_specs": drafts})
    assert response.status_code == 200
    assert client.get("/api/settings").get_json() == {"extraction_field_specs": drafts}
    assert FAKE_KEY not in webapp.SETTINGS_FILE.read_text(encoding="utf-8")


def test_frontend_extraction_controls_and_routes():
    template = TEMPLATE.read_text(encoding="utf-8")
    script = SCRIPT.read_text(encoding="utf-8")
    for element_id in (
        "extractionFields", "generateFieldGuidanceBtn", "fieldGuidancePanel", "fieldGuidanceWarnings",
        "fieldGuidanceConfirmBar", "confirmFieldSpecsBtn", "panel-extraction", "extractionGroundingSummary",
        "extractionSearchInput", "extractionNeedsReviewOnly", "detailModal",
        "enhancePdfScreenPrompt", "enhanceScreenCriteria",
    ):
        assert f'id="{element_id}"' in template
    assert 'data-type="extraction_fields"' not in template
    assert "/api/extraction/guidance" in script
    assert "#page=" in script
    assert 'target="_blank" rel="noopener"' in script
    assert "prisma compliant" not in template.lower()
    assert "automatic prisma compliance" not in template.lower()


def test_frontend_renders_filters_and_pairs_evidence_offline():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for the offline render contract")
    harness = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const nodes = new Map();
const rows = [0, 1].map((index) => ({ dataset: { extractionIndex: String(index) } }));
const control = (selector) => {
  if (!nodes.has(selector)) nodes.set(selector, {
    value: "", checked: false, focus() {},
    classList: { toggle() {}, add() {} },
    querySelector() { return control(".modal"); },
  });
  return nodes.get(selector);
};
const document = {
  addEventListener() {},
  querySelector: control,
  querySelectorAll: () => rows,
  createElement() {
    return { get innerHTML() { return this.textContent.replace(/&/g, "&amp;").replace(/</g, "&lt;"); } };
  },
};
const script = fs.readFileSync(process.argv[2], "utf8");
const expose = "globalThis.testApi = { renderExtractionResults, filterExtractionResults, showExtractionModal };";
const context = vm.createContext({ document });
vm.runInContext(script.replace(/\}\)\(\);\s*$/, expose + "})();"), context);
const api = context.testApi;
const filename = "Batch #1/Study + review.pdf";
const result = {
  display_filename: "Paper A",
  server_filename: filename,
  fields: {
    outcome_quote: "First <quoted> part ... Second fragment",
    outcome: "Complete extracted answer",
    sample: 0,
    limits: "Not reported",
  },
  evidence_grounding: {
    outcome: { status: "pass_fragmented", matched_pages: "3,5" },
    sample: { status: "partial", matched_pages: "2" },
    limits: { status: "not_reported", matched_pages: "" },
  },
  processing_time: 1.2,
  api_tokens_used: 17,
};
const unchecked = { display_filename: "Paper B", fields: { outcome: "Legacy answer" } };
api.renderExtractionResults([result, unchecked]);
const head = control("#extractionHead").innerHTML;
const table = control("#extractionTableBody").innerHTML;
const summary = control("#extractionGroundingSummary").innerHTML;
assert.match(head, />File<.*>outcome<.*>sample</s);
assert.doesNotMatch(head, /outcome quote/);
assert.doesNotMatch(table, /Second fragment/);
assert.match(table, /extraction-value">0</);
assert.match(table, /extraction-cell-review/);
assert.match(table, /extraction-value">Complete extracted answer</);
assert.match(table, /\/api\/pdfs\/file\/Batch%20%231\/Study%20%2B%20review\.pdf#page=3/);
assert.match(table, /#page=2/);
assert.match(summary, /Verified <strong>1<\/strong>/);
assert.match(summary, /Physical Pages Located <strong>2<\/strong>.*1 verified · 1 partial/);
assert.match(summary, /Needs Review <strong>1<\/strong>/);
assert.match(summary, /Not Reported <strong>1<\/strong>/);

control("#extractionNeedsReviewOnly").checked = true;
api.filterExtractionResults();
assert.equal(rows[0].hidden, false);
assert.equal(rows[1].hidden, true);
control("#extractionSearchInput").value = "second fragment";
api.filterExtractionResults();
assert.equal(rows[0].hidden, false);
control("#extractionSearchInput").value = "no match";
api.filterExtractionResults();
assert.equal(control("#extractionNoMatches").hidden, false);

api.showExtractionModal(result, control("inspect"));
assert.equal(control("#modalTitle").textContent, "Paper A");
const modal = control("#modalBody").innerHTML;
assert.match(modal, /Open PDF/);
assert.match(modal, /1\.20 s/);
assert.match(modal, /Tokens used 17/);
assert.match(modal, /#page=5" target="_blank" rel="noopener">Page 5/);
assert.match(modal, /Complete extracted answer/);
assert.match(modal, /First &lt;quoted> part/);
assert.match(modal, /Second fragment/);
"""
    result = subprocess.run(
        [node, "-", str(SCRIPT)], input=harness, encoding="utf-8",
        cwd=ROOT, capture_output=True, timeout=10,
    )
    assert result.returncode == 0, result.stderr
