"""Field-specific drawings: circuit diagrams (schemdraw) and molecules (RDKit).

Both libraries are optional. If one is missing or the input cannot be drawn, the figure raises
`SpecialistUnavailable` and the lesson falls back to its plain diagram.
"""

from __future__ import annotations

import threading
from pathlib import Path

from app.visuals.scene import Scene
from app.visuals.theme import WIDTH

MARGIN = 36
_LOCK = threading.Lock()  # schemdraw and matplotlib keep global drawing state


class SpecialistUnavailable(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Circuits: components in one series loop, as in school and first-year circuits
# ---------------------------------------------------------------------------

_COMPONENTS = {
    "resistor": "Resistor", "resistance": "Resistor", "battery": "Battery", "cell": "BatteryCell",
    "source": "SourceV", "dc source": "SourceV", "voltage source": "SourceV", "ac source": "SourceSin",
    "ac": "SourceSin", "current source": "SourceI", "capacitor": "Capacitor", "inductor": "Inductor",
    "coil": "Inductor", "lamp": "Lamp", "bulb": "Lamp", "switch": "Switch", "diode": "Diode",
    "led": "LED", "ammeter": "MeterA", "voltmeter": "MeterV", "fuse": "Fuse", "wire": "Line",
    "motor": "Motor", "speaker": "Speaker",
}


def _component(name: str):
    import schemdraw.elements as elm

    key = name.strip().lower()
    for word, attribute in _COMPONENTS.items():
        if key == word or key.startswith(word):
            return getattr(elm, attribute, elm.Resistor)
    return elm.Resistor


def circuit(spec: dict, work: Path) -> Scene:
    try:
        import schemdraw
        import schemdraw.elements as elm
    except ImportError as exc:
        raise SpecialistUnavailable("schemdraw is not installed") from exc
    parts = [item for item in spec["items"] if item["label"]][:8]
    if not parts:
        raise SpecialistUnavailable("no components")
    top = parts[: (len(parts) + 1) // 2]
    bottom = parts[(len(parts) + 1) // 2 :]
    svg_path, png_path = work / "circuit.svg", work / "circuit.png"

    def build():
        drawing = schemdraw.Drawing(show=False)
        drawing.config(unit=3, fontsize=14, color="#1F2A37", lw=1.6)
        for part in top:
            drawing += _component(part["label"])().right().label(part["detail"] or part["label"])
        drawing += (elm.Line().down() if not bottom else _component(bottom[0]["label"])().down().label(
            bottom[0]["detail"] or bottom[0]["label"], loc="bottom"))
        for part in bottom[1:]:
            drawing += _component(part["label"])().left().label(part["detail"] or part["label"], loc="bottom")
        drawing += elm.Line().endpoints(drawing.here, (0, drawing.here[1]))
        drawing += elm.Line().endpoints(drawing.here, (0, 0))
        return drawing

    with _LOCK:
        try:
            schemdraw.use("svg")
            build().save(str(svg_path))
            schemdraw.use("matplotlib")
            build().save(str(png_path), dpi=220)
        except Exception as exc:
            raise SpecialistUnavailable(f"circuit could not be drawn: {exc}") from exc
        finally:
            schemdraw.use("svg")
    return _framed(spec, png_path, svg_path)


# ---------------------------------------------------------------------------
# Molecules: structure from a SMILES string
# ---------------------------------------------------------------------------


def molecule(spec: dict, work: Path) -> Scene:
    try:
        from rdkit import Chem
        from rdkit.Chem.Draw import rdMolDraw2D
    except ImportError as exc:
        raise SpecialistUnavailable("RDKit is not installed") from exc
    mol = Chem.MolFromSmiles(spec["smiles"].strip()) if spec["smiles"].strip() else None
    if mol is None:
        raise SpecialistUnavailable("not a valid SMILES string")
    from rdkit.Chem import rdDepictor

    rdDepictor.Compute2DCoords(mol)
    svg_path, png_path = work / "molecule.svg", work / "molecule.png"
    width, height = 720, 460
    drawer = rdMolDraw2D.MolDraw2DSVG(width, height)
    _style(drawer)
    drawer.DrawMolecule(mol)
    drawer.FinishDrawing()
    svg_path.write_text(drawer.GetDrawingText(), encoding="utf-8")
    try:
        raster = rdMolDraw2D.MolDraw2DCairo(width * 2, height * 2)
        _style(raster)
        raster.DrawMolecule(mol)
        raster.FinishDrawing()
        png_path.write_bytes(raster.GetDrawingText())
    except Exception as exc:
        raise SpecialistUnavailable(f"molecule picture could not be drawn: {exc}") from exc
    return _framed(spec, png_path, svg_path)


def _style(drawer) -> None:
    options = drawer.drawOptions()
    options.bondLineWidth = 2
    options.addStereoAnnotation = True
    options.clearBackground = True
    try:
        options.setBackgroundColour((1, 1, 1, 1))
    except AttributeError:
        pass


def _framed(spec: dict, png: Path, svg: Path) -> Scene:
    from PIL import Image

    with Image.open(png) as picture:
        ratio = picture.width / picture.height
    w = min(WIDTH - 2 * MARGIN, 760)
    h = min(w / ratio, 560)
    w = h * ratio
    scene = Scene(WIDTH, h + 2 * MARGIN, alt=spec["alt_text"])
    scene.image((WIDTH - w) / 2, MARGIN, w, h, png, svg_path=svg)
    return scene


SPECIALIST = {"circuit": circuit, "molecule": molecule}
