import base64
import json
import re
import threading
import time
import urllib.error
import urllib.request
from typing import Dict, Any, List, Tuple, Optional
from .database import camera_db_extended_field_specs, has_camera_db_value, is_ptz_camera
from .spec_profiles import split_profiles, type_kind
from .compliance_optics import evaluate_dori_requirement, extract_dori_requirements
from .compliance_standards import clause_for, find_ambiguities


# One worked example — grounds the model on the exact JSON shape and the
# category vocabulary. DORI/range requirements get category "dori" with
# required_ppm + distance_m so the optic engine can be pointed at them.
_FEWSHOT = {
    "spec": ("Dış ortam sabit bullet kamera. 30 metre mesafede yüz teşhisi "
             "yapılabilmeli. Otopark girişinde 25 m'de plaka okunmalı. En az "
             "4K/8MP çözünürlük. IR menzili en az 40 m. IP66 ve IK10."),
    "json": {
        "profiles": [{"id": "P1", "name": "Dış ortam sabit bullet", "description": "Bullet, dış ortam"}],
        "requirements": [
            {"id": "P1-R1", "profile_id": "P1", "profile_name": "Dış ortam sabit bullet",
             "category": "dori", "requirement": "30 m mesafede yüz teşhisi (>=250 px/m)",
             "task": "identify", "required_ppm": 250, "distance_m": 30, "weight": 5,
             "spec_quote": "30 metre mesafede yüz teşhisi yapılabilmeli"},
            {"id": "P1-R2", "profile_id": "P1", "profile_name": "Dış ortam sabit bullet",
             "category": "dori", "requirement": "25 m mesafede plaka okuma (>=143 px/m)",
             "task": "anpr", "required_ppm": 143, "distance_m": 25, "weight": 5,
             "spec_quote": "25 m'de plaka okunmalı"},
            {"id": "P1-R3", "profile_id": "P1", "profile_name": "Dış ortam sabit bullet",
             "category": "resolution", "requirement": "En az 4K / 8MP çözünürlük", "weight": 3,
             "spec_quote": "En az 4K/8MP çözünürlük"},
            {"id": "P1-R4", "profile_id": "P1", "profile_name": "Dış ortam sabit bullet",
             "category": "ir", "requirement": "IR menzili en az 40 m", "value": 40, "weight": 3,
             "spec_quote": "IR menzili en az 40 m"},
            {"id": "P1-R5", "profile_id": "P1", "profile_name": "Dış ortam sabit bullet",
             "category": "environment", "requirement": "IP66 ve IK10 koruma", "weight": 3,
             "spec_quote": "IP66 ve IK10"},
        ],
        "matrix": [], "camera_scores": [],
        "recommendation": "Uzun odaklı (>=50 mm), 8MP, IP66/IK10 bir model gerekir.",
    },
}


def build_compliance_prompt(spec_text: str, camera_library: Dict[str, Any],
                            profile: Optional[Dict[str, Any]] = None) -> str:
    camera_summary = camera_library_for_prompt(camera_library)
    compact_spec = spec_text[:32000]
    scope = ""
    if profile:
        scope = (f"BU İSTEK YALNIZCA TEK KAMERA PROFİLİNİ KAPSAR: id={profile.get('id')}, "
                 f"ad='{profile.get('name')}'. profiles listesine yalnız bu profili yaz (aynı id ile), "
                 "diğer kamera tiplerinin isterlerini üretme. ")
    return (
        "Sen CCTV teknik şartname analiz uzmanısın. Gelen şartname metninden ölçülebilir kamera "
        "isterlerini çıkar, verilen kamera kütüphanesine göre uygunluk matrisi oluştur ve en uygun "
        "kameraları öner. Şartnamede birden fazla kamera tipi/profili varsa bunları ayrı profiller olarak "
        "ayır: örneğin sabit bullet, dome, PTZ/speed dome, plaka, iç ortam, dış ortam, termal vb. "
        "Kamera tipi yorumunda zoom/focus lens hareketini hareketli kamera sayma; hareketli kamera "
        "pan/tilt/PTZ/speed dome mekanik hareketi olan kameradır. "
        "Mesafe+görev isterlerini (teşhis/tanıma/gözlem/algılama/plaka @ X m) category='dori' yap ve "
        "required_ppm (teşhis 250, plaka 143, tanıma 125, gözlem 62.5, algılama 25) + distance_m ver. "
        "Her ister için spec_quote alanına şartnameden birebir alıntı koy. "
        "Her profil için ayrı ister, ayrı matrix satırları ve ayrı model skorları üret. "
        + scope +
        "Sadece geçerli JSON döndür; markdown kullanma.\n\n"
        "JSON şeması:\n"
        "{\n"
        '  "profiles": [{"id": "P1", "name": "Dış ortam sabit kamera", "description": "..."}],\n'
        '  "requirements": [{"id": "R1", "profile_id": "P1", "profile_name": "...", '
        '"category": "resolution|ir|lux|lens_range|camera_type|wdr|fps|environment|analytics|storage|codec|audio|dori|other", '
        '"requirement": "...", "weight": 1, "spec_quote": "...", '
        '"task": "identify|recognize|observe|detect|anpr (yalnız dori)", '
        '"required_ppm": 0, "distance_m": 0}],\n'
        '  "matrix": [{"profile_id": "P1", "profile_name": "...", '
        '"requirement_id": "R1", "requirement": "...", "camera_model": "...", '
        '"status": "Uyumlu|Kısmi|Uyumsuz", "evidence": "..."}],\n'
        '  "camera_scores": [{"profile_id": "P1", "profile_name": "...", '
        '"camera_model": "...", "score": 0, "verdict": "Uyumlu|Kısmi|Uyumsuz", '
        '"notes": "..."}],\n'
        '  "recommendation": "..."\n'
        "}\n\n"
        "ÖRNEK\n"
        f"ŞARTNAME: {_FEWSHOT['spec']}\n"
        f"JSON: {json.dumps(_FEWSHOT['json'], ensure_ascii=False)}\n\n"
        f"KAMERA KÜTÜPHANESİ:\n{json.dumps(camera_summary, ensure_ascii=False)}\n\n"
        f"ŞARTNAME:\n{compact_spec}"
    )


def camera_library_for_prompt(camera_library: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = []
    for name, model in camera_library.items():
        if not model:
            continue
        row = {
            "model_name": name,
            "stock_code": model.get("stock_code", ""),
            "sensor": model.get("sensor_name", ""),
            "resolution": model.get("resolution_name", ""),
            "focal_min_mm": model.get("focal_min_mm", ""),
            "focal_max_mm": model.get("focal_max_mm", ""),
            "ir_range_m": model.get("ir_range_m", ""),
            "min_lux": model.get("min_lux", ""),
            "source": model.get("source_sheet", ""),
        }
        for key, _label in camera_db_extended_field_specs():
            value = model.get(key, "")
            if has_camera_db_value(value):
                row[key] = value
        rows.append(row)
    return rows


def gemini_response_text(response_data: Dict[str, Any]) -> str:
    candidates = response_data.get("candidates", [])
    if not candidates:
        raise ValueError("Gemini cevabında candidate yok.")
    parts = candidates[0].get("content", {}).get("parts", [])
    return "\n".join(part.get("text", "") for part in parts).strip()


def extract_json_object(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?", "", cleaned, flags=re.IGNORECASE).strip()
        cleaned = re.sub(r"```$", "", cleaned).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("JSON nesnesi bulunamadı.")
    return cleaned[start : end + 1]


_OLLAMA_URL = "http://127.0.0.1:11434/api/generate"


def ollama_available(timeout: float = 0.8) -> bool:
    try:
        with urllib.request.urlopen("http://127.0.0.1:11434/api/tags", timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


_LLM_SPEC_LIMIT = 32000
_LLM_COMMON_LIMIT = 8000


def llm_chunks(spec_text: str, limit: int = _LLM_SPEC_LIMIT,
               common_limit: int = _LLM_COMMON_LIMIT) -> List[Tuple[Optional[Dict[str, Any]], str]]:
    """Texts to send to a language model, as ``(profile | None, text)``.

    A specification that fits the model window goes out as one request. A long one that
    splits into several camera profiles goes out as one request per profile (its own
    text + the common clauses, each within ``limit``) so no profile is cut off the end.
    """
    if len(spec_text) <= limit:
        return [(None, spec_text)]
    profiles = [p for p in split_spec_profiles(spec_text) if p.get("source") == "heading"]
    if len(profiles) < 2:
        return [(None, spec_text)]
    chunks = []
    for p in profiles:
        common = p.get("common_text", "")[:common_limit]
        own = p.get("own_text", "")[:max(limit - len(common) - 1, 1000)]
        chunks.append((p, "\n".join(x for x in (own, common) if x)))
    return chunks


_PROFILE_PREFIX = re.compile(r"^P\d+[-:]")


def merge_llm_results(parts: List[Tuple[Optional[Dict[str, Any]], Dict[str, Any]]]) -> Dict[str, Any]:
    """Merge per-profile model answers into one result. Ids are re-prefixed with the
    real profile id so they stay unique ("P2-R1"), and every row is pinned to its profile."""
    merged: Dict[str, Any] = {"profiles": [], "requirements": [], "matrix": [], "camera_scores": [],
                              "recommendation": "", "ambiguities": [], "clarification_questions": []}
    recs: List[str] = []
    seen_q: set = set()
    for n, (profile, res) in enumerate(parts, start=1):
        pid = (profile or {}).get("id") or f"P{n}"
        pname = (profile or {}).get("name") or pid
        merged["profiles"].append({"id": pid, "name": pname, "description": "",
                                   "expected_type": (profile or {}).get("expected_type"),
                                   "quantity": (profile or {}).get("quantity")})
        idmap: Dict[str, str] = {}
        for req in res.get("requirements") or []:
            old = str(req.get("id", ""))
            new = f"{pid}-{_PROFILE_PREFIX.sub('', old) or len(merged['requirements']) + 1}"
            idmap[old] = new
            merged["requirements"].append({**req, "id": new, "profile_id": pid, "profile_name": pname})
        for row in res.get("matrix") or []:
            old = str(row.get("requirement_id", ""))
            merged["matrix"].append({**row, "requirement_id": idmap.get(old, f"{pid}-{_PROFILE_PREFIX.sub('', old)}"),
                                     "profile_id": pid, "profile_name": pname})
        for row in res.get("camera_scores") or []:
            merged["camera_scores"].append({**row, "profile_id": pid, "profile_name": pname})
        rec = str(res.get("recommendation") or "").strip()
        if rec:
            recs.append(f"{pname}: {rec}")
        for amb in res.get("ambiguities") or []:
            merged["ambiguities"].append(amb)
        for q in res.get("clarification_questions") or []:
            if q not in seen_q:
                seen_q.add(q)
                merged["clarification_questions"].append(q)
    merged["camera_scores"].sort(key=lambda r: -float(r.get("score") or 0))
    merged["recommendation"] = " | ".join(recs)
    return merged


def run_llm_chunked(spec_text: str, camera_library: Dict[str, Any], ask) -> Optional[Dict[str, Any]]:
    """Ask a model (``ask(prompt) -> dict | None``) once per chunk and merge. None when any
    request fails: a result that silently misses a camera profile is worse than the rule fallback."""
    chunks = llm_chunks(spec_text)
    parts: List[Tuple[Optional[Dict[str, Any]], Dict[str, Any]]] = []
    for profile, text in chunks:
        res = ask(build_compliance_prompt(text, camera_library, profile=profile))
        if not isinstance(res, dict):
            return None
        parts.append((profile, res))
    return parts[0][1] if chunks[0][0] is None else merge_llm_results(parts)


# Local models that handle Turkish + structured JSON well (Ollama tags).
OLLAMA_MODELS = ["qwen2.5:7b", "qwen2.5:14b", "llama3.1:8b", "gemma2:9b", "qwen2.5:3b"]


def _ollama_ask(prompt: str, model: str, timeout: float) -> Optional[Dict[str, Any]]:
    body = json.dumps({
        "model": model,
        "prompt": prompt + "\n\nYalnızca geçerli JSON döndür, açıklama yazma.",
        "stream": False,
        "format": "json",
        # Specs are long; the default 2k context silently truncates them.
        "options": {"temperature": 0.1, "num_ctx": 16384, "num_predict": 8192},
        "keep_alive": "10m",
    }).encode("utf-8")
    req = urllib.request.Request(_OLLAMA_URL, data=body,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return json.loads(extract_json_object(data.get("response", "")))
    except Exception:
        return None


def analyze_with_ollama(spec_text: str, camera_library: Dict[str, Any],
                        model: str = "qwen2.5:7b", timeout: float = 300.0,
                        ask=None) -> Optional[Dict[str, Any]]:
    """Local-LLM spec analysis via Ollama, same JSON contract as Gemini.

    A long specification with several camera profiles is sent one profile per request
    and merged (``run_llm_chunked``). Returns the parsed dict, or None if Ollama is not
    reachable / a reply is not valid JSON (caller should fall back to the rule engine).
    ``ask(prompt) -> dict | None`` replaces the HTTP call (tests).
    """
    return run_llm_chunked(spec_text, camera_library,
                           ask or (lambda prompt: _ollama_ask(prompt, model, timeout)))


class GeminiCancelled(Exception):
    pass


def gemini_request(spec_text: str, camera_library: Dict[str, Any], api_key: str,
                   model: str = "gemini-2.0-flash", pdf_bytes: Optional[bytes] = None,
                   profile: Optional[Dict[str, Any]] = None) -> urllib.request.Request:
    """The generateContent request for a spec (optionally with the PDF inline)."""
    prompt = build_compliance_prompt(spec_text, camera_library, profile=profile)
    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    parts: List[Dict[str, Any]] = [{"text": prompt}]
    if pdf_bytes:
        parts.append({"inline_data": {"mime_type": "application/pdf",
                                      "data": base64.b64encode(pdf_bytes).decode("ascii")}})
    payload = {"contents": [{"role": "user", "parts": parts}], "generationConfig": {"temperature": 0.1}}
    return urllib.request.Request(
        endpoint, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key}, method="POST")


def gemini_requests(spec_text: str, camera_library: Dict[str, Any], api_key: str,
                    model: str = "gemini-2.0-flash", pdf_bytes: Optional[bytes] = None
                    ) -> List[Tuple[Optional[Dict[str, Any]], urllib.request.Request]]:
    """One request for a short spec; one per camera profile for a long multi-profile one
    (the PDF is only attached to the single-request form)."""
    chunks = llm_chunks(spec_text)
    if chunks[0][0] is None:
        return [(None, gemini_request(spec_text, camera_library, api_key, model, pdf_bytes))]
    return [(profile, gemini_request(text, camera_library, api_key, model, None, profile=profile))
            for profile, text in chunks]


_RETRY_WAITS = [15, 30, 60]


def call_gemini(api_request: urllib.request.Request, *, on_status=None, is_cancelled=None) -> Dict[str, Any]:
    """Blocking Gemini call with 429 back-off; returns the parsed JSON result.

    Raises GeminiCancelled when ``is_cancelled()`` turns true, or an Exception
    with a Turkish message (404 model, 403 key, quota)."""
    status = on_status or (lambda _msg: None)
    cancelled = is_cancelled or (lambda: False)
    for attempt in range(len(_RETRY_WAITS) + 1):
        if cancelled():
            raise GeminiCancelled()
        try:
            with urllib.request.urlopen(api_request, timeout=90) as response:
                response_data = json.loads(response.read().decode("utf-8"))
            return json.loads(extract_json_object(gemini_response_text(response_data)))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise Exception(
                    "Model bulunamadı (HTTP 404).\n\n"
                    "Girdiğiniz model adı Google API'sinde mevcut değil.\n"
                    "Geçerli modeller: gemini-2.0-flash, gemini-1.5-flash, "
                    "gemini-1.5-pro, gemini-2.0-flash-lite\n\n"
                    "Lütfen model adını kontrol edin.") from None
            if exc.code == 403:
                raise Exception(
                    "API key geçersiz veya yetkisiz (HTTP 403).\n\n"
                    "API anahtarınızı kontrol edin veya\n"
                    "https://aistudio.google.com/apikey adresinden yeni bir key oluşturun.") from None
            if exc.code == 429 and attempt < len(_RETRY_WAITS):
                for remaining in range(_RETRY_WAITS[attempt], 0, -1):
                    if cancelled():
                        raise GeminiCancelled() from None
                    status(f"API kota limiti (429) — Deneme {attempt + 1}/{len(_RETRY_WAITS)}. "
                           f"{remaining} saniye sonra tekrar denenecek...")
                    time.sleep(1)
                status(f"Tekrar deneniyor ({attempt + 2}/{len(_RETRY_WAITS) + 1})...")
                continue
            raise
    raise Exception(
        f"API kota limiti ({len(_RETRY_WAITS)} denemede de 429 hatası aldı). "
        "Birkaç dakika bekleyip tekrar deneyin veya API kotanızı kontrol edin.")


def evaluate_template(tpl: Dict[str, Any], camera_library: Dict[str, Any]) -> Dict[str, Any]:
    """A saved requirement template re-evaluated against the current camera
    library: same result shape as rule_based_compliance (DORI rows through the
    optic engine, the rest against the brochure fields)."""
    requirements = tpl.get("requirements", [])
    items = [(n, m) for n, m in camera_library.items() if m]
    real = [(n, m) for n, m in items if m.get("stock_code")] or items
    matrix, rows = [], []
    for model_name, model in real:
        passed = total = 0.0
        for req in requirements:
            w = max(float(req.get("weight", 1)), 0.1)
            total += w
            if req.get("category") == "dori":
                status, ev = evaluate_dori_requirement(model_name, model, req)
                kind = "optik motor"
            else:
                status, ev = evaluate_rule_requirement(model_name, model, req)
                kind = "broşür"
            if status == "Uyumlu":
                passed += w
            elif status == "Kısmi":
                passed += w * 0.5
            matrix.append({
                "profile_name": req.get("profile_name", tpl.get("name", "Şablon")),
                "requirement_id": req.get("id", ""), "requirement": req.get("requirement", ""),
                "camera_model": model_name, "status": status, "evidence": ev,
                "evidence_kind": kind, "standard_clause": req.get("standard_clause", ""),
                "confidence": req.get("confidence", 0.7), "spec_quote": req.get("spec_quote", ""),
            })
        score = round(passed / max(total, 1) * 100)
        rows.append({"profile_name": tpl.get("name", "Şablon"), "camera_model": model_name,
                     "score": score, "verdict": "Uyumlu" if score >= 82 else "Kısmi" if score >= 50 else "Uyumsuz",
                     "notes": f"{passed:g}/{total:g} ağırlık"})
    rows.sort(key=lambda r: r["score"], reverse=True)
    return {
        "profiles": [{"id": "T1", "name": tpl.get("name", "Şablon"), "description": ""}],
        "requirements": requirements, "matrix": matrix, "camera_scores": rows,
        "recommendation": f"Şablon “{tpl.get('name', '')}” — en yüksek: "
                          + (f"{rows[0]['camera_model']} ({rows[0]['score']}/100)" if rows else "model yok"),
        "ambiguities": [], "clarification_questions": [],
    }


def run_gemini_in_thread(
    parent_win: Any,          # tk.Widget; Tk is imported lazily so the core stays Tk-free
    api_request: urllib.request.Request,
    on_success: Any,
    on_failure: Any
):
    """Gemini API çağrısını arka plan thread'inde çalıştırır; ilerleme ve 429 retry yönetimi sunar."""
    import tkinter as tk
    from tkinter import messagebox, ttk

    progress_win = tk.Toplevel(parent_win)
    progress_win.title("Gemini Analizi")
    progress_win.geometry("400x150")
    progress_win.resizable(False, False)
    progress_win.grab_set()

    status_var = tk.StringVar(value="Gemini API'ye bağlanılıyor, lütfen bekleyin...")
    tk.Label(progress_win, textvariable=status_var, wraplength=360, pady=12).pack()
    pb = ttk.Progressbar(progress_win, mode="indeterminate", length=340)
    pb.pack(pady=(0, 10))
    pb.start(12)

    cancelled = [False]
    result_container = [None]
    error_container = [None]

    def cancel():
        cancelled[0] = True
        if progress_win.winfo_exists():
            progress_win.destroy()

    ttk.Button(progress_win, text="İptal", command=cancel).pack()
    progress_win.protocol("WM_DELETE_WINDOW", cancel)

    def worker():
        def post_status(msg):
            try:
                progress_win.after(0, lambda m=msg: status_var.set(m))
            except Exception:
                pass
        try:
            result_container[0] = call_gemini(api_request, on_status=post_status,
                                              is_cancelled=lambda: cancelled[0])
        except GeminiCancelled:
            return
        except Exception as exc:
            error_container[0] = exc

    def poll():
        if cancelled[0]:
            return
        if worker_thread.is_alive():
            progress_win.after(250, poll)
            return
        if not progress_win.winfo_exists():
            return
        progress_win.destroy()
        if cancelled[0]:
            return
        if error_container[0] is not None:
            messagebox.showwarning(
                "Gemini analizi başarısız",
                f"Gemini cevabı alınamadı veya JSON parse edilemedi:\n{error_container[0]}"
                "\n\nKurallı analiz çalıştırılıyor.",
            )
            on_failure()
        elif result_container[0] is not None:
            on_success(result_container[0])

    worker_thread = threading.Thread(target=worker, daemon=True)
    worker_thread.start()
    progress_win.after(250, poll)


def split_spec_profiles(spec_text: str) -> List[Dict[str, Any]]:
    """Camera profiles of a specification (see ``spec_profiles``): heading based first
    (sheets, ITEM / Lot / Tip headings, numbered camera sections), else the fixed / moving
    keyword split. Each profile carries ``id, name, text, expected_type, quantity``."""
    return split_profiles(spec_text)


def extract_lens_ranges_from_text(spec_text: str) -> List[Tuple[float, float]]:
    ranges = []
    seen = set()
    patterns = [
        r"(\d+(?:[.,]\d+)?)\s*mm\s*(?:ile|ila|-|–|—)\s*(?:minimum\s*|en\s+az\s*)?(\d+(?:[.,]\d+)?)\s*mm",
        r"(\d+(?:[.,]\d+)?)\s*(?:-|–|—|ile|ila)\s*(?:minimum\s*|en\s+az\s*)?(\d+(?:[.,]\d+)?)\s*mm",
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, spec_text, flags=re.IGNORECASE):
            low = float(match.group(1).replace(",", "."))
            high = float(match.group(2).replace(",", "."))
            if high < low:
                low, high = high, low
            if high <= 0 or high > 1000:
                continue
            key = (round(low, 3), round(high, 3))
            if key in seen:
                continue
            seen.add(key)
            ranges.append((low, high))
    return ranges


_RE_THERMAL_MODEL = re.compile(r"lwir|mwir|termal|thermal")
_RE_LWIR_BAND = re.compile(
    r"8\s*(?:µm|μm|um|mikron)?\s*[-–—]\s*14\s*(?:µm|μm|um|mikron)|lwir|uzun\s+dalga")
_RE_MP = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:mp|megapiksel|megapixel)\b")


def is_thermal_model(model: Dict[str, Any]) -> bool:
    """Library model sees in the thermal band (same fields the desktop library reads)."""
    blob = " ".join(str(model.get(k, "")) for k in
                    ("sensor_name", "camera_type", "model_name", "resolution_name")).casefold()
    return bool(_RE_THERMAL_MODEL.search(blob))


def _positive_floats(pattern: str, text: str) -> List[float]:
    return [v for v in (float(m.group(1).replace(",", ".")) for m in re.finditer(pattern, text)) if v > 0]


def _wdr_db_values(text: str) -> List[float]:
    """dB values written next to a WDR / HDR keyword (same line, a few words around it) -
    a bare "NN dB" elsewhere is an S/N ratio or an audio level, not dynamic range."""
    values: List[float] = []
    for line in text.splitlines():
        for kw in re.finditer(r"wdr|hdr", line):
            window = line[max(0, kw.start() - 20):kw.end() + 90]
            values.extend(float(v) for v in re.findall(r"(\d{2,3})\s*db", window) if 60 <= float(v) <= 200)
    return values


def _conflict(quantity: str, unit: str, values: List[Any]) -> Optional[Dict[str, Any]]:
    """Several different values of one quantity in one profile: a contradiction to ask about."""
    distinct = sorted({round(float(v), 4) for v in values})
    if len(distinct) < 2:
        return None
    return {"quantity": quantity, "unit": unit, "values": distinct}


def _resolution_mp(text: str) -> Optional[float]:
    """Highest megapixel figure on a line that talks about resolution / sensor."""
    values = _resolution_values(text)
    return max(values) if values else None


def _resolution_values(text: str) -> List[float]:
    """Every megapixel figure on lines that talk about resolution / sensor."""
    found: List[float] = []
    for line in text.splitlines():
        if not re.search(r"çözünürlük|resolution|megapiksel|megapixel|\bmp\b|\b4\s*k\b|sensör|sensor|cmos", line):
            continue
        values = [float(m.group(1).replace(",", ".")) for m in _RE_MP.finditer(line)]
        if re.search(r"\b4\s*k\b|3840\s*[x×]\s*2160", line):
            values.append(8.0)
        if re.search(r"full\s*hd|1920\s*[x×]\s*1080", line):
            values.append(2.0)
        found.extend(values)
    return found


_TYPE_LABELS = {
    "fixed": "Sabit kamera tipi",
    "moving": "Hareketli / PTZ kamera tipi",
    "ptz": "Hareketli / PTZ kamera tipi",
    "thermal": "Termal kamera (LWIR)",
    "dome": "Sabit dome kamera tipi",
    "bullet": "Sabit bullet kamera tipi",
    "fisheye": "Sabit 360° fisheye kamera tipi",
}


def extract_rule_requirements(
    spec_text: str,
    profile_id: str = "P1",
    profile_name: str = "Genel kamera isterleri",
    expected_type: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Requirements of ONE camera profile. Every value comes from ``spec_text`` only
    (the caller passes the profile's own text); thermal profiles carry no lux / IR /
    WDR requirement and get LWIR band + thermal resolution instead."""
    text = spec_text.lower()
    if expected_type is None:
        profile_key = f"{profile_name}\n{text}".casefold()
        if re.search(r"\bsabit\b|fixed|bullet", profile_key):
            expected_type = "fixed"
        elif re.search(r"\bhareketli\b|\bptz\b|speed\s*dome|pan\s*/?\s*tilt|pan\s+tilt", profile_key):
            expected_type = "moving"
    kind = type_kind(expected_type)
    thermal = kind == "thermal"

    requirements: List[Dict[str, Any]] = []
    req_id = 1

    def add(category: str, requirement: str, weight: float, **extra: Any) -> None:
        nonlocal req_id
        req = {"id": f"{profile_id}-R{req_id}", "profile_id": profile_id, "profile_name": profile_name,
               "category": category, "requirement": requirement}
        req.update(extra)
        if req.get("conflict") is None:
            req.pop("conflict", None)
        req["weight"] = weight
        requirements.append(req)
        req_id += 1

    if expected_type:
        add("camera_type", _TYPE_LABELS.get(expected_type, "Kamera tipi"), 4, value=expected_type)

    lens_ranges = extract_lens_ranges_from_text(spec_text)
    if lens_ranges:
        mode = "zoom_cover" if kind == "moving" else "any_cover"
        if mode == "zoom_cover":
            target = max(lens_ranges, key=lambda item: item[1])
            lens_text = f"Hareketli kamerada lens/zoom aralığı en az {target[0]:g}-{target[1]:g} mm"
        else:
            lens_text = ("Termal kamerada lens aralığı " if thermal else "Sabit kamerada lens aralığı ") + " veya ".join(
                f"{low:g}-{high:g} mm" for low, high in lens_ranges
            )
        add("lens_range", lens_text, 4, ranges=lens_ranges, mode=mode,
            conflict={"quantity": "lens aralığı", "unit": "mm",
                      "values": [f"{lo:g}-{hi:g}" for lo, hi in lens_ranges]} if len(lens_ranges) > 1 else None)

    if thermal:
        if _RE_LWIR_BAND.search(text):
            add("thermal_band", "Termal dedektör LWIR (8-14 µm) spektral bantta", 3, value="LWIR")
        res = re.search(r"(\d{3,4})\s*[x×]\s*(\d{3,4})", "\n".join(
            ln for ln in text.splitlines() if re.search(r"termal|thermal|çözünürlük|resolution|dedekt", ln)))
        if res:
            w, h = int(res.group(1)), int(res.group(2))
            add("thermal_resolution", f"Termal çözünürlük en az {w}x{h} piksel", 3, value={"w": w, "h": h})
    else:
        mp_all = _resolution_values(text)
        mp = max(mp_all) if mp_all else None
        n_before = len(requirements)
        if mp is not None and mp >= 8:
            add("resolution", "En az 4K / 8MP çözünürlük", 3, value=mp)
        elif mp is not None and mp == 2:
            add("resolution", "En az Full HD / 2MP çözünürlük", 2, value=mp)
        elif mp is not None and mp > 0:
            add("resolution", f"En az {mp:g} MP çözünürlük", 2, value=mp)
        if len(requirements) > n_before:
            conflict = _conflict("çözünürlük", "MP", mp_all)
            if conflict:
                requirements[-1]["conflict"] = conflict

    # BUGFIX: "ir" had no \b, so it matched inside any Turkish verb ending
    # in "-ebilir"/"-abilir" ("yapılabilir", "sağlanır" -> "...ilir" has
    # "ir")  -- extremely common in spec prose -- turning an unrelated
    # sentence with a nearby distance into a fabricated IR requirement.
    if not thermal:
        ir_values = [
            float(match.group(1).replace(",", "."))
            for match in re.finditer(
                r"(?:\bir\b|ayd[ıi]nlatma).{0,140}?(\d+(?:[.,]\d+)?)\s*(?:metre|m)(?![a-zçğıöşü])", text)
        ]
        if ir_values:
            add("ir", f"IR aydınlatma mesafesi en az {max(ir_values):g} m", 2, value=max(ir_values),
                conflict=_conflict("IR aydınlatma mesafesi", "m", ir_values))

        # A zero ("0 Lux" of a thermal column) is "no light needed", never a colour requirement.
        colour = (_positive_floats(r"(\d+(?:[.,]\d+)?)\s*lux\s*\(?\s*(?:renkli|colou?r)", text)
                  + _positive_floats(r"renkli[^.\n|]{0,30}?(\d+(?:[.,]\d+)?)\s*lux", text))
        lux_values = colour or _positive_floats(r"(\d+(?:[.,]\d+)?)\s*lux", text)
        if lux_values:
            strictest = min(lux_values)
            label = f"Renkli minimum ışık hassasiyeti en fazla {strictest:g} lux"
            distinct = sorted(set(lux_values))
            if len(distinct) > 1:
                label += " (şartnamede " + " / ".join(f"{v:g}" for v in distinct) + " lux geçiyor; en sıkısı alındı)"
            add("lux", label, 2, value=strictest, conflict=_conflict("renkli min. aydınlatma", "lux", lux_values))

    if re.search(r"\bip\s*66\b|ip66|su\s+geçirmez", text):
        add("environment_ip", "Dış ortam için IP66 / su geçirmez koruma", 2, value="IP66")

    # BUGFIX: this used to collect every degree-marked number in the WHOLE
    # document (FOV/tilt/pan angles are also written "90°" etc.) and fire as
    # long as the word "sıcak" appeared *anywhere* in the spec, with no
    # positional relation between the two. Scope the numbers to sentences
    # that actually mention "sıcak..." (sıcaklık/soğuk ortam/sıcak iklim),
    # sentence-bounded like the DORI distance windows in compliance_optics.py.
    temp_values: List[float] = []
    for sentence in re.split(r"[.\n]", text):
        if re.search(r"s[ıi]cak", sentence):
            temp_values.extend(
                float(m.group(1).replace(",", "."))
                for m in re.finditer(r"([-+]?\d+(?:[.,]\d+)?)\s*(?:°|derece|santigrat)", sentence)
            )
    if len(temp_values) >= 2:
        add("temperature", f"Çalışma sıcaklığı {min(temp_values):g} ile {max(temp_values):g} °C aralığını kapsamalı", 1,
            value={"min": min(temp_values), "max": max(temp_values)})

    # 1. WDR / HDR (the keyword must be near the number, see _wdr_db_values)
    if not thermal:
        wdr_values = _wdr_db_values(text)
        if wdr_values:
            req_wdr = max(wdr_values)
            add("wdr", f"Gelişmiş dinamik aralık en az {req_wdr:g} dB WDR / HDR", 2, value=req_wdr,
                conflict=_conflict("WDR dinamik aralığı", "dB", wdr_values))
        elif "wdr" in text or "hdr" in text or "dinamik aralık" in text:
            add("wdr", "WDR / HDR (Geniş Dinamik Aralık) desteği", 2, value=120.0)

    # 2. Vandal / IK Rating
    if re.search(r"ik\s*10|ik10|vandal|darbeye\s+dayanıklı", text):
        add("environment_ik", "Vandalizm / Darbeye dayanıklı IK10 koruma", 2, value="IK10")
    elif re.search(r"ik\s*0?8|ik08", text):
        add("environment_ik", "En az IK08 darbe koruması", 1, value="IK08")

    # 3. FPS (Kare hızı): the highest figure the profile demands
    fps_values = [float(v) for v in re.findall(r"(\d{2,3})\s*fps", text)]
    if fps_values:
        target_fps = max(fps_values)
        add("fps", f"En az {target_fps:g} fps akış hızı", 2, value=target_fps,
            conflict=_conflict("kare hızı", "fps", fps_values))

    # 4. Sensör Boyutu
    sensor_match = None if thermal else re.search(r"1\s*/\s*(1\.(?:2|8)|2\.(?:7|8)|3)\s*(?:inç|inch|\")?", text)
    if sensor_match:
        req_sensor = f"1/{sensor_match.group(1)}\""
        add("sensor_size", f"En az {req_sensor} sensör boyutu", 2, value=req_sensor)

    # 4b. Panoramic field of view (fisheye)
    if expected_type == "fisheye" and re.search(r"360\s*(?:°|derece|degree)?", text):
        add("fov", "Yatay görüş alanı 360° (fisheye / panoramik)", 4, value=360)

    # 5. AI / Gelişmiş Analitikler
    if re.search(r"sınır\s+ihlali|çevre\s+koruma|geçiş|perimeter|line\s*crossing|intrusion", text):
        add("analytics_ai", "Çevre Güvenliği / Sınır & Bölge İhlali Analitiği", 2, type="perimeter")

    if re.search(r"insan\s*/?\s*araç|hedef\s+sınıflandırma|target\s+classification|human\s*/?\s*vehicle", text):
        add("analytics_ai", "İnsan / Araç Ayrımı & Yapay Zeka Sınıflandırma", 2, type="classification")

    if re.search(r"kişi\s+sayma|insan\s+sayma|people\s+counting", text):
        add("analytics_ai", "Kişi Sayma / Yoğunluk Analitiği", 2, type="counting")

    # 6. MicroSD / Depolama
    if re.search(r"sd\s*kart|microsd|dahili\s+hafıza|kart\s+yuvası|memory\s+card", text):
        add("storage", "MicroSD / Dahili Hafıza Kart Yuvası Desteği", 1)

    # 7. Ses / Alarm
    if re.search(r"\bses\b|mikrofon|audio|alarm", text):
        add("audio_alarm", "Ses (Audio) / Alarm Girdi-Çıktı Arayüzü", 1)

    # 8. Codec
    if re.search(r"h\.?265\+?|smart\s*codec", text):
        add("codec", "H.265 / H.265+ Yüksek Verimli Sıkıştırma", 1)

    return requirements


_RE_FORM_FISHEYE = re.compile(r"fish\s*-?\s*eye|balık\s*gözü|panoram|\b360\b")
_RE_FORM_PTZ = re.compile(r"\bptz\b|speed\s*dome|hız\s*kubbe")
_RE_FORM_DOME = re.compile(r"\bdome\b|kubbe")
_RE_FORM_BULLET = re.compile(r"\bbullet\b")


def model_form_factor(model: Dict[str, Any]) -> Optional[str]:
    """'fisheye' | 'ptz' | 'dome' | 'bullet' read from the model's own words: camera_type
    first, then model name, then the brochure summary. None when none of them says."""
    for key in ("camera_type", "kamera_tipi", "model_name", "product_name", "ozet_paragraf", "overview"):
        low = str(model.get(key, "")).casefold()
        if not low:
            continue
        for form, rx in (("fisheye", _RE_FORM_FISHEYE), ("ptz", _RE_FORM_PTZ),
                         ("bullet", _RE_FORM_BULLET), ("dome", _RE_FORM_DOME)):
            if rx.search(low):
                return form
    return None


def _wide_fov(model: Dict[str, Any]) -> bool:
    try:
        return float(model.get("horizontal_fov_deg") or 0) >= 180.0
    except (TypeError, ValueError):
        return False


def _profile_candidates(profile: Dict[str, Any], items: List[Tuple[str, Dict[str, Any]]]
                        ) -> Tuple[List[Tuple[str, Dict[str, Any]]], str]:
    """Library models a profile may be scored against. A heading-typed profile only sees
    models of its own kind (thermal -> thermal, PTZ -> visible PTZ, dome / bullet / fisheye /
    fixed -> visible fixed); an empty result is reported, never widened to all models."""
    kind = type_kind(profile.get("expected_type"))
    if profile.get("source") != "heading" or kind is None:
        return items, ""
    if kind == "thermal":
        picked = [(n, m) for n, m in items if is_thermal_model(m)]
        label = "termal"
    elif kind == "moving":
        picked = [(n, m) for n, m in items if is_ptz_camera(m) and not is_thermal_model(m)]
        label = "görünür bant PTZ"
    elif profile.get("expected_type") == "fisheye":
        picked = [(n, m) for n, m in items
                  if not is_ptz_camera(m) and not is_thermal_model(m)
                  and (model_form_factor(m) == "fisheye" or _wide_fov(m))]
        if not picked:
            return [], "Kütüphanede fisheye / 360° model yok; puanlanmadı."
        return picked, ""
    else:
        picked = [(n, m) for n, m in items if not is_ptz_camera(m) and not is_thermal_model(m)]
        label = "görünür bant sabit"
    if not picked:
        return [], f"Kütüphanede bu profile uygun ({label}) model yok; puanlanmadı."
    return picked, ""


def rule_based_compliance(spec_text: str, camera_library: Dict[str, Any]) -> Dict[str, Any]:
    profiles = split_spec_profiles(spec_text)
    all_requirements = []
    matrix = []
    profile_rows = []
    profile_info: List[Dict[str, Any]] = []

    items = [(name, model) for name, model in camera_library.items() if model]
    real_items = [(name, model) for name, model in items if model.get("stock_code")]
    compliance_cameras = real_items or items

    for profile in profiles:
        etype = profile.get("expected_type")
        # A profile only ever reads its own text (plus the common clauses): a profile
        # that yields nothing says so instead of borrowing another camera's requirements.
        requirements = extract_rule_requirements(profile["text"], profile["id"], profile["name"], etype)
        dori_reqs = extract_dori_requirements(profile["text"], profile["id"], profile["name"],
                                              thermal=type_kind(etype) == "thermal")
        requirements = list(requirements) + dori_reqs

        for req in requirements:
            req.setdefault("confidence", 0.85 if _is_quantified(req) else 0.55)
            if "standard_clause" not in req:
                ref, desc = clause_for(req.get("category", "other"))
                req["standard_clause"] = ref
                req["standard_desc"] = desc
        all_requirements.extend(requirements)

        candidates, note = _profile_candidates(profile, compliance_cameras)
        if not requirements:
            note = note or "Bu profil için ölçülebilir ister çıkarılamadı; puanlanmadı."
            candidates = []
        first_row = len(profile_rows)

        for model_name, model in candidates:
            if not model:
                continue
            passed = 0.0
            partial = 0.0
            not_found = 0.0
            blocker = False
            total_weight = sum(max(float(req.get("weight", 1)), 0.1) for req in requirements) or 1.0
            for requirement in requirements:
                weight = max(float(requirement.get("weight", 1)), 0.1)
                if requirement.get("category") == "dori":
                    status, evidence = evaluate_dori_requirement(model_name, model, requirement)
                    evidence_kind = "optik motor"
                else:
                    status, evidence = evaluate_rule_requirement(model_name, model, requirement)
                    evidence_kind = "broşür"
                if status == "Uyumlu":
                    passed += weight
                elif status == "Kısmi":
                    partial += weight
                elif status == "Bulunamadı":
                    not_found += weight
                elif status == "Uyumsuz" and requirement.get("category") in ("camera_type", "dori"):
                    blocker = True
                matrix.append(
                    {
                        "profile_id": profile["id"],
                        "profile_name": profile["name"],
                        "requirement_id": requirement["id"],
                        "requirement": requirement["requirement"],
                        "camera_model": model_name,
                        "status": status,
                        "evidence": evidence,
                        "evidence_kind": evidence_kind,
                        "spec_quote": requirement.get("spec_quote", ""),
                        "standard_clause": requirement.get("standard_clause", ""),
                        "confidence": requirement.get("confidence", 0.6),
                    }
                )
            score = round(((passed + partial * 0.5 + not_found * 0.15) / total_weight) * 100)
            if blocker:
                score = min(score, 40)
                verdict = "Uyumsuz"
            else:
                verdict = "Uyumlu" if score >= 82 else "Kısmi" if score >= 50 else "Uyumsuz"
            profile_rows.append(
                {
                    "profile_id": profile["id"],
                    "profile_name": profile["name"],
                    "camera_model": model_name,
                    "score": score,
                    "verdict": verdict,
                    "notes": f"{passed:g}/{total_weight:g} ağırlık tam uyumlu, {partial:g} kısmi, {not_found:g} bulunamadı.",
                }
            )
        own_rows = sorted(profile_rows[first_row:], key=lambda item: item["score"], reverse=True)
        best = own_rows[0] if own_rows else None
        profile_info.append({
            "id": profile["id"], "name": profile["name"], "description": "",
            "expected_type": etype, "quantity": profile.get("quantity"),
            "requirement_count": len(requirements), "candidate_count": len(candidates),
            "best_model": best["camera_model"] if best else "",
            "best_score": best["score"] if best else None,
            "note": note,
        })

    if not all_requirements:
        all_requirements = [
            {
                "id": "R1",
                "profile_id": "P1",
                "profile_name": "Genel kamera isterleri",
                "category": "other",
                "requirement": "Kurallı analiz ölçülebilir ister çıkaramadı; Gemini ile analiz önerilir.",
                "weight": 1,
            }
        ]

    parts = []
    for info in profile_info:
        qty = f" ({info['quantity']} adet)" if info["quantity"] else ""
        if info["best_model"]:
            parts.append(f"{info['name']}{qty}: {info['best_model']} ({info['best_score']}/100)")
        else:
            parts.append(f"{info['name']}{qty}: {info['note'] or 'uygun model yok'}")
    recommendation = "En yüksek kurallı skorlar: " + ("; ".join(parts) if parts else "model yok")

    ambiguities = find_ambiguities(spec_text)
    for req in all_requirements:
        conflict = req.get("conflict")
        if not conflict:
            continue
        vals = [v if isinstance(v, str) else f"{v:g}" for v in conflict["values"]]
        joined = " / ".join(vals) if conflict["unit"] == "mm" and len(vals) > 2 else " ve ".join(
            [", ".join(vals[:-1]), vals[-1]] if len(vals) > 2 else vals)
        unit = "" if conflict["unit"] == "mm" else f" {conflict['unit']}"
        pname = req.get("profile_name", "")
        ambiguities.append({
            "term": conflict["quantity"],
            "quote": req["requirement"],
            "clarification": f"{pname}: {conflict['quantity']} için {joined}{unit} — hangisi bağlayıcı?",
            "profile_id": req.get("profile_id", ""),
        })

    return {
        "profiles": profile_info,
        "requirements": all_requirements,
        "matrix": matrix,
        "camera_scores": sorted(profile_rows, key=lambda item: item["score"], reverse=True),
        "recommendation": recommendation,
        "ambiguities": ambiguities,
        "clarification_questions": [a["clarification"] for a in ambiguities],
    }


def _is_quantified(req: Dict[str, Any]) -> bool:
    if req.get("ranges") or isinstance(req.get("value"), (int, float)) or req.get("required_ppm"):
        return True
    return bool(re.search(r"\d", str(req.get("requirement", ""))))


def evaluate_rule_requirement(model_name: str, model: Dict[str, Any], requirement: Dict[str, Any]) -> Tuple[str, str]:
    category = requirement.get("category")
    focal_min = float(model.get("focal_min_mm", 2.8))
    focal_max = float(model.get("focal_max_mm", focal_min))
    if focal_max < focal_min:
        focal_min, focal_max = focal_max, focal_min
    ir_range = float(model.get("ir_range_m", 0.0))
    min_lux = float(model.get("min_lux", 0.01))
    cam_type = str(model.get("camera_type", "")).casefold()

    if category == "camera_type":
        expected = requirement.get("value")
        if expected in ("thermal", "ptz", "dome", "bullet", "fisheye"):
            moving = is_ptz_camera(model)
            if expected == "thermal":
                if is_thermal_model(model):
                    return "Uyumlu", f"Termal bantta çalışan model ({model.get('sensor_name') or cam_type})."
                return "Uyumsuz", "Termal kamera isteniyor ancak model görünür bant."
            if expected == "ptz":
                if moving:
                    return "Uyumlu", f"Kamera tipi PTZ/hareketli ({cam_type or 'PTZ'})."
                return "Uyumsuz", f"PTZ / speed dome isteniyor ancak model sabit ({cam_type or 'Sabit'})."
            form = "ptz" if moving else model_form_factor(model)
            wide = _wide_fov(model)
            if expected == "fisheye" and wide and form in (None, "dome", "fisheye"):
                form = "fisheye"
            want_tr = {"dome": "dome", "bullet": "bullet", "fisheye": "fisheye / 360°"}[expected]
            if form == expected:
                return "Uyumlu", f"Form faktörü {want_tr} ({model.get('camera_type') or model.get('model_name')})."
            if form is None:
                return "Bulunamadı", (f"{want_tr} form faktörü isteniyor; kamera tipi / model adı / özette "
                                      "form faktörü yazılı değil.")
            names = {"ptz": "PTZ / speed dome", "dome": "dome", "bullet": "bullet", "fisheye": "fisheye"}
            return "Uyumsuz", f"{want_tr} isteniyor ancak model {names[form]} ({model.get('camera_type') or model.get('model_name')})."
        is_moving = bool(re.search(r"ptz|speed\s*dome|hareketli|pan\s*/?\s*tilt", cam_type))
        if expected == "fixed":
            if not is_moving:
                return "Uyumlu", f"Kamera tipi sabit/varifokal ({cam_type or 'Sabit'})."
            return "Uyumsuz", f"Sabit kamera isteniyor ancak model PTZ/hareketli ({cam_type})."
        if expected == "moving":
            if is_moving:
                return "Uyumlu", f"Kamera tipi PTZ/hareketli ({cam_type})."
            return "Uyumsuz", f"Hareketli kamera isteniyor ancak model sabit ({cam_type or 'Sabit'})."

    if category == "lens_range":
        ranges = requirement.get("ranges", [])
        mode = requirement.get("mode", "any_cover")
        if mode == "zoom_cover" and ranges:
            target_low, target_high = max(ranges, key=lambda item: item[1])
            if focal_min <= target_low and focal_max >= target_high:
                return "Uyumlu", f"Lens aralığı {focal_min:g}-{focal_max:g} mm, istenen {target_low:g}-{target_high:g} mm aralığını kapsıyor."
            if focal_max >= target_high:
                return "Kısmi", f"Max odak {focal_max:g} mm yeterli ancak min odak {focal_min:g} mm geniş açıda kalıyor."
            return "Uyumsuz", f"Lens aralığı {focal_min:g}-{focal_max:g} mm, istenen {target_low:g}-{target_high:g} mm aralığı için yetersiz."

        for low, high in ranges:
            if focal_min <= low and focal_max >= high:
                return "Uyumlu", f"Model lens aralığı {focal_min:g}-{focal_max:g} mm, istenen {low:g}-{high:g} mm ile tam uyumlu."
            if (focal_min <= high and focal_max >= low) or (low <= focal_max <= high) or (low <= focal_min <= high):
                return "Kısmi", f"Model lens aralığı {focal_min:g}-{focal_max:g} mm, istenen {low:g}-{high:g} mm ile kısmen kesişiyor."
        return "Uyumsuz", f"Model lens aralığı {focal_min:g}-{focal_max:g} mm."

    if category == "resolution":
        res_name = str(model.get("resolution_name", ""))
        if not res_name:
            return "Bulunamadı", "Broşür veritabanında çözünürlük bilgisi bulunamadı."
        want_mp = requirement.get("value")
        have_mp = re.search(r"(\d+(?:[.,]\d+)?)\s*MP", res_name)
        if isinstance(want_mp, (int, float)) and have_mp and want_mp not in (2, 8):
            got = float(have_mp.group(1).replace(",", "."))
            if got >= want_mp:
                return "Uyumlu", f"Çözünürlük {res_name} (istenen en az {want_mp:g} MP)."
            if got >= want_mp / 2:
                return "Kısmi", f"İstenen {want_mp:g} MP, mevcut {res_name}."
            return "Uyumsuz", f"Çözünürlük {res_name}, istenen {want_mp:g} MP."
        if "8 MP" in requirement.get("requirement", ""):
            if "8 MP" in res_name or "12 MP" in res_name:
                return "Uyumlu", f"Çözünürlük {res_name} (8MP/4K desteği)."
            if "4 MP" in res_name or "5 MP" in res_name:
                return "Kısmi", f"İstenen 8MP, mevcut {res_name}."
            return "Uyumsuz", f"Çözünürlük {res_name}."
        if "2 MP" in res_name or "4 MP" in res_name or "5 MP" in res_name or "8 MP" in res_name or "12 MP" in res_name:
            return "Uyumlu", f"Çözünürlük {res_name}."
        return "Kısmi", f"Çözünürlük {res_name}."

    if category == "thermal_band":
        sensor = str(model.get("sensor_name", "")).upper()
        if "LWIR" in sensor:
            return "Uyumlu", f"Sensör LWIR bandında ({model.get('sensor_name')})."
        if "MWIR" in sensor:
            return "Uyumsuz", f"Sensör MWIR; LWIR (8-14 µm) isteniyor ({model.get('sensor_name')})."
        if is_thermal_model(model):
            return "Bulunamadı", "Termal model ama spektral bant broşür veritabanında yazılı değil."
        return "Uyumsuz", "Görünür bant model; LWIR isteniyor."

    if category == "thermal_resolution":
        want = requirement.get("value") or {}
        blob = f"{model.get('resolution_name', '')} {model.get('sensor_name', '')}"
        dims = re.search(r"(\d{3,4})\s*[x×]\s*(\d{3,4})", blob)
        if not dims:
            return "Bulunamadı", "Broşür veritabanında termal dedektör çözünürlüğü bulunamadı."
        w, h = int(dims.group(1)), int(dims.group(2))
        if w >= want.get("w", 0) and h >= want.get("h", 0):
            return "Uyumlu", f"Termal çözünürlük {w}x{h} >= {want.get('w')}x{want.get('h')}."
        return "Uyumsuz", f"Termal çözünürlük {w}x{h}, istenen {want.get('w')}x{want.get('h')}."

    if category == "fov":
        blob = " ".join(str(model.get(k, "")) for k in ("model_name", "camera_type", "ozet_paragraf")).casefold()
        if re.search(r"fish\s*-?\s*eye|balık\s*gözü|360", blob):
            return "Uyumlu", "Model fisheye / 360° olarak tanımlı."
        return "Bulunamadı", "Broşür veritabanında yatay görüş alanı (360°) bilgisi bulunamadı."

    if category == "ir":
        target = float(requirement.get("value", 0))
        if ir_range <= 0:
            return "Bulunamadı", "Broşür veritabanında IR aydınlatma mesafesi bilgisi bulunamadı."
        if ir_range >= target:
            return "Uyumlu", f"IR mesafesi {ir_range:g} m >= {target:g} m."
        if ir_range >= target * 0.7:
            return "Kısmi", f"IR mesafesi {ir_range:g} m, istenen {target:g} m."
        return "Uyumsuz", f"IR mesafesi {ir_range:g} m yetersiz."

    if category == "lux":
        target = float(requirement.get("value", 0.01))
        if "min_lux" not in model:
            return "Bulunamadı", "Broşür veritabanında minimum lux hassasiyeti bilgisi bulunamadı."
        if min_lux <= target:
            return "Uyumlu", f"Min lux {min_lux:g} <= {target:g}."
        if min_lux <= target * 2:
            return "Kısmi", f"Min lux {min_lux:g}, istenen {target:g}."
        return "Uyumsuz", f"Min lux {min_lux:g} yüksek."

    if category == "wdr":
        wdr_text = str(model.get("wdr", "")).casefold()
        if not wdr_text or wdr_text == "none":
            return "Bulunamadı", "Broşür veritabanında WDR / Geniş Dinamik Aralık bilgisi bulunamadı."
        target_db = float(requirement.get("value", 120.0))
        found_db = [float(m.group(1)) for m in re.finditer(r"(\d{2,3})\s*db", wdr_text)]
        model_db = max(found_db) if found_db else (120.0 if "wdr" in wdr_text or "hdr" in wdr_text else 0.0)
        if model_db >= target_db:
            return "Uyumlu", f"WDR desteği {model.get('wdr', 'Var')} ({model_db:g} dB >= {target_db:g} dB)."
        if model_db > 0 or "wdr" in wdr_text:
            return "Kısmi", f"WDR desteği {model.get('wdr', 'Var')}, istenen {target_db:g} dB."
        return "Uyumsuz", "WDR / Geniş Dinamik Aralık yetersiz."

    if category == "environment_ip":
        ip = str(model.get("ip_rating", "")).upper()
        if not ip:
            return "Bulunamadı", "Broşür veritabanında IP koruma sınıfı bilgisi bulunamadı."
        if "IP66" in ip or "IP67" in ip or "IP68" in ip:
            return "Uyumlu", f"IP koruma sınıfı {ip}."
        return "Kısmi", f"IP koruma sınıfı {ip}."

    if category == "environment_ik":
        ik = str(model.get("ik_rating", "")).upper()
        if not ik:
            return "Bulunamadı", "Broşür veritabanında IK darbe koruma sınıfı bilgisi bulunamadı."
        target_ik = str(requirement.get("value", "IK10"))
        if target_ik in ik or "IK10" in ik:
            return "Uyumlu", f"Darbe koruma sınıfı {ik}."
        return "Kısmi", f"Darbe koruması {ik}, istenen {target_ik}."

    if category == "fps":
        target_fps = float(requirement.get("value", 30))
        if "max_fps" not in model:
            return "Bulunamadı", "Broşür veritabanında kare hızı (fps) bilgisi bulunamadı."
        try:
            max_fps = float(model.get("max_fps", 30))
        except (ValueError, TypeError):
            return "Bulunamadı", "Broşür veritabanında geçerli fps bilgisi bulunamadı."
        if max_fps >= target_fps:
            return "Uyumlu", f"Akış hızı {max_fps:g} fps >= {target_fps:g} fps."
        return "Kısmi", f"Akış hızı {max_fps:g} fps, istenen {target_fps:g} fps."

    if category == "sensor_size":
        req_sensor = str(requirement.get("value", ""))
        sensor = str(model.get("sensor_name", ""))
        if not sensor:
            return "Bulunamadı", "Broşür veritabanında sensör boyutu bilgisi bulunamadı."
        if req_sensor and req_sensor in sensor:
            return "Uyumlu", f"Sensör boyutu {sensor}."
        return "Kısmi", f"Sensör boyutu {sensor}, istenen {req_sensor}."

    if category == "analytics_ai":
        notes = (
            str(model.get("ai_analytics", ""))
            + " "
            + str(model.get("basic_analytics", ""))
            + " "
            + str(model.get("perimeter_protection", ""))
            + " "
            + str(model.get("target_classification", ""))
            + " "
            + str(model.get("object_tracking", ""))
            + " "
            + str(model.get("people_counting", ""))
            + " "
            + str(model.get("analytics_notes", ""))
        ).casefold()
        if not notes.strip():
            return "Bulunamadı", "Broşür veritabanında AI analitik bilgisi bulunamadı."
        ai_type = requirement.get("type", "")
        if ai_type == "perimeter" and re.search(r"perimeter|sınır|çevre|geçiş|line|intrusion", notes):
            return "Uyumlu", f"Çevre güvenliği & sınır ihlali analitiği mevcut ({model.get('perimeter_protection') or 'Var'})."
        if ai_type == "classification" and re.search(r"human|vehicle|insan|araç|sınıf|target", notes):
            return "Uyumlu", f"İnsan/araç yapay zeka sınıflandırma mevcut ({model.get('target_classification') or 'Var'})."
        if ai_type == "counting" and re.search(r"count|sayma|yoğunluk|heat", notes):
            return "Uyumlu", f"Kişi sayma / yoğunluk analitiği mevcut ({model.get('people_counting') or 'Var'})."
        return "Kısmi", "Analitik özellikleri broşür notlarında mevcut ancak bu spesifik tür yazılmamış."

    if category == "storage":
        storage = (str(model.get("internal_storage", "")) + " " + str(model.get("network_storage", ""))).casefold()
        if not storage.strip():
            return "Bulunamadı", "Broşür veritabanında dahili depolama bilgisi bulunamadı."
        if re.search(r"sd|card|kart|gb|tb|slot|hafıza", storage):
            return "Uyumlu", f"Dahili depolama desteği mevcut ({model.get('internal_storage') or 'MicroSD desteği'})."
        return "Kısmi", f"Depolama bilgisi: {model.get('internal_storage')}."

    if category == "audio_alarm":
        audio = (str(model.get("audio_io", "")) + " " + str(model.get("built_in_audio", "")) + " " + str(model.get("alarm_io", ""))).casefold()
        if not audio.strip():
            return "Bulunamadı", "Broşür veritabanında ses/alarm arayüz bilgisi bulunamadı."
        if re.search(r"in|out|giriş|çıkış|mikrofon|mic|speaker|hoparlör|alarm|channel|kanal", audio):
            return "Uyumlu", f"Ses/Alarm arayüzü mevcut ({model.get('audio_io') or model.get('alarm_io') or 'Var'})."
        return "Kısmi", "Ses veya alarm bağlantısı kısmen belirtilmiş."

    if category == "codec":
        codec = (str(model.get("codec", "")) + " " + str(model.get("smart_codec", ""))).casefold()
        if not codec.strip():
            return "Bulunamadı", "Broşür veritabanında video codec bilgisi bulunamadı."
        if "h.265" in codec or "smart" in codec:
            return "Uyumlu", f"Sıkıştırma biçimi {model.get('codec') or 'H.265 / Smart Codec'}."
        return "Kısmi", f"Sıkıştırma biçimi {model.get('codec') or 'H.264'}."

    if category == "temperature":
        target = requirement.get("value", {})
        if "temperature_min_c" not in model:
            return "Bulunamadı", "Broşür veritabanında çalışma sıcaklığı bilgisi bulunamadı."
        try:
            t_min = float(model.get("temperature_min_c", -30))
            t_max = float(model.get("temperature_max_c", 60))
        except (ValueError, TypeError):
            return "Bulunamadı", "Broşür veritabanında geçerli sıcaklık bilgisi bulunamadı."
        if t_min <= target.get("min", -30) and t_max >= target.get("max", 60):
            return "Uyumlu", f"Çalışma sıcaklık aralığı {t_min:g}..{t_max:g} °C."
        return "Kısmi", f"Çalışma sıcaklık aralığı {t_min:g}..{t_max:g} °C."

    if category == "analytics":
        notes = (
            str(model.get("analytics_notes", ""))
            + " "
            + str(model.get("ai_analytics", ""))
            + " "
            + str(model.get("anpr_lpr", ""))
            + " "
            + str(model.get("face_detection", ""))
        ).casefold()
        if not notes.strip():
            return "Bulunamadı", "Broşür veritabanında analitik bilgisi bulunamadı."
        req_text = requirement.get("requirement", "").casefold()
        if ("plaka" in req_text and ("anpr" in notes or "lpr" in notes or "plaka" in notes)) or (
            "yüz" in req_text and ("yüz" in notes or "face" in notes)
        ):
            return "Uyumlu", "Analitik modülü ve broşür notları isterle örtüşüyor."
        return "Kısmi", "Analitik notları kısmen destekliyor."

    return "Bulunamadı", "Broşür veritabanında bu ister için veri bulunamadı."
