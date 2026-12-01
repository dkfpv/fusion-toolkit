"""Turn whatever the user pasted into a local CAD file plus whatever metadata the source knows.

Accepted sources:
  * LCSC / JLCPCB part number (``C2040``) or an lcsc.com / jlcpcb.com product link
    -> STEP model from EasyEDA's public component API, with manufacturer, MPN and package.
  * GrabCAD, TraceParts and other sign-in sites -> browser download (see ``browser``).
  * Any direct link to a .step/.stp/.zip/... file.
  * ``latest`` -> the newest CAD/ZIP file in ~/Downloads.
  * A local file or folder path.
"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import browser, downloads

USER_AGENT = "Mozilla/5.0 (compatible; fusion-toolkit/2.0)"
EASYEDA_COMPONENT_API = "https://easyeda.com/api/products/{code}/components?version=6.4.19.5"
EASYEDA_STEP_URL = "https://modules.easyeda.com/qAxj6KHrDKw4blvCG8QJPs7Y/{uuid}"
_LCSC_RE = re.compile(r"(?<![A-Za-z0-9])C\d{2,9}(?![\d])", re.IGNORECASE)


@dataclass
class Fetched:
    path: Path
    kind: str
    origin: str
    meta: dict[str, Any] = field(default_factory=dict)


def classify(source: str) -> str:
    s = source.strip()
    low = s.lower()
    if low == "latest":
        return "latest"
    if low.startswith(("http://", "https://")):
        host = (urllib.parse.urlparse(s).hostname or "").lower()
        if host.endswith(("lcsc.com", "jlcpcb.com", "easyeda.com")) and _LCSC_RE.search(s):
            return "lcsc"
        if browser.portal_for(s):
            return "portal"
        return "url"
    if re.fullmatch(r"[Cc]\d{2,9}", s):
        return "lcsc"
    return "local"


def lcsc_code(source: str) -> str | None:
    found = _LCSC_RE.findall(source)
    return found[-1].upper() if found else None  # LCSC/JLC links end with the part number


_CJK_SUFFIX = re.compile(r"\s*[(（][^()（）]*[\u3000-\u9fff][^()（）]*[)）]\s*$")


def _clean_name(value: Any) -> str:
    """EasyEDA appends the Chinese brand name: 'SAMSUNG(三星)' -> 'SAMSUNG'."""
    return _CJK_SUFFIX.sub("", str(value or "")).strip()


def _get(url: str, timeout: float = 45) -> tuple[bytes, str]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(), resp.headers.get("Content-Type", "")


def parse_easyeda_component(payload: Any, code: str) -> dict[str, Any]:
    """Extract the 3D model id and useful part metadata from an EasyEDA component record."""
    if not isinstance(payload, dict) or payload.get("success") is False:
        raise ValueError(f"EasyEDA has no component record for {code}.")
    result = payload.get("result") or {}
    if not isinstance(result, dict) or not result:
        raise ValueError(f"EasyEDA has no component record for {code}.")
    data = result.get("dataStr") or {}
    params = (data.get("head") or {}).get("c_para") or {} if isinstance(data, dict) else {}
    package = result.get("packageDetail") or {}
    pdata = package.get("dataStr") or {}
    model_uuid = model_title = None
    for shape in (pdata.get("shape") or []) if isinstance(pdata, dict) else []:
        if isinstance(shape, str) and shape.startswith("SVGNODE~"):
            try:
                attrs = json.loads(shape.split("~", 1)[1]).get("attrs", {})
            except ValueError:
                continue
            model_uuid = attrs.get("uuid") or attrs.get("modelUuid")
            model_title = attrs.get("title")
            if model_uuid:
                break
    if not model_uuid:
        raise ValueError(f"LCSC part {code} has no 3D model on EasyEDA.")
    lcsc = result.get("lcsc") or {}
    return {
        "lcsc": code,
        "name": str(result.get("title") or params.get("name") or code),
        "manufacturer": _clean_name(params.get("Manufacturer")),
        "mpn": params.get("Manufacturer Part") or "",
        "package": params.get("package") or package.get("title") or "",
        "description": str(result.get("description") or ""),
        "supplier": "LCSC",
        "supplier_url": lcsc.get("url") or f"https://www.lcsc.com/product-detail/{code}.html",
        "datasheet": params.get("link") or "",
        "easyeda_model_uuid": str(model_uuid),
        "easyeda_model_title": model_title or "",
    }


def fetch_lcsc(source: str, workdir: Path) -> Fetched:
    code = lcsc_code(source)
    if not code:
        raise ValueError("Enter an LCSC/JLC part number such as C2040, or its product link.")
    try:
        raw, _ = _get(EASYEDA_COMPONENT_API.format(code=code), timeout=30)
        meta = parse_easyeda_component(json.loads(raw.decode("utf-8", errors="replace")), code)
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Could not look up {code} on EasyEDA: {exc}") from exc
    model, _ = _get(EASYEDA_STEP_URL.format(uuid=urllib.parse.quote(meta["easyeda_model_uuid"])), timeout=60)
    if b"ISO-10303-21" not in model[:512]:
        raise ValueError(f"EasyEDA did not return a STEP model for {code}.")
    path = workdir / f"{code}.step"
    path.write_bytes(model)
    return Fetched(path, "lcsc", meta["supplier_url"], meta)


def fetch_url(url: str, workdir: Path, on_progress: Callable[[str], None] | None = None) -> Fetched:
    data, ctype = _get(url)
    if "text/html" in ctype.lower():
        # A product page, not a file: let the browser handle it.
        return Fetched(browser.download(url, workdir, on_progress), "browser", url)
    name = Path(urllib.parse.urlparse(url).path).name or "download.zip"
    path = workdir / name
    path.write_bytes(data)
    return Fetched(path, "url", url)


def portal_meta(url: str, site: str | None, title: str | None) -> dict[str, Any]:
    """Name a portal part after its page, not the file inside the download (often another language)."""
    meta: dict[str, Any] = {"supplier": browser.SITE_NAMES.get(site or "", site or ""), "supplier_url": url}
    query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    part_number = (query.get("PartNumber") or [""])[0].strip()  # TraceParts links carry it
    if part_number:
        meta["mpn"] = part_number
    title = " ".join((title or "").split())
    if part_number:  # TraceParts titles are long descriptions; the part number makes a usable name
        meta["name"] = part_number
        if title:
            meta["description"] = title
    elif title:
        meta["name"] = title
    return meta


def fetch(source: str, workdir: Path, on_progress: Callable[[str], None] | None = None) -> Fetched:
    source = source.strip().strip('"').strip("'")
    if not source:
        raise ValueError("Paste a part number, a link, a file path or 'latest'.")
    kind = classify(source)
    if kind == "lcsc":
        return fetch_lcsc(source, workdir)
    if kind == "portal":
        site = browser.portal_for(source)
        page: dict[str, Any] = {}
        path = browser.download(source, workdir, on_progress, info=page)
        return Fetched(path, site or "portal", source, portal_meta(source, site, page.get("title")))
    if kind == "url":
        return fetch_url(source, workdir, on_progress)
    if kind == "latest":
        path = downloads.latest_download()
        return Fetched(path, "local", str(path))
    path = Path(source).expanduser()
    if not path.exists():
        raise FileNotFoundError(f"File not found: {path}")
    return Fetched(path.resolve(), "local", str(path.resolve()))
