import json
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "WebApp" / "templates" / "index.html"
SCRIPTS = ROOT / "WebApp" / "static" / "js"
LANGUAGE_SCRIPT = SCRIPTS / "i18n.js"
APP_SCRIPT = SCRIPTS / "app.js"
TRANSLATION_ATTRIBUTES = {
    "data-i18n", "data-i18n-html", "data-i18n-placeholder", "data-i18n-title", "data-i18n-aria-label",
}


class TemplateTranslations(HTMLParser):
    def __init__(self):
        super().__init__()
        self.keys = set()
        self.scripts = []
        self.elements = {}
        self.topics = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.keys.update(attrs[name] for name in TRANSLATION_ATTRIBUTES & attrs.keys())
        if tag == "script":
            self.scripts.append(attrs.get("src"))
        if "id" in attrs:
            self.elements[attrs["id"]] = (tag, attrs)
        if tag == "button" and "data-topic" in attrs:
            self.topics.append(attrs)


def test_template_translation_keys_exist_in_english_and_chinese():
    template = TemplateTranslations()
    template.feed(TEMPLATE.read_text(encoding="utf-8"))
    assert template.scripts.index("/static/js/i18n.js") + 1 == template.scripts.index("/static/js/app.js")
    tag, attrs = template.elements["langToggleBtn"]
    assert tag == "button" and attrs["aria-pressed"] == "false"
    assert len(template.topics) == 10
    assert all("data-i18n" in tab for tab in template.topics)
    assert [template.elements[f"htopic-{tab['data-topic']}"][1].get("lang") for tab in template.topics] == [
        None, *(["en"] * 9),
    ]

    dictionaries = {
        key: json.loads(pair)
        for key, pair in re.findall(
            r"^    (\w+): (\[.*\]),$", LANGUAGE_SCRIPT.read_text(encoding="utf-8"), flags=re.M,
        )
    }
    assert template.keys and not (template.keys - dictionaries.keys())
    for key in template.keys:
        en, zh = dictionaries[key]
        assert en.strip() and zh.strip(), key


def test_language_toggle_updates_rendered_interface_without_reloading():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for the offline language-switching test")

    harness = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const [i18nPath, appPath, templatePath] = process.argv.slice(2);
const i18n = fs.readFileSync(i18nPath, "utf8");
const app = fs.readFileSync(appPath, "utf8");
const template = fs.readFileSync(templatePath, "utf8");
const decode = (value) => value.replace(/&(?:amp|lt|quot|#39);/g, (entity) => ({
  "&amp;": "&", "&lt;": "<", "&quot;": '"', "&#39;": "'",
})[entity]);

// Minimal DOM for the rendered translation bindings and input state used by this test.
class Element {
  constructor(attributes = {}) {
    this.dataset = {};
    this.attributes = new Map();
    this.handlers = new Map();
    this.classList = { add() {}, toggle() {} };
    this.style = {};
    this.value = "";
    this.checked = false;
    this.textContent = "";
    this.children = [];
    this.writes = 0;
    for (const [name, value] of Object.entries(attributes)) this.setAttribute(name, value);
  }

  setAttribute(name, value) {
    this.attributes.set(name, value);
    if (name.startsWith("data-")) {
      const key = name.slice(5).replace(/-([a-z])/g, (_, letter) => letter.toUpperCase());
      this.dataset[key] = value;
    }
  }

  getAttribute(name) { return this.attributes.get(name) ?? null; }
  matches() { return Object.keys(this.dataset).some((key) => /^i18n(?:Html|Placeholder|Title|AriaLabel)?$/.test(key)); }
  querySelectorAll() { return this.children.filter((child) => child.matches()); }
  querySelector(selector) {
    return this.children.find((child) => selector === "[data-i18n]" && child.dataset.i18n) ?? new Element();
  }

  set innerHTML(value) {
    this.html = value;
    this.writes++;
    this.children = [];
    for (const match of value.matchAll(/<([a-z][\w-]*)([^<>]*\bdata-i18n[^<>]*)>([^<]*)/gi)) {
      const attrs = Object.fromEntries(Array.from(match[2].matchAll(/([\w-]+)="([^"]*)"/g), ([, key, val]) => [key, decode(val)]));
      const child = new Element(attrs);
      child.textContent = decode(match[3]);
      this.children.push(child);
    }
  }

  get innerHTML() { return this.html; }
  addEventListener(event, handler) { this.handlers.set(event, handler); }
  click() { this.handlers.get("click")?.({ target: this }); }
  focus() {}
  translation(key) { return this.children.find((child) => child.dataset.i18n === key); }
}

const controls = new Map();
function control(id) {
  if (!controls.has(id)) controls.set(id, new Element());
  return controls.get(id);
}

const fromTemplate = (id, key, fallback) => {
  assert.match(template, new RegExp('id="' + id + '"[^>]*data-i18n="' + key + '"'));
  const element = control("#" + id);
  element.setAttribute("data-i18n", key);
  element.textContent = fallback;
  return element;
};
const confirm = fromTemplate("confirmFieldSpecsBtn", "confirmFields", "Confirm Definitions for Extraction");
const guideStatus = fromTemplate("fieldGuidanceStatus", "fieldDraft", "Draft — not yet applied");
const toggle = control("#langToggleBtn");
toggle.setAttribute("data-i18n-aria-label", "languageSwitchHint");
toggle.innerHTML = '<span data-i18n="languageSwitch">简体中文</span>';
const search = control("#extractionSearchInput");
search.setAttribute("data-i18n-placeholder", "searchExtractionsHint");
search.value = "cohort";
control("#extractionNeedsReviewOnly").checked = true;
const resultRow = new Element({ "data-extraction-index": "0" });

const document = {
  documentElement: {},
  addEventListener() {},
  querySelector: control,
  querySelectorAll(selector) {
    if (selector === "#extractionTableBody [data-extraction-index]") return [resultRow];
    const elements = [...controls.values()];
    return elements.filter((el) => el.matches()).concat(elements.flatMap((el) => el.querySelectorAll()));
  },
  createElement() {
    return { get innerHTML() { return this.textContent.replace(/&/g, "&amp;").replace(/</g, "&lt;"); } };
  },
};
let lastLanguage;
const storage = new Map();
const localStorage = {
  getItem(key) { return storage.get(key) ?? null; },
  setItem(key, value) { storage.set(key, value); },
};
const context = vm.createContext({
  document, localStorage,
  fetch() { assert.fail("Switching languages must not make an API request"); },
});
vm.runInContext(i18n, context);
assert.equal(context.SLR_I18N.getLang(), "en");
assert.equal(context.SLR_I18N.t("missing", "Hello {name}!", { name: "$& {other}" }), "Hello $& {other}!");
context.SLR_I18N.onChange((lang) => { lastLanguage = lang; });
const exposed = "globalThis.testApi = { S, initLanguage, initFieldGuidance, renderFieldSpecs, " +
  "renderExtractionResults, showExtractionModal, setButtonLoading };";
vm.runInContext(app.replace(/\}\)\(\);\s*$/, exposed + "})();"), context);
const ui = context.testApi;
ui.initLanguage();
ui.initFieldGuidance();
assert.equal(document.documentElement.lang, "en");
assert.equal(toggle.translation("languageSwitch").textContent, "简体中文");
assert.equal(search.getAttribute("placeholder"), "File, field, answer or quote");

ui.S.fieldSpecs = [{ name: "study_design", include: "Use study <design>", exclude: "Do not infer" }];
control("#extractionFields").value = "study_design";
ui.renderFieldSpecs();
assert.equal(guideStatus.textContent, "Draft — not yet applied");
confirm.click();
assert.equal(guideStatus.textContent, "Confirmed — will be used for extraction");
assert.equal(confirm.disabled, true);
const list = control("#fieldGuidanceList");
const fieldMarkup = list.innerHTML;
const fieldWrites = list.writes;

const result = {
  filename: "review.pdf",
  fields: {
    study_design: "Cohort <study>",
    study_design_quote: "Original excerpt ... Another fragment",
    sample_size: 42,
    limitations: "Not reported",
  },
  field_order: ["study_design", "sample_size", "limitations"],
  evidence_grounding: {
    study_design: { status: "pass_fragmented", matched_pages: "3,5" },
    sample_size: { status: "partial", matched_pages: "2" },
    limitations: { status: "not_reported" },
  },
  processing_time: 1.2,
  api_tokens_used: 17,
};
ui.renderExtractionResults([result]);
ui.showExtractionModal(result, new Element());
const table = control("#extractionTableBody");
const summary = control("#extractionGroundingSummary");
const modal = control("#modalBody");
const modalWrites = modal.writes;
assert.match(summary.innerHTML, /Physical Pages Located <strong>2<\/strong>.*1 verified · 1 partial/);
assert.equal(modal.translation("openPdf").textContent, "Open PDF");
assert.equal(resultRow.hidden, false);

const generate = fromTemplate("generateFieldGuidanceBtn", "generateGuidance", "Generate Field Guidance");
generate.innerHTML = "Generate Field Guidance";
ui.setButtonLoading(generate, true, "generatingGuidance", "Generating guidance…");
toggle.click();
assert.equal(lastLanguage, "zh");
assert.equal(localStorage.getItem("slr_webapp_lang"), "zh");
assert.equal(document.documentElement.lang, "zh-CN");
assert.equal(toggle.getAttribute("aria-pressed"), "true");
assert.equal(toggle.getAttribute("aria-label"), "切换到英语");
assert.equal(toggle.translation("languageSwitch").textContent, "English");
assert.equal(confirm.textContent, "确认用于本次抽取");
assert.equal(guideStatus.textContent, "已确认 — 将用于本次抽取");
assert.equal(list.translation("includeAction").textContent, "纳入");
assert.equal(list.translation("requiredToConfirm").textContent, "（确认前必填）");
assert.equal(list.querySelectorAll().find((el) => el.getAttribute("data-i18n-aria-label") === "removeField").getAttribute("aria-label"), "移除字段 study_design");
assert.equal(generate.translation("generatingGuidance").textContent, "正在生成字段说明…");
ui.setButtonLoading(generate, false);
assert.equal(generate.textContent, "生成字段说明");
assert.equal(generate.disabled, false);

assert.match(summary.innerHTML, /已核验 <strong>1<\/strong>/);
assert.match(summary.innerHTML, /已定位物理页码 <strong>2<\/strong>.*（1 已核验 · 1 部分命中）/);
assert.match(summary.innerHTML, /待复核 <strong>1<\/strong>/);
assert.match(summary.innerHTML, /未报告 <strong>1<\/strong>/);
assert.equal(control("#extractionHead").translation("file").textContent, "文件");
assert.equal(table.translation("inspect").textContent, "查看证据");
assert.equal(table.translation("inspect").getAttribute("aria-label"), "查看 review.pdf 的证据");
assert.equal(table.translation("groundPartial").getAttribute("title"), "仅找到引文的部分内容");
assert.equal(modal.translation("openPdf").textContent, "打开 PDF");
assert.equal(modal.translation("extractedAnswer").textContent, "抽取答案");
assert.equal(modal.translation("verbatimQuote").textContent, "原文引文");
assert.equal(modal.translation("noQuote").textContent, "未记录引文。");
assert.equal(modal.translation("evidencePageExpanded").textContent, "第 3 页");
assert.match(modal.innerHTML, /Cohort &lt;study>/);
assert.match(modal.innerHTML, /Original excerpt/);
assert.equal(modal.writes, modalWrites);
assert.equal(list.innerHTML, fieldMarkup);
assert.equal(list.writes, fieldWrites);
assert.equal(ui.S.fieldSpecs[0].include, "Use study <design>");
assert.equal(control("#extractionFields").value, "study_design");
assert.equal(search.value, "cohort");
assert.equal(search.getAttribute("placeholder"), "文件名、字段、答案或引文");
assert.equal(control("#extractionNeedsReviewOnly").checked, true);
assert.equal(resultRow.hidden, false);

toggle.click();
assert.equal(lastLanguage, "en");
assert.equal(localStorage.getItem("slr_webapp_lang"), "en");
assert.equal(document.documentElement.lang, "en");
assert.equal(toggle.getAttribute("aria-pressed"), "false");
assert.equal(confirm.textContent, "Confirm Definitions for Extraction");
assert.equal(guideStatus.textContent, "Confirmed — will be used for extraction");
assert.equal(generate.textContent, "Generate Field Guidance");
assert.equal(table.translation("inspect").textContent, "Inspect");
assert.equal(modal.translation("evidencePageExpanded").textContent, "Page 3");
assert.match(summary.innerHTML, /Physical Pages Located <strong>2<\/strong>.*1 verified · 1 partial/);

const defaultChinese = vm.createContext({ navigator: { language: "ZH-Hans" }, localStorage });
vm.runInContext(i18n, defaultChinese);
assert.equal(defaultChinese.SLR_I18N.getLang(), "en", "The saved setting takes precedence");
storage.clear();
vm.runInContext(i18n, defaultChinese);
assert.equal(defaultChinese.SLR_I18N.getLang(), "zh", "Chinese browser language is detected");
const unavailableStorage = vm.createContext({
  get localStorage() { throw new Error("Blocked storage"); },
});
vm.runInContext(i18n, unavailableStorage);
assert.equal(unavailableStorage.SLR_I18N.getLang(), "en");
unavailableStorage.SLR_I18N.setLang("zh");
assert.equal(unavailableStorage.SLR_I18N.getLang(), "zh");
"""
    result = subprocess.run(
        [node, "-", str(LANGUAGE_SCRIPT), str(APP_SCRIPT), str(TEMPLATE)],
        input=harness, encoding="utf-8", capture_output=True, cwd=ROOT, timeout=10, check=False,
    )
    assert result.returncode == 0, result.stderr
