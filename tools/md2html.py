"""Convert the project's Markdown reports (SECURITY.md, README.md) into a self-contained HTML page.

usage:  python -I tools\\md2html.py SECURITY.md SECURITY.html

Handles the subset these files use: headings, paragraphs, **bold**, *italic*, `code`, tables,
blockquotes and bullet lists. Severity words and status words in tables get coloured badges.
Standard library only; no network, no external CSS/JS.
"""
import html
import re
import sys

SEV = {"critical": "crit", "high": "high", "medium": "med", "low": "low", "privacy": "priv", "reliability": "rel"}
STATUS = {"removed": "ok", "fenced": "ok", "inert": "ok", "disabled": "ok", "contained": "ok", "blocked": "ok",
          "not run": "ok", "replaced": "ok", "hidden": "ok", "not loaded": "ok",
          "improved": "part", "reduced": "part", "remains": "bad"}


def inline(t):
    t = html.escape(t, quote=False)
    t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
    t = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", t)
    t = re.sub(r"(?<![\w*])\*([^*]+)\*(?![\w*])", r"<em>\1</em>", t)
    return t


def badge_cell(raw, rendered):
    low = re.sub(r"[*`]", "", raw).strip().lower()
    if low in SEV:
        return f'<span class="sev {SEV[low]}">{rendered}</span>'
    for word, cls in STATUS.items():
        if low.startswith(word):
            return rendered.replace("<strong>", f'<strong class="st {cls}">', 1) if "<strong>" in rendered \
                else f'<span class="st {cls}">{rendered}</span>'
    return rendered


def convert(md):
    out, lines, i = [], md.splitlines(), 0
    title = "Report"
    while i < len(lines):
        ln = lines[i]
        if not ln.strip():
            i += 1
            continue
        m = re.match(r"^(#{1,4}) (.*)", ln)
        if m:
            lvl = len(m.group(1))
            if lvl == 1:
                title = re.sub(r"[*`]", "", m.group(2))
            anchor = re.sub(r"[^a-z0-9]+", "-", m.group(2).lower()).strip("-")
            out.append(f'<h{lvl} id="{anchor}">{inline(m.group(2))}</h{lvl}>')
            i += 1
            continue
        if ln.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            head, body = rows[0], [r for r in rows[2:]]
            out.append('<div class="tw"><table><thead><tr>' + "".join(f"<th>{inline(c)}</th>" for c in head) +
                       "</tr></thead><tbody>")
            for r in body:
                out.append("<tr>" + "".join(f"<td>{badge_cell(c, inline(c))}</td>" for c in r) + "</tr>")
            out.append("</tbody></table></div>")
            continue
        if ln.startswith(">"):
            q = []
            while i < len(lines) and lines[i].startswith(">"):
                q.append(lines[i].lstrip("> ").rstrip())
                i += 1
            out.append(f'<blockquote>{inline(" ".join(q))}</blockquote>')
            continue
        if re.match(r"^\s*[-*] ", ln):
            items = []
            while i < len(lines) and re.match(r"^\s*[-*] ", lines[i]):
                items.append(re.sub(r"^\s*[-*] ", "", lines[i]))
                i += 1
                while i < len(lines) and lines[i].startswith("  ") and lines[i].strip():
                    items[-1] += " " + lines[i].strip()
                    i += 1
            out.append("<ul>" + "".join(f"<li>{inline(x)}</li>" for x in items) + "</ul>")
            continue
        para = []
        while i < len(lines) and lines[i].strip() and not re.match(r"^(#{1,4} |\||>|\s*[-*] )", lines[i]):
            para.append(lines[i].strip())
            i += 1
        out.append(f"<p>{inline(' '.join(para))}</p>")
    return title, "\n".join(out)


CSS = """
:root{--bg:#fbfbfa;--fg:#1d1d1f;--muted:#5f6368;--line:#e2e2e0;--card:#fff;--code:#f1f1ef;
--crit:#b3261e;--high:#c2410c;--med:#a16207;--low:#4d7c0f;--priv:#6d28d9;--ok:#15803d;--part:#a16207;--bad:#b3261e}
@media (prefers-color-scheme:dark){:root{--bg:#141416;--fg:#e8e8ea;--muted:#a1a1a6;--line:#2c2c30;--card:#1c1c1f;
--code:#26262a;--crit:#f2665c;--high:#fb923c;--med:#facc15;--low:#a3e635;--priv:#c4b5fd;--ok:#4ade80;--part:#facc15;--bad:#f2665c}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:980px;margin:0 auto;padding:28px 16px 60px}h1{font-size:1.6em;line-height:1.25;margin:0 0 12px}
h2{font-size:1.2em;margin:34px 0 10px;padding-bottom:6px;border-bottom:1px solid var(--line)}h3{font-size:1.05em}
p,li{max-width:80ch}code{background:var(--code);padding:1px 5px;border-radius:4px;font-size:.92em;word-break:break-word}
blockquote{margin:16px 0;padding:12px 16px;border-left:4px solid var(--crit);background:var(--card);border-radius:6px}
.tw{overflow-x:auto;margin:12px 0}table{border-collapse:collapse;width:100%;background:var(--card);font-size:.93em}
th,td{border:1px solid var(--line);padding:7px 9px;text-align:left;vertical-align:top}th{background:var(--code)}
.sev,.st{display:inline-block;padding:1px 8px;border-radius:999px;font-size:.85em;font-weight:600;white-space:nowrap;
border:1px solid currentColor}.sev.crit{color:var(--crit)}.sev.high{color:var(--high)}.sev.med{color:var(--med)}
.sev.low{color:var(--low)}.sev.priv{color:var(--priv)}.sev.rel{color:var(--muted)}strong.st,.st{color:inherit}.st.ok{color:var(--ok)}
.st.part{color:var(--part)}.st.bad{color:var(--bad)}footer{margin-top:40px;color:var(--muted);font-size:.85em}
@media print{body{background:#fff;color:#000}blockquote,table{break-inside:avoid}}
"""


def main():
    src, dst = sys.argv[1], sys.argv[2]
    title, body = convert(open(src, encoding="utf-8").read())
    page = (f'<!doctype html>\n<html lang="en"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{html.escape(title)}</title><style>{CSS}</style></head><body><main>\n{body}\n"
            f"<footer>Generated from {html.escape(src.split(chr(92))[-1])} by tools/md2html.py. "
            "Private - do not publish.</footer></main></body></html>\n")
    open(dst, "w", encoding="utf-8", newline="\n").write(page)
    print(f"{dst}: {len(page)} bytes")


if __name__ == "__main__":
    main()
