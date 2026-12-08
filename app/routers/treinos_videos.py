from __future__ import annotations

import os
import re
import time
import urllib.parse
import urllib.request
import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Query

router = APIRouter(prefix="/treinos", tags=["Treinos"])

# Cache simples em memoria: { chave_normalizada: (timestamp_epoch, payload) }
_VIDEO_CACHE: Dict[str, tuple[float, Dict[str, Any]]] = {}
_CACHE_TTL_SEC = 60 * 60 * 6  # 6 horas


def _build_search_query(raw_q: str) -> str:
    cleaned = " ".join(raw_q.strip().split())
    lower = cleaned.lower()
    if any(k in lower for k in ("execucao", "execu??o", "como fazer", "tecnica", "t?cnica", "treino", "musculacao", "muscula??o")):
        return cleaned
    return f"{cleaned} execucao correta musculacao treino"


def _parse_iso8601_duration(iso_dur: str) -> str:
    if not iso_dur or not iso_dur.startswith("PT"):
        return ""
    hours = re.search(r"(\d+)H", iso_dur)
    mins = re.search(r"(\d+)M", iso_dur)
    secs = re.search(r"(\d+)S", iso_dur)
    h = int(hours.group(1)) if hours else 0
    m = int(mins.group(1)) if mins else 0
    s = int(secs.group(1)) if secs else 0
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


def _http_get_json(url: str, timeout_sec: float = 8.0) -> Optional[Dict[str, Any]]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "FitAI-Coach/1.0 (+https://fitai-coach-backend-47bv.onrender.com)",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _http_get_text(url: str, timeout_sec: float = 8.0) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1",
            "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except Exception:
        return ""


def _search_via_youtube_api(query_text: str, api_key: str, limit: int = 8) -> List[Dict[str, str]]:
    params = urllib.parse.urlencode({
        "part": "snippet",
        "q": query_text,
        "type": "video",
        "videoEmbeddable": "true",
        "maxResults": str(min(max(limit, 1), 15)),
        "relevanceLanguage": "pt",
        "key": api_key,
    })
    search_url = f"https://www.googleapis.com/youtube/v3/search?{params}"
    data = _http_get_json(search_url)
    if not data or not isinstance(data.get("items"), list):
        return []

    items = data["items"]
    video_ids = [
        str((it.get("id") or {}).get("videoId") or "").strip()
        for it in items
        if isinstance(it, dict) and str((it.get("id") or {}).get("videoId") or "").strip()
    ]

    durations_map: Dict[str, str] = {}
    if video_ids:
        v_params = urllib.parse.urlencode({
            "part": "contentDetails",
            "id": ",".join(video_ids),
            "key": api_key,
        })
        v_data = _http_get_json(f"https://www.googleapis.com/youtube/v3/videos?{v_params}")
        if v_data and isinstance(v_data.get("items"), list):
            for v_it in v_data["items"]:
                if not isinstance(v_it, dict):
                    continue
                vid = str(v_it.get("id") or "").strip()
                iso_d = str(((v_it.get("contentDetails") or {}).get("duration")) or "")
                if vid:
                    durations_map[vid] = _parse_iso8601_duration(iso_d)

    results: List[Dict[str, str]] = []
    for it in items:
        if not isinstance(it, dict):
            continue
        vid = str((it.get("id") or {}).get("videoId") or "").strip()
        if not vid:
            continue
        snip = it.get("snippet") if isinstance(it.get("snippet"), dict) else {}
        thumbs = snip.get("thumbnails") if isinstance(snip.get("thumbnails"), dict) else {}
        thumb_url = (
            str(((thumbs.get("high") or thumbs.get("medium") or thumbs.get("default")) or {}).get("url") or "")
            or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
        )
        results.append({
            "video_id": vid,
            "titulo": str(snip.get("title") or "Execucao de exercicio").strip(),
            "canal": str(snip.get("channelTitle") or "YouTube").strip(),
            "thumbnail_url": thumb_url,
            "duracao": durations_map.get(vid, ""),
        })
    return results


def _search_via_public_fallback(query_text: str, limit: int = 8) -> List[Dict[str, str]]:
    encoded = urllib.parse.quote_plus(query_text)

    # 1) Tenta APIs JSON publicas compativeis com YouTube (Piped / Invidious)
    piped_mirrors = [
        f"https://pipedapi.kavin.rocks/search?q={encoded}&filter=videos",
        f"https://pipedapi.adminforge.de/search?q={encoded}&filter=videos",
    ]
    for mirror_url in piped_mirrors:
        data = _http_get_json(mirror_url, timeout_sec=6.0)
        items = data.get("items") if isinstance(data, dict) else None
        if isinstance(items, list) and items:
            results: List[Dict[str, str]] = []
            for it in items:
                if not isinstance(it, dict):
                    continue
                raw_url = str(it.get("url") or "")
                m_vid = re.search(r"(?:v=|/watch\?v=|youtu\.be/)([a-zA-Z0-9_-]{11})", raw_url)
                vid = m_vid.group(1) if m_vid else ""
                if not vid:
                    continue
                dur_sec = it.get("duration")
                dur_str = ""
                if isinstance(dur_sec, int) and dur_sec > 0:
                    dur_str = f"{dur_sec // 60}:{dur_sec % 60:02d}"
                results.append({
                    "video_id": vid,
                    "titulo": str(it.get("title") or f"{query_text} (YouTube)").strip(),
                    "canal": str(it.get("uploaderName") or "YouTube").strip(),
                    "thumbnail_url": str(it.get("thumbnail") or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg").strip(),
                    "duracao": dur_str,
                })
                if len(results) >= limit:
                    break
            if results:
                return results

    # 2) Fallback secundario via HTML publico do YouTube
    urls = [
        f"https://www.youtube.com/results?search_query={encoded}&hl=pt-BR&gl=BR",
        f"https://m.youtube.com/results?search_query={encoded}&hl=pt-BR&gl=BR",
    ]
    found_ids: List[str] = []
    titles_by_id: Dict[str, str] = {}

    for u in urls:
        html = _http_get_text(u, timeout_sec=8.0)
        if not html:
            continue
        for m in re.finditer(r'"videoId"\s*:\s*"([a-zA-Z0-9_-]{11})"', html):
            vid = m.group(1)
            if vid not in found_ids:
                found_ids.append(vid)
            if vid not in titles_by_id:
                snippet_window = html[m.end() : m.end() + 400]
                t_match = re.search(r'"title"\s*:\s*\{\s*"runs"\s*:\s*\[\s*\{\s*"text"\s*:\s*"([^"]+)"', snippet_window)
                if t_match:
                    titles_by_id[vid] = t_match.group(1)
            if len(found_ids) >= max(limit, 8):
                break
        if found_ids:
            break

    results = []
    for vid in found_ids[:limit]:
        results.append({
            "video_id": vid,
            "titulo": titles_by_id.get(vid) or f"{query_text} (YouTube)",
            "canal": "YouTube",
            "thumbnail_url": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
            "duracao": "",
        })
    return results


@router.get("/videos")
def buscar_videos_treino(
    q: str = Query(..., min_length=2, description="Nome do exercicio para buscar video de execucao"),
    limit: int = Query(default=6, ge=1, le=12),
) -> Dict[str, Any]:
    raw_q = q.strip()
    if not raw_q:
        raise HTTPException(status_code=400, detail="Informe o nome do exercicio em ?q=")

    refined_query = _build_search_query(raw_q)
    cache_key = f"{refined_query.lower()}::{limit}"
    now = time.time()

    cached = _VIDEO_CACHE.get(cache_key)
    if cached and (now - cached[0]) < _CACHE_TTL_SEC:
        payload = dict(cached[1])
        payload["cached"] = True
        return payload

    api_key = (os.getenv("YOUTUBE_API_KEY") or "").strip()
    videos: List[Dict[str, str]] = []
    source = "youtube_fallback"

    if api_key:
        videos = _search_via_youtube_api(refined_query, api_key=api_key, limit=limit)
        if videos:
            source = "youtube_data_api_v3"

    if not videos:
        videos = _search_via_public_fallback(refined_query, limit=limit)
        if not videos and refined_query != raw_q:
            videos = _search_via_public_fallback(f"{raw_q} execucao", limit=limit)
        source = "youtube_fallback"

    payload = {
        "query": raw_q,
        "refined_query": refined_query,
        "source": source,
        "cached": False,
        "videos": videos,
    }
    if not videos:
        payload["debug_reason"] = (
            "youtube_api_key_missing_or_empty_results"
            if not api_key
            else "youtube_api_returned_empty"
        )
    else:
        _VIDEO_CACHE[cache_key] = (now, payload)
    return payload
