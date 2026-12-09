"""Multi-camera tender specs: workbook input, per-camera profile split, no requirement
leakage between cameras, type-filtered candidates, per-profile LLM requests.

The workbook is synthetic (neutral invented content), built with openpyxl.
"""
from __future__ import annotations

import re

import pytest

from cctv_simulator.compliance import (
    llm_chunks,
    merge_llm_results,
    rule_based_compliance,
    run_llm_chunked,
    split_spec_profiles,
)
from cctv_simulator.compliance_optics import extract_dori_requirements
from cctv_simulator.service.spec_methods import spec_read_file
from cctv_simulator.viewshed_3d import ZONE_OBSERVE, zone_ppm

_SHEETS = {
    "Özet & Karşılaştırma": [
        ["Örnek ihale - kamera özeti ZZSUMMARYMARK"],
        ["Item No", "Kamera Tipi", "Birim A", "Birim B", "Toplam Adet"],
        ["ITEM 1", "Termal kamera", 4, 6, 10],
        ["ITEM 2", "PTZ speed dome", 20, 30, 50],
        ["ITEM 3", "IP dome", 1, 2, 3],
        ["ITEM 4", "IP fisheye", 3, 4, 7],
        ["Lens", "12-14 mm", "5-160 mm", "3-10 mm", "IR 250 m / 8 MP / WDR 130 dB / 0 Lux"],
    ],
    "ITEM 1 - Termal": [
        ["ITEM 1 — SABİT TERMAL KAMERA (Bullet)"],
        ["Katalog: 111 | Toplam Miktar: 10 Adet (A: 4, B: 6)"],
        ["1.1", "Sensör", "8 µm – 14 µm LWIR spektral aralıkta çalışma zorunludur."],
        ["1.2", "Çözünürlük", "Minimum 320x240 piksel termal çözünürlük."],
        ["1.3", "Lens", "12 mm ile 14 mm sabit lens; cihaz en az 150 metre mesafedeki bir insan hedefini "
                         "sınıflandırabilmelidir (classification at min 150 meters)."],
        ["1.4", "Düşük ışık", "0 Lux (termal, ışıktan bağımsız)"],
        ["1.5", "IR aydınlatma", "Yok"],
    ],
    "ITEM 2 - PTZ Speed Dome": [
        ["ITEM 2 — IP SPEED DOME PTZ KAMERA"],
        ["2.1", "Lens", "5 mm - 160 mm motorize varifokal, en az 32x optik zoom."],
        ["2.2", "Aydınlatma", "Entegre IR aydınlatma en az 250 metre."],
        ["2.3", "Düşük ışık", "Renkli modda en fazla 0.03 lux."],
        ["2.4", "WDR", "Minimum 120 dB WDR (2x @ 60 fps)."],
        ["2.5", "Çözünürlük", "Minimum 2.0 Megapiksel çözünürlük."],
    ],
    "ITEM 3 - IP Dome": [
        ["ITEM 3 — SABİT IP DOME KAMERA"],
        ["Toplam: 3 adet"],
        ["3.1", "Lens", "3 mm - 10 mm motorize varifokal lens."],
        ["3.2", "WDR", "WDR en az 130 dB (3x @ 20 fps)."],
        ["3.3", "Aydınlatma", "Entegre IR en az 50 metre."],
        ["3.4", "Çözünürlük", "Minimum 2.0 Megapiksel çözünürlük."],
    ],
    "ITEM 4 - IP Fisheye": [
        ["ITEM 4 — 360° IP FISHEYE KAMERA"],
        ["4.1", "Çözünürlük", "Minimum 8.0 Megapiksel çözünürlük."],
        ["4.2", "Görüş", "360° yatay görüş alanı."],
        ["4.3", "Aydınlatma", "Entegre IR en az 15 metre yarıçap."],
        ["4.4", "WDR", "True WDR en az 120 dB; en az 25 fps."],
    ],
    "Genel Bağlayıcı Maddeler": [
        ["Tüm kameralar için bağlayıcı genel maddeler"],
        ["G.1", "Garanti", "ZZGENERALMARK en az 3 yıl fabrika garantisi."],
        ["G.2", "Koruma", "Tüm cihazlar IP66 koruma sınıfında olmalıdır."],
    ],
}


def _model(name, **kw):
    base = {"model_name": name, "stock_code": name, "sensor_name": '1/2.8"',
            "resolution_name": "4 MP (2K - 2688x1520)", "focal_min_mm": 3.0, "focal_max_mm": 10.0,
            "camera_type": "Sabit", "ir_range_m": 50.0, "min_lux": 0.01, "wdr": "120 dB", "max_fps": 30}
    base.update(kw)
    return base


_LIB = {
    "Termal Sabit": _model("Termal Sabit", sensor_name="LWIR 640x512 (12µm)", resolution_name="LWIR (640x512)",
                           focal_min_mm=13.0, focal_max_mm=13.0, camera_type="Termal Bullet"),
    "Termal PTZ": _model("Termal PTZ", sensor_name="LWIR 640x512 (12µm)", resolution_name="LWIR (640x512)",
                         focal_min_mm=25.0, focal_max_mm=225.0, camera_type="PTZ / Speed Dome"),
    "Gorunur PTZ": _model("Gorunur PTZ", focal_min_mm=5.0, focal_max_mm=160.0, camera_type="PTZ / Speed Dome",
                          ir_range_m=250.0),
    "Gorunur Dome": _model("Gorunur Dome", camera_type="Sabit Dome"),
    "Gorunur Fisheye": _model("Gorunur Fisheye", camera_type="Fisheye", resolution_name="8 MP (4K - 3840x2160)"),
}


@pytest.fixture()
def workbook(tmp_path):
    from openpyxl import Workbook

    wb = Workbook()
    wb.remove(wb.active)
    for title, rows in _SHEETS.items():
        ws = wb.create_sheet(title)
        for row in rows:
            ws.append(row)
    path = tmp_path / "synthetic_tender.xlsx"
    wb.save(path)
    return path


@pytest.fixture()
def spec_text(workbook):
    return spec_read_file({"path": str(workbook)}, None)["text"]


def _by_profile(result, category):
    out = {}
    for r in result["requirements"]:
        if r["category"] == category:
            out.setdefault(r["profile_id"], []).append(r)
    return out


def test_read_file_accepts_xlsx_and_returns_sheets(workbook):
    f = spec_read_file({"path": str(workbook)}, None)
    assert [s["title"] for s in f["sheets"]] == list(_SHEETS)
    assert f["sheets"][1]["rows"] == len(_SHEETS["ITEM 1 - Termal"])
    assert f["text"].startswith("## Özet & Karşılaştırma")
    assert "## ITEM 2 - PTZ Speed Dome" in f["text"]
    assert "Item No | Kamera Tipi | Birim A | Birim B | Toplam Adet" in f["text"]
    assert f["pdf"] is False and f["chars"] == len(f["text"])


def test_four_camera_profiles_with_type_and_quantity(spec_text):
    profiles = split_spec_profiles(spec_text)
    assert [p["expected_type"] for p in profiles] == ["thermal", "ptz", "dome", "fisheye"]
    assert [p["quantity"] for p in profiles] == [10, 50, 3, 7]    # own text, summary table, own text, summary
    assert [p["id"] for p in profiles] == ["P1", "P2", "P3", "P4"]
    assert all(len(p["name"]) <= 80 for p in profiles)


def test_general_clauses_in_every_profile_summary_in_none(spec_text):
    for p in split_spec_profiles(spec_text):
        assert "ZZGENERALMARK" in p["text"]
        assert "ZZSUMMARYMARK" not in p["text"]
        assert "IR 250 m / 8 MP" not in p["text"]


def test_no_requirement_leaks_between_cameras(spec_text):
    res = rule_based_compliance(spec_text, _LIB)
    ir = {pid: r[0]["value"] for pid, r in _by_profile(res, "ir").items()}
    assert ir == {"P2": 250.0, "P3": 50.0, "P4": 15.0}            # thermal: none
    res_req = {pid: r[0]["requirement"] for pid, r in _by_profile(res, "resolution").items()}
    assert "8MP" in res_req["P4"] and all("8MP" not in v for k, v in res_req.items() if k != "P4")
    assert "P1" not in res_req                                     # thermal has its own resolution category
    wdr = {pid: r[0]["value"] for pid, r in _by_profile(res, "wdr").items()}
    assert wdr == {"P2": 120.0, "P3": 130.0, "P4": 120.0}
    fps = {pid: r[0]["value"] for pid, r in _by_profile(res, "fps").items()}
    assert fps["P2"] == 60.0 and fps["P3"] == 20.0 and fps["P4"] == 25.0 and "P1" not in fps
    lens = {pid: r[0]["ranges"] for pid, r in _by_profile(res, "lens_range").items()}
    assert lens == {"P1": [(12.0, 14.0)], "P2": [(5.0, 160.0)], "P3": [(3.0, 10.0)]}
    # "0 Lux" of the thermal sheet is never a colour requirement of 0 lux.
    lux = _by_profile(res, "lux")
    assert "P1" not in lux and "P3" not in lux
    assert all(r["value"] > 0 for rs in lux.values() for r in rs)
    assert lux["P2"][0]["value"] == 0.03
    # common clause reaches every camera
    assert set(_by_profile(res, "environment_ip")) == {"P1", "P2", "P3", "P4"}
    assert set(_by_profile(res, "fov")) == {"P4"}


def test_thermal_profile_has_lwir_resolution_and_johnson_dori(spec_text):
    res = rule_based_compliance(spec_text, _LIB)
    thermal = [r for r in res["requirements"] if r["profile_id"] == "P1"]
    cats = {r["category"] for r in thermal}
    assert {"thermal_band", "thermal_resolution", "camera_type", "dori"} <= cats
    assert not cats & {"lux", "ir", "wdr", "resolution"}
    res_req = next(r for r in thermal if r["category"] == "thermal_resolution")
    assert res_req["value"] == {"w": 320, "h": 240}
    dori = [r for r in thermal if r["category"] == "dori"]
    assert len(dori) == 1 and dori[0]["distance_m"] == 150.0
    assert dori[0]["required_ppm"] == zone_ppm(ZONE_OBSERVE, thermal=True)      # classification = Johnson recognition
    assert dori[0]["thermal"] is True and "Johnson" in dori[0]["requirement"]
    evidence = [m["evidence"] for m in res["matrix"] if m["requirement_id"] == dori[0]["id"]]
    assert evidence and all("Johnson" in e for e in evidence)


def test_candidates_are_filtered_by_profile_type(spec_text):
    res = rule_based_compliance(spec_text, _LIB)
    models = {}
    for m in res["matrix"]:
        models.setdefault(m["profile_id"], set()).add(m["camera_model"])
    assert models["P1"] == {"Termal Sabit", "Termal PTZ"}
    assert models["P2"] == {"Gorunur PTZ"}
    assert models["P3"] == {"Gorunur Dome", "Gorunur Fisheye"}
    assert models["P4"] == {"Gorunur Fisheye"}                    # strict: only fisheye / 360 models
    by_id = {p["id"]: p for p in res["profiles"]}
    assert by_id["P1"]["expected_type"] == "thermal" and by_id["P1"]["quantity"] == 10
    assert by_id["P2"]["best_model"] == "Gorunur PTZ" and isinstance(by_id["P2"]["best_score"], int)
    assert by_id["P4"]["requirement_count"] == len([r for r in res["requirements"] if r["profile_id"] == "P4"])
    assert "P2" in res["recommendation"] or "PTZ" in res["recommendation"]


def test_profile_without_matching_models_is_reported_not_widened(spec_text):
    lib = {k: v for k, v in _LIB.items() if not k.startswith("Termal")}
    res = rule_based_compliance(spec_text, lib)
    p1 = next(p for p in res["profiles"] if p["id"] == "P1")
    assert p1["candidate_count"] == 0 and p1["best_model"] == "" and p1["best_score"] is None
    assert "model yok" in p1["note"]
    assert not [m for m in res["matrix"] if m["profile_id"] == "P1"]
    assert not [s for s in res["camera_scores"] if s["profile_id"] == "P1"]


def test_profile_without_requirements_does_not_borrow_from_the_rest():
    spec = "Tip 1 kamera\n8 MP çözünürlük, IR en az 40 m\nTip 2 kamera\nKamera sağlam olmalıdır."
    res = rule_based_compliance(spec, _LIB)
    by_id = {p["id"]: p for p in res["profiles"]}
    assert by_id["P1"]["requirement_count"] >= 2
    assert by_id["P2"]["requirement_count"] == 0
    assert "ister çıkarılamadı" in by_id["P2"]["note"]
    assert not [r for r in res["requirements"] if r.get("profile_id") == "P2" and r["category"] != "other"]
    assert not [m for m in res["matrix"] if m["profile_id"] == "P2"]


def test_english_dori_phrases():
    thermal = extract_dori_requirements("The camera shall classify a human target at min 150 meters.",
                                        thermal=True)
    assert [(r["task"], r["distance_m"]) for r in thermal] == [("classify", 150.0)]
    visible = extract_dori_requirements("It must identify a person at 30 m; detection at min 100 metres.")
    assert {(r["task"], r["distance_m"]) for r in visible} == {("identify", 30.0), ("detect", 100.0)}
    # Turkish keeps working, and a visible profile never turns AI "sınıflandırma" into a DORI level.
    assert extract_dori_requirements("30 m mesafede teşhis", thermal=False)[0]["required_ppm"] == 250.0
    assert extract_dori_requirements("insan ve araç sınıflandırma 100 m") == []


# --- old-style specs keep their profiles ------------------------------------------------

def test_keyword_specs_still_split_as_before():
    a = split_spec_profiles("Sabit bullet kamera 8 MP olmalı. IR 40 m.\nHareketli PTZ kamera 30x zoom olmalı.")
    assert [(p["id"], p["name"], p["expected_type"]) for p in a] == [
        ("P1", "Sabit kamera isterleri", "fixed"), ("P2", "Hareketli / PTZ kamera isterleri", "moving")]
    assert a[0]["text"] == "Sabit bullet kamera 8 MP olmalı. IR 40 m."
    assert a[1]["text"] == "Hareketli PTZ kamera 30x zoom olmalı."

    b = split_spec_profiles("Sabit kamera. 30 m mesafede yüz teşhisi. En az 8 MP çözünürlük. IR en az 40 m.")
    assert [(p["name"], p["expected_type"]) for p in b] == [("Sabit kamera isterleri", "fixed")]

    c = split_spec_profiles("Tip 1 kamera\n4 MP, IR 30 m\nTip 2 kamera\n8 MP, IR 60 m")
    assert [(p["name"], p["expected_type"], p["text"]) for p in c] == [
        ("Tip 1 kamera", None, "Tip 1 kamera\n4 MP, IR 30 m"), ("Tip 2 kamera", None, "Tip 2 kamera\n8 MP, IR 60 m")]

    d = split_spec_profiles("IP66 dış ortam.\nSabit kamera 4 MP.\nPTZ kamera 32x zoom.")
    assert [p["expected_type"] for p in d] == ["fixed", "moving"]
    assert d[0]["text"] == "IP66 dış ortam.\nSabit kamera 4 MP." and d[1]["text"] == "IP66 dış ortam.\nPTZ kamera 32x zoom."
    # unmarked lines follow the camera they were written under, they are not copied to both
    e = split_spec_profiles("Sabit kamera\n8 MP olmalı\nPTZ kamera\n32x zoom olmalı")
    assert "32x" not in e[0]["text"] and "8 MP" not in e[1]["text"]


def test_keyword_profiles_are_not_type_filtered():
    spec = "Sabit kamera 4 MP olmalı.\nPTZ kamera 32x zoom olmalı."
    res = rule_based_compliance(spec, _LIB)
    models = {m["camera_model"] for m in res["matrix"] if m["profile_id"] == "P1"}
    assert models == set(_LIB)                                   # legacy behaviour: camera_type row decides


def test_type_of_heading_thermal_beats_bullet():
    p = split_spec_profiles("## Termal Kamera (Bullet)\nLWIR 8-14 µm\n## Fisheye 360°\n360° görüş")
    assert [x["expected_type"] for x in p] == ["thermal", "fisheye"]


# --- LLM paths --------------------------------------------------------------------------

def _long_spec(spec_text: str) -> str:
    pad = "\n".join(f"{i}.{j} | Dolgu satırı için uzun bir açıklama metni " + "x" * 80 for i in range(1, 5) for j in range(60))
    parts = spec_text.split("## ")
    out = []
    for part in parts:
        if part.startswith("ITEM"):
            part = part + "\n" + pad
        out.append(part)
    return "## ".join(out)


def test_short_spec_is_one_request(spec_text):
    assert llm_chunks(spec_text) == [(None, spec_text)]
    calls = []
    res = run_llm_chunked(spec_text, _LIB, lambda prompt: calls.append(prompt) or {"requirements": []})
    assert len(calls) == 1 and res == {"requirements": []}


def test_long_multi_profile_spec_is_one_request_per_profile(spec_text):
    long_text = _long_spec(spec_text)
    assert len(long_text) > 32000
    chunks = llm_chunks(long_text)
    assert [c[0]["id"] for c in chunks] == ["P1", "P2", "P3", "P4"]
    assert all(len(text) <= 32000 for _, text in chunks)
    assert all("ZZGENERALMARK" in text for _, text in chunks)

    prompts = []

    def fake(prompt):
        prompts.append(prompt)
        pid = re.search(r"id=(P\d+)", prompt).group(1)
        return {
            "profiles": [{"id": "P1", "name": "ignored"}],
            "requirements": [{"id": "R1", "profile_id": "P1", "category": "ir", "requirement": f"ister {pid}"},
                             {"id": "P1-R2", "profile_id": "P1", "category": "fps", "requirement": "fps"}],
            "matrix": [{"requirement_id": "R1", "camera_model": "M", "status": "Uyumlu", "evidence": "e"},
                       {"requirement_id": "P1-R2", "camera_model": "M", "status": "Kısmi", "evidence": "e"}],
            "camera_scores": [{"camera_model": "M", "score": int(pid[1:]) * 10, "verdict": "Kısmi"}],
            "recommendation": f"öneri {pid}",
            "clarification_questions": ["ortak soru"],
        }

    res = run_llm_chunked(long_text, _LIB, fake)
    assert len(prompts) == 4
    for prompt, (profile, _text) in zip(prompts, chunks):
        assert f"id={profile['id']}" in prompt and profile["name"] in prompt
    ids = [r["id"] for r in res["requirements"]]
    assert ids == ["P1-R1", "P1-R2", "P2-R1", "P2-R2", "P3-R1", "P3-R2", "P4-R1", "P4-R2"]
    assert len(set(ids)) == len(ids)
    assert {m["requirement_id"] for m in res["matrix"]} == set(ids)
    assert all(m["profile_id"] == m["requirement_id"].split("-")[0] for m in res["matrix"])
    assert [p["id"] for p in res["profiles"]] == ["P1", "P2", "P3", "P4"]
    assert res["profiles"][0]["name"] == chunks[0][0]["name"] and res["profiles"][1]["quantity"] == 50
    assert [s["profile_id"] for s in res["camera_scores"]] == ["P4", "P3", "P2", "P1"]       # best first
    assert res["clarification_questions"] == ["ortak soru"]
    assert "öneri P3" in res["recommendation"]


def test_failed_profile_request_falls_back_instead_of_dropping_a_camera(spec_text):
    long_text = _long_spec(spec_text)
    answers = iter([{"requirements": []}, None])
    assert run_llm_chunked(long_text, _LIB, lambda p: next(answers)) is None


def test_merge_handles_missing_sections():
    merged = merge_llm_results([({"id": "P1", "name": "A"}, {}), ({"id": "P2", "name": "B"}, {"recommendation": "x"})])
    assert [p["id"] for p in merged["profiles"]] == ["P1", "P2"] and merged["recommendation"] == "B: x"


# --- form factor and conflicting values ---------------------------------------------------

_FORM_LIB = {
    "Bullet 4K": _model("Bullet 4K", camera_type="Sabit", resolution_name="8 MP (4K - 3840x2160)"),
    "Mini Dome": _model("Mini Dome", camera_type="Sabit Dome"),
    "Fisheye 360": _model("Fisheye 360", camera_type="Fisheye", resolution_name="8 MP (4K - 3840x2160)"),
    "Wide Cam": _model("Wide Cam", camera_type="Sabit", horizontal_fov_deg=185),
    "Mystery": _model("Mystery", camera_type=""),
}
_FORM_LIB["Bullet 4K"]["model_name"] = "ODAKAN 4K 3X Bullet"


def _row(res, pid, model, needle="kamera tipi"):
    return next(m for m in res["matrix"] if m["profile_id"] == pid and m["camera_model"] == model
                and needle in m["requirement"])


def test_form_factor_decides_dome_and_fisheye_candidates():
    spec = "## ITEM 1 - IP Dome\n3 mm - 10 mm lens, 2.0 Megapiksel\n## ITEM 2 - IP Fisheye\n360° görüş, 8.0 Megapiksel"
    res = rule_based_compliance(spec, _FORM_LIB)
    # dome profile: the bullet is a clear mismatch (blocker), the dome fits, unknown stays unknown
    assert _row(res, "P1", "Bullet 4K")["status"] == "Uyumsuz"
    assert _row(res, "P1", "Mini Dome")["status"] == "Uyumlu"
    assert _row(res, "P1", "Fisheye 360")["status"] == "Uyumsuz"
    assert _row(res, "P1", "Mystery")["status"] == "Bulunamadı" and "form faktörü" in _row(res, "P1", "Mystery")["evidence"]
    scores = {s["camera_model"]: s["score"] for s in res["camera_scores"] if s["profile_id"] == "P1"}
    assert scores["Bullet 4K"] <= 40 < scores["Mini Dome"]
    best = next(p for p in res["profiles"] if p["id"] == "P1")["best_model"]
    assert best == "Mini Dome"
    # fisheye profile: strict candidates (fisheye by type/name or HFOV >= 180), never a bullet
    models = {m["camera_model"] for m in res["matrix"] if m["profile_id"] == "P2"}
    assert models == {"Fisheye 360", "Wide Cam"}
    assert _row(res, "P2", "Fisheye 360")["status"] == "Uyumlu"
    assert _row(res, "P2", "Wide Cam")["status"] == "Uyumlu"       # wide HFOV counts as panoramic


def test_bullet_profile_rejects_dome_and_fisheye_models():
    res = rule_based_compliance("## ITEM 1 - Bullet\n4 MP\n## ITEM 2 - PTZ Speed Dome\n5-160 mm", _FORM_LIB)
    assert _row(res, "P1", "Bullet 4K")["status"] == "Uyumlu"
    assert _row(res, "P1", "Mini Dome")["status"] == "Uyumsuz"
    assert _row(res, "P1", "Fisheye 360")["status"] == "Uyumsuz"


def test_fisheye_profile_with_no_fisheye_model_is_not_scored():
    lib = {k: v for k, v in _FORM_LIB.items() if k in ("Bullet 4K", "Mini Dome")}
    res = rule_based_compliance("## ITEM 1 - IP Fisheye\n360° görüş, 8.0 Megapiksel\n## ITEM 2 - IP Dome\n3 mm - 10 mm", lib)
    p1 = next(p for p in res["profiles"] if p["id"] == "P1")
    assert p1["candidate_count"] == 0 and p1["best_model"] == "" and "fisheye / 360° model yok" in p1["note"]
    assert not [m for m in res["matrix"] if m["profile_id"] == "P1"]


def test_conflicting_values_keep_strictest_and_ask_which_is_binding():
    spec = ("## ITEM 30 - IP Dome\n"
            "Katalog | max 0.002 lux color\n"
            "Renkli modda en fazla 0.02 lux minimum aydınlatma.\n"
            "Entegre IR en az 50 metre; IR etkin mesafe 60 metre.\n"
            "WDR en az 120 dB; WDR 130 dB.\n30 fps; 20 fps\n"
            "Minimum 2.0 Megapiksel; 8.0 Megapiksel sensör\n3 mm - 10 mm lens; 5 mm - 160 mm lens\n"
            "## ITEM 31 - IP Fisheye\n360° görüş, 8.0 Megapiksel, 25 fps")
    res = rule_based_compliance(spec, _FORM_LIB)
    reqs = {r["category"]: r for r in res["requirements"] if r["profile_id"] == "P1"}
    assert reqs["lux"]["value"] == 0.002 and reqs["ir"]["value"] == 60.0 and reqs["wdr"]["value"] == 130.0
    assert reqs["fps"]["value"] == 30.0 and reqs["resolution"]["value"] == 8.0
    qs = [a["clarification"] for a in res["ambiguities"] if a.get("profile_id") == "P1"]
    assert "ITEM 30 - IP Dome: renkli min. aydınlatma için 0.002 ve 0.02 lux — hangisi bağlayıcı?" in qs
    for needle in ("IR aydınlatma mesafesi için 50 ve 60 m", "WDR dinamik aralığı için 120 ve 130 dB",
                   "kare hızı için 20 ve 30 fps", "çözünürlük için 2 ve 8 MP", "lens aralığı için 3-10 ve 5-160"):
        assert any(needle in q for q in qs), needle
    assert set(qs) <= set(res["clarification_questions"])
    assert not [a for a in res["ambiguities"] if a.get("profile_id") == "P2"]       # single values: no question
