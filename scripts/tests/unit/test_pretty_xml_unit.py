"""``pretty_xml`` writes exactly what the minidom round trip it replaced wrote, special characters included."""
import ast
import re
from pathlib import Path
from xml.dom import minidom
from xml.etree import ElementTree as ET

import pytest

SRC = Path(__file__).parents[3] / "io" / "writer" / "helpers.py"


def _pretty_xml():
    """The function without its package (``helpers`` imports bpy)."""
    names = {"_NEEDS_REPARSE", "pretty_xml"}
    body = [n for n in ast.parse(SRC.read_text(encoding="utf-8")).body
            if getattr(n, "name", None) in names or
            (isinstance(n, ast.Assign) and n.targets[0].id in names)]
    ns = {"re": re, "minidom": minidom, "indent": ET.indent, "tostring": ET.tostring}
    exec(compile(ast.Module(body, []), str(SRC), "exec"), ns)
    return ns["pretty_xml"]


def _tree(text="a", attr="b", mixed=False):
    root = ET.Element("{urn:x}root", {"plain": attr, "{urn:y}q": "1"})
    child = ET.SubElement(root, "{urn:x}child")
    ET.SubElement(child, "{urn:y}empty")
    ET.SubElement(child, "{urn:y}blank").text = ""
    ET.SubElement(child, "leaf").text = text
    if mixed:
        child.text = "mixed"
    return root


@pytest.mark.parametrize("kw", [
    {}, {"text": "  "}, {"text": "a & <b> \"c\" />\n\tä€𝄞"}, {"attr": "x\"y<z> & />\nä"}, {"attr": "tab\there"},
    {"text": "carriage\rreturn"}, {"mixed": True}])
def test_same_text_as_minidom(kw):
    want = minidom.parseString(ET.tostring(_tree(**kw), encoding="utf-8", xml_declaration=True)).toprettyxml(indent="  ")
    assert _pretty_xml()(_tree(**kw)) == want


def test_a_character_xml_forbids_is_still_refused():
    with pytest.raises(Exception):
        _pretty_xml()(_tree(text="bad\x0bchar"))
