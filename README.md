# notelog

A fast, timestamped note logger for the terminal and the browser. Type a line, press Enter, and it's saved with a timestamp and an entry number. Built for logging radio traffic, but works for anything narrative: shift logs, meeting notes, field notes, incident timelines.

Notes are plain Markdown files. Everything runs locally with no network access. 

<img width="1232" height="374" alt="cli ss" src="https://github.com/user-attachments/assets/48addff6-7214-4af1-9565-f41e4879ef08" />
Notelog CLI

<img width="2854" height="1352" alt="notelog web screenshot" src="https://github.com/user-attachments/assets/f366bb78-91ea-4b77-91e3-c1314b1ed165" />
Notelog web client

## Features

- Timestamped, numbered entries from a single prompt
- Mark entries **FLAG** or **CRITICAL**, including after the fact by entry number
- Review in the terminal, color-coded
- Export to a standalone HTML report (search and filter built in) or a formatted PDF
- Custom title and subtitle on every export
- Optional browser interface: add notes, toggle flags, edit the title, search, and download PDF / HTML / Markdown
- Each write is appended and closed immediately, so a crash or closed terminal doesn't lose entries
- Reads logs from the earlier `radiolog.py` format

## Standalone Browser App (notelog.html)
For offline use, easy access, or in restrictive technical environments (cannot run python code), I've created a fully static HTML page that retains most functionality of the original Notelog app. This version is ran solely in the browser and retains 100% of your data locally on your machine. The page can interact with your locally stored notes files in real time and leverages IndexedDB to pick up where you left off if your page refreshes or browser closes. If not saved to disk, notes are saved in the browser's storage. Includes many of the same features as the Python program, minus CLI availability. 

### Installing Standalone Browser App
If you'd like to use Notelog.html, it's as simple as downloading the file from this repo and opening it in your browser. There is an option to open a previous file either from disk or from the browser storage, or choose a location on disk to save to. More to come in Wiki Page soon.

## Install (Primary Python app)

Requires Python 3.8 or newer (developed and tested on 3.12).

```
git clone <your-repo-url>
cd notelog
python notelog.py
```

The core program uses only the standard library. PDF export needs one package:

```
pip install -r requirements.txt
```

If `reportlab` isn't installed, everything else still works and `/export-pdf` tells you what's missing.

## Quick start

```
python notelog.py --title "Grass fire - Hwy 9" --subtitle "Dispatch ops"
```

```
> Unit 4 en route
#1 [2026-09-02 19:16:35] Unit 4 en route
> /critical Structure fire confirmed, evac ordered
#2 [2026-09-02 19:16:50] [CRITICAL] Structure fire confirmed, evac ordered
> Command established
#3 [2026-09-02 19:17:10] Command established
> /mark 3 flag
#3 is now FLAG: Command established
> /export-pdf
```

Running again with the same title appends to the same note.

## Command-line options

| Option | What it does |
|---|---|
| `--title`, `-t` | Note title. Shown on exports and used as the file name |
| `--subtitle` | Second header line on exports |
| `--section`, `-s` | Start the session with a `##` section heading |
| `--file`, `-f` | Use exactly this note file |
| `--dir` | Folder for notes (default: current folder) |
| `--tags` | Comma-separated tags added to new notes |
| `--export-dir` | Where exports go (default: `exports/` beside the note) |
| `--save-config` | Remember `--dir`, `--tags`, `--export-dir` in `~/.notelog.json` |
| `--serve` | Run the browser interface (see below) |
| `--host`, `--port`, `--token` | Server settings for `--serve` |

With no title the note is named `Log YYYY-MM-DD.md`.

## Terminal commands

Anything you type that doesn't start with `/` is logged as a normal entry.

| Command | What it does |
|---|---|
| `/flag <text>` | New entry marked FLAG |
| `/critical <text>` | New entry marked CRITICAL (alias `/crit`) |
| `/mark <n> [crit\|flag\|none]` | Change entry #n after the fact. Toggles: marking an entry that already has that mark makes it normal. Default mark is critical. Several numbers work: `/mark 4 9 12` |
| `/rcrit <n>`, `/rflag <n>` | Shortcuts for `/mark <n> crit` and `/mark <n> flag` |
| `/section <name>` | Start a new `##` section (alias `/session`) |
| `/title <text>` | Change the note title |
| `/subtitle [text]` | Set the subtitle, or clear it with no text |
| `/review [n]` | Print the note, numbered and color-coded (last `n` entries if given) |
| `/export` | Write a standalone HTML report and open it |
| `/export-pdf` | Write a PDF report |
| `/path` | Show where the note file is |
| `/help` | Full command list |
| `/quit` | End the session (Ctrl+C and Ctrl+D also work) |

Entry numbers are positions in the file. If you delete or insert entries by hand, the ones after them renumber.

## Browser interface

```
python notelog.py --serve --title "Shift log"
```

Opens `http://127.0.0.1:8765/`. It edits the same note file as the terminal mode, so you can use both at once; the page refreshes every couple of seconds.

- **Enter** adds a note, **Shift+Enter** adds a flag, **Ctrl+Enter** adds a critical
- Hover an entry to toggle Flag or Crit
- Click the title or subtitle to edit it
- Search and filter to critical or flagged entries
- Download PDF, HTML, or Markdown (the Markdown download is the note file itself)

One note is served per run. Pick it with the same `--title`, `--file`, and `--dir` options as the terminal mode.

### Reaching it from other devices

The server binds to localhost by default. To use it from another device on your network:

```
python notelog.py --serve --host 0.0.0.0 --token auto
```

Any host other than localhost requires `--token`. Use `--token auto` to generate one, or pass your own. Open the URL it prints; the token is part of the URL.

Security notes:

- It serves plain HTTP with a single shared token. Keep it on a trusted network or behind a VPN or reverse proxy with TLS. Don't expose it directly to the internet.
- On localhost, requests with an unexpected `Host` header are rejected, and writes require a custom header so other websites can't post to it.
- Input is collapsed to a single line, so pasted text can't create fake entries or headings.

## Note format

Notes are Markdown with a small frontmatter block:

```markdown
---
title: "Grass fire - Hwy 9"
subtitle: "Dispatch ops"
created: 2026-09-02T19:16:35
tags: [area/dispatch]
---

- `2026-09-02 19:16:35` Unit 4 en route
- `2026-09-02 19:16:50` **CRITICAL** ==Structure fire confirmed, evac ordered==

## Phase 2

- `2026-09-02 19:17:10` **FLAG** Command established
```

You can edit notes in any editor. Exports include only timestamped entries and `##` headings; other lines are ignored. Indented lines under an entry are treated as a continuation of it. Unknown frontmatter keys are preserved.

I personally prefer Obsidian, this is what an exported MD file looks like in there, or you can do some tricks to write directly into your Obsidian Vault:
<img width="1996" height="1510" alt="obsidian ss notelog" src="https://github.com/user-attachments/assets/94636d19-67a9-47f2-9947-574218e85ec4" />


## Exports

Exports are written to an `exports/` folder next to the note (or `--export-dir`), named after the note.

- **HTML**: a single self-contained file with search and critical/flagged filters. No external assets.
- **PDF**: title, subtitle, summary counts, numbered entries, page footer. Critical and flagged entries are colored.

If you commit your notes to a repo, add `exports/` to `.gitignore`.

## Building a Windows executable

```
pip install pyinstaller reportlab
pyinstaller --onefile --console --name notelog notelog.py
```

The executable is `dist/notelog.exe`. It runs standalone and writes notes to the folder you launch it from, unless you set `--dir`.

## Limitations

- Entries are single lines
- PDF export uses built-in fonts, so characters outside Western European alphabets won't render in the PDF (the HTML export handles them)
- Colored terminal output needs a modern terminal (Windows Terminal, PowerShell on Windows 10+, or any standard Unix terminal)
- The browser interface serves one note per run; Notelog.html has a switcher interface
- Notelog.html: Please save often, as I am still vetting this code; browser/computer crashes, page refreshes, etc. could *potentially* lead to data loss, use at your own discretion.

Transparency disclosure: This program was written by Claude Code, however the developer is actively working to vet the code and assure this program confines to programming and security best-practices.
