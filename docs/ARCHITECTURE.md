# Architecture

How Project Analyzer works, end to end: what each part does, where data lives, and how to change it safely. Read this
first; then the module docstrings at the top of each file go deeper.

## In one paragraph

A project folder (usually a **copy** of a civil-engineering job from another drive) is read **without changing it**.
Every file is copied to the local disk and its content extracted to plain text with the right tool (ArtCraft's
WordCraft, PdfCraft, GridCraft and CADCraft, 7-Zip, Outlook readers, Pillow). Files inside files (archive members,
email attachments, mailbox messages) are opened too. Everything is recorded in one SQLite database so the run can stop
and resume. References between files (CAD xrefs, Office links, paths typed in emails) are resolved relative to the
analysed folder, and missing ones are reported. A program pass then finds connections without reading anything:
people and their aliases, organizations, places, document numbers, a timeline, email threads, document versions,
story lines per RFI or change order, and problems worth checking. Finally, a person or an AI reads the text (in order
of importance) and records **checked facts with sources** in a knowledge base, which can be shared with the Civil 3D
MCP and TBC MCP tools.

## The stages

```
                         analyze.py run  (asks: copy? from where?)
 source folder ──read only──►  pipeline.py ──► extract.py / mail.py ──► files\<xx>\<id>\content.txt
 (the job copy)                    │  walk, copy+hash, dedupe,              (+ facts.json, previews,
                                   │  children, resume                        sheets\*.csv, original_*)
                                   ▼
                              analysis.db  (store.py: files, meta, refs)
                                   │
                    references.py  │  resolve refs relative to the top folder ──► intel\REFERENCES.md, relink_map.csv
                                   ▼
                    intel.py       │  phase 1: mentions, entities+aliases, events, threads, versions ──► intel\*.md, *.csv
                    insights.py    │  phase 2: edges, stories, checks, graph.html, timeline.html
                                   ▼
             kb.py + knowledge.py  │  checked knowledge: summaries, facts (with sources), questions, preferences
             views.py              │  OVERVIEW / TIMELINE / PEOPLE / ISSUES / INDEX .md
                                   ▼
             shared.py             │  sync-shared ⇄ <shared dir>\projects\<slug>.json (+ analysis\ reports)
                                   ▼
                     Civil 3D MCP, TBC MCP (other repos) read and write the same per-job files
```

| Stage | Command | Code | Output |
|---|---|---|---|
| Check tools | `analyze.py check` | `analyze.py`, `tools.py` | console |
| Estimate | `analyze.py survey <src>` | `analyze.py`, `kinds.py` | console |
| Extract | `analyze.py run <src> --out <out>` | `pipeline.py`, `extract.py`, `mail.py`, `dxftext.py`, `store.py`, `job.py`, `kinds.py`, `tools.py` | `files\`, `analysis.db`, `log.txt` |
| References | (end of `run`), `analyze.py references` | `references.py` | `intel\REFERENCES.md`, `references.csv`, `relink_map.csv` |
| Connections | (end of `run`), `analyze.py intel` | `intel.py`, `signals.py`, `insights.py` | `intel\*.md`, `*.csv`, `graph.html`, `timeline.html` |
| Reports | (end of `run`), `analyze.py report` | `report.py` | `REPORT.md`, `inventory.csv` |
| Lookup | `analyze.py find "J. Smith"` | `intel.py` (`find`) | console |
| Reading + facts | `kb.py init/next/add-*/import/search/status` | `kb.py`, `knowledge.py` | `knowledge\*.json(l)` |
| Views | `kb.py build-views` | `views.py` | `knowledge\*.md` |
| Sharing | `kb.py link-shared`, `sync-shared` | `shared.py` | `<shared dir>\projects\<slug>.json` + `\<slug>\analysis\` |
| Transfer, merge | `kb.py export`, `import-package`, `merge` | `transfer.py` | a package (.zip); merged entries in `knowledge\` ([tutorial](TRANSFER-AND-MERGE.md)) |
| Self-test | `python selftest.py` | `selftest.py` | `_work\selftest\` (ignored by Git) |

## Rules the whole design follows

1. **The source is never written to.** Every tool runs on a local copy in `<out>\_tmp\`; paths are opened read-only.
2. **No project data in this repository.** `analyze.py run` refuses a source or output folder inside the repo, and
   `.gitignore` blocks job file types. Only code, docs and the made-up self-test live here.
3. **Resume anywhere.** A file's row is `running` while it's processed; a crash leaves it `running`, and the next run
   redoes it from scratch (its children and references are deleted first). Finished, unchanged files are skipped.
4. **Precision over recall** in automatic detection: a missed mention is better than a wrong connection.
5. **Automatic findings are leads, not facts.** `intel\` is rebuilt on every run and marked as unchecked. Checked
   facts live in `knowledge\`, and **every fact must cite a source file** (or a shared note).
6. **Add, never delete** in the knowledge base: a correction is a new fact that `supersedes` the old one; another
   tool's shared note is never rewritten.
7. **Files are copies** unless the user says otherwise: references are translated to the copy, never assumed gone.

## Where data lives

### Output folder (`--out`)

```
<out>\
  analysis.db            SQLite: everything below is indexed here
  log.txt                run log (progress every 30 s)
  REPORT.md, inventory.csv
  files\<id[:2]>\<id>\   one folder per file (also files found inside files)
    content.txt          extracted text, with a header (path, type, size, dates, author, summary, status)
    facts.json           raw details from the tool (properties, layers, sheet info, EXIF...)
    preview.png|jpg      drawings and images
    sheets\NN_<name>.csv spreadsheets, one CSV per sheet
    markup.md            Word files with comments / tracked changes
    original_<name>      a file that came out of an archive or email (kept so it can be opened)
  intel\                 automatic findings (rebuilt each time)
  knowledge\             checked knowledge (kb.py)
  _tmp\                  scratch copies during the run (deleted at the end)
```

### File ids and logical paths

- `files.id` = first 16 hex characters of SHA-1 of the logical path (lower-cased); children add `#<parent id>` so the
  same inner name in two archives gets two ids.
- Logical path: relative to the source for top-level files (`Email\RE culvert.eml`); `outer::inner` for files inside
  files (`Archives\submittal.zip::Submittal 3/inner.zip::deep/notes.txt`, `mail.pst::Inbox/000042 Subject`).
- `depth` 0 = on the source; `root_id` = the top-level file a child came from (used to redo a whole tree on resume).

### Database (`analysis.db`)

| Table | Written by | One row per | Key columns |
|---|---|---|---|
| `files` | `pipeline.py` | file (on the source or inside another) | `id`, `root_id`, `parent_id`, `depth`, `path`, `kind`, `size`, `mtime`, `sha256`, `status`, `duplicate_of`, `chars`, `summary`, `doc_date`, `author`, `error` |
| `meta` | several | setting | see below |
| `refs` | `pipeline.py` (collect), `references.py` (resolve) | reference from a file to another file | `kind` (xref, hyperlink, path in text...), `raw`, `normalized`, `status` (found, found by name, ambiguous, missing, support), `target_path`, `expected_path`, `method` |
| `intel_mentions` | `intel.py` | detected thing in a file | `type` (date, money, docref, station, structure, sheet, place, person, org), `value` (normalized), `found` (as written), `location`, `context` |
| `intel_entities` | `intel.py` | person / org / place / docref / structure / station / sheet | `name`, `aliases` (JSON), `files`, `first_date`, `last_date`, `related` |
| `intel_entity_files` | `intel.py` | entity × file | `count` |
| `intel_events` | `intel.py` | timeline event | `date`, `precision`, `kind` (email, photo, document, mentioned, modified), `confidence` |
| `intel_threads`, `intel_thread_messages` | `intel.py` | email conversation / message in it | `title`, `participants`, `sender`, `recipients`, `snippet` |
| `intel_versions` | `intel.py` | document in a version group | `label`, `similarity`, `added`, `removed` |
| `intel_edges` | `insights.py` | connection | `kind` (emailed, together, attached, reply, version, references), `weight`, `evidence` |
| `intel_stories`, `intel_story_steps` | `insights.py` | story / step in it | `title`, `refs`, `people`, `amounts`, `what` |
| `intel_checks` | `insights.py` | problem to follow up | `severity` (high, medium, info), `kind`, `title`, `detail`, `files` |

`files.status`: `pending` → `running` → one of `done`, `partial` (read with warnings), `failed`, `password`,
`no_reader` (type with no reader, or binary data), `duplicate` (same SHA-256 as a file already read), `ignored`
(Thumbs.db, Office lock files).

`meta` keys: `source`, `first_started`, `last_started`, `last_finished` (pipeline); `copy_status`, `original_roots`
(the user's answer, `analyze.py`); `reference_roots`, `references_resolved` (references); `intel_built`,
`insights_built`.

### Knowledge base (`<out>\knowledge\`)

`project.json` (name, permanent `id`, source, shared-project link, merges), `preferences.json` (`pref-N`), `summaries.jsonl` (one per file
read; latest wins), `facts.jsonl` (`fact-N`: text, topics such as `person:John Smith`, date, sources, confidence,
key, supersedes, conflicts_with), `questions.jsonl` (`q-N`), and the generated views. Source references: a file id,
an inventory path, either with `@where` (`@p.3`), or `shared:<tool>:note-N`.

### Shared project knowledge

One JSON file per job in `CIVIL3D_KNOWLEDGE_DIR` (default `Documents\Civil3DMcp-KnowledgeBase\projects\`), plus that
job's files folder. The contract all three tools follow is [shared-project-knowledge.md](shared-project-knowledge.md).

## How the main algorithms work

- **Extraction choice** (`kinds.py` → `extract.py`/`mail.py`): by extension; unknown extensions are read as text if
  the bytes look like text. PDFs with pages under 30 characters are OCR'd (PdfCraft fills only pages without text).
  Drawings: CADCraft `info`, a PNG picture, the Reference Manager's xrefs, and a DXF copy parsed by `dxftext.py` for
  every text item, block, layer, image and underlay.
- **Children**: handlers call `job.add_child(...)`; the pipeline processes each child immediately (streaming), so a
  100,000-message mailbox never sits in memory. Depth is capped (`--max-depth`, default 6).
- **Duplicates**: a file whose SHA-256 matches an already-read file is marked `duplicate` and not read again.
- **References** (`references.py`): collected during extraction; resolved afterwards in this order: the user's
  original folder (placed where the files show it landed), original locations *learned* from path-suffix matches
  (two or more votes; one vote = "weak", used only to say where a missing file belongs), relative to the containing
  file, by path ending, by file name. Program files (fonts, plot styles) are ignored.
- **People** (`intel.py` + `signals.py`): strong evidence (email headers, document authors, title blocks, credentials
  like "P.E.", sign-offs) creates people; "J. Smith" in running text only attaches to someone already known. Merging:
  same email address, same normalized name, unique initial + surname match, address patterns (`jsmith@`).
- **Versions**: candidates by matching file name (version words removed) or shared text fingerprints (bottom-k
  sketches of 5-word runs, 3-word for short documents); grouped when similar enough; ordered draft → v1, v2 → final.
- **Stories**: document references (RFI, CO...) that appear in the same file or email thread are merged into one
  story; its steps are every file mentioning them, plus whole threads, in date order.
- **Checks**: conflicting amounts (the amount nearest a reference in the same passage), RFI with no reply, reference
  without its own document, photo showing a later date, version newer than FINAL, quiet periods > 60 days, missing
  referenced files (xrefs/linked files = needs attention).

## How to extend

| To add | Do this | Test it |
|---|---|---|
| A file type | Map its extension in `kinds.py`; write `handle_<kind>(job)` in `extract.py` (set `job.add_text`, `job.facts`, `job.summary`, `job.doc_date`, `job.author`, `job.add_child`, `job.add_ref`; raise `PasswordProtected` / `Skip`); register it in `HANDLERS` | Add a sample to `selftest.build()` and an `EXPECT` row |
| A document-number type | Add a `(label, regex)` pair to `_DOCREFS` in `signals.py`; if it should have its own document, add the label to `DOCUMENT_REFS` in `insights.py` | A sentence in `REPORT_V1` + a `check_intel` case |
| A detector (new mention type) | A `find_*` function in `signals.py` returning `(found, normalized, start, end)`; call it in `Intel.build` pass 1; add the type to `_value_entities` if it should become an entity | `check_intel` |
| A check | A block in `Insights._checks` calling `flag(severity, kind, title, detail, refs, files)` | Plant the problem in `selftest.build_connected`/`build_copied`; assert it in `check_insights` (and that a clean case isn't flagged) |
| A reference kind | `job.add_ref(kind, raw, where)` in the handler; for "needed" kinds, add the kind to `structural` in `Insights._checks` | `check_references` |
| A kb command | A `cmd_*` function and a `command(...)` entry in `kb.py`, logic in `knowledge.py` | `check_knowledge` |
| A shared-project field | Write it in `shared.sync` as `project-analyzer_<name>`; document it in the contract | the shared section of `check_knowledge` |

After changing code, run `python selftest.py` (all checks must pass). To prove an edit changed only comments,
`python _work/check_comments_only.py` compares the code with the last commit, ignoring comments and docstrings (that
script is kept outside Git, in `_work`).

## Known limits

- Civil 3D custom objects in drawings are read by CADCraft only as outlines (labels and text are still read).
- No reader for video/audio, old `.ppt`, Revit, GIS formats: listed and fingerprinted; paths inside them are still
  collected.
- OCR is weaker on handwriting, angled photos and low-resolution faxes.
- PST attachments sometimes come without a name (saved as `attachment_N` with a guessed extension).
- Everything has been tested on built test data and public Outlook test files; not yet on a real project.
