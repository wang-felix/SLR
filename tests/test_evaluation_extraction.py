import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

from evaluation.extraction import extraction_utils as utils


def test_wilson_interval_has_positive_upper_bound_at_zero_errors():
    lo, hi = utils.wilson(0, 10)

    assert lo == pytest.approx(0)
    assert hi == pytest.approx(0.27754, abs=1e-5)


def test_coating_material_normalizes_formulas_synonyms_and_percentages():
    assert utils.material_components("Al₂O₃ coating with 13 wt% TiO₂") == {
        "Al2O3", "TiO2"
    }
    status, overlap, _, _ = utils.score_material("氧化铝和氧化钛涂层", "Al2O3-TiO2")
    assert (status, overlap) == ("exact", 1.0)


def test_material_scoring_ignores_substrate_and_electrolyte():
    answer = (
        "Al2O3-CePO4-MoS2 composite coating formed on 6061-T6 Al alloy "
        "in an alkaline electrolyte (4 g/L NaOH)."
    )

    status, overlap, actual, expected = utils.score_material(answer, "Al2O3-CePO4-MoS2")

    assert (status, overlap) == ("exact", 1.0)
    assert actual == expected == {"Al2O3", "CePO4", "MoS2"}


def test_coating_based_on_a_compound_is_not_substrate_context():
    answer = "Ceramic coating based on MgO and MgF2 deposited on AZ31 Mg alloy."

    assert utils.material_components(answer) == {"MgO", "MgF2"}


def test_material_scoring_drops_electrolyte_recipe_and_voltage_units():
    answer = (
        "Coating formed on Mg alloy in alkaline electrolyte (NaOH, KF) "
        "with graphene additive; coatings consist of MgO only at 200 V."
    )

    assert utils.material_components(answer) == {"MgO", "graphene"}


def test_dopant_amount_does_not_double_count_an_element_in_the_formula():
    text = "AlSiN coating with different Si doping contents (1 wt.% and 2 wt.% Si)"

    assert utils.material_components(text) == {"AlSiN"}
    assert utils.material_components(text.replace("AlSiN", "AlN")) == {"AlN", "Si"}


def test_material_scoring_keeps_formula_groups_and_decimals():
    status, overlap, actual, expected = utils.score_material(
        "Hf₀.₅Zr₀.₅O₂ and Ca(OH)2", "Hf0.5Zr0.5O2/Ca(OH)2"
    )

    assert (status, overlap) == ("exact", 1.0)
    assert actual == expected == {"Hf0.5Zr0.5O2", "Ca(OH)2"}


def test_material_scoring_detects_real_omissions():
    answer = (
        "SiC particles reinforced a coating on AZ31 Mg alloy; "
        "fabricated in a phosphate electrolyte (4 g/L Na3PO4)."
    )

    status, overlap, actual, expected = utils.score_material(answer, "MgO-Mg3(PO4)2-SiC")

    assert status == "partial"
    assert overlap == pytest.approx(1 / 3)
    assert expected - actual == {"MgO", "Mg3(PO4)2"}
    assert not actual - expected


@pytest.mark.parametrize(
    ("answer", "reference"),
    [
        ("MgO-MgAl2O4", "氧化物陶瓷"),
        ("Oxide coatings, e.g. MgO", "MgO"),
        ("Ti/TiO2 duplex coating", "TiO2"),
    ],
)
def test_material_scoring_defers_ambiguous_results(answer, reference):
    assert utils.score_material(answer, reference)[:2] == ("review", None)


@pytest.mark.parametrize(
    ("description", "category"),
    [
        ("HVOF thermal spray", "超音速火焰喷涂(HVOF/HVAF)"),
        ("微弧氧化后磁控溅射", "复合工艺"),
        ("未说明", "未说明"),
    ],
)
def test_preparation_method_category(description, category):
    assert utils.classify_method(description)[0] == category


@pytest.mark.parametrize(
    ("excerpt", "status", "verified"),
    [
        ("The coating was deposited by magnetron sputtering", "pass", 1),
        ("Samples were cured in a sealed vessel overnight", "fail", 0),
        ("薄膜样品采用磁控溅射工艺完成沉积并进行表面分析", "language_mismatch", 0),
    ],
)
def test_excerpt_status(excerpt, status, verified):
    text = utils.norm_search(
        "The coating was deposited by magnetron sputtering at room temperature."
    )

    result = utils.check_excerpt(text, excerpt)

    assert result[:3] == (status, 1, verified)
    assert bool(result[3]) == (status != "pass")


def test_excerpt_ignores_super_and_subscript_tags():
    text = "The H<sub>2</sub>O sample was tested at 4 mA/cm<SUP>2</SUP>."
    quote = "The H2O sample was tested at 4 mA/cm2."

    assert utils.check_excerpt(text, quote) == ("pass", 1, 1, "")


def test_excerpt_rejoins_a_word_split_across_a_page_header():
    text = (
        "The probe acted as an an-\r\n\r\n3 of 18\r\n\r\n"
        "_Sample Journal_ **2026**, _10_, 200\r\n\r\n"
        "ode during the test."
    )
    quote = "The probe acted as an anode during the test."

    assert utils.check_excerpt(text, quote) == ("pass", 1, 1, "")
    assert utils.norm_search("sample\n3 of 18\n42\nvalue") == "sample42value"


def test_excerpt_matches_fragments_with_a_caption_after_the_first_word():
    tail = (
        "the chosen conditions the cooled specimen was weighed before and after cleaning "
        "to measure the amount of loose residue remaining on its surface."
    )
    text = "Under\n\n**Fig. 2.** Overview of the test fixture.\n\n" + tail

    assert utils.check_excerpt(text, "Under " + tail) == ("pass_fragmented", 1, 1, "")


@pytest.mark.parametrize("case", ["rewritten", "absent", "out_of_order", "too_far"])
def test_excerpt_rejects_missing_reordered_or_distant_fragments(case):
    first = "The coated steel coupon rested inside the chamber"
    last = "while dry nitrogen flowed over the heated surface."
    text = {
        "rewritten": first + " as technicians adjusted the pressure valve near noon.",
        "absent": "The operator rinsed the glass vial with cold water before weighing it.",
        "out_of_order": last + " Fig. 1. " + first,
        "too_far": first + " " * 801 + "Fig. 1. Sample holder.\n" + last,
    }[case]

    status, n_segments, n_verified, first_unverified = utils.check_excerpt(text, first + " " + last)

    assert (status, n_segments, n_verified) == ("fail", 1, 0)
    assert first_unverified


def test_excerpt_checker_distinguishes_locations_and_checks_only_the_quote(tmp_path):
    script = Path(__file__).resolve().parents[1] / "evaluation" / "extraction" / "check_excerpts.py"
    location_only = 'Section 2.1 "Preparation of the MAO layer" (Experimental materials), text excerpt'
    quote = "The oxide layer remained intact."
    location = "Section 2.1 xxx"
    table = tmp_path / "extraction.csv"
    pd.DataFrame(
        {
            "Filename": ["location.pdf", "not_found.pdf", "quote.pdf"],
            "Source Section Table or Text Excerpt": [location_only, "NOT_FOUND", f"{quote} || {location}"],
        }
    ).to_csv(table, index=False)
    (tmp_path / "quote.txt").write_text(f"After immersion, the sample was inspected. {quote}", encoding="utf-8")

    subprocess.run(
        [sys.executable, str(script), str(table), "--pdf-dir", str(tmp_path)],
        cwd=tmp_path, check=True, capture_output=True, text=True,
    )

    checked = pd.read_csv(tmp_path / "excerpt_check.csv", keep_default_na=False)
    assert checked["status"].tolist() == ["location_only", "not_found", "pass"]
    assert checked["location"].tolist() == [location_only, "", location]
    assert checked["n_segments"].tolist() == checked["n_verified"].tolist() == [0, 0, 1]
    assert checked["matched_pages"].tolist() == ["", "", ""]


@pytest.mark.parametrize(
    ("page_texts", "quote", "status", "expected_pages"),
    [
        (["Unrelated page.", "The thermal spray formed a uniform ceramic layer."],
         "The thermal spray formed a uniform ceramic layer.", "pass", "2"),
        (["The sample was measured", "after the immersion test."],
         "The sample was measured after the immersion test.", "pass", "1,2"),
        (["The specimen surface was charac-", "2 of 2\n_Coatings_ **2021**, _11_, 459\nterized using microscopy."],
         "The specimen surface was characterized using microscopy.", "pass", "1,2"),
        (["The surface was coated with alumina.", "Intervening text.", "The immersion time was six hours."],
         "The surface was coated with alumina.; The immersion time was six hours.", "pass", "1,3"),
        (["Unrelated page.", "The ceramic coating remained intact after the test."],
         "The ceramic coating remained intact after the tests.", "pass", "2"),
        (["The ceramic coating."], "A sentence about an unrelated process.", "fail", ""),
        (["The ceramic coating."], "The ceramic coating.; An unrelated process was used.", "partial", "1"),
        (["The ceramic coating."], "这是一句只出现在译文里的完全不同的话", "language_mismatch", ""),
        (["The ceramic coating."], "", "no_excerpt", ""),
        (["The ceramic coating."], "short", "too_short", ""),
    ],
)
def test_excerpt_page_locations_keep_existing_statuses(page_texts, quote, status, expected_pages):
    text = "\n".join(page_texts)
    pages = list(enumerate(page_texts, 1))
    legacy = utils.check_excerpt(text, quote)
    assert legacy[0] == status
    assert utils.check_excerpt_with_pages(text, quote, pages) == (*legacy, expected_pages)
    assert utils.check_excerpt_with_pages(text, quote) == (*legacy, "")


def test_excerpt_keeps_whole_text_unicode_normalization_at_page_boundary():
    pages = [(1, "The article used the symbol A"), (2, "\u030a to measure the film.")]
    text = "".join(page for _, page in pages)
    quote = "The article used the symbol Å to measure the film."
    assert utils.check_excerpt(text, quote, near=1) == ("pass", 1, 1, "")
    assert utils.check_excerpt_with_pages(text, quote, pages, near=1) == ("pass", 1, 1, "", "")


def test_partial_excerpt_maps_only_the_pages_of_matching_segments():
    first = "The surface was coated with alumina."
    last = "The immersion time was six hours."
    absent = "The specimen was dried in a vacuum chamber."
    pages = [(2, first), (3, "Figure 1 shows the apparatus."), (4, last)]
    text = "\n".join(content for _, content in pages)
    result = utils.check_excerpt_with_pages(text, f"{last} ... {absent} ... {first}", pages, near=1)
    assert result[:3] == ("partial", 3, 2)
    assert result[4] == "2,4"


@pytest.mark.parametrize("across_pages", [False, True])
def test_fragmented_excerpt_maps_matched_fragments_around_caption(across_pages):
    first = "The coated samples were cut into small strips and carefully cleaned"
    last = "then they were exposed to sodium chloride solution for twelve hours"
    caption = "Figure 3 shows the apparatus."
    if across_pages:
        texts = [first, caption, last]
        expected = "1,3"
    else:
        texts = ["Unrelated page.", "\n".join((first, caption, last))]
        expected = "2"
    result = utils.check_excerpt_with_pages("\n".join(texts), f"{first} {last}", list(enumerate(texts, 1)))
    assert result == ("pass_fragmented", 1, 1, "", expected)


def test_excerpt_checker_cli_maps_pages_from_synthetic_pdf(tmp_path):
    pymupdf = pytest.importorskip("pymupdf")
    script = Path(__file__).resolve().parents[1] / "evaluation" / "extraction" / "check_excerpts.py"
    path = tmp_path / "synthetic.pdf"
    texts = [
        "The coating was fabricated by thermal spraying.\nThe sample was measured",
        "after the immersion test.\nThe surface was charac-",
        "terized using optical microscopy.\nThe immersion time was six hours.",
    ]
    with pymupdf.open() as pdf:
        for text in texts:
            pdf.new_page().insert_text((72, 72), text)
        pdf.save(path)

    table = tmp_path / "extraction.csv"
    pd.DataFrame({
        "Filename": [path.name] * 5 + ["missing.pdf"],
        "Source Section Table or Text Excerpt": [
            "The immersion time was six hours.",
            "The sample was measured after the immersion test.",
            "The surface was characterized using optical microscopy.",
            "The coating was fabricated by thermal spraying.; The immersion time was six hours.",
            "The film was examined in a vacuum chamber.",
            "The immersion time was six hours.",
        ],
    }).to_csv(table, index=False)
    result = subprocess.run(
        [sys.executable, str(script), str(table), "--pdf-dir", str(tmp_path)],
        cwd=tmp_path, check=True, capture_output=True, text=True,
    )
    checked = pd.read_csv(tmp_path / "excerpt_check.csv", keep_default_na=False)
    assert checked.columns.tolist() == [
        "filename", "status", "n_segments", "n_verified", "first_unverified_segment", "location", "matched_pages",
    ]
    assert checked["status"].tolist() == ["pass"] * 4 + ["fail", "pdf_missing"]
    assert checked["matched_pages"].tolist() == ["3", "1,2", "2,3", "1,3", "", ""]
    assert "verified excerpts with matched pages: 4/4" in result.stdout


@pytest.mark.parametrize(
    ("use_new_column", "old_excerpt", "new_excerpt", "expected_status"),
    [
        (True, "NOT_FOUND", "The coating remained intact.", "pass"),
        (True, "The coating remained intact.", "NOT_FOUND", "not_found"),
        (False, "The coating remained intact.", "NOT_FOUND", "pass"),
    ],
    ids=["select-new-column", "not-found-in-new-column", "default-to-old-column"],
)
def test_excerpt_checker_selects_the_requested_column(
    tmp_path, use_new_column, old_excerpt, new_excerpt, expected_status,
):
    script = Path(__file__).resolve().parents[1] / "evaluation" / "extraction" / "check_excerpts.py"
    new_column = "source_verbatim_quote_copied_exactly_in_original_language_or_NOT_FOUND"
    table = tmp_path / "extraction.csv"
    pd.DataFrame({
        "Filename": ["synthetic.pdf"],
        "Source Section Table or Text Excerpt": [old_excerpt],
        new_column: [new_excerpt],
        "source_section_number_and_title": ["Section 2.1 Test procedure"],
    }).to_csv(table, index=False)
    (tmp_path / "synthetic.txt").write_text("The coating remained intact.", encoding="utf-8")

    command = [sys.executable, str(script), str(table), "--pdf-dir", str(tmp_path)]
    if use_new_column:
        command.extend(["--excerpt-column", new_column])
    subprocess.run(command, cwd=tmp_path, check=True, capture_output=True, text=True)

    checked = pd.read_csv(tmp_path / "excerpt_check.csv")
    assert checked["status"].tolist() == [expected_status]


@pytest.mark.parametrize(
    ("reference", "expected_score"),
    [("氧化铝", "exact"), ("氧化物陶瓷", "review")],
)
def test_extraction_sample_and_evaluation_use_human_answers(tmp_path, reference, expected_score):
    scripts = Path(__file__).resolve().parents[1] / "evaluation" / "extraction"
    results = tmp_path / "extraction.csv"
    pd.DataFrame(
        [
            {
                "Filename": "synthetic.pdf",
                "Coating Material": "Al₂O₃",
                "Preparation Method": "HVOF spraying",
                "Source Section Table or Text Excerpt": "A synthetic excerpt for this test",
            }
        ]
    ).to_csv(results, index=False)

    subprocess.run(
        [sys.executable, "-X", "utf8", str(scripts / "make_extraction_sheet.py"),
         str(results), "--n", "1"],
        cwd=tmp_path, check=True, capture_output=True, text=True,
    )
    labels_path = tmp_path / "extraction_label_sheet.xlsx"
    labels = pd.read_excel(labels_path, sheet_name="标注表", dtype=object)
    assert labels.loc[0, "文件名"] == "synthetic.pdf"
    assert labels["人工_涂层材料"].isna().all()
    assert labels["人工_制备方法类别"].isna().all()
    labels.loc[0, ["该论文应纳入吗", "人工_涂层材料", "人工_制备方法类别"]] = [
        "是", reference, "超音速火焰喷涂(HVOF/HVAF)"
    ]
    labels.to_excel(labels_path, sheet_name="标注表", index=False)

    checks = tmp_path / "excerpt_check.csv"
    data = {"status": ["pass", "pass_fragmented", "fail"]}
    if expected_score == "exact":
        data["matched_pages"] = ["3,4", "", ""]
    pd.DataFrame(data).to_csv(checks, index=False)

    subprocess.run(
        [sys.executable, "-X", "utf8", str(scripts / "evaluate_extraction.py"),
         str(labels_path), str(tmp_path / "extraction_key.csv"), "--excerpt-check", str(checks)],
        cwd=tmp_path, check=True, capture_output=True, text=True,
    )

    material = pd.read_csv(tmp_path / "material_comparison.csv", keep_default_na=False).iloc[0]
    assert material["score"] == expected_score
    report = (tmp_path / "report_extraction.md").read_text(encoding="utf-8")
    assert ("已定位到具体页码：1/2 篇" in report) == (expected_score == "exact")
    if expected_score == "review":
        assert "自动评分 0 篇，待复核 1 篇" in report
        assert material["review_reason"] and not material["extra"]
    else:
        assert material["matched"] == "Al2O3"
        assert not material["missing"] and not material["extra"]
    assert pd.read_csv(tmp_path / "method_comparison.csv").loc[0, "correct"] == 1
