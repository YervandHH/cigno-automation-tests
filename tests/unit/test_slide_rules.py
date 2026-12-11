import pytest

from utils.deliverable_qa.slide_rules import invented_figures, pagination_issues, title_fidelity_issues

pytestmark = pytest.mark.unit


def _slides(*page_texts: str) -> list[dict]:
    return [{"pageTexts": [text] if text else []} for text in page_texts]


class TestPagination:
    def test_counting_up_by_one_passes(self):
        assert pagination_issues(_slides("Seite 01", "Seite 02", "Seite 03")) == []

    def test_unnumbered_slides_are_skipped_but_still_counted(self):
        # slide 2 has no number, so slide 3 must be numbered two more than slide 1
        assert pagination_issues(_slides("Page 1", "", "Page 3")) == []
        assert pagination_issues(_slides("Page 1", "", "Page 2")) == [
            "Page numbers jump from 1 on slide 1 to 2 on slide 3."
        ]

    def test_number_above_its_total(self):
        assert pagination_issues(_slides("2 / 3", "3 / 2")) == ["Slide 2 is numbered 3 of 2."]

    def test_jump(self):
        assert pagination_issues(_slides("Slide 1", "Slide 4")) == [
            "Page numbers jump from 1 on slide 1 to 4 on slide 2."
        ]


class TestInventedFigures:
    def test_figure_from_the_text_passes_even_when_rounded(self):
        assert invented_figures(["Margin up 12%", "12.3% growth"], "growth of 12.34% in margin") == []

    def test_figure_missing_from_the_text(self):
        assert invented_figures(["Revenue €45m"], "revenue grew strongly") == ["€45"]

    def test_thousands_separators_and_duplicates(self):
        assert invented_figures(["$1,500", "$1,500", "7%"], "a budget of 1500") == ["7%"]


class TestTitleFidelity:
    def test_shortened_section_title_passes(self):
        slide = {"header": {"text": "Market entry options for Switzerland"}}
        assert title_fidelity_issues(slide, "Market entry options", "Switzerland and Austria", "") == []

    def test_unrelated_title(self):
        slide = {"header": {"text": "Quarterly hiring roadmap overview"}}
        issues = title_fidelity_issues(slide, "Market entry options", "Switzerland", "")
        assert len(issues) == 1 and "doesn't match the section title" in issues[0]

    def test_figure_the_section_does_not_have(self):
        slide = {"header": {"text": "Market entry options: 3 routes"}}
        issues = title_fidelity_issues(slide, "Market entry options", "", "two routes")
        assert issues == ['Slide title "Market entry options: 3 routes" has figures the section doesn\'t: 3.']

    def test_no_header_box(self):
        assert title_fidelity_issues({}, "Anything", "", "") == []
