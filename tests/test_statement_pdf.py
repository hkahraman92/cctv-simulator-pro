"""EN 62676-4 statement PDF: readable text (no UTF-16 garbage), Turkish glyphs, wrapping."""
from __future__ import annotations

import re

import pytest

from cctv_simulator import exporters
from cctv_simulator.compliance import rule_based_compliance
from cctv_simulator.compliance_report import write_statement_pdf

pypdf = pytest.importorskip("pypdf")

_SPEC = """## ITEM 1 Sabit Bullet Kamera
- Kamera en az 4 MP çözünürlüklü olmalıdır.
- IR aydınlatma mesafesi en az 40 m olmalıdır.
- 30 m mesafede teşhis yapılabilmelidir.

## ITEM 2 Hız Kubbe PTZ Kamera
- Kamera en az 30x optik zoom sunmalıdır.
- Gece görüşü yeterli olmalıdır.
"""

_LIB = {
    "Model A": {"stock_code": "A-1", "resolution": "4 MP", "ir_range_m": 50, "camera_type": "Sabit"},
}


def _result():
    res = rule_based_compliance(_SPEC, _LIB)
    res["ambiguities"] = [{"term": "yeterli", "quote": "yeterli",
                           "clarification": "“Yeterli gece görüşü” için lux değeri nedir?"}]
    res["clarification_questions"] = [res["ambiguities"][0]["clarification"]]
    return res


def _text(path):
    return "\n".join(p.extract_text() for p in pypdf.PdfReader(str(path)).pages)


def test_statement_pdf_is_readable_turkish(tmp_path):
    res = _result()
    out = tmp_path / "s.pdf"
    write_statement_pdf(str(out), res, project_name="Çankaya Şantiyesi", bidder="Işık Ltd.")
    assert out.read_bytes().startswith(b"%PDF-")
    text = _text(out)
    assert "Uygunluk" in text
    assert "Çankaya Şantiyesi" in text and "Işık Ltd." in text
    assert "aydınlatma" in text and "İster" in text
    for prof in res["profiles"]:
        assert prof["name"] in text
    assert "Yeterli gece görüşü" in text
    assert "þÿ" not in text and "\xfe\xff" not in text
    assert "Hazırlayan" in text


def test_statement_pdf_fallback_is_not_garbled(tmp_path, monkeypatch):
    import builtins
    real = builtins.__import__

    def fake(name, *a, **k):
        if name == "reportlab" or name.startswith("reportlab."):
            raise ImportError("no reportlab")
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake)
    out = tmp_path / "f.pdf"
    write_statement_pdf(str(out), _result(), project_name="Çankaya")
    monkeypatch.undo()
    raw = out.read_bytes()
    assert raw.startswith(b"%PDF-") and b"FEFF" not in raw
    text = _text(out)
    assert "þÿ" not in text
    assert "aydinlatma" in text            # transliterated, not mojibake
    assert "UYGUNLUK" in text


def test_simple_pdf_wraps_and_escapes(tmp_path):
    out = tmp_path / "w.pdf"
    exporters.write_simple_pdf(str(out), "Başlık (1)", ["x" * 300, "a " + chr(92) + " (b) ışğ"])
    raw = out.read_bytes().decode("latin-1")
    for line in re.findall(r"\((.*)\) Tj", raw):
        assert len(line) <= exporters._PDF_LINE_CHARS + 12
    assert "Baslik" in raw and chr(92) + "(b" + chr(92) + ")" in raw


def test_pdf_text_string_translit():
    assert exporters.pdf_text_string("ıİşŞğĞ") == b"(iIsSgG)"
    assert exporters.pdf_text_string("€") == b"(\x80)"
    assert exporters.pdf_text_string("\u4e2d") == b"(?)"
