"""Formulas typed with Unicode characters or plain words are drawn correctly."""

import warnings

from app.visuals.equations import clean_latex, render_latex


def test_unicode_subscripts_and_symbols_become_latex():
    assert clean_latex("MSE = (1/n)Σ(yᵢ − ŷ)²") == [r"\mathrm{MSE} = (1/n)\Sigma (y_{i} - \hat{y})^{2}"]
    assert clean_latex("area = πr²") == [r"\mathrm{area} = \pi r^{2}"]
    assert clean_latex("√(x+1) ≥ 0") == [r"\sqrt{x+1} \geq  0"]
    assert clean_latex("xᵢⱼ") == ["x_{ij}"]
    assert clean_latex("ŷ = x̄") == [r"\hat{y} = \bar{x}"]


def test_words_keep_their_spaces_and_commands_are_untouched():
    assert clean_latex("accuracy = correct predictions / total predictions") == [
        r"\mathrm{accuracy} = \mathrm{correct\ predictions} / \mathrm{total\ predictions}"]
    assert clean_latex(r"\text{accuracy} = \frac{\text{correct predictions}}{n}") == [
        r"\mathrm{accuracy} = \frac{\mathrm{correct\ predictions}}{n}"]
    assert clean_latex(r"\hat{y} = \sigma(w^T x + b)") == [r"\hat{y} = \sigma(w^T x + b)"]
    assert clean_latex(r"\frac{d}{dx}\sin x = \cos x") == [r"\frac{d}{dx}\sin x = \cos x"]
    assert clean_latex("sin θ + F = ma") == [r"\sin  \theta  + F = ma"]


def test_no_missing_glyphs_when_drawn(tmp_path):
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        import logging
        records = []
        handler = logging.Handler()
        handler.emit = records.append
        logging.getLogger("matplotlib").addHandler(handler)
        try:
            picture = render_latex("MSE = (1/n)Σ(yᵢ − ŷᵢ)²", tmp_path / "f.png", size=40, display=True)
        finally:
            logging.getLogger("matplotlib").removeHandler(handler)
    assert not picture.plain
    messages = [str(w.message) for w in caught] + [r.getMessage() for r in records]
    assert not [m for m in messages if "glyph" in m], messages
