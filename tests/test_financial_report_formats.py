"""Regression tests for financial report export formats."""

import xml.etree.ElementTree as ET
import zipfile
from io import BytesIO

from core.web.services.financial_report.formats import W, render_docx


def test_docx_ordered_lists_increment_and_restart_after_other_blocks():
    text = "\n".join([
        "1. first", "1. **second**", "9) third", "", "4. restarted",
        "- bullet", "1. after bullet", "paragraph", "1. after paragraph",
        "```", "1. code", "```", "1. after code",
        "| column |", "| --- |", "| value |", "1. after table",
    ])
    with zipfile.ZipFile(BytesIO(render_docx(text, completed_at=""))) as package:
        root = ET.fromstring(package.read("word/document.xml"))
    ns = {"w": W}
    paragraphs = ["".join(node.itertext()) for node in root.findall("./w:body/w:p", ns)]
    assert paragraphs == [
        "1. first", "2. second", "3. third", "1. restarted", "• bullet",
        "1. after bullet", "paragraph", "1. after paragraph", "1. code",
        "1. after code", "1. after table",
    ]
