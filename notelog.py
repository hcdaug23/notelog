#!/usr/bin/env python3
"""
notelog.py - fast timestamped note logger (terminal or browser)

Type a line, hit Enter, it's saved with a timestamp and a number. Use it for
radio traffic, meeting notes, field notes, shift logs - anything narrative.
Offline, stdlib only (PDF export also needs reportlab: pip install reportlab).

Usage:
    python notelog.py                                  # Log YYYY-MM-DD.md in the current folder
    python notelog.py --title "Grass fire - Hwy 9"      # topic note (resumes if it exists)
    python notelog.py -t "Staff meeting" --subtitle "Ops review"
    python notelog.py --dir ~/notes --save-config       # remember the notes folder
    python notelog.py --serve -t "Shift log"            # browser interface, see below

Options:
    --file/-f PATH      exactly this note file (overrides --dir/--title naming)
    --dir PATH          folder for notes (default: current folder)
    --title/-t TEXT     note title (shown on exports; names the file)
    --subtitle TEXT     second header line on exports
    --section/-s TEXT   start the session with a ## section heading
    --tags TEXT         comma-separated tags added to new notes
    --export-dir PATH   where exports go (default: "exports" beside the note)
    --save-config       remember --dir/--tags/--export-dir in ~/.notelog.json

In-session commands (start a line with /):
    /title <text>       change the note title
    /subtitle [text]    set the subtitle; no text clears it
    /section <name>     start a new ## section (alias: /session)
    /flag <text>        new entry marked FLAG
    /critical <text>    new entry marked CRITICAL (alias: /crit)
    /mark <n> [crit|flag|none]
                        change entry #n after the fact. Toggles: marking an entry
                        that already has that mark makes it normal again.
                        Default mark is critical. Several numbers work: /mark 4 9 12
    /rcrit <n>          shortcut for /mark <n> crit
    /rflag <n>          shortcut for /mark <n> flag
    /review [n]         print the note, numbered and color-coded (last n if given)
    /export             standalone HTML report (opens in your browser)
    /export-pdf         PDF report (needs reportlab)
    /path               show where the note file lives
    /note               print a blank line in the console (not saved)
    /help               show this text
    /quit               end the session (also Ctrl+C / Ctrl+D)

Browser interface:
    python notelog.py --serve [-t TITLE] [--port 8765] [--host 127.0.0.1] [--token SECRET]
    Add notes, flag/unflag entries, edit the title, search/filter, and download
    PDF / HTML / Markdown, all from the browser. It edits the same note file as
    the terminal mode, so the two can be used side by side. Binds to localhost
    by default. Any other --host (for example 0.0.0.0 to reach it from other
    devices on your network) requires --token (use --token auto to generate one);
    open the URL it prints, which includes the token.

Note format (plain Markdown):
    ---
    title: "..."            <- frontmatter: title, subtitle, created, tags
    ---
    - `2026-09-02 19:16:35` normal entry
    - `2026-09-02 19:16:40` **FLAG** flagged entry
    - `2026-09-02 19:16:50` **CRITICAL** ==critical entry==
    ## Section heading

Entry numbers are positions in the file (1 = first entry), so deleting or
inserting entries by hand renumbers the ones after them. Exports include only
timestamped entries and ## headings.
"""

import argparse
import hmac
import json
import re
import secrets
import sys
import threading
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, urlparse

CONFIG_PATH = Path.home() / ".notelog.json"
LOCK = threading.RLock()  # serializes file edits (terminal session + web requests)

# ---------------------------------------------------------------------------
# Terminal colors (ANSI). Windows needs VT processing switched on explicitly.
# ---------------------------------------------------------------------------

RESET = "\033[0m"
BOLD = "\033[1m"
RED = "\033[31m"
YELLOW = "\033[33m"
CYAN = "\033[36m"
DIM = "\033[2m"


def enable_windows_ansi():
    if sys.platform == "win32":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            kernel32.SetConsoleMode(kernel32.GetStdHandle(-11), 7)
        except Exception:
            pass  # no color is not fatal


def timestamp():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def clean_line(s, limit=None):
    """Collapse to a single line so input can never inject extra lines into the note."""
    if not isinstance(s, str):
        return ""
    s = " ".join(s.splitlines()).strip()
    return s[:limit] if limit else s


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

def load_config():
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_config(cfg):
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# Frontmatter helpers (minimal YAML: one "key: value" per line; lines we don't
# know about are preserved untouched)
# ---------------------------------------------------------------------------

FM_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.S)


def split_frontmatter(text):
    m = FM_RE.match(text)
    if m:
        return m.group(1).splitlines(), text[m.end():]
    return None, text


def decode_value(raw):
    raw = raw.strip()
    if raw.startswith('"'):
        try:
            return json.loads(raw)
        except ValueError:
            pass
    if len(raw) >= 2 and raw[0] == raw[-1] == "'":
        return raw[1:-1].replace("''", "'")
    return raw.strip('"')


def get_meta(fm_lines, key):
    if not fm_lines:
        return ""
    pat = re.compile(r"^" + re.escape(key) + r":\s*(.*)$")
    for ln in fm_lines:
        m = pat.match(ln)
        if m:
            return decode_value(m.group(1))
    return ""


def set_meta(fm_lines, key, value):
    """Return frontmatter lines with key set; an empty value removes the key."""
    lines = list(fm_lines or [])
    pat = re.compile(r"^" + re.escape(key) + r":")
    new = f"{key}: {json.dumps(value, ensure_ascii=False)}" if value else None
    for i, ln in enumerate(lines):
        if pat.match(ln):
            if new is None:
                del lines[i]
            else:
                lines[i] = new
            return lines
    if new is not None:
        if key == "title":
            lines.insert(0, new)
        else:
            lines.append(new)
    return lines


def render_frontmatter(lines):
    return "---\n" + "\n".join(lines) + "\n---\n\n"


def update_note_meta(path, **changes):
    with LOCK:
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        fm, body = split_frontmatter(text)
        fm = fm or []
        for key, value in changes.items():
            fm = set_meta(fm, key, value)
        path.write_text(render_frontmatter(fm) + body.lstrip("\r\n"), encoding="utf-8")


def init_note(path, title, subtitle, tags):
    """Create the note with frontmatter, or apply --title/--subtitle to an existing one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists() or path.stat().st_size == 0:
        fm = []
        if title:
            fm.append("title: " + json.dumps(title, ensure_ascii=False))
        if subtitle:
            fm.append("subtitle: " + json.dumps(subtitle, ensure_ascii=False))
        fm.append("created: " + datetime.now().isoformat(timespec="seconds"))
        tag_list = [t.strip().lstrip("#") for t in (tags or "").split(",") if t.strip()]
        if tag_list:
            fm.append("tags: [" + ", ".join(tag_list) + "]")
        path.write_text(render_frontmatter(fm), encoding="utf-8")
        return
    meta, _ = parse_note(path)
    changes = {}
    if title and title != meta["title"]:
        changes["title"] = title
    if subtitle and subtitle != meta["subtitle"]:
        changes["subtitle"] = subtitle
    if changes:
        update_note_meta(path, **changes)


# ---------------------------------------------------------------------------
# Writing / parsing entries
# ---------------------------------------------------------------------------

TS_PAT = r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}"
ENTRY_RE = re.compile(r"^-\s+`(?P<ts>" + TS_PAT + r")`\s+(?:\*\*(?P<tag>FLAG|CRITICAL)\*\*\s+)?(?P<text>.*)$")
SECTION_RE = re.compile(r"^##\s+(?P<text>.+?)\s*$")
LEGACY_RE = re.compile(r"^\[(?P<ts>" + TS_PAT + r")\]\s*(?:\[(?P<tag>[A-Z]+)\]\s*)?(?P<text>.*)$")


def append_text(path, s):
    """Open, append, close on every write: crash-safe and safe alongside other editors."""
    with LOCK:
        needs_nl = False
        if path.exists() and path.stat().st_size:
            with open(path, "rb") as fh:
                fh.seek(-1, 2)
                needs_nl = fh.read(1) != b"\n"
        with open(path, "a", encoding="utf-8") as fh:
            if needs_nl:
                fh.write("\n")
            fh.write(s)


def format_entry(ts, tag, text):
    if tag == "CRITICAL":
        return f"- `{ts}` **CRITICAL** =={text}==\n"
    if tag == "FLAG":
        return f"- `{ts}` **FLAG** {text}\n"
    return f"- `{ts}` {text}\n"


def write_section(path, name):
    append_text(path, f"\n## {name}\n\n")


def match_line(raw):
    """Classify one line of the note body -> {ts, tag, text} or None.
    Also understands logs written by the old radiolog.py."""
    m = ENTRY_RE.match(raw)
    if m:
        tag = m.group("tag") or ""
        t = m.group("text")
        if tag == "CRITICAL" and len(t) >= 4 and t.startswith("==") and t.endswith("=="):
            t = t[2:-2]
        return {"ts": m.group("ts"), "tag": tag, "text": t}
    m = SECTION_RE.match(raw)
    if m:
        return {"ts": "", "tag": "SECTION", "text": m.group("text")}
    m = LEGACY_RE.match(raw)
    if m:
        tag = m.group("tag") or ""
        if tag == "SESSION":
            return {"ts": "", "tag": "SECTION", "text": m.group("text")}
        return {"ts": m.group("ts"), "tag": tag, "text": m.group("text")}
    return None


def parse_note(path):
    """Return (meta, entries). Entries carry n = their position (sections have n = 0)."""
    meta = {"title": "", "subtitle": "", "created": ""}
    entries = []
    if not path.exists():
        return meta, entries
    text = path.read_text(encoding="utf-8")
    fm, body = split_frontmatter(text)
    for key in meta:
        meta[key] = get_meta(fm, key)
    n = 0
    for raw in body.splitlines():
        if not raw.strip():
            continue
        d = match_line(raw)
        if d:
            if d["tag"] == "SECTION":
                d["n"] = 0
            else:
                n += 1
                d["n"] = n
            entries.append(d)
        elif raw[0] in " \t" and entries and entries[-1]["tag"] != "SECTION":
            entries[-1]["text"] += " " + raw.strip()  # indented continuation line
    return meta, entries


def apply_mark(path, n, want):
    """Change entry #n. want is 'FLAG' or 'CRITICAL' (toggles back to normal if the
    entry already has that mark) or '' (clear). Returns (old, new, entry) or None."""
    with LOCK:
        text = path.read_text(encoding="utf-8")
        m = FM_RE.match(text)
        head, body = (text[:m.end()], text[m.end():]) if m else ("", text)
        lines = body.splitlines(keepends=True)
        count = 0
        for i, line in enumerate(lines):
            parts = line.splitlines()
            d = match_line(parts[0]) if parts else None
            if not d or d["tag"] == "SECTION":
                continue
            count += 1
            if count == n:
                old = d["tag"]
                new = "" if (not want or old == want) else want
                lines[i] = format_entry(d["ts"], new, d["text"])
                path.write_text(head + "".join(lines), encoding="utf-8")
                return old, new, d
    return None


def display_title(meta, path):
    return meta["title"] or path.stem


def count_entries(entries):
    return sum(1 for e in entries if e["tag"] != "SECTION")


def export_dir_for(note_path, export_dir):
    d = Path(export_dir).expanduser() if export_dir else note_path.parent / "exports"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------------------------------------------------------------------------
# Terminal review
# ---------------------------------------------------------------------------

def print_review(path, limit=None):
    meta, entries = parse_note(path)
    if limit:
        entries = entries[-limit:]
    if not entries:
        print("(no entries yet)")
        return
    print(f"\n{BOLD}{display_title(meta, path)}{RESET}")
    if meta["subtitle"]:
        print(f"{DIM}{meta['subtitle']}{RESET}")
    print(f"{DIM}----- {count_entries(entries)} entries -----{RESET}")
    for e in entries:
        if e["tag"] == "CRITICAL":
            print(f"{BOLD}{RED}#{e['n']} [{e['ts']}] !! CRITICAL !! {e['text']}{RESET}")
        elif e["tag"] == "FLAG":
            print(f"{YELLOW}#{e['n']} [{e['ts']}] [FLAG] {e['text']}{RESET}")
        elif e["tag"] == "SECTION":
            print(f"{CYAN}{BOLD}--- {e['text']} ---{RESET}")
        else:
            print(f"#{e['n']} [{e['ts']}] {e['text']}")
    print(f"{DIM}----- end -----{RESET}\n")


# ---------------------------------------------------------------------------
# HTML export (single self-contained file, no network, no external assets)
# ---------------------------------------------------------------------------

HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%%TITLE%%</title>
<style>
  :root {
    --bg: #0f1216; --panel: #171b21; --text: #e6e9ef; --dim: #8891a0;
    --border: #262b33; --critical: #ff4d4f; --critical-bg: #3a1214;
    --flag: #f5b942; --flag-bg: #33280a; --section: #4fa8ff; --accent: #4fa8ff;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; padding: 2rem; background: var(--bg); color: var(--text);
    font-family: -apple-system, Segoe UI, Roboto, sans-serif;
  }
  h1 { font-size: 1.5rem; margin: 0 0 0.25rem 0; }
  .subtitle { font-size: 1rem; color: var(--dim); margin-bottom: 0.25rem; }
  .meta { color: var(--dim); font-size: 0.85rem; margin-bottom: 1.5rem; }
  .controls {
    display: flex; gap: 0.5rem; margin-bottom: 1rem; flex-wrap: wrap;
    position: sticky; top: 0; background: var(--bg); padding: 0.75rem 0; z-index: 5;
  }
  input[type=text] {
    flex: 1; min-width: 180px; background: var(--panel); border: 1px solid var(--border);
    color: var(--text); padding: 0.5rem 0.75rem; border-radius: 6px; font-size: 0.9rem;
  }
  button {
    background: var(--panel); border: 1px solid var(--border); color: var(--text);
    padding: 0.5rem 0.9rem; border-radius: 6px; cursor: pointer; font-size: 0.85rem;
  }
  button.active { border-color: var(--accent); color: var(--accent); }
  .entry {
    border: 1px solid var(--border); border-left-width: 4px; border-radius: 6px;
    padding: 0.6rem 0.9rem; margin-bottom: 0.5rem; background: var(--panel);
    font-family: ui-monospace, Consolas, monospace; font-size: 0.9rem; line-height: 1.4;
  }
  .entry.critical { border-left-color: var(--critical); background: var(--critical-bg); }
  .entry.flag { border-left-color: var(--flag); background: var(--flag-bg); }
  .entry.section {
    border-left-color: var(--section); background: transparent; border-color: transparent;
    color: var(--section); font-weight: 700; font-size: 1rem; margin-top: 1rem;
  }
  .entry.plain { border-left-color: var(--border); }
  .num { color: var(--dim); margin-right: 0.6rem; }
  .ts { color: var(--dim); margin-right: 0.75rem; }
  .tagpill {
    display: inline-block; font-size: 0.7rem; font-weight: 700; padding: 0.1rem 0.4rem;
    border-radius: 4px; margin-right: 0.5rem; vertical-align: middle;
  }
  .critical .tagpill { background: var(--critical); color: #fff; }
  .flag .tagpill { background: var(--flag); color: #221a02; }
  .count { color: var(--dim); font-size: 0.8rem; margin-bottom: 0.75rem; }
  #empty { color: var(--dim); padding: 2rem 0; text-align: center; }
  @media print {
    body { background: #fff; color: #000; }
    .controls { display: none; }
    .entry { background: #fff; border-color: #ccc; }
    .entry.critical { background: #fde8e8; }
    .entry.flag { background: #fff4d6; }
  }
</style>
</head>
<body>
  <h1>%%TITLE%%</h1>
  %%SUBTITLE%%
  <div class="meta">generated %%GENERATED%% &middot; %%COUNT%% entries</div>
  <div class="controls">
    <input type="text" id="search" placeholder="Search text...">
    <button id="btn-all" class="active">All</button>
    <button id="btn-critical">Critical only</button>
    <button id="btn-flag">Flagged only</button>
  </div>
  <div class="count" id="count"></div>
  <div id="entries"></div>
  <div id="empty" style="display:none;">No matching entries.</div>

<script>
const DATA = %%DATA%%;
let filterMode = "all";
let searchTerm = "";

const esc = s => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

function cls(tag) {
  if (tag === "CRITICAL") return "critical";
  if (tag === "FLAG") return "flag";
  if (tag === "SECTION") return "section";
  return "plain";
}

function render() {
  const box = document.getElementById("entries");
  box.innerHTML = "";
  let shown = 0;
  DATA.forEach(e => {
    const isSection = e.tag === "SECTION";
    if (filterMode === "critical" && e.tag !== "CRITICAL") return;
    if (filterMode === "flag" && e.tag !== "FLAG") return;
    if (searchTerm && !e.text.toLowerCase().includes(searchTerm)) return;
    if (!isSection) shown++;
    const div = document.createElement("div");
    div.className = "entry " + cls(e.tag);
    if (isSection) {
      div.innerHTML = esc(e.text);
    } else {
      const pill = (e.tag === "CRITICAL" || e.tag === "FLAG")
        ? `<span class="tagpill">${e.tag}</span>` : "";
      div.innerHTML = `<span class="num">#${Number(e.n)}</span><span class="ts">[${esc(e.ts)}]</span>${pill}${esc(e.text)}`;
    }
    box.appendChild(div);
  });
  document.getElementById("count").textContent = shown + " shown";
  document.getElementById("empty").style.display = shown === 0 ? "block" : "none";
}

document.getElementById("search").addEventListener("input", ev => {
  searchTerm = ev.target.value.toLowerCase();
  render();
});

["all", "critical", "flag"].forEach(mode => {
  document.getElementById("btn-" + mode).addEventListener("click", () => {
    filterMode = mode;
    document.querySelectorAll(".controls button").forEach(b => b.classList.remove("active"));
    document.getElementById("btn-" + mode).classList.add("active");
    render();
  });
});

render();
</script>
</body>
</html>
"""


def html_escape(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def export_html(note_path, export_dir=None):
    meta, entries = parse_note(note_path)
    title = display_title(meta, note_path)
    values = {
        "TITLE": html_escape(title),
        "SUBTITLE": f'<div class="subtitle">{html_escape(meta["subtitle"])}</div>' if meta["subtitle"] else "",
        "GENERATED": timestamp(),
        "COUNT": str(count_entries(entries)),
        # "<" escaped so note text can never close the script tag
        "DATA": json.dumps(entries, ensure_ascii=False).replace("<", "\\u003c"),
    }
    # single-pass substitution so note text can't be re-expanded as a placeholder
    html = re.sub(r"%%(\w+)%%", lambda m: values.get(m.group(1), m.group(0)), HTML_TEMPLATE)
    out_path = export_dir_for(note_path, export_dir) / f"{note_path.stem}.html"
    out_path.write_text(html, encoding="utf-8")
    return out_path


# ---------------------------------------------------------------------------
# PDF export (needs reportlab)
# ---------------------------------------------------------------------------

def export_pdf(note_path, export_dir=None):
    try:
        from reportlab.lib.pagesizes import letter
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib.units import inch
        from reportlab.lib import colors
        from reportlab.platypus import (
            SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable
        )
        from reportlab.lib.enums import TA_LEFT
    except ImportError:
        raise RuntimeError("reportlab isn't installed. Run: pip install reportlab")

    meta, entries = parse_note(note_path)
    title = display_title(meta, note_path)
    subtitle = meta["subtitle"]
    out_path = export_dir_for(note_path, export_dir) / f"{note_path.stem}.pdf"

    def esc(text):
        return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("ReportTitle", parent=styles["Title"], fontSize=18, spaceAfter=2)
    subtitle_style = ParagraphStyle(
        "ReportSubtitle", parent=styles["Normal"], fontSize=11, alignment=1,
        textColor=colors.HexColor("#444444"), spaceAfter=4,
    )
    meta_style = ParagraphStyle(
        "Meta", parent=styles["Normal"], fontSize=9, textColor=colors.HexColor("#666666")
    )
    entry_style = ParagraphStyle(
        "Entry", parent=styles["Normal"], fontName="Helvetica", fontSize=10,
        leading=14, alignment=TA_LEFT,
    )
    critical_style = ParagraphStyle(
        "Critical", parent=entry_style, textColor=colors.HexColor("#8a0000"),
        fontName="Helvetica-Bold",
    )
    flag_style = ParagraphStyle(
        "Flag", parent=entry_style, textColor=colors.HexColor("#8a5a00"),
        fontName="Helvetica-Bold",
    )
    section_style = ParagraphStyle(
        "Section", parent=entry_style, textColor=colors.HexColor("#1a4d8f"),
        fontName="Helvetica-Bold", fontSize=11, spaceBefore=10, spaceAfter=4,
    )

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.HexColor("#888888"))
        canvas.drawString(0.75 * inch, 0.5 * inch, title[:90])
        canvas.drawRightString(letter[0] - 0.75 * inch, 0.5 * inch, f"Page {doc.page}")
        canvas.restoreState()

    doc = SimpleDocTemplate(
        str(out_path), pagesize=letter, title=title,
        topMargin=0.75 * inch, bottomMargin=0.75 * inch,
        leftMargin=0.75 * inch, rightMargin=0.75 * inch,
    )
    story = [Paragraph(esc(title), title_style)]
    if subtitle:
        story.append(Paragraph(esc(subtitle), subtitle_style))
    story.append(Paragraph(
        f"generated {timestamp()} &nbsp;&middot;&nbsp; {count_entries(entries)} entries",
        meta_style,
    ))
    story.append(Spacer(1, 10))
    story.append(HRFlowable(width="100%", color=colors.HexColor("#cccccc")))
    story.append(Spacer(1, 10))

    critical_count = sum(1 for e in entries if e["tag"] == "CRITICAL")
    flag_count = sum(1 for e in entries if e["tag"] == "FLAG")
    if critical_count or flag_count:
        summary = Table(
            [["Critical", "Flagged", "Total"],
             [str(critical_count), str(flag_count), str(count_entries(entries))]],
            colWidths=[1.5 * inch] * 3,
        )
        summary.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eeeeee")),
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 9),
            ("ALIGN", (0, 0), (-1, -1), "CENTER"),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#dddddd")),
            ("TEXTCOLOR", (0, 1), (0, 1), colors.HexColor("#8a0000")),
            ("TEXTCOLOR", (1, 1), (1, 1), colors.HexColor("#8a5a00")),
        ]))
        story.append(summary)
        story.append(Spacer(1, 14))

    for e in entries:
        text = esc(e["text"])
        num = f"<font color='#888888'>#{e['n']}</font> "
        if e["tag"] == "CRITICAL":
            story.append(Paragraph(f"{num}[{e['ts']}] &nbsp;<b>CRITICAL</b> &mdash; {text}", critical_style))
        elif e["tag"] == "FLAG":
            story.append(Paragraph(f"{num}[{e['ts']}] &nbsp;<b>FLAG</b> &mdash; {text}", flag_style))
        elif e["tag"] == "SECTION":
            story.append(Paragraph(text, section_style))
            story.append(HRFlowable(width="100%", color=colors.HexColor("#dddddd")))
        else:
            story.append(Paragraph(f"{num}[{e['ts']}] &nbsp;{text}", entry_style))
        story.append(Spacer(1, 3))

    if not entries:
        story.append(Paragraph("No entries logged.", entry_style))

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return out_path


# ---------------------------------------------------------------------------
# Browser interface (stdlib http.server; one note per server)
# ---------------------------------------------------------------------------

WEB_UI_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Notes</title>
<style>
  :root {
    --bg: #0f1216; --panel: #171b21; --text: #e6e9ef; --dim: #8891a0;
    --border: #262b33; --critical: #ff4d4f; --critical-bg: #3a1214;
    --flag: #f5b942; --flag-bg: #33280a; --section: #4fa8ff; --accent: #4fa8ff;
  }
  * { box-sizing: border-box; }
  html, body { height: 100%; }
  body {
    margin: 0; display: flex; flex-direction: column; background: var(--bg); color: var(--text);
    font-family: -apple-system, Segoe UI, Roboto, sans-serif;
  }
  header { padding: 1rem 1.25rem 0.5rem; }
  .field {
    display: block; width: 100%; background: transparent; color: var(--text);
    border: 1px solid transparent; border-radius: 6px; padding: 0.15rem 0.4rem; font-family: inherit;
  }
  .field:hover, .field:focus { border-color: var(--border); outline: none; }
  #title { font-size: 1.5rem; font-weight: 700; }
  #subtitle { font-size: 1rem; color: var(--dim); }
  .toolbar {
    display: flex; gap: 0.5rem; flex-wrap: wrap; align-items: center;
    padding: 0.6rem 1.25rem; border-bottom: 1px solid var(--border);
  }
  .grow { flex: 1; min-width: 160px; }
  input.box {
    background: var(--panel); border: 1px solid var(--border); color: var(--text);
    padding: 0.5rem 0.75rem; border-radius: 6px; font-size: 0.9rem; font-family: inherit;
  }
  input.box:focus { outline: none; border-color: var(--accent); }
  button, a.btn {
    background: var(--panel); border: 1px solid var(--border); color: var(--text);
    padding: 0.45rem 0.8rem; border-radius: 6px; cursor: pointer; font-size: 0.85rem;
    text-decoration: none; font-family: inherit;
  }
  button.active { border-color: var(--accent); color: var(--accent); }
  .sep { width: 1px; align-self: stretch; background: var(--border); margin: 0 0.25rem; }
  #status { color: var(--dim); font-size: 0.75rem; }
  main { flex: 1; overflow-y: auto; padding: 1rem 1.25rem; }
  .entry {
    display: flex; gap: 0.6rem; align-items: baseline;
    border: 1px solid var(--border); border-left-width: 4px; border-radius: 6px;
    padding: 0.5rem 0.8rem; margin-bottom: 0.4rem; background: var(--panel);
    font-family: ui-monospace, Consolas, monospace; font-size: 0.9rem; line-height: 1.4;
  }
  .entry.critical { border-left-color: var(--critical); background: var(--critical-bg); }
  .entry.flag { border-left-color: var(--flag); background: var(--flag-bg); }
  .entry.section {
    border-color: transparent; border-left-color: var(--section); background: transparent;
    color: var(--section); font-weight: 700; font-size: 1rem; margin-top: 1rem; display: block;
  }
  .num { color: var(--dim); min-width: 2.6rem; text-align: right; }
  .ts { color: var(--dim); white-space: nowrap; }
  .text { flex: 1; word-break: break-word; }
  .tagpill {
    display: inline-block; font-size: 0.7rem; font-weight: 700; padding: 0.1rem 0.4rem;
    border-radius: 4px; margin-right: 0.5rem; vertical-align: middle;
  }
  .critical .tagpill { background: var(--critical); color: #fff; }
  .flag .tagpill { background: var(--flag); color: #221a02; }
  .acts { display: flex; gap: 0.25rem; opacity: 0; transition: opacity 0.1s; }
  .entry:hover .acts, .entry:focus-within .acts { opacity: 1; }
  @media (hover: none) { .acts { opacity: 1; } }
  .acts button { padding: 0.15rem 0.5rem; font-size: 0.75rem; }
  .acts button.on[data-tag="FLAG"] { border-color: var(--flag); color: var(--flag); }
  .acts button.on[data-tag="CRITICAL"] { border-color: var(--critical); color: var(--critical); }
  #empty { color: var(--dim); padding: 2rem 0; text-align: center; }
  footer { display: flex; gap: 0.5rem; padding: 0.75rem 1.25rem; border-top: 1px solid var(--border); background: var(--bg); }
</style>
</head>
<body>
  <header>
    <input class="field" id="title" type="text" placeholder="Title" spellcheck="false">
    <input class="field" id="subtitle" type="text" placeholder="Subtitle (optional)" spellcheck="false">
  </header>
  <div class="toolbar">
    <input class="box grow" type="text" id="search" placeholder="Search...">
    <button id="btn-all" class="active">All</button>
    <button id="btn-critical">Critical</button>
    <button id="btn-flag">Flagged</button>
    <span class="sep"></span>
    <a class="btn" id="x-pdf" target="_blank" rel="noopener">PDF</a>
    <a class="btn" id="x-html" target="_blank" rel="noopener">HTML</a>
    <a class="btn" id="x-md">Markdown</a>
    <span id="status"></span>
  </div>
  <main id="list"></main>
  <footer>
    <input class="box grow" type="text" id="compose" autocomplete="off" autofocus
           placeholder="Type a note, then Enter  (Shift+Enter = flag, Ctrl+Enter = critical)">
    <button id="b-add">Add</button>
    <button id="b-flag">Flag</button>
    <button id="b-crit">Critical</button>
    <button id="b-sec">Section</button>
  </footer>

<script>
const TOKEN = new URLSearchParams(location.search).get("token") || "";
const q = TOKEN ? "?token=" + encodeURIComponent(TOKEN) : "";
let DATA = { title: "", subtitle: "", entries: [] };
let filterMode = "all", searchTerm = "", lastJson = "", firstDraw = true;

const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
const cls = tag => tag === "CRITICAL" ? "critical" : tag === "FLAG" ? "flag" : tag === "SECTION" ? "section" : "plain";

$("x-pdf").href = "/export/pdf" + q;
$("x-html").href = "/export/html" + q;
$("x-md").href = "/export/md" + q;

async function api(path, body) {
  const opt = { headers: { "X-NoteLog": "1", "X-Token": TOKEN } };
  if (body !== undefined) {
    opt.method = "POST";
    opt.headers["Content-Type"] = "application/json";
    opt.body = JSON.stringify(body);
  }
  const r = await fetch(path, opt);
  if (!r.ok) throw new Error(await r.text());
  return r.json();
}

function row(e) {
  if (e.tag === "SECTION") return `<div class="entry section">${esc(e.text)}</div>`;
  const n = Number(e.n);
  const pill = (e.tag === "CRITICAL" || e.tag === "FLAG") ? `<span class="tagpill">${e.tag}</span>` : "";
  const acts = `<span class="acts">` +
    `<button data-n="${n}" data-tag="FLAG" class="${e.tag === "FLAG" ? "on" : ""}">Flag</button>` +
    `<button data-n="${n}" data-tag="CRITICAL" class="${e.tag === "CRITICAL" ? "on" : ""}">Crit</button></span>`;
  return `<div class="entry ${cls(e.tag)}"><span class="num">#${n}</span>` +
    `<span class="ts">${esc(e.ts)}</span><span class="text">${pill}${esc(e.text)}</span>${acts}</div>`;
}

function draw() {
  const list = $("list");
  const stick = firstDraw || list.scrollHeight - list.scrollTop - list.clientHeight < 80;
  if (document.activeElement !== $("title")) $("title").value = DATA.title;
  if (document.activeElement !== $("subtitle")) $("subtitle").value = DATA.subtitle;
  document.title = DATA.title || "Notes";
  let html = "", shown = 0;
  DATA.entries.forEach(e => {
    if (filterMode === "critical" && e.tag !== "CRITICAL") return;
    if (filterMode === "flag" && e.tag !== "FLAG") return;
    if (searchTerm && !e.text.toLowerCase().includes(searchTerm)) return;
    if (e.tag !== "SECTION") shown++;
    html += row(e);
  });
  list.innerHTML = html || `<div id="empty">No matching entries.</div>`;
  if (stick) list.scrollTop = list.scrollHeight;
  firstDraw = false;
}

async function refresh(force) {
  try {
    const d = await api("/api/note");
    $("status").textContent = "live";
    const j = JSON.stringify(d);
    if (!force && j === lastJson) return;
    lastJson = j;
    DATA = d;
    draw();
  } catch (err) {
    $("status").textContent = "disconnected";
  }
}

async function act(path, body) {
  try { await api(path, body); } catch (err) { alert(err.message); }
  await refresh(true);
}

async function add(tag) {
  const text = $("compose").value.trim();
  if (!text) return;
  $("compose").value = "";
  await act("/api/entry", { text, tag });
  $("list").scrollTop = $("list").scrollHeight;
}

async function addSection() {
  const name = $("compose").value.trim();
  if (!name) return;
  $("compose").value = "";
  await act("/api/section", { name });
  $("list").scrollTop = $("list").scrollHeight;
}

$("compose").addEventListener("keydown", ev => {
  if (ev.key !== "Enter" || ev.isComposing) return;
  ev.preventDefault();
  add(ev.ctrlKey || ev.metaKey ? "CRITICAL" : ev.shiftKey ? "FLAG" : "");
});
$("b-add").onclick = () => add("");
$("b-flag").onclick = () => add("FLAG");
$("b-crit").onclick = () => add("CRITICAL");
$("b-sec").onclick = addSection;

$("list").addEventListener("click", ev => {
  const b = ev.target.closest(".acts button");
  if (b) act("/api/mark", { n: Number(b.dataset.n), tag: b.dataset.tag });
});

$("title").addEventListener("change", () => act("/api/meta", { title: $("title").value }));
$("subtitle").addEventListener("change", () => act("/api/meta", { subtitle: $("subtitle").value }));

$("search").addEventListener("input", ev => { searchTerm = ev.target.value.toLowerCase(); draw(); });
["all", "critical", "flag"].forEach(mode => {
  $("btn-" + mode).addEventListener("click", () => {
    filterMode = mode;
    document.querySelectorAll(".toolbar button").forEach(b => b.classList.remove("active"));
    $("btn-" + mode).classList.add("active");
    draw();
  });
});

refresh(true);
setInterval(() => { if (!document.hidden) refresh(false); }, 2000);
</script>
</body>
</html>
"""


def note_snapshot(path):
    meta, entries = parse_note(path)
    return {
        "title": display_title(meta, path),
        "subtitle": meta["subtitle"],
        "file": path.name,
        "entries": entries,
    }


def make_handler(ctx):
    class Handler(BaseHTTPRequestHandler):
        server_version = "notelog"

        def log_message(self, *args):
            pass  # keep the terminal quiet

        # -- helpers --------------------------------------------------------
        def _send(self, code, body, ctype, extra=None):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj), "application/json; charset=utf-8")

        def _err(self, code, msg):
            self._json({"error": msg}, code)

        def _host_ok(self):
            h = self.headers.get("Host") or ""
            name = h[1:h.find("]")] if h.startswith("[") else h.split(":")[0]
            return name.lower() in ("localhost", "127.0.0.1", "::1")

        def _guard(self, api=False):
            # Loopback-only servers reject foreign Host headers (DNS rebinding).
            if ctx.loopback and not self._host_ok():
                self._err(403, "bad host")
                return False
            if ctx.token:
                qs = parse_qs(urlparse(self.path).query)
                supplied = self.headers.get("X-Token") or (qs.get("token") or [""])[0]
                if not hmac.compare_digest(supplied.encode(), ctx.token.encode()):
                    self._err(401, "token required - open the URL printed by notelog")
                    return False
            # A custom header forces a CORS preflight, so other websites can't
            # make the browser write to the note.
            if api and self.headers.get("X-NoteLog") is None:
                self._err(403, "missing header")
                return False
            return True

        # -- routes ---------------------------------------------------------
        def do_GET(self):
            route = urlparse(self.path).path
            if not self._guard(api=route.startswith("/api/")):
                return
            try:
                if route == "/":
                    self._send(200, WEB_UI_TEMPLATE, "text/html; charset=utf-8")
                elif route == "/api/note":
                    with LOCK:
                        snap = note_snapshot(ctx.note_path)
                    self._json(snap)
                elif route.startswith("/export/"):
                    self._export(route[len("/export/"):])
                else:
                    self._err(404, "not found")
            except RuntimeError as exc:
                self._send(501, str(exc), "text/plain; charset=utf-8")
            except Exception as exc:  # keep the server alive
                self._err(500, str(exc))

        def _export(self, kind):
            path = ctx.note_path
            with LOCK:
                if kind == "pdf":
                    out, ctype, disp = export_pdf(path, ctx.export_dir), "application/pdf", "inline"
                elif kind == "html":
                    out, ctype, disp = export_html(path, ctx.export_dir), "text/html; charset=utf-8", "inline"
                elif kind == "md":
                    out, ctype, disp = path, "text/markdown; charset=utf-8", "attachment"
                else:
                    self._err(404, "not found")
                    return
                data = out.read_bytes()
            self._send(200, data, ctype,
                       {"Content-Disposition": f"{disp}; filename*=UTF-8''{quote(out.name)}"})

        def do_POST(self):
            if not self._guard(api=True):
                return
            route = urlparse(self.path).path
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if length > 65536:
                    self._err(413, "request too large")
                    return
                body = json.loads(self.rfile.read(length) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("object expected")
            except ValueError:
                self._err(400, "bad request body")
                return
            path = ctx.note_path
            try:
                if route == "/api/entry":
                    text = clean_line(body.get("text"), 2000)
                    tag = body.get("tag") or ""
                    if not text or tag not in ("", "FLAG", "CRITICAL"):
                        self._err(400, "bad entry")
                        return
                    append_text(path, format_entry(timestamp(), tag, text))
                    self._json({"ok": True})
                elif route == "/api/section":
                    name = clean_line(body.get("name"), 200)
                    if not name:
                        self._err(400, "bad section")
                        return
                    write_section(path, name)
                    self._json({"ok": True})
                elif route == "/api/mark":
                    n, tag = body.get("n"), body.get("tag") or ""
                    if (not isinstance(n, int) or isinstance(n, bool) or n < 1
                            or tag not in ("", "FLAG", "CRITICAL")):
                        self._err(400, "bad mark")
                        return
                    res = apply_mark(path, n, tag)
                    if res is None:
                        self._err(404, f"no entry #{n}")
                        return
                    self._json({"ok": True, "tag": res[1]})
                elif route == "/api/meta":
                    changes = {}
                    for key in ("title", "subtitle"):
                        if key in body:
                            changes[key] = clean_line(body.get(key), 200)
                    if changes:
                        update_note_meta(path, **changes)
                    self._json({"ok": True})
                else:
                    self._err(404, "not found")
            except Exception as exc:
                self._err(500, str(exc))

    return Handler


def serve(note_path, export_dir, host, port, token):
    loopback = host in ("127.0.0.1", "localhost")
    if not loopback and not token:
        raise SystemExit(
            f"--host {host} is reachable from other devices, so --token is required "
            "(use --token auto to generate one)."
        )
    ctx = SimpleNamespace(note_path=note_path, export_dir=export_dir, token=token, loopback=loopback)
    httpd = ThreadingHTTPServer((host, port), make_handler(ctx))
    shown_host = host if loopback else "<this-machine-ip>" if host in ("0.0.0.0", "") else host
    url = f"http://{shown_host}:{port}/" + (f"?token={quote(token)}" if token else "")
    print(f"Serving: {note_path.resolve()}")
    print(f"Open:    {url}")
    print("Ctrl+C to stop.")
    if loopback:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        httpd.server_close()


# ---------------------------------------------------------------------------
# Path resolution + terminal session
# ---------------------------------------------------------------------------

def safe_filename(name):
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name).strip().strip(".")
    return cleaned[:80]


def resolve_note_path(args, cfg):
    if args.file:
        return Path(args.file).expanduser()
    d = args.dir or cfg.get("dir")
    if not d and cfg.get("vault"):  # settings saved by the previous version
        d = str(Path(cfg["vault"]) / cfg.get("folder", "NoteLog"))
    base = Path(d).expanduser() if d else Path.cwd()
    name = (safe_filename(args.title) if args.title else "") or f"Log {datetime.now().strftime('%Y-%m-%d')}"
    return base / f"{name}.md"


def parse_args():
    p = argparse.ArgumentParser(description="Timestamped note logger (terminal or browser).")
    p.add_argument("--file", "-f", help="Note file to use (overrides --dir/--title naming)")
    p.add_argument("--dir", help="Folder for notes (default: current folder)")
    p.add_argument("--title", "-t", help="Note title (used in exports and as the file name)")
    p.add_argument("--subtitle", help="Subtitle shown under the title on exports")
    p.add_argument("--section", "--session", "-s", dest="section", help="Start with a ## section heading")
    p.add_argument("--tags", help="Comma-separated tags for new notes")
    p.add_argument("--export-dir", help='Where exports go (default: "exports" beside the note)')
    p.add_argument("--save-config", action="store_true",
                   help="Remember --dir/--tags/--export-dir in ~/.notelog.json")
    p.add_argument("--serve", action="store_true", help="Run the browser interface instead of the terminal prompt")
    p.add_argument("--host", default="127.0.0.1", help="Address for --serve (default: 127.0.0.1)")
    p.add_argument("--port", type=int, default=8765, help="Port for --serve (default: 8765)")
    p.add_argument("--token", help="Access token for --serve (required for non-local --host; 'auto' generates one)")
    return p.parse_args()


def parse_mark_args(cmd, arg):
    """Turn '/mark 3 flag', '/rcrit 3 7' etc. into ([numbers], want, error)."""
    tokens = arg.split()
    nums = [int(t) for t in tokens if t.isdigit()]
    words = [t.lower() for t in tokens if not t.isdigit()]
    if cmd == "rcrit":
        want = "CRITICAL"
    elif cmd == "rflag":
        want = "FLAG"
    elif not words or words[0] in ("crit", "critical", "c"):
        want = "CRITICAL"
    elif words[0] in ("flag", "f"):
        want = "FLAG"
    elif words[0] in ("none", "clear", "normal", "n"):
        want = ""
    else:
        return [], "", f"Unknown mark '{words[0]}' (use crit, flag or none)"
    if not nums:
        return [], "", f"Usage: /{cmd} <n> [<n> ...]" + (" [crit|flag|none]" if cmd == "mark" else "")
    return nums, want, None


def main():
    enable_windows_ansi()
    args = parse_args()
    cfg = load_config()

    if args.save_config:
        new_cfg = dict(cfg)
        for key in ("dir", "tags", "export_dir"):
            val = getattr(args, key, None)
            if val is not None:
                new_cfg[key] = val
        save_config(new_cfg)
        cfg = new_cfg
        print(f"Settings saved to {CONFIG_PATH}")

    note_path = resolve_note_path(args, cfg)
    tags = args.tags if args.tags is not None else cfg.get("tags", "")
    export_dir = args.export_dir or cfg.get("export_dir")

    init_note(note_path, args.title, args.subtitle, tags)

    if args.serve:
        token = secrets.token_urlsafe(12) if args.token == "auto" else args.token
        serve(note_path, export_dir, args.host, args.port, token)
        return

    print(f"Logging to: {note_path.resolve()}")
    print("Type /help for commands. Ctrl+C or /quit to end.\n")

    if args.section:
        write_section(note_path, args.section)
        print(f"Section: {args.section}")

    def log_entry(tag, text):
        ts = timestamp()
        append_text(note_path, format_entry(ts, tag, text))
        n = count_entries(parse_note(note_path)[1])
        label = f"[{tag}] " if tag else ""
        color = {"FLAG": YELLOW, "CRITICAL": BOLD + RED}.get(tag, "")
        print(f"{color}#{n} [{ts}] {label}{text}{RESET if color else ''}")

    try:
        while True:
            try:
                line = input("> ")
            except EOFError:
                break
            line = clean_line(line)
            if not line:
                continue

            if not line.startswith("/"):
                log_entry("", line)
                continue

            cmd, *rest = line[1:].split(" ", 1)
            arg = rest[0].strip() if rest else ""
            cmd = cmd.lower()

            if cmd in ("quit", "exit", "q"):
                break
            elif cmd == "help":
                print(__doc__)
            elif cmd == "title":
                if not arg:
                    print("Usage: /title <text>")
                else:
                    update_note_meta(note_path, title=arg)
                    print(f"Title set to: {arg}")
            elif cmd == "subtitle":
                update_note_meta(note_path, subtitle=arg)
                print(f"Subtitle set to: {arg}" if arg else "Subtitle cleared")
            elif cmd in ("section", "session"):
                if not arg:
                    print("Usage: /section <name>")
                else:
                    write_section(note_path, arg)
                    print(f"{CYAN}{BOLD}--- {arg} ---{RESET}")
            elif cmd in ("flag", "critical", "crit"):
                if not arg:
                    print(f"Usage: /{cmd} <text>")
                else:
                    log_entry("FLAG" if cmd == "flag" else "CRITICAL", arg)
            elif cmd in ("mark", "rcrit", "rflag"):
                nums, want, err = parse_mark_args(cmd, arg)
                if err:
                    print(err)
                for n in nums:
                    res = apply_mark(note_path, n, want)
                    if res is None:
                        print(f"No entry #{n}")
                    else:
                        _, new, d = res
                        state = new if new else "normal"
                        print(f"#{n} is now {state}: {d['text'][:60]}")
            elif cmd == "review":
                print_review(note_path, int(arg) if arg.isdigit() else None)
            elif cmd == "export":
                out = export_html(note_path, export_dir)
                print(f"HTML report written to: {out.resolve()}")
                try:
                    webbrowser.open(out.resolve().as_uri())
                except Exception:
                    print("(couldn't auto-open a browser - open the file manually)")
            elif cmd == "export-pdf":
                try:
                    out = export_pdf(note_path, export_dir)
                    print(f"PDF report written to: {out.resolve()}")
                except RuntimeError as err:
                    print(f"{RED}{err}{RESET}")
            elif cmd == "path":
                print(note_path.resolve())
            elif cmd == "note":
                print()
            else:
                print(f"Unknown command: /{cmd}  (try /help)")

    except KeyboardInterrupt:
        print()
    finally:
        print(f"\nSession closed. Note saved to: {note_path.resolve()}")


if __name__ == "__main__":
    main()
