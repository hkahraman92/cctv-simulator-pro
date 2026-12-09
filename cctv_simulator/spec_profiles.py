"""Split a tender specification into per-camera profiles (Tk-free).

A real tender (a workbook with one sheet per item, or a PDF with one numbered
section per camera) describes several different cameras. Requirements of one
camera must never leak into another, so the text is cut at camera headings:

1. heading based: markdown ``## `` sheet lines, "ITEM 28" / "Kalem 3" / "Lot 2" /
   "Tip 1" lines, numbered section headings that name a camera type, and plain
   type headings ("Sabit kamera ...");
2. only when fewer than two camera headings exist, the older keyword split into a
   fixed and a moving (PTZ) profile.

Summary / comparison sections mix every camera, so they are kept out of every
profile (they may only be read for quantities). General / binding sections are
appended to every camera profile as common text.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

# Camera type ids a profile can carry. "fixed" / "moving" are the legacy values of the
# keyword split (and of older saved results); the others come from headings.
TYPES = ("thermal", "ptz", "fisheye", "dome", "bullet", "fixed", "moving")

_RE_THERMAL = re.compile(r"termal|thermal|lwir|mwir|radyometrik|radiometric")
_RE_FISHEYE = re.compile(r"fish\s*-?\s*eye|balık\s*gözü|panoramik|\b360\b")
_RE_PTZ = re.compile(r"\bptz\b|speed\s*dome|hız\s*kubbe|hareketli|pan\s*/?\s*tilt|pan\s+tilt")
_RE_DOME = re.compile(r"\bdome\b|kubbe")
_RE_BULLET = re.compile(r"\bbullet\b")
_RE_FIXED = re.compile(r"\bsabit\b|\bfixed\b")

_RE_SUMMARY = re.compile(r"özet|ozet|karşılaştırma|karsilastirma|summary|comparison|overview")
_RE_COMMON = re.compile(r"\bgenel\b|\bgeneral\b|bağlayıcı|baglayici|\bortak\b|\bcommon\b|binding")
_RE_ITEM = re.compile(r"^(?:item|kalem|lot|tip|type|profil|profile|grup|group)\s*[-:.]?\s*0*(\d+)\b", re.IGNORECASE)
_RE_NUMBERED = re.compile(r"^\d+(?:\.\d+)*\.?\s+\S")
_RE_TYPE_HEADING = re.compile(
    r"^(?:sabit|bullet|dome|ptz|speed\s*dome|hareketli|termal|thermal|fisheye|fish-eye|360|plaka|lpr|anpr|"
    r"iç ortam|dış ortam).{0,80}kamera", re.IGNORECASE)
_RE_QTY = re.compile(r"toplam(?:\s+miktar|\s+adet)?\s*[:=]\s*(\d{1,3}(?:\.\d{3})+|\d+)", re.IGNORECASE)
_RE_ITEM_NO = re.compile(r"(?:item|kalem)\s*0*(\d+)", re.IGNORECASE)

# Keyword split (legacy behaviour).
_FIXED_LINE = re.compile(r"\bsabit\b|fixed|bullet")
_MOVING_LINE = re.compile(r"\bhareketli\b|\bptz\b|speed\s*dome|pan\s*/?\s*tilt|pan\s+tilt")


def classify_type(text: str) -> Optional[str]:
    """Camera type named by ``text`` (heading + first line): thermal wins over bullet,
    fisheye over dome, PTZ over dome; None when the text names no type."""
    low = text.casefold()
    if _RE_THERMAL.search(low):
        return "thermal"
    if _RE_FISHEYE.search(low):
        return "fisheye"
    if _RE_PTZ.search(low):
        return "ptz"
    if _RE_DOME.search(low):
        return "dome"
    if _RE_BULLET.search(low):
        return "bullet"
    if _RE_FIXED.search(low):
        return "fixed"
    return None


def type_kind(expected_type: Optional[str]) -> Optional[str]:
    """Collapse to the legacy pair: 'moving' (ptz / moving), 'fixed' (everything else
    that is a fixed visible body), 'thermal', or None."""
    if expected_type in ("ptz", "moving"):
        return "moving"
    if expected_type == "thermal":
        return "thermal"
    if expected_type in ("fixed", "dome", "bullet", "fisheye"):
        return "fixed"
    return None


def _kind_of_title(title: str, first_line: str = "") -> str:
    """Kind of a markdown / sheet heading: summary, camera or common."""
    if _RE_SUMMARY.search(title.casefold()):
        return "summary"
    if _RE_ITEM.match(title.strip()) or classify_type(title):
        return "camera"
    if re.search(r"kamera|camera", title, re.IGNORECASE) and classify_type(first_line):
        return "camera"
    return "common"


def _plain_heading(line: str) -> Optional[Tuple[str, str]]:
    """(kind, title) for a plain-text heading line, else None."""
    s = line.strip()
    if not s or " | " in s or len(s) > 120 or s.startswith("#"):
        return None
    short = len(s) <= 80 and not s.endswith(".")
    if _RE_ITEM.match(s):
        return "camera", s
    if _RE_NUMBERED.match(s) and len(s) <= 100 and not s.endswith(".") \
            and classify_type(s) and re.search(r"kamera|camera", s, re.IGNORECASE):
        return "camera", s
    if short and _RE_TYPE_HEADING.match(s):
        return "camera", s
    if len(s) <= 60 and not s.endswith(".") and not s.endswith(":"):
        low = s.casefold()
        if _RE_SUMMARY.search(low):
            return "summary", s
        if re.match(r"^(?:\d+[.)]?\s*)?(?:genel|general|ortak|common)\b", low) or "bağlayıcı" in low:
            return "common", s
    return None


def _md_heading(line: str) -> Optional[str]:
    m = re.match(r"^#{1,3}\s+(.+?)\s*$", line.strip())
    return m.group(1) if m else None


def _quantity(own_text: str, item_no: Optional[int], summary_lines: List[str]) -> Optional[int]:
    m = _RE_QTY.search(own_text)
    if m:
        return int(m.group(1).replace(".", ""))
    if item_no is None:
        return None
    # Summary table: header row with a "Toplam" column, item rows with the same layout.
    toplam_idx: Optional[int] = None
    for ln in summary_lines:
        if " | " in ln and re.search(r"toplam", ln, re.IGNORECASE):
            cells = [c.strip().casefold() for c in ln.split("|")]
            for i, c in enumerate(cells):
                if c.startswith("toplam"):
                    toplam_idx = i
                    break
            if toplam_idx is not None:
                break
    for ln in summary_lines:
        if " | " not in ln:
            continue
        cells = [c.strip() for c in ln.split("|")]
        mm = _RE_ITEM_NO.match(cells[0])
        if not mm or int(mm.group(1)) != item_no:
            continue
        if toplam_idx is not None and toplam_idx < len(cells) and re.fullmatch(r"\d[\d.]*", cells[toplam_idx]):
            return int(cells[toplam_idx].replace(".", ""))
        ints = [c for c in cells[1:] if re.fullmatch(r"\d{1,3}(?:\.\d{3})+|\d+", c)]
        if ints:
            return int(ints[-1].replace(".", ""))
    return None


def _build_heading_profiles(lines: List[str], marks: List[Tuple[int, str, str]],
                            include_heading: bool) -> List[Dict[str, Any]]:
    """``marks`` = (line index, kind, title) sorted by index; section = up to next mark."""
    common: List[str] = []
    summary: List[str] = []
    sections: List[Tuple[str, str, List[str]]] = []
    if marks and marks[0][0] > 0:
        common.extend(lines[:marks[0][0]])          # preamble before any heading
    for n, (idx, kind, title) in enumerate(marks):
        end = marks[n + 1][0] if n + 1 < len(marks) else len(lines)
        body = lines[idx + 1:end]
        head_line = [lines[idx]] if include_heading else []
        if kind == "summary":
            summary.extend(body)
        elif kind == "common":
            common.extend(body)
        else:
            sections.append((title, kind, head_line + body))
    common_text = "\n".join(common).strip()
    profiles: List[Dict[str, Any]] = []
    for n, (title, _kind, body) in enumerate(sections, start=1):
        own = "\n".join(body).strip()
        first = next((ln for ln in body if ln.strip() and not ln.startswith("#")), "")
        etype = classify_type(title) or classify_type(first[:120])
        im = _RE_ITEM_NO.search(title) or _RE_ITEM_NO.search(first)
        item_no = int(im.group(1)) if im else None
        profiles.append({
            "id": f"P{n}",
            "name": title.strip(" :-")[:80] or f"Kamera profili {n}",
            "text": "\n".join(x for x in (own, common_text) if x),
            "own_text": own,
            "common_text": common_text,
            "expected_type": etype,
            "quantity": _quantity(own, item_no, summary),
            "source": "heading",
        })
    return profiles


def _split_by_headings(spec_text: str) -> Optional[List[Dict[str, Any]]]:
    lines = [ln.strip() for ln in spec_text.splitlines() if ln.strip()]
    # Tier 1: sheet / markdown headings.
    marks: List[Tuple[int, str, str]] = []
    for i, ln in enumerate(lines):
        title = _md_heading(ln)
        if title is None:
            continue
        first = next((x for x in lines[i + 1:i + 4] if not x.startswith("#")), "")
        marks.append((i, _kind_of_title(title, first), title))
    if sum(1 for m in marks if m[1] == "camera") >= 2:
        return _build_heading_profiles(lines, marks, include_heading=False)
    # Tier 2: plain headings (ITEM nn, numbered camera sections, type headings).
    marks = []
    for i, ln in enumerate(lines):
        if _md_heading(ln) is not None:
            continue
        h = _plain_heading(ln)
        if h:
            marks.append((i, h[0], h[1]))
    if sum(1 for m in marks if m[1] == "camera") >= 2:
        return _build_heading_profiles(lines, marks, include_heading=True)
    return None


def _split_by_keywords(spec_text: str) -> List[Dict[str, Any]]:
    """Legacy fixed / moving split. Unmarked lines follow the most recent type-marked
    line; lines before any marked line are general and go to every profile."""
    lines = [ln.strip() for ln in spec_text.splitlines() if ln.strip()]
    groups: Dict[str, List[str]] = {"fixed": [], "moving": []}
    preamble: List[str] = []
    current: Optional[str] = None
    for ln in lines:
        low = ln.casefold()
        fixed_hit = bool(_FIXED_LINE.search(low))
        moving_hit = bool(_MOVING_LINE.search(low))
        if fixed_hit and not moving_hit:
            current = "fixed"
        elif moving_hit and not fixed_hit:
            current = "moving"
        elif current is None:
            preamble.append(ln)
            continue
        groups[current].append(ln)
    out: List[Dict[str, Any]] = []
    common_text = "\n".join(preamble)
    for kind, name in (("fixed", "Sabit kamera isterleri"), ("moving", "Hareketli / PTZ kamera isterleri")):
        if not groups[kind]:
            continue
        own = "\n".join(groups[kind])
        out.append({
            "id": f"P{len(out) + 1}", "name": name,
            "text": "\n".join(x for x in (common_text, own) if x).strip(),
            "own_text": own, "common_text": common_text,
            "expected_type": kind, "quantity": None, "source": "keyword",
        })
    return out


def _split_by_legacy_headings(spec_text: str) -> List[Dict[str, Any]]:
    """Old fallback: 'Tip 1' style headings (any count), else one general profile."""
    lines = [ln.strip() for ln in spec_text.splitlines()]
    sections: List[Tuple[str, str]] = []
    current_title = "Genel kamera isterleri"
    current_lines: List[str] = []
    heading_pattern = re.compile(
        r"^(?:kamera\s*)?(?:tip|type|profil|profile|grup|group)\s*[-:]?\s*\d+|"
        r"^(?:sabit|bullet|dome|ptz|speed\s*dome|hareketli|plaka|lpr|anpr|iç ortam|dış ortam).{0,80}kamera",
        re.IGNORECASE,
    )
    for line in lines:
        if heading_pattern.search(line) and len(line) <= 120:
            if current_lines:
                sections.append((current_title, "\n".join(current_lines)))
            current_title = line
            current_lines = []
        else:
            current_lines.append(line)
    if current_lines:
        sections.append((current_title, "\n".join(current_lines)))
    if not sections:
        sections = [("Genel kamera isterleri", spec_text)]
    profiles: List[Dict[str, Any]] = []
    for index, (title, text) in enumerate(sections, start=1):
        clean_title = title.strip(" :-") or f"Kamera profili {index}"
        lowered = clean_title.casefold()
        expected_type = None
        if _FIXED_LINE.search(lowered):
            expected_type = "fixed"
        elif _MOVING_LINE.search(lowered):
            expected_type = "moving"
        profiles.append({
            "id": f"P{index}", "name": clean_title[:80], "text": text, "own_text": text,
            "common_text": "", "expected_type": expected_type, "quantity": None, "source": "keyword",
        })
    return profiles


def split_profiles(spec_text: str) -> List[Dict[str, Any]]:
    by_heading = _split_by_headings(spec_text)
    if by_heading:
        return by_heading
    by_kw = _split_by_keywords(spec_text)
    if by_kw:
        return by_kw
    return _split_by_legacy_headings(spec_text)
