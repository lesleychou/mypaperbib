#!/usr/bin/env python3
"""Paper Notes: a tiny local server for the papers you read.

No dependencies beyond the Python standard library.

    python3 server.py              # http://127.0.0.1:8780 (or the next free port)
    PORT=9000 python3 server.py    # another port

All data lives in data/papers.json (plain JSON, safe to edit / git-track).
The server stores any field the frontend sends, so adding a new field only
needs a one-line change to FIELDS in static/index.html.
"""
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
DATA_FILE = Path(os.environ.get("PAPERS_FILE", ROOT / "data" / "papers.json"))
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = int(os.environ.get("PORT", "8780"))
UA = "Mozilla/5.0 (compatible; PaperNotes/1.0)"

_lock = threading.Lock()


# ---------------------------------------------------------------- storage

def load():
    if not DATA_FILE.exists():
        return []
    with open(DATA_FILE, encoding="utf-8") as f:
        return json.load(f)


def save(papers):
    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = DATA_FILE.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(papers, f, indent=2, ensure_ascii=False)
    os.replace(tmp, DATA_FILE)  # atomic: never leaves a half-written file


def now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def clean(data):
    """Accept any field from the client, except the server-owned ones."""
    out = {k: v for k, v in data.items() if k not in ("id", "added", "updated")}
    if "tags" in out:
        tags = out["tags"]
        if isinstance(tags, str):
            tags = tags.split(",")
        seen, result = set(), []
        for t in tags:
            t = " ".join(str(t).split())
            if t and t.lower() not in seen:
                seen.add(t.lower())
                result.append(t)
        out["tags"] = result
    return out


# ---------------------------------------------------------------- links & metadata

ARXIV_ID = r"(\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})"


def arxiv_id(url):
    m = re.search(r"arxiv\.org/(?:abs|pdf|html|format)/" + ARXIV_ID, url, re.I)
    return m.group(1) if m else None


def doi_of(url):
    m = re.search(r"(?:doi\.org/|^doi:\s*)(10\.\d{4,9}/[^\s?#]+)", url, re.I)
    return m.group(1) if m else None


def normalize_input(s):
    """Turn '2301.00001', 'arxiv:2301.00001', 'doi:10.x/y', 'example.com/p' into URLs."""
    s = s.strip()
    if s.lower().startswith("arxiv:"):
        s = s[6:].strip()
    if re.fullmatch(ARXIV_ID + r"(v\d+)?", s, re.I):
        return "https://arxiv.org/abs/" + s
    m = re.match(r"^(?:doi:\s*)?(10\.\d{4,9}/\S+)$", s, re.I)
    if m:
        return "https://doi.org/" + m.group(1)
    if not re.match(r"^[a-z]+://", s, re.I) and "." in s and " " not in s:
        return "https://" + s
    return s


def url_key(url):
    """Key for spotting duplicates: arXiv abs/pdf/v2 all count as one paper."""
    if not url:
        return None
    a = arxiv_id(url)
    if a:
        return "arxiv:" + a.lower()
    d = doi_of(url)
    if d:
        return "doi:" + d.lower()
    return re.sub(r"^https?://(www\.)?", "", url.strip().lower()).rstrip("/")


def _get(url, accept="*/*", limit=800_000):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
    with urllib.request.urlopen(req, timeout=8) as r:
        return r.read(limit), r.headers


def meta_from_arxiv(aid):
    raw, _ = _get("https://export.arxiv.org/api/query?id_list=" + urllib.parse.quote(aid))
    ns = {"a": "http://www.w3.org/2005/Atom"}
    e = ET.fromstring(raw).find("a:entry", ns)
    if e is None:
        return {}
    t = lambda tag: " ".join((e.findtext(tag, "", ns) or "").split())
    title = t("a:title")
    if not title or title.lower() == "error":
        return {}
    authors = [" ".join(x.findtext("a:name", "", ns).split()) for x in e.findall("a:author", ns)]
    return {"title": title, "authors": ", ".join(authors), "year": t("a:published")[:4],
            "venue": "arXiv", "abstract": t("a:summary")}


def meta_from_doi(doi):
    raw, _ = _get("https://api.crossref.org/works/" + urllib.parse.quote(doi), "application/json")
    m = json.loads(raw)["message"]
    year = ((m.get("issued") or {}).get("date-parts") or [[None]])[0][0]
    authors = [" ".join(filter(None, [a.get("given"), a.get("family")])) for a in m.get("author", [])]
    title = (m.get("title") or [""])[0]
    if m.get("subtitle"):
        title += ": " + m["subtitle"][0]
    return {"title": " ".join(title.split()),
            "authors": ", ".join(authors),
            "year": str(year or ""),
            "venue": (m.get("container-title") or [""])[0],
            "abstract": " ".join(re.sub(r"<[^>]+>", " ", m.get("abstract", "")).split())}


class _MetaParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.meta, self.title, self._in_title = {}, "", False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta":
            k = (a.get("name") or a.get("property") or "").lower()
            if k and a.get("content"):
                self.meta.setdefault(k, []).append(a["content"].strip())
        elif tag == "title":
            self._in_title = True

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False

    def handle_data(self, d):
        if self._in_title:
            self.title += d


def meta_from_html(url):
    raw, headers = _get(url, "text/html,application/xhtml+xml,*/*;q=0.8")
    if "html" not in headers.get_content_type():
        return {}  # e.g. a raw PDF: nothing to read cheaply
    p = _MetaParser()
    p.feed(raw.decode(headers.get_content_charset() or "utf-8", "replace"))
    m = p.meta
    g = lambda *ks: next((m[k][0] for k in ks if k in m), "")
    date = g("citation_publication_date", "citation_date", "citation_online_date",
             "dc.date", "article:published_time")
    year = re.search(r"(19|20)\d{2}", date)
    return {"title": g("citation_title", "dc.title", "og:title", "twitter:title") or " ".join(p.title.split()),
            "authors": ", ".join(m.get("citation_author") or m.get("dc.creator") or []),
            "year": year.group(0) if year else "",
            "venue": g("citation_conference_title", "citation_journal_title", "og:site_name"),
            "abstract": g("citation_abstract", "dc.description", "og:description", "description")}


def fetch_meta(url):
    """Best effort: arXiv API, then Crossref for DOIs, then the page's <meta> tags."""
    attempts = []
    if arxiv_id(url):
        attempts.append(lambda: meta_from_arxiv(arxiv_id(url)))
    if doi_of(url):
        attempts.append(lambda: meta_from_doi(doi_of(url)))
    if url.startswith("http"):
        attempts.append(lambda: meta_from_html(url))
    for attempt in attempts:
        try:
            meta = {k: v for k, v in attempt().items() if v}
            if meta.get("title"):
                return meta
        except Exception as e:  # network errors, bad HTML, rate limits...
            print(f"  metadata fetch failed for {url}: {e}")
    return {}


# ---------------------------------------------------------------- markdown export

LABELS = [("url", "Link"), ("authors", "Authors"), ("year", "Year"), ("venue", "Venue"),
          ("status", "Status")]
SECTIONS = [("key_ideas", "Key ideas"), ("connection", "Connection to my work"),
            ("thoughts", "My thoughts"), ("abstract", "Abstract")]


def to_markdown(papers):
    out = ["# Paper Notes", ""]
    known = {"id", "added", "updated", "title", "tags"} | {k for k, _ in LABELS + SECTIONS}
    for p in sorted(papers, key=lambda p: p.get("added", ""), reverse=True):
        out += [f"## {p.get('title') or p.get('url') or 'Untitled'}", ""]
        for k, label in LABELS:
            if p.get(k):
                out.append(f"- **{label}:** {p[k]}")
        if p.get("tags"):
            out.append("- **Tags:** " + " ".join(f"`{t}`" for t in p["tags"]))
        out.append("")
        extra = [(k, k.replace("_", " ").capitalize()) for k in p if k not in known]
        for k, label in SECTIONS + extra:
            if isinstance(p.get(k), str) and p[k].strip():
                out += [f"### {label}", "", p[k].strip(), ""]
    return "\n".join(out)


# ---------------------------------------------------------------- HTTP

PAPER_PATH = re.compile(r"^/api/papers/([\w-]+)$")
MIME = {".html": "text/html", ".css": "text/css", ".js": "application/javascript",
        ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass  # keep the terminal quiet

    def _send(self, body, ctype, code=200, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8", code)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        data = json.loads(self.rfile.read(n) or b"{}")
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
        return data

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/api/papers":
            with _lock:
                return self._json(load())
        if u.path == "/api/meta":
            url = normalize_input(urllib.parse.parse_qs(u.query).get("url", [""])[0])
            return self._json(fetch_meta(url) if url else {})
        if u.path == "/api/export.md":
            with _lock:
                md = to_markdown(load()).encode()
            return self._send(md, "text/markdown; charset=utf-8",
                              extra={"Content-Disposition": 'attachment; filename="papers.md"'})
        rel = "index.html" if u.path in ("", "/") else urllib.parse.unquote(u.path).lstrip("/")
        f = (STATIC / rel).resolve()
        if STATIC in f.parents and f.is_file():
            return self._send(f.read_bytes(), MIME.get(f.suffix, "application/octet-stream") + "; charset=utf-8")
        self._json({"error": "not found"}, 404)

    def do_POST(self):
        if self.path != "/api/papers":
            return self._json({"error": "not found"}, 404)
        try:
            data = clean(self._body())
        except ValueError as e:
            return self._json({"error": str(e)}, 400)
        if data.get("url"):
            data["url"] = normalize_input(data["url"])
        if not data.get("url") and not data.get("title"):
            return self._json({"error": "give a link or a title"}, 400)

        key = url_key(data.get("url"))
        with _lock:
            dup = next((p for p in load() if key and url_key(p.get("url")) == key), None)
        if dup:
            return self._json({"error": "already in your library", "id": dup["id"]}, 409)

        # Fetch title/authors/abstract outside the lock: it can take a few seconds.
        if data.get("url") and not data.get("title"):
            for k, v in fetch_meta(data["url"]).items():
                data.setdefault(k, v)

        paper = {"id": uuid.uuid4().hex[:10], "title": "", "url": "", "tags": [],
                 "status": "to read", **data, "added": now(), "updated": now()}
        with _lock:
            papers = load()
            papers.append(paper)
            save(papers)
        self._json(paper, 201)

    def do_PUT(self):
        m = PAPER_PATH.match(self.path)
        if not m:
            return self._json({"error": "not found"}, 404)
        try:
            data = clean(self._body())
        except ValueError as e:
            return self._json({"error": str(e)}, 400)
        with _lock:
            papers = load()
            for p in papers:
                if p["id"] == m.group(1):
                    p.update(data)
                    p["updated"] = now()
                    save(papers)
                    return self._json(p)
        self._json({"error": "not found"}, 404)

    def do_DELETE(self):
        m = PAPER_PATH.match(self.path)
        if not m:
            return self._json({"error": "not found"}, 404)
        with _lock:
            papers = load()
            rest = [p for p in papers if p["id"] != m.group(1)]
            if len(rest) == len(papers):
                return self._json({"error": "not found"}, 404)
            save(rest)
        self._json({"ok": True})


if __name__ == "__main__":
    for port in range(PORT, PORT + 20):  # if the port is busy, try the next ones
        try:
            server = ThreadingHTTPServer((HOST, port), Handler)
            break
        except OSError as e:
            if e.errno not in (48, 98):  # 48 macOS / 98 Linux: address already in use
                raise
            print(f"Port {port} is in use, trying {port + 1}...")
    else:
        raise SystemExit(f"No free port in {PORT}-{PORT + 19}; set one with PORT=xxxx")
    print(f"Paper Notes running at http://{HOST}:{port}  (data: {DATA_FILE})")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nbye")
