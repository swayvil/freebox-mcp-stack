"""Serveur MCP « youtube-transcript » : expose les transcripts YouTube à Claude."""

import html
import json
import os
import re
import tempfile
from pathlib import Path

import anyio
import yt_dlp
from fastmcp import FastMCP
from fastmcp.server.auth.oidc_proxy import OIDCProxy
from key_value.aio.stores.disk import DiskStore
from starlette.requests import Request
from starlette.responses import PlainTextResponse

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
CACHE_DIR = DATA_DIR / "cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# --- Authentification : OAuth 2.1 côté Claude, login délégué à Authelia ---
auth = OIDCProxy(
    config_url=os.environ["OIDC_CONFIG_URL"],          # https://auth.<DOMAIN>/.well-known/openid-configuration
    client_id=os.environ["OIDC_CLIENT_ID"],            # yt-mcp
    client_secret=os.environ["OIDC_CLIENT_SECRET"],    # secret en clair généré au §8
    base_url=os.environ["PUBLIC_BASE_URL"],            # https://yt.<DOMAIN>
    jwt_signing_key=os.environ["JWT_SIGNING_KEY"],     # openssl rand -hex 32
    client_storage=DiskStore(directory=str(DATA_DIR / "oauth")),
    # offline_access : Authelia délivre un jeton de rafraîchissement, ce qui permet
    # à Claude de renouveler sa connexion sans nouvelle authentification
    required_scopes=["openid", "offline_access"],
    # Page de consentement de FastMCP : affichée une seule fois, puis mémorisée
    require_authorization_consent="remember",
    # Seuls les clients Claude peuvent s'enregistrer
    allowed_client_redirect_uris=[
        "https://claude.ai/api/mcp/auth_callback",
        "https://claude.com/api/mcp/auth_callback",
    ],
)

mcp = FastMCP(
    name="youtube-transcript",
    instructions=(
        "Outils pour récupérer le transcript et les métadonnées d'une vidéo YouTube. "
        "Appelle get_transcript avec l'URL fournie, puis applique la demande de "
        "l'utilisateur (résumé, traduction, analyse) au texte obtenu."
    ),
    auth=auth,
)

# --- Utilitaires -------------------------------------------------------------

_ID_RE = re.compile(r"(?:v=|youtu\.be/|shorts/|embed/|live/)([A-Za-z0-9_-]{11})")
_TS_RE = re.compile(r"^(?:\d{2}:)?\d{2}:\d{2}\.\d{3}\s+-->")
_BASE_OPTS = {"quiet": True, "no_warnings": True, "noprogress": True, "skip_download": True}


def video_id(url_or_id: str) -> str:
    url_or_id = url_or_id.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", url_or_id):
        return url_or_id
    match = _ID_RE.search(url_or_id)
    if not match:
        raise ValueError(f"URL YouTube non reconnue : {url_or_id}")
    return match.group(1)


def watch_url(vid: str) -> str:
    return f"https://www.youtube.com/watch?v={vid}"


def format_date(yyyymmdd: str | None) -> str | None:
    """'20261129' → '2026-11-29'."""
    if not yyyymmdd or len(yyyymmdd) != 8:
        return yyyymmdd
    return f"{yyyymmdd[:4]}-{yyyymmdd[4:6]}-{yyyymmdd[6:]}"


def fetch_info(vid: str) -> dict:
    with yt_dlp.YoutubeDL(_BASE_OPTS) as ydl:
        return ydl.extract_info(watch_url(vid), download=False)


def _base(code: str) -> str:
    """'en-US' → 'en', 'fr-orig' → 'fr'."""
    return code.split("-")[0].lower()


def _find(tracks: dict, language: str, allow_orig: bool = True) -> str | None:
    """Code exact d'abord ('en'), puis variante régionale ('en-US', 'en-GB')."""
    if not language:
        return None
    if language in tracks:
        return language
    for code in tracks:
        if _base(code) == language and (allow_orig or not code.endswith("-orig")):
            return code
    return None


def video_language(info: dict, auto: dict) -> str:
    """Langue d'origine de la vidéo ('' si inconnue).

    Les vidéos doublées automatiquement par YouTube ont une piste audio par langue,
    et donc une piste de sous-titres « -orig » par langue : la première venue n'est
    pas forcément la langue d'origine. Ordre de recherche :
    1. la piste audio marquée « original » (format_note) : c'est la source la plus
       fiable, le champ `language` pouvant désigner une piste doublée ;
    2. le champ `language` de yt-dlp ;
    3. la piste audio que yt-dlp classe en tête (language_preference) ;
    4. l'unique piste automatique « -orig », s'il n'y en a qu'une.
    Sinon, langue inconnue : pick_track passe à l'anglais."""
    audio = [
        f for f in (info.get("formats") or [])
        if f.get("language") and f.get("acodec") not in (None, "none")
    ]
    originals = [f for f in audio if "original" in (f.get("format_note") or "").lower()]
    if originals:
        return _base(originals[0]["language"])
    if info.get("language"):
        return _base(info["language"])
    if audio:
        best = max(audio, key=lambda f: f.get("language_preference") or -1)
        if (best.get("language_preference") or -1) > 0:
            return _base(best["language"])
    origs = [code for code in auto if code.endswith("-orig")]
    if len(origs) == 1:
        return _base(origs[0])
    return ""


def pick_track(info: dict, lang: str | None) -> tuple[str, str] | None:
    """Choisit la piste de sous-titres, dans cet ordre :
    1. la langue demandée (`lang`), si des sous-titres manuels existent dans cette langue ;
    2. la langue de la vidéo : manuels, puis automatiques (reconnaissance vocale de YouTube) ;
    3. l'anglais : manuels, puis automatiques ;
    4. la première langue disponible : manuels, puis automatiques.
    La langue de la vidéo est déterminée par `video_language`."""
    manual = {k: v for k, v in (info.get("subtitles") or {}).items() if k != "live_chat"}
    auto = info.get("automatic_captions") or {}

    orig = video_language(info, auto)

    def in_language(language: str) -> tuple[str, str] | None:
        if not language:
            return None
        if code := _find(manual, language):
            return "manual", code
        if code := (f"{language}-orig" if f"{language}-orig" in auto else _find(auto, language)):
            return "auto", code
        return None

    if lang and (code := _find(manual, _base(lang))):
        return "manual", code
    for language in (orig, "en"):
        if track := in_language(language):
            return track
    if manual:
        return "manual", next(iter(manual))
    if auto:
        return "auto", next(iter(auto))
    return None


def download_vtt(vid: str, kind: str, code: str) -> str:
    with tempfile.TemporaryDirectory() as tmp:
        opts = {
            **_BASE_OPTS,
            "writesubtitles": kind == "manual",
            "writeautomaticsub": kind == "auto",
            "subtitleslangs": [code],
            "subtitlesformat": "vtt",
            "outtmpl": f"{tmp}/%(id)s.%(ext)s",
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([watch_url(vid)])
        files = list(Path(tmp).glob("*.vtt"))
        if not files:
            raise RuntimeError("YouTube n'a renvoyé aucun fichier de sous-titres.")
        return files[0].read_text(encoding="utf-8")


def parse_vtt(vtt: str) -> list[tuple[str, str]]:
    """WebVTT → [(horodatage, texte)], sans balises ni doublons
    (les sous-titres auto répètent la ligne précédente à chaque cue)."""
    segments: list[tuple[str, str]] = []
    current, previous = "", None
    for raw in vtt.splitlines():
        line = raw.strip()
        if _TS_RE.match(line):
            current = line.split(" -->")[0].split(".")[0]
            continue
        if not line or line == "WEBVTT" or line.startswith(("Kind:", "Language:", "NOTE")):
            continue
        text = html.unescape(re.sub(r"<[^>]+>", "", line)).strip()
        if text and text != previous:
            segments.append((current, text))
            previous = text
    return segments


MAX_CHARS_DEFAULT = 100_000  # marge sous la limite de ~150 000 caractères de Claude
MAX_CHARS_LIMIT = 120_000


def transcript_sync(
    url: str, lang: str | None, with_timestamps: bool, offset: int, max_chars: int
) -> dict:
    vid = video_id(url)
    cache_file = CACHE_DIR / f"{vid}_{lang or 'auto'}_v4.json"  # v4 : détection de la langue d'origine (vidéos doublées)

    if cache_file.exists():
        data = json.loads(cache_file.read_text(encoding="utf-8"))
    else:
        info = fetch_info(vid)
        track = pick_track(info, lang)
        if track is None:
            return {
                "video_id": vid,
                "title": info.get("title"),
                "error": "Aucun sous-titre disponible pour cette vidéo.",
            }
        kind, code = track
        segments = parse_vtt(download_vtt(vid, kind, code))
        data = {
            "video_id": vid,
            "title": info.get("title"),
            "channel": info.get("channel") or info.get("uploader"),
            "upload_date": format_date(info.get("upload_date")),
            "duration_seconds": info.get("duration"),
            "description": (info.get("description") or "")[:5000],
            "language": code,
            "source": "sous-titres manuels" if kind == "manual" else "sous-titres automatiques",
            "segments": segments,
        }
        cache_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    segments = data.pop("segments")
    separator = "\n" if with_timestamps else " "
    if with_timestamps:
        full = "\n".join(f"[{ts}] {txt}" for ts, txt in segments)
    else:
        full = " ".join(txt for _, txt in segments)

    # Pagination : on coupe sur une fin de mot (ou de ligne) pour ne rien tronquer
    total = len(full)
    offset = max(0, min(offset, total))
    max_chars = max(1_000, min(max_chars, MAX_CHARS_LIMIT))
    end = min(offset + max_chars, total)
    if end < total:
        cut = full.rfind(separator, offset, end)
        if cut > offset:
            end = cut

    if offset > 0:
        data.pop("description", None)  # déjà fournie avec la première page
    data["transcript"] = full[offset:end].strip()
    data["offset"] = offset
    data["total_chars"] = total
    data["next_offset"] = end if end < total else None
    return data


def metadata_sync(url: str) -> dict:
    info = fetch_info(video_id(url))
    return {
        "video_id": info.get("id"),
        "title": info.get("title"),
        "channel": info.get("channel") or info.get("uploader"),
        "upload_date": format_date(info.get("upload_date")),
        "duration_seconds": info.get("duration"),
        "description": (info.get("description") or "")[:5000],
        "chapters": [
            {"start_seconds": c.get("start_time"), "title": c.get("title")}
            for c in (info.get("chapters") or [])
        ],
        "manual_subtitle_languages": sorted(
            k for k in (info.get("subtitles") or {}) if k != "live_chat"
        ),
        "original_language": info.get("language"),
    }


# --- Outils MCP --------------------------------------------------------------

@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True})
async def get_transcript(
    url: str,
    lang: str | None = None,
    with_timestamps: bool = False,
    offset: int = 0,
    max_chars: int = MAX_CHARS_DEFAULT,
) -> dict:
    """Récupère le transcript d'une vidéo YouTube.

    Args:
        url: URL YouTube (youtube.com, youtu.be, shorts) ou identifiant de vidéo.
        lang: langue souhaitée (ex. "fr", "en"), utilisée si des sous-titres manuels
              existent dans cette langue. Sinon, et par défaut : la langue de la
              vidéo, puis l'anglais, puis la première langue disponible.
        with_timestamps: si vrai, préfixe chaque ligne par son horodatage [hh:mm:ss].
        offset: position de départ dans le transcript (pagination). 0 au premier appel.
        max_chars: nombre maximal de caractères renvoyés (1 000 à 120 000).

    Si `next_offset` n'est pas nul dans la réponse, le transcript continue :
    rappeler l'outil avec offset=next_offset pour obtenir la suite.
    """
    return await anyio.to_thread.run_sync(
        transcript_sync, url, lang, with_timestamps, offset, max_chars
    )


@mcp.tool(annotations={"readOnlyHint": True, "openWorldHint": True})
async def get_video_metadata(url: str) -> dict:
    """Titre, chaîne, durée, description, chapitres et langues de sous-titres d'une vidéo YouTube."""
    return await anyio.to_thread.run_sync(metadata_sync, url)


@mcp.custom_route("/health", methods=["GET"])
async def health(_: Request) -> PlainTextResponse:
    return PlainTextResponse("ok")


if __name__ == "__main__":
    mcp.run(transport="http", host="0.0.0.0", port=8000)  # endpoint MCP : /mcp
