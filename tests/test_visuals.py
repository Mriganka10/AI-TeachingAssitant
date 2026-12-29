"""Lesson figures: every kind draws to SVG and PNG, safely, in any script, and reaches the guide."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from app.agents.contracts import validate_output
from app.agents.llm import LLMService
from app.artifacts.generator import create_artifacts, figure_manifest
from app.core import languages
from app.core.subjects import detect_subject, guidance
from app.visuals import clean_figure, figure_from_diagram, images, render_figure
from app.visuals.charts import compile_expression
from app.visuals.equations import clean_latex, latex_to_omml, render_latex


def spec(**fields) -> dict:
    empty = {
        "kind": "", "title": "", "caption": "", "alt_text": "", "items": [], "links": [],
        "columns": [], "rows": [], "categories": [], "series": [], "x_label": "", "y_label": "",
        "expression": "", "x_min": 0, "x_max": 0, "equations": [], "image_query": "", "parts": [],
        "smiles": "",
    }
    return {**empty, **fields}


def item(label, detail="", parent="", group=""):
    return {"label": label, "detail": detail, "parent": parent, "group": group}


SAMPLES = {
    "process": spec(kind="process", items=[item("Collect", "Gather data"), item("Clean", "Fix errors"), item("Model", "Fit it")]),
    "cycle": spec(kind="cycle", title="Water cycle", items=[item("Evaporation"), item("Condensation"), item("Rain")]),
    "hierarchy": spec(kind="hierarchy", items=[item("Courts"), item("Supreme Court", parent="Courts"),
                                               item("High Courts", parent="Supreme Court")]),
    "concept_map": spec(kind="concept_map", items=[item("Inflation"), item("Demand-pull", parent="Inflation"),
                                                   item("Cost-push", parent="Inflation")],
                        links=[{"source": "Demand-pull", "target": "Inflation", "label": "causes"}]),
    "comparison": spec(kind="comparison", columns=["Aspect", "Mitosis", "Meiosis"],
                       rows=[["Divisions", "One", "Two"], ["Cells", "Two", "Four"]]),
    "table": spec(kind="table", columns=["Date", "Particulars", "Debit"], rows=[["1 Apr", "Cash A/c Dr.", "50,000"],
                                                                              ["", "   To Capital A/c", ""]]),
    "timeline": spec(kind="timeline", items=[item("Revolt", group="1857"), item("Independence", group="1947")]),
    "venn": spec(kind="venn", columns=["Fiscal", "Monetary"], items=[item("Taxes", group="Fiscal"),
                                                                     item("Inflation control", group="Fiscal, Monetary")]),
    "bar_chart": spec(kind="bar_chart", categories=["2023", "2024"], series=[{"name": "Sales", "values": [10, 14]}]),
    "line_chart": spec(kind="line_chart", categories=["Jan", "Feb", "Mar"], series=[{"name": "Rain", "values": [5, 9, 30]}]),
    "pie_chart": spec(kind="pie_chart", categories=["A", "B"], series=[{"name": "Share", "values": [40, 60]}]),
    "function_plot": spec(kind="function_plot", expression="x^2 - 4x + 3; 2x - 5", x_min=-1, x_max=5),
    "equation_steps": spec(kind="equation_steps", equations=[{"latex": r"ax^2+bx+c=0", "note": "Standard form"},
                                                             {"latex": r"x=\frac{-b\pm\sqrt{b^2-4ac}}{2a}", "note": "Formula"}]),
}


@pytest.mark.parametrize("kind", sorted(SAMPLES))
def test_every_kind_draws_svg_and_png(kind: str, tmp_path: Path) -> None:
    cleaned = clean_figure(SAMPLES[kind])
    assert cleaned and cleaned["kind"] == kind
    figure = render_figure(cleaned, tmp_path, kind)
    svg = Path(figure.svg).read_text(encoding="utf-8")
    assert svg.startswith("<svg") or "<svg" in svg[:200]
    with Image.open(figure.png) as image:
        assert image.size == (figure.width, figure.height)
        assert image.width >= 1000
    # Only the two output files stay behind; working files are removed.
    assert sorted(p.suffix for p in tmp_path.iterdir()) == [".png", ".svg"]


def test_specialist_kinds_draw_when_libraries_are_installed(tmp_path: Path) -> None:
    pytest.importorskip("schemdraw")
    circuit = clean_figure(spec(kind="circuit", items=[item("battery", "9 V"), item("resistor", "R1 = 100 Ω"), item("lamp")]))
    assert Path(render_figure(circuit, tmp_path, "circuit").png).exists()
    pytest.importorskip("rdkit")
    molecule = clean_figure(spec(kind="molecule", title="Aspirin", smiles="CC(=O)OC1=CC=CC=C1C(=O)O"))
    assert Path(render_figure(molecule, tmp_path, "molecule").png).exists()


def test_bengali_labels_stay_text_in_svg(tmp_path: Path) -> None:
    with languages.using_language("Bengali", "হৃৎপিণ্ড"):
        figure = render_figure(clean_figure(spec(kind="process", items=[item("রক্ত ফেরে"), item("ডান নিলয়")])),
                               tmp_path, "bn")
    svg = Path(figure.svg).read_text(encoding="utf-8")
    assert "রক্ত ফেরে" in svg  # the browser shapes the script; nothing is turned into paths
    assert Path(figure.png).stat().st_size > 1000


def test_clean_figure_rejects_unusable_specs_and_falls_back_to_the_diagram() -> None:
    assert clean_figure(None) is None
    assert clean_figure(spec(kind="process", items=[item("Only one")])) is None
    assert clean_figure(spec(kind="unknown")) is None
    assert clean_figure(spec(kind="molecule", smiles="")) is None
    fallback = figure_from_diagram({"type": "cycle", "title": "Loop", "nodes": [
        {"label": "A", "detail": ""}, {"label": "B", "detail": ""}, {"label": "C", "detail": ""}]})
    assert fallback and fallback["kind"] == "cycle"


@pytest.mark.parametrize("expression", [
    "__import__('os').system('echo hi')", "x.__class__", "open('f')", "[x for x in range(9)]",
    "x if x else 1",
])
def test_function_plot_expressions_cannot_run_code(expression: str) -> None:
    with pytest.raises(ValueError):
        compile_expression(expression)


def test_function_plot_expressions_evaluate_ordinary_maths() -> None:
    assert compile_expression("2x^2 - 3x + 1")(2) == pytest.approx(3)
    assert compile_expression("log10(100)")(0) == pytest.approx(2)
    assert compile_expression("e^(-x^2)")(0) == pytest.approx(1)
    # Huge powers are refused at evaluation (no point is drawn) instead of hanging the worker.
    assert compile_expression("2^99999")(1) is None


def test_equations_render_and_convert_to_word_maths(tmp_path: Path) -> None:
    assert clean_latex(r"\dfrac{a}{b} \\ c") == [r"\frac{a}{b}", "c"]
    image = render_latex(r"x=\frac{-b\pm\sqrt{b^2-4ac}}{2a}", tmp_path / "eq.png")
    assert Path(image.png).exists() and image.width > 0
    omml = latex_to_omml(r"\frac{a}{b}")
    assert "m:f" in omml


def test_commons_search_keeps_only_open_licences(monkeypatch) -> None:
    def page(index, licence, mime="image/jpeg"):
        return {"index": index, "title": f"File:Heart {index}.jpg", "imageinfo": [{
            "thumburl": f"https://upload.example/{index}.jpg", "descriptionurl": f"https://commons.example/{index}",
            "mime": mime, "width": 1200, "height": 900,
            "extmetadata": {"LicenseShortName": {"value": licence}, "Artist": {"value": "<a>Jane Doe</a>"}},
        }]}

    data = {"query": {"pages": {str(i): p for i, p in enumerate([
        page(1, "CC BY-NC 4.0"), page(2, "CC BY-SA 4.0"), page(3, "Public domain"),
        page(4, "CC BY-ND 2.0"), page(5, "GFDL"), page(6, "CC0", mime="image/svg+xml"),
    ])}}}
    monkeypatch.setattr(images, "_get_json", lambda url: data)
    found = images.search_commons("human heart")
    # open licences only; SVG diagrams are kept (Commons sends them as PNG thumbnails)
    assert [f["title"] for f in found] == ["Heart 2.jpg", "Heart 3.jpg", "Heart 6.jpg"]
    assert found[0]["credit"] == "Image: Jane Doe, CC BY-SA 4.0, via Wikimedia Commons"


def test_labelled_photo_uses_a_found_picture_and_credits_it(monkeypatch, tmp_path: Path) -> None:
    picture = Image.new("RGB", (900, 700), "#d88")
    buffer = io.BytesIO()
    picture.save(buffer, format="JPEG")
    monkeypatch.setattr(images, "search_commons", lambda query, limit=8: [{
        "title": "Heart.jpg", "url": "https://upload.example/heart.jpg", "page": "https://commons.example/heart",
        "credit": "Image: Jane Doe, CC BY 4.0, via Wikimedia Commons"}])
    monkeypatch.setattr(images, "_get_bytes", lambda url, limit=0: buffer.getvalue())
    figure = render_figure(clean_figure(spec(kind="labelled_photo", image_query="human heart", title="Heart",
                                             parts=[{"name": "Aorta", "description": "Main artery"},
                                                    {"name": "Left ventricle", "description": "Pumps blood"}])),
                           tmp_path, "photo", topic="Heart")
    assert figure.credit.startswith("Image: Jane Doe")
    assert figure.source_url == "https://commons.example/heart"


def test_subject_profiles_follow_the_field() -> None:
    assert detect_subject("Law of Contract", "LLB").key == "law"
    assert detect_subject("French Revolution").key == "history"
    assert detect_subject("Cardiac cycle", "MBBS").key == "medicine"
    assert detect_subject("Quadratic equations").key == "mathematics"
    assert detect_subject("something unusual").key == "general"
    assert guidance(detect_subject("Journal entries", "B.Com"))


def test_mock_lesson_figures_reach_the_guide(tmp_path: Path) -> None:
    request = {"topic": "Statistics basics", "duration_minutes": 60}
    result = LLMService._mock(request)
    assert validate_output("teaching", result, request) == []
    paths = create_artifacts(result, agent_type="teaching", output_dir=tmp_path)
    figures = [p for p in paths if p.suffix == ".png"]
    assert len(figures) == len(result["lecture_sections"])
    manifest = figure_manifest(tmp_path)
    assert [entry["number"] for entry in manifest] == [1, 2, 3]
    docx = next(p for p in paths if p.suffix == ".docx")
    with zipfile.ZipFile(docx) as archive:
        media = [name for name in archive.namelist() if name.startswith("word/media/")]
        body = archive.read("word/document.xml").decode("utf-8")
    assert len(media) >= 3 and "Figure 1" in body
    pdf = next(p for p in paths if p.suffix == ".pdf")
    assert b"/Subtype /Image" in pdf.read_bytes()
    # The lesson JSON stays as written by the model (no file paths in it).
    saved = json.loads(next(p for p in paths if p.suffix == ".json").read_text(encoding="utf-8"))
    assert "_figure" not in json.dumps(saved)


def test_figure_failures_never_stop_the_documents(monkeypatch, tmp_path: Path) -> None:
    from app import visuals

    def broken(result, out_dir):
        raise RuntimeError("drawing failed")

    monkeypatch.setattr(visuals, "render_lesson_figures", broken)
    result = LLMService._mock({"topic": "Statistics basics", "duration_minutes": 60})
    paths = create_artifacts(result, agent_type="teaching", output_dir=tmp_path)
    assert {p.suffix for p in paths} == {".json", ".docx", ".pdf", ".pptx"}


def test_lesson_preview_lists_figures_but_downloads_do_not(monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from app.main import app
    from tests.test_api import login

    with TestClient(app) as client:
        login(client)
        response = client.post("/api/agents/teaching", json={"topic": "Figure preview", "use_web_search": False})
        job = client.get(f"/api/jobs/{response.json()['job_id']}").json()
        assert job["status"] == "completed"
        assert {a["type"] for a in job["artifacts"]} == {"json", "docx", "pdf", "pptx"}
        figures = job["result"]["figures"]
        assert len(figures) == 3 and all(f["artifact_id"] for f in figures)
        image = client.get(f"/api/artifacts/{figures[0]['artifact_id']}?inline=true")
        assert image.status_code == 200 and image.headers["content-type"] == "image/png"
