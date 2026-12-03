# Paper Notes

A local library of the papers you read: key ideas, how each one connects to your work, your thoughts, and tags.
Needs only Python 3, no packages.

```bash
python3 server.py          # then open http://127.0.0.1:8780 (it picks the next port if busy)
PORT=9000 python3 server.py
```

## Using it
- **Add:** paste an arXiv / DOI / any paper URL (or just type a title) in the top box and press Enter.
  arXiv and DOI links fill in title, authors, year, venue and abstract automatically.
- **Tag:** the cursor lands in the Tags box: type a tag, then Enter (or comma). Existing tags autocomplete.
- **Notes:** write Key ideas / Connection to my work / My thoughts. Everything autosaves.
- **View:** papers are listed in a table, newest first; click a row to edit it.
  Each column has its own search box under its header (Status is a dropdown); they combine.
  The ☾/☀︎ button (top right) switches light/dark mode and remembers your choice.
- **Find:** click tags in the sidebar (several = AND), filter by status, or search all text. Shortcuts: `n` add, `/` search, `Esc` close.
- **Export:** "Export all as Markdown" in the sidebar.

## Data
Everything is in `data/papers.json` (readable JSON, safe to back up or put in git).
Use another file with `PAPERS_FILE=/path/to/papers.json python3 server.py`.

## Extending
- **New field** (e.g. `rating`, `code_link`, `related_papers`): add one line to `FIELDS` at the top of the
  `<script>` in `static/index.html`. The server stores any field as is, and search and export include it automatically.
  To show it as a table column too, add an entry to `COLUMNS` just below `FIELDS` (`hue` sets the colour of its header line).
- **API** (for scripts or other tools):
  `GET /api/papers` · `POST /api/papers {url|title, ...}` · `PUT /api/papers/<id> {...}` ·
  `DELETE /api/papers/<id>` · `GET /api/meta?url=...` · `GET /api/export.md`
- **Better metadata for a site:** add a `meta_from_xxx` function in `server.py` and call it in `fetch_meta`.
