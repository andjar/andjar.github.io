#!/usr/bin/env python3
"""Sync scientific papers and outreach entries from the NVA (Sikt) public API.

Usage:
    python3 scripts/sync_nva.py
    python3 scripts/sync_nva.py --person-id 1164249 --dry-run
    python3 scripts/sync_nva.py --papers-only
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_PERSON_ID = "1164249"
NVA_SEARCH_URL = "https://api.nva.unit.no/search/resources"

PAPER_TYPES: dict[str, str] = {
    "AcademicArticle": "Article",
    "AcademicLiteratureReview": "Review",
    "JournalLetter": "Letter",
}

OUTREACH_TYPES: dict[str, str] = {
    "ConferenceLecture": "Oral presentation",
    "ConferencePoster": "Poster",
    "Lecture": "Lecture",
    "MediaInterview": "Media interview",
    "MediaParticipationInRadioOrTv": "Radio / TV",
}

LANGUAGE_MAP: dict[str, str] = {
    "http://lexvo.org/id/iso639-3/eng": "English",
    "http://lexvo.org/id/iso639-3/nob": "Norwegian",
    "http://lexvo.org/id/iso639-3/nno": "Norwegian",
    "http://lexvo.org/id/iso639-3/nor": "Norwegian",
}

# Coordinates for common conference cities so synced outreach entries appear on the Leaflet map.
CITY_COORDS: dict[str, tuple[float, float]] = {
    "trondheim": (63.4305, 10.3951),
    "oslo": (59.9139, 10.7522),
    "bergen": (60.3913, 5.3221),
    "stavanger": (58.9700, 5.7331),
    "tromsø": (69.6492, 18.9553),
    "tromso": (69.6492, 18.9553),
    "ålesund": (62.4722, 6.1495),
    "lillehammer": (61.1153, 10.4662),
    "kristiansand": (58.1599, 8.0182),
    "bodø": (67.2804, 14.4049),
    "uppsala": (59.8586, 17.6389),
    "stockholm": (59.3293, 18.0686),
    "gothenburg": (57.7089, 11.9746),
    "göteborg": (57.7089, 11.9746),
    "copenhagen": (55.6761, 12.5683),
    "københavn": (55.6761, 12.5683),
    "helsinki": (60.1699, 24.9384),
    "reykjavik": (64.1466, -21.9426),
    "erfurt": (50.9787, 11.0328),
    "berlin": (52.5200, 13.4050),
    "munich": (48.1351, 11.5820),
    "hamburg": (53.5511, 9.9937),
    "london": (51.5072, -0.1276),
    "edinburgh": (55.9533, -3.1883),
    "amsterdam": (52.3676, 4.9041),
    "rotterdam": (51.9244, 4.4777),
    "paris": (48.8566, 2.3522),
    "vienna": (48.2082, 16.3738),
    "zurich": (47.3769, 8.5417),
    "geneva": (46.2044, 6.1432),
    "barcelona": (41.3874, 2.1686),
    "madrid": (40.4168, -3.7038),
    "rome": (41.9028, 12.4964),
    "milan": (45.4642, 9.1900),
    "montreal": (45.5017, -73.5673),
    "montréal": (45.5017, -73.5673),
    "toronto": (43.6532, -79.3832),
    "boston": (42.3601, -71.0589),
    "new york": (40.7128, -74.0060),
    "san francisco": (37.7749, -122.4194),
    "tokyo": (35.6762, 139.6503),
    "rotorua": (-38.1368, 176.2497),
    "sydney": (-33.8688, 151.2093),
}

PLACEHOLDER_SUMMARIES = (
    "this talk demonstrates how to create a dynamic, map-based portfolio",
    "a brief summary of the paper for the list page.",
)

PLACEHOLDER_BODIES = (
    "to be written",
    "it was an honor to deliver the keynote at hugoconf",
)


def clean_text(text: str | None) -> str:
    """Strip HTML tags, unescape entities, and normalize whitespace."""
    if not text:
        return ""
    cleaned = re.sub(r"</?[a-zA-Z][a-zA-Z0-9-]*(?:\s+[^<>]*)?>", "", text)
    cleaned = html.unescape(cleaned)
    cleaned = cleaned.replace("\r\n", "\n").replace("\r", "\n")
    return cleaned.strip()


def clean_title(text: str | None) -> str:
    """Clean a publication title to a single line."""
    return re.sub(r"\s+", " ", clean_text(text)).strip()


def normalize_for_match(text: str) -> str:
    """Normalize a title for fuzzy equality matching."""
    text = unicodedata.normalize("NFKD", text.lower())
    return re.sub(r"[^a-z0-9]+", "", text)


def extract_doi(raw: str | None) -> tuple[str, str]:
    """Return (doi_code, external_url) from a raw NVA doi/url field."""
    if not raw:
        return "", ""
    val = raw.strip()
    m = re.search(r"(10\.\d{4,9}/[^\s\"'<>]+)", val, re.IGNORECASE)
    if m:
        doi = m.group(1).rstrip(".")
        return doi, ""
    if val.startswith(("http://", "https://")):
        return "", val
    return "", ""


def make_slug(title: str, max_len: int = 50) -> str:
    """Generate a URL-friendly ASCII slug from a title."""
    norm = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", norm.lower()).strip("-")
    if len(slug) > max_len:
        slug = slug[:max_len].rsplit("-", 1)[0]
    return slug or "untitled"


def make_summary(abstract: str, max_len: int = 240) -> str:
    """Build a short single-paragraph summary from an abstract."""
    if not abstract:
        return ""
    flat = re.sub(r"\s+", " ", abstract).strip()
    if len(flat) <= max_len:
        return flat
    # Try to end cleanly at a sentence boundary within max_len.
    cutoff = flat[:max_len]
    last_period = cutoff.rfind(". ")
    if last_period >= 100:
        return cutoff[: last_period + 1]
    return cutoff.rsplit(" ", 1)[0].rstrip(",;:") + "..."


def format_date(pub_date: dict[str, Any] | None) -> str:
    """Format NVA publicationDate dict into YYYY-MM-DD."""
    if not pub_date:
        return "2000-01-01"
    year = str(pub_date.get("year") or "2000").zfill(4)
    month = str(pub_date.get("month") or "1").zfill(2)
    day = str(pub_date.get("day") or "1").zfill(2)
    return f"{year}-{month}-{day}"


def yaml_quote(value: str) -> str:
    """Safely double-quote a YAML scalar string."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    return f'"{escaped}"'


def parse_frontmatter_and_body(content: str) -> tuple[dict[str, Any], str]:
    """Minimal YAML frontmatter parser tailored to this repo's Markdown files."""
    if not content.startswith("---"):
        return {}, content
    parts = content.split("---", 2)
    if len(parts) < 3:
        return {}, content
    fm_text = parts[1]
    body = parts[2].lstrip("\n")

    data: dict[str, Any] = {}
    current_key: str | None = None
    current_subdict: str | None = None

    for raw_line in fm_text.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        # Nested list item
        if re.match(r"^\s*-\s+", line) and current_key is not None:
            item = re.sub(r"^\s*-\s+", "", line).strip()
            if (item.startswith('"') and item.endswith('"')) or (
                item.startswith("'") and item.endswith("'")
            ):
                item = item[1:-1]
            if not isinstance(data.get(current_key), list):
                data[current_key] = []
            data[current_key].append(item)
            continue

        # Nested mapping under location:
        if line.startswith(("  ", "\t")) and current_subdict is not None and ":" in stripped:
            sk, sv = stripped.split(":", 1)
            sk = sk.strip()
            sv = sv.strip()
            if (sv.startswith('"') and sv.endswith('"')) or (
                sv.startswith("'") and sv.endswith("'")
            ):
                sv = sv[1:-1]
            else:
                try:
                    sv = float(sv)
                except ValueError:
                    pass
            if not isinstance(data.get(current_subdict), dict):
                data[current_subdict] = {}
            data[current_subdict][sk] = sv
            continue

        if ":" in line:
            k, v = line.split(":", 1)
            k = k.strip()
            v = v.strip()
            current_key = k
            current_subdict = None

            if v == "":
                # Could be a list or nested dict on following lines
                if k == "location":
                    current_subdict = k
                    data[k] = {}
                else:
                    data[k] = []
            elif v.startswith("[") and v.endswith("]"):
                inner = v[1:-1].strip()
                if not inner:
                    data[k] = []
                else:
                    items = []
                    for part in re.findall(r'"([^"]*)"|\'([^\']*)\'|([^,\s][^,]*)', inner):
                        val = next(p for p in part if p != "")
                        items.append(val.strip())
                    data[k] = items
            elif v.lower() in ("true", "false"):
                data[k] = v.lower() == "true"
            elif (v.startswith('"') and v.endswith('"')) or (
                v.startswith("'") and v.endswith("'")
            ):
                data[k] = v[1:-1].replace('\\"', '"').replace("\\\\", "\\")
            else:
                data[k] = v

    return data, body


def is_placeholder_summary(summary: str) -> bool:
    low = summary.strip().lower()
    if not low:
        return True
    return any(p in low for p in PLACEHOLDER_SUMMARIES)


def is_placeholder_body(body: str) -> bool:
    low = body.strip().lower()
    if not low:
        return True
    return any(low.startswith(p) for p in PLACEHOLDER_BODIES)


def fetch_nva_resources(person_id: str) -> list[dict[str, Any]]:
    """Fetch all NVA search results for a Cristin/NVA person ID with pagination."""
    contributor = f"https://api.nva.unit.no/cristin/person/{person_id}"
    params = urllib.parse.urlencode({"contributor": contributor, "results": "100"})
    url: str | None = f"{NVA_SEARCH_URL}?{params}"
    hits: list[dict[str, Any]] = []

    while url:
        req = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "User-Agent": "andjar.github.io-nva-sync/1.0"},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        hits.extend(payload.get("hits", []))
        url = payload.get("nextResults")

    return hits


def extract_contributors(entity: dict[str, Any]) -> list[str]:
    """Return ordered contributor names."""
    contributors = entity.get("contributors") or []
    try:
        contributors = sorted(contributors, key=lambda c: int(c.get("sequence") or 999))
    except (ValueError, TypeError):
        pass
    names: list[str] = []
    for c in contributors:
        name = (c.get("identity") or {}).get("name")
        if name:
            cleaned = clean_title(name)
            if cleaned and cleaned not in names:
                names.append(cleaned)
    return names


def render_paper_markdown(fm: dict[str, Any], body: str) -> str:
    """Serialize a paper's frontmatter and body into clean Markdown."""
    lines = [
        "---",
        f"title: {yaml_quote(str(fm.get('title', '')))}",
        f"date: {fm.get('date', '2000-01-01')}",
        f"draft: {'true' if fm.get('draft') else 'false'}",
        "",
        "# Paper metadata",
    ]
    coauthors = fm.get("coauthors") or []
    if coauthors:
        lines.append("coauthors:")
        for author in coauthors:
            lines.append(f"  - {yaml_quote(str(author))}")

    if fm.get("journal"):
        lines.append(f"journal: {yaml_quote(str(fm['journal']))}")
    if fm.get("publication_type"):
        lines.append(f"publication_type: {yaml_quote(str(fm['publication_type']))}")
    if fm.get("volume"):
        lines.append(f"volume: {yaml_quote(str(fm['volume']))}")
    if fm.get("issue"):
        lines.append(f"issue: {yaml_quote(str(fm['issue']))}")
    if fm.get("pages"):
        lines.append(f"pages: {yaml_quote(str(fm['pages']))}")
    if fm.get("doi"):
        lines.append(f"doi: {yaml_quote(str(fm['doi']))}")
    if fm.get("external_url"):
        lines.append(f"external_url: {yaml_quote(str(fm['external_url']))}")
    if fm.get("nva_id"):
        lines.append(f"nva_id: {yaml_quote(str(fm['nva_id']))}")
    lines.append(f"youtube: {yaml_quote(str(fm.get('youtube', '')))}")

    lines.append("")
    lines.append("# Standard hugo params")
    lines.append(f"summary: {yaml_quote(str(fm.get('summary', '')))}")

    tags = [str(t).strip().lower() for t in (fm.get("tags") or []) if str(t).strip()]
    # Deduplicate preserving order
    seen: set[str] = set()
    unique_tags = [t for t in tags if not (t in seen or seen.add(t))]
    tags_yaml = ", ".join(yaml_quote(t) for t in unique_tags)
    lines.append(f"tags: [{tags_yaml}]")
    lines.append("---")
    lines.append("")
    if body.strip():
        lines.append(body.strip())
        lines.append("")
    return "\n".join(lines)


def render_outreach_markdown(fm: dict[str, Any], body: str) -> str:
    """Serialize an outreach entry's frontmatter and body into clean Markdown."""
    lines = [
        "---",
        f"title: {yaml_quote(str(fm.get('title', '')))}",
        f"date: {fm.get('date', '2000-01-01')}",
        f"draft: {'true' if fm.get('draft') else 'false'}",
        "",
        "# Outreach metadata",
    ]
    if fm.get("presentation"):
        lines.append(f"presentation: {yaml_quote(str(fm['presentation']))}")
    if fm.get("event"):
        lines.append(f"event: {yaml_quote(str(fm['event']))}")
    if fm.get("presentation_lang"):
        lines.append(f"presentation_lang: {yaml_quote(str(fm['presentation_lang']))}")
    if fm.get("note"):
        lines.append(f"note: {yaml_quote(str(fm['note']))}")
    if fm.get("nva_id"):
        lines.append(f"nva_id: {yaml_quote(str(fm['nva_id']))}")
    if fm.get("external_url"):
        lines.append(f"external_url: {yaml_quote(str(fm['external_url']))}")
    if fm.get("youtube"):
        lines.append(f"youtube: {yaml_quote(str(fm['youtube']))}")

    loc = fm.get("location")
    if isinstance(loc, dict) and loc.get("name"):
        lines.append("")
        lines.append("location:")
        lines.append(f"  name: {yaml_quote(str(loc['name']))}")
        if loc.get("lat") is not None and loc.get("lon") is not None:
            lines.append(f"  lat: {loc['lat']}")
            lines.append(f"  lon: {loc['lon']}")

    lines.append("")
    lines.append("# Standard Hugo params")
    lines.append(f"summary: {yaml_quote(str(fm.get('summary', '')))}")

    tags = [str(t).strip().lower() for t in (fm.get("tags") or []) if str(t).strip()]
    seen: set[str] = set()
    unique_tags = [t for t in tags if not (t in seen or seen.add(t))]
    if unique_tags:
        tags_yaml = ", ".join(yaml_quote(t) for t in unique_tags)
        lines.append(f"tags: [{tags_yaml}]")

    lines.append("---")
    lines.append("")
    if body.strip():
        lines.append(body.strip())
        lines.append("")
    return "\n".join(lines)


def lookup_city_coords(place_name: str) -> tuple[float, float] | None:
    low = place_name.lower()
    for city, coords in CITY_COORDS.items():
        if city in low:
            return coords
    return None


def sync_papers(
    hits: list[dict[str, Any]], papers_dir: Path, dry_run: bool = False
) -> tuple[int, int]:
    """Sync paper entries into content/en/papers/."""
    existing_files: list[tuple[Path, dict[str, Any], str]] = []
    by_nva: dict[str, int] = {}
    by_doi: dict[str, int] = {}
    by_title: dict[str, int] = {}

    for path in sorted(papers_dir.glob("*.md")):
        if path.name.startswith("_"):
            continue
        fm, body = parse_frontmatter_and_body(path.read_text(encoding="utf-8"))
        idx = len(existing_files)
        existing_files.append((path, fm, body))
        if fm.get("nva_id"):
            by_nva[str(fm["nva_id"])] = idx
        if fm.get("doi"):
            doi_code, _ = extract_doi(str(fm["doi"]))
            if doi_code:
                by_doi[doi_code.lower()] = idx
        if fm.get("title"):
            by_title[normalize_for_match(str(fm["title"]))] = idx

    created = 0
    updated = 0

    for hit in hits:
        entity = hit.get("entityDescription") or {}
        ref = entity.get("reference") or {}
        pub_instance = ref.get("publicationInstance") or {}
        raw_type = pub_instance.get("type") or ""
        if raw_type not in PAPER_TYPES:
            continue

        nva_id = str(hit.get("identifier") or "").strip()
        title = clean_title(entity.get("mainTitle"))
        if not title:
            continue
        pub_date = format_date(entity.get("publicationDate"))
        year = pub_date[:4]
        doi, ext_url = extract_doi(ref.get("doi"))
        journal = clean_title((ref.get("publicationContext") or {}).get("name"))
        abstract = clean_text(entity.get("abstract"))
        coauthors = extract_contributors(entity)
        nva_tags = [clean_title(t).lower() for t in (entity.get("tags") or []) if clean_title(t)]
        pub_type = PAPER_TYPES[raw_type]

        volume = str(pub_instance.get("volume") or "").strip()
        issue = str(pub_instance.get("issue") or "").strip()
        pages_obj = pub_instance.get("pages") or {}
        pages = ""
        if pages_obj.get("begin") and pages_obj.get("end"):
            pages = f"{pages_obj['begin']}-{pages_obj['end']}"
        elif pub_instance.get("articleNumber"):
            pages = str(pub_instance["articleNumber"]).strip()

        match_idx = by_nva.get(nva_id)
        if match_idx is None and doi:
            match_idx = by_doi.get(doi.lower())
        if match_idx is None:
            match_idx = by_title.get(normalize_for_match(title))

        if match_idx is not None:
            path, fm, body = existing_files[match_idx]
            original = path.read_text(encoding="utf-8")

            # Preserve manually curated fields; fill missing/placeholder fields from NVA.
            fm.setdefault("title", title)
            fm.setdefault("date", pub_date)
            fm["nva_id"] = nva_id
            fm["publication_type"] = pub_type
            if volume:
                fm["volume"] = volume
            if issue:
                fm["issue"] = issue
            if pages:
                fm["pages"] = pages
            if doi and not fm.get("doi"):
                fm["doi"] = doi
            if ext_url and not fm.get("external_url") and not fm.get("doi"):
                fm["external_url"] = ext_url
            if journal and not fm.get("journal"):
                fm["journal"] = journal
            if coauthors and not fm.get("coauthors"):
                fm["coauthors"] = coauthors
            if nva_tags and not fm.get("tags"):
                fm["tags"] = nva_tags
            if is_placeholder_summary(str(fm.get("summary", ""))) and abstract:
                fm["summary"] = make_summary(abstract)
            if is_placeholder_body(body):
                body = abstract if abstract else ""

            rendered = render_paper_markdown(fm, body)
            if rendered != original:
                updated += 1
                print(f"[paper:update] {path.name}")
                if not dry_run:
                    path.write_text(rendered, encoding="utf-8")
        else:
            slug = make_slug(title)
            candidate = papers_dir / f"{year}-{slug}.md"
            suffix = 2
            while candidate.exists():
                candidate = papers_dir / f"{year}-{slug}-{suffix}.md"
                suffix += 1

            fm = {
                "title": title,
                "date": pub_date,
                "draft": False,
                "coauthors": coauthors,
                "journal": journal,
                "publication_type": pub_type,
                "volume": volume,
                "issue": issue,
                "pages": pages,
                "doi": doi,
                "external_url": ext_url,
                "nva_id": nva_id,
                "youtube": "",
                "summary": make_summary(abstract),
                "tags": nva_tags,
            }
            rendered = render_paper_markdown(fm, abstract)
            created += 1
            print(f"[paper:create] {candidate.name}")
            if not dry_run:
                candidate.write_text(rendered, encoding="utf-8")

    return created, updated


def sync_outreach(
    hits: list[dict[str, Any]], outreach_dir: Path, dry_run: bool = False
) -> tuple[int, int]:
    """Sync conference talks, posters, lectures, and media appearances into content/en/outreach/."""
    existing_files: list[tuple[Path, dict[str, Any], str]] = []
    by_nva: dict[str, int] = {}
    by_title: dict[str, int] = {}

    for path in sorted(outreach_dir.glob("*.md")):
        if path.name.startswith("_"):
            continue
        fm, body = parse_frontmatter_and_body(path.read_text(encoding="utf-8"))
        idx = len(existing_files)
        existing_files.append((path, fm, body))
        if fm.get("nva_id"):
            by_nva[str(fm["nva_id"])] = idx
        if fm.get("title"):
            by_title[normalize_for_match(str(fm["title"]))] = idx

    created = 0
    updated = 0
    matched_existing: set[int] = set()

    for hit in hits:
        entity = hit.get("entityDescription") or {}
        ref = entity.get("reference") or {}
        pub_instance = ref.get("publicationInstance") or {}
        raw_type = pub_instance.get("type") or ""
        if raw_type not in OUTREACH_TYPES:
            continue

        nva_id = str(hit.get("identifier") or "").strip()
        title = clean_title(entity.get("mainTitle"))
        if not title:
            continue
        pub_date = format_date(entity.get("publicationDate"))
        year = pub_date[:4]
        presentation = OUTREACH_TYPES[raw_type]
        context = ref.get("publicationContext") or {}
        event_name = clean_title(
            context.get("name") or context.get("disseminationChannel") or ""
        )
        lang_uri = str(entity.get("language") or "")
        presentation_lang = LANGUAGE_MAP.get(lang_uri, "")
        abstract = clean_text(entity.get("abstract"))
        doi, ext_url = extract_doi(ref.get("doi"))
        if doi and not ext_url:
            ext_url = f"https://doi.org/{doi}"

        place_obj = context.get("place") or {}
        place_name = clean_title(place_obj.get("name"))
        country_code = str(place_obj.get("countryCode") or "").strip()
        full_place = f"{place_name}, {country_code}" if (place_name and country_code) else place_name

        nva_tags = [clean_title(t).lower() for t in (entity.get("tags") or []) if clean_title(t)]

        match_idx = by_nva.get(nva_id)
        if match_idx is None:
            match_idx = by_title.get(normalize_for_match(title))

        if match_idx is not None:
            matched_existing.add(match_idx)
            path, fm, body = existing_files[match_idx]
            original = path.read_text(encoding="utf-8")

            fm["nva_id"] = nva_id
            if not fm.get("presentation"):
                fm["presentation"] = presentation
            if not fm.get("event") and event_name:
                fm["event"] = event_name
            if not fm.get("presentation_lang") and presentation_lang:
                fm["presentation_lang"] = presentation_lang
            if ext_url and not fm.get("external_url"):
                fm["external_url"] = ext_url
            if nva_tags and not fm.get("tags"):
                fm["tags"] = nva_tags
            if is_placeholder_summary(str(fm.get("summary", ""))):
                fm["summary"] = make_summary(abstract) if abstract else ""
            if is_placeholder_body(body):
                body = abstract if abstract else ""

            rendered = render_outreach_markdown(fm, body)
            if rendered != original:
                updated += 1
                print(f"[outreach:update] {path.name}")
                if not dry_run:
                    path.write_text(rendered, encoding="utf-8")
        else:
            slug = make_slug(title)
            candidate = outreach_dir / f"{year}-{slug}.md"
            suffix = 2
            while candidate.exists():
                candidate = outreach_dir / f"{year}-{slug}-{suffix}.md"
                suffix += 1

            location: dict[str, Any] = {}
            if full_place:
                location["name"] = full_place
                coords = lookup_city_coords(place_name)
                if coords:
                    location["lat"], location["lon"] = coords

            fm = {
                "title": title,
                "date": pub_date,
                "draft": False,
                "presentation": presentation,
                "event": event_name,
                "presentation_lang": presentation_lang,
                "nva_id": nva_id,
                "external_url": ext_url,
                "location": location,
                "summary": make_summary(abstract) if abstract else "",
                "tags": nva_tags,
            }
            rendered = render_outreach_markdown(fm, abstract)
            created += 1
            print(f"[outreach:create] {candidate.name}")
            if not dry_run:
                candidate.write_text(rendered, encoding="utf-8")

    # Clean up HugoConf placeholder text on any unmatched manual outreach entries too.
    for idx, (path, fm, body) in enumerate(existing_files):
        if idx in matched_existing:
            continue
        original = path.read_text(encoding="utf-8")
        changed = False
        if is_placeholder_summary(str(fm.get("summary", ""))):
            fm["summary"] = ""
            changed = True
        if is_placeholder_body(body):
            body = ""
            changed = True
        if changed:
            rendered = render_outreach_markdown(fm, body)
            if rendered != original:
                updated += 1
                print(f"[outreach:clean] {path.name}")
                if not dry_run:
                    path.write_text(rendered, encoding="utf-8")

    return created, updated


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync publications and outreach from NVA.")
    parser.add_argument("--person-id", default=DEFAULT_PERSON_ID, help="NVA/Cristin person ID")
    parser.add_argument("--papers-only", action="store_true", help="Only sync scientific papers")
    parser.add_argument("--dry-run", action="store_true", help="Print changes without writing files")
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    papers_dir = repo_root / "content" / "en" / "papers"
    outreach_dir = repo_root / "content" / "en" / "outreach"

    print(f"Fetching NVA resources for person {args.person_id}...")
    hits = fetch_nva_resources(args.person_id)
    print(f"Fetched {len(hits)} total records from NVA.")

    p_created, p_updated = sync_papers(hits, papers_dir, dry_run=args.dry_run)
    print(f"Papers: {p_created} created, {p_updated} updated.")

    if not args.papers_only:
        o_created, o_updated = sync_outreach(hits, outreach_dir, dry_run=args.dry_run)
        print(f"Outreach: {o_created} created, {o_updated} updated.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
