"""Standard-library UI template renderer and allowlisted static asset loader.

Security invariants:
- No external dependencies outside backend/requirements.lock.
- Strictly prohibits eval/exec.
- Restricts template, CSS, and JS file lookups to flat, allowlisted filenames
  inside their respective directories under backend/app/.
- Single-pass token substitution (%%TOKEN%%) where plain values are HTML-escaped
  automatically and only explicit SafeHTML fragments are rendered unescaped.
"""
from functools import lru_cache
import html
from pathlib import Path
import re
from typing import Any, Mapping

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

APP_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = (APP_DIR / "templates").resolve()
CSS_DIR = (APP_DIR / "static" / "css").resolve()
JS_DIR = (APP_DIR / "static" / "js").resolve()

ASSET_NAME_RE = re.compile(r"^[a-z0-9_]+\.(html|css|js)$")
ASSET_PLACEHOLDER_RE = re.compile(r"%%ASSET_(CSS|JS):([a-z0-9_]+\.(?:css|js))%%")
TOKEN_RE = re.compile(r"%%([A-Z0-9_]+)%%")

router = APIRouter(tags=["ui-assets"])


class SafeHTML(str):
    """Explicit wrapper marking a string as a trusted, already-escaped HTML fragment."""


def _resolve_safe_file(base_dir: Path, name: str, expected_suffix: str) -> Path:
    if not isinstance(name, str) or not ASSET_NAME_RE.fullmatch(name) or not name.endswith(expected_suffix):
        raise ValueError(f"Disallowed UI asset name: {name!r}")
    candidate = (base_dir / name).resolve()
    if candidate.parent != base_dir or not candidate.is_file():
        raise FileNotFoundError(f"UI asset not found: {name!r}")
    return candidate


@lru_cache(maxsize=64)
def load_css(name: str) -> str:
    return _resolve_safe_file(CSS_DIR, name, ".css").read_text(encoding="utf-8")


@lru_cache(maxsize=64)
def load_js(name: str) -> str:
    return _resolve_safe_file(JS_DIR, name, ".js").read_text(encoding="utf-8")


@lru_cache(maxsize=64)
def load_template(name: str) -> str:
    raw = _resolve_safe_file(TEMPLATES_DIR, name, ".html").read_text(encoding="utf-8")

    def _inject_asset(match: re.Match[str]) -> str:
        kind, asset_name = match.group(1), match.group(2)
        return load_css(asset_name) if kind == "CSS" else load_js(asset_name)

    return ASSET_PLACEHOLDER_RE.sub(_inject_asset, raw)


def render_template(name: str, context: Mapping[str, Any] | None = None) -> str:
    """Render a template in a single pass.

    - SafeHTML values are inserted without additional escaping.
    - All other values are converted to string and escaped with html.escape(..., quote=True).
    - Missing tokens raise KeyError to fail closed.
    """
    template_text = load_template(name)
    values = context or {}

    def _replace_token(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in values:
            raise KeyError(f"Missing template token %%{key}%% in {name}")
        val = values[key]
        if isinstance(val, SafeHTML):
            return str(val)
        if val is None:
            return ""
        return html.escape(str(val), quote=True)

    return TOKEN_RE.sub(_replace_token, template_text)


@router.get("/static/css/{name}", include_in_schema=False)
def get_css_asset(name: str) -> Response:
    try:
        content = load_css(name)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail="Static CSS asset not found") from exc
    return Response(
        content=content,
        media_type="text/css; charset=utf-8",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "public, max-age=3600",
        },
    )


@router.get("/static/js/{name}", include_in_schema=False)
def get_js_asset(name: str) -> Response:
    try:
        content = load_js(name)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail="Static JS asset not found") from exc
    return Response(
        content=content,
        media_type="application/javascript; charset=utf-8",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "public, max-age=3600",
        },
    )
