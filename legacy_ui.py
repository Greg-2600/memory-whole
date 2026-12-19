"""Legacy HTML calendar and review UI generators.

These helpers were extracted from :mod:`rss_reader` for the legacy
``--detect-important`` / ``--from-markdown`` calendar workflow. They are
re-exported from ``rss_reader`` for backward compatibility.
"""

from __future__ import annotations

import datetime as dt
import html
import json
from pathlib import Path
from typing import Any

from utils import favicon_for_source, safe_http_url, slugify


def write_calendar_html(  # pylint: disable=too-many-nested-blocks
    clusters: list[dict[str, Any]],
    output_dir: Path,
    title: str = "News Calendar",
    window_days: int | None = 30,
) -> None:
    """Write a simple calendar-like HTML that places clusters as events.

    Events span their start..end (single-day if end==start). Visual weight
    correlates with `score`.
    """
    if not clusters:
        return

    # Compute the display window: last `window_days` if provided, else full range
    today = dt.datetime.now(dt.timezone.utc).date()
    start: Any
    end: Any
    if window_days is None:
        # determine range from clusters
        all_dates: list[Any] = [c.get("start") for c in clusters if c.get("start")]
        all_dates += [c.get("end") for c in clusters if c.get("end")]
        all_dates = [d for d in all_dates if d is not None]
        if not all_dates:
            return
        start = min(all_dates)
        end = max(all_dates)
        num_days = (end - start).days + 1
    else:
        num_days = int(window_days)
        start = today - dt.timedelta(days=num_days - 1)
        end = today
    num_weeks = (num_days + 6) // 7
    # Align grid so columns are Monday..Sunday. Compute the Monday before `start`.
    start_monday = start - dt.timedelta(days=start.weekday())

    # Normalize scores for visual scaling
    scores = [c["score"] for c in clusters]
    max_score = max(scores) if scores else 1.0

    # Prepare event files and placement segments split by week
    output_dir.mkdir(parents=True, exist_ok=True)
    event_map: dict[str, str] = {}
    segments: list[dict[str, Any]] = []
    for c in clusters:
        # compute raw start/end dates
        s_raw = c.get("start") or c.get("end") or today
        e_raw = c.get("end") or c.get("start") or today
        if s_raw is None or e_raw is None:
            continue
        # clip to window
        s_clipped = max(start, s_raw)
        e_clipped = min(end, e_raw)
        if s_clipped > e_clipped:
            continue
        s_idx = (s_clipped - start_monday).days
        e_idx = (e_clipped - start_monday).days

        # write per-cluster detail page and remember filename
        label_slug = slugify(str(c.get("label")))
        event_fname = f"calendar_event_{label_slug}.html"
        event_map[label_slug] = event_fname
        event_lines = [
            "<!doctype html>",
            "<html><head><meta charset='utf-8'>",
            f"<title>{html.escape(str(c.get('rep_title') or 'Story'))}</title>",
            "<style>body{font-family:Arial,Helvetica,sans-serif;padding:20px}</style>",
            "</head><body>",
        ]
        event_lines.append(
            f"<h1>{html.escape(str(c.get('rep_title') or 'Story'))}</h1>"
        )
        event_lines.append(
            f"<p>Score: {float(c.get('score',0)):.2f} — Mentions: {int(c.get('mentions',0))}</p>"
        )
        event_lines.append("<ul>")
        for it in c.get("items", []):
            link = safe_http_url(it.get("link"))
            it_title = it.get("title") or link
            feed = it.get("feed") or ""
            date = it.get("date") or ""
            event_lines.append(
                f'<li><a href="{html.escape(link)}">{html.escape(it_title)}</a> — {html.escape(feed)} — {html.escape(date)}</li>'
            )
        event_lines.append("</ul>")
        event_lines.append("</body></html>")
        (output_dir / event_fname).write_text("\n".join(event_lines), encoding="utf-8")

        # split across weeks into segments (so an event spanning weeks is drawn per-week)
        day = s_idx
        while day <= e_idx:
            wk = day // 7
            wk_end = min(e_idx, (wk + 1) * 7 - 1)
            start_col = day % 7
            span = wk_end - day + 1
            weight = float(c.get("score", 1.0)) / float(max_score)
            # Cap font scaling to keep event labels readable and avoid overlap
            font_scale = min(1.2, 0.95 + weight * 0.6)
            segments.append(
                {
                    "week": wk,
                    "start_col": start_col,
                    "span": span,
                    "title": c.get("rep_title"),
                    "font_scale": font_scale,
                    "sources": c.get("sources", []),
                    "event_fname": event_fname,
                    "weight": weight,
                    "score": c.get("score"),
                    "label": c.get("label"),
                }
            )
            day = wk_end + 1

    # Build HTML
    # Build table-based calendar to allow multiple rows per week
    html_lines: list[str] = []
    html_lines.append("<!doctype html>")
    html_lines.append(
        "<html><head><meta charset='utf-8'><title>" + html.escape(title) + "</title>"
    )
    html_lines.append("<style>")
    html_lines.append(
        "body{font-family: Arial, Helvetica, sans-serif; padding:12px; font-size:13px}"
    )
    html_lines.append("table.calendar{border-collapse:collapse; width:100%}")
    html_lines.append(
        "table.calendar th, table.calendar td{border:1px solid #eee; padding:6px; vertical-align:top}"
    )
    html_lines.append(
        "table.calendar th{background:#f3f3f3; font-weight:700; text-align:center}"
    )
    html_lines.append(
        ".week-label{width:140px; font-weight:700; text-align:right; padding-right:12px}"
    )
    html_lines.append(
        ".event{color:white; padding:6px 8px; border-radius:6px; display:block; text-decoration:none; margin-bottom:4px; max-height:3.0em; overflow:hidden}"
    )
    html_lines.append(
        ".event img{width:16px; height:16px; vertical-align:middle; margin-right:6px; border-radius:3px}"
    )
    html_lines.append(
        ".legend{display:flex; gap:8px; align-items:center; margin-bottom:8px}"
    )
    html_lines.append(
        ".swatch{width:28px; height:16px; border-radius:4px; display:inline-block; border:1px solid rgba(0,0,0,0.08)}"
    )
    html_lines.append("</style></head><body>")
    html_lines.append(f"<h1>{html.escape(title)}</h1>")
    # legend with numeric range and a toggle to show only multi-source stories
    lo, hi = min(scores) if scores else 0.0, max(scores) if scores else 1.0
    html_lines.append("<div class='legend'>")
    html_lines.append(
        f"<div style='display:flex;flex-direction:column'><span style='font-weight:600'>Importance</span><small>{lo:.2f} — {hi:.2f}</small></div>"
    )
    html_lines.append("<div class='swatch' style='background:hsl(240,85%,45%)'></div>")
    html_lines.append("<div class='swatch' style='background:hsl(180,85%,45%)'></div>")
    html_lines.append("<div class='swatch' style='background:hsl(60,85%,45%)'></div>")
    html_lines.append("<div class='swatch' style='background:hsl(0,85%,45%)'></div>")
    html_lines.append("</div>")
    # Toggle control (client-side): when checked, show only multi-source stories
    html_lines.append(
        "<div style='margin:8px 0'><label><input type='checkbox' id='multiToggle' checked> Show only multi-source stories</label></div>"
    )

    html_lines.append("<table class='calendar'>")
    # header row with weekdays
    weekdays = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    html_lines.append("<tr><th></th>")
    for wd in weekdays:
        html_lines.append(f"<th>{html.escape(wd)}</th>")
    html_lines.append("</tr>")

    # organize segments by week and place them into rows to avoid overlap
    weeks_segments: dict[int, list[dict[str, Any]]] = {}
    for seg in segments:
        weeks_segments.setdefault(int(seg["week"]), []).append(seg)

    # compute per-week row placements
    week_rows: dict[int, list[list[tuple[int, int]]]] = {}
    seg_position: dict[int, list[dict[str, Any]]] = {}
    for wk in range(num_weeks):
        segs = weeks_segments.get(wk, [])
        rows: list[list[tuple[int, int]]] = []
        placements: list[dict[str, Any]] = []
        for s in segs:
            start_col = int(s["start_col"])  # 0..6
            end_col = start_col + int(s["span"]) - 1
            placed = False
            for r_idx, r in enumerate(rows):
                if all(
                    not (start_col <= r_end and end_col >= r_start)
                    for (r_start, r_end) in r
                ):
                    r.append((start_col, end_col))
                    placements.append({**s, "row": r_idx})
                    placed = True
                    break
            if not placed:
                rows.append([(start_col, end_col)])
                placements.append({**s, "row": len(rows) - 1})
        week_rows[wk] = rows
        seg_position[wk] = placements

    # render table rows per week
    for wk in range(num_weeks):
        wk_start = start_monday + dt.timedelta(days=wk * 7)
        rows = week_rows.get(wk, [])
        if not rows:
            # still render one empty row for the week
            html_lines.append(
                f"<tr><td class='week-label'>{html.escape(wk_start.isoformat())}</td>"
            )
            for d in range(7):
                day_idx = wk * 7 + d
                if day_idx >= num_days:
                    html_lines.append("<td></td>")
                else:
                    day_date = start + dt.timedelta(days=day_idx)
                    html_lines.append(f"<td>{html.escape(day_date.isoformat())}</td>")
            html_lines.append("</tr>")
            continue

        placements = seg_position.get(wk, [])
        max_rows = len(rows)
        for row_idx in range(max_rows):
            html_lines.append("<tr>")
            if row_idx == 0:
                html_lines.append(
                    f"<td class='week-label' rowspan='{max_rows}'>{html.escape(wk_start.isoformat())}</td>"
                )
            # for each day column, check if a placement starts here on this row
            for d in range(7):
                # find placement that starts at this day and row==row_idx
                p = next(
                    (
                        p
                        for p in placements
                        if p.get("row") == row_idx and p.get("start_col") == d
                    ),
                    None,
                )
                if p:
                    span = int(p.get("span", 1))
                    title = p.get("title") or "Story"
                    fname = p.get("event_fname") or ""
                    weight = float(p.get("weight", 0.0))
                    hue = int((1.0 - max(0.0, min(1.0, weight))) * 240)
                    bg = f"hsl({hue},85%,45%)"
                    size_style = f"font-size:{p.get('font_scale',1.0):.2f}em;"
                    is_multi = 1 if len(p.get("sources", [])) > 1 else 0
                    # include up to two favicons for the event sources
                    srcs = p.get("sources", []) or []
                    icons_html = ""
                    for sname in srcs[:2]:
                        try:
                            ico = favicon_for_source(str(sname))
                        except (TypeError, ValueError):
                            ico = ""
                        if ico:
                            icons_html += f"<img src='{html.escape(ico)}' alt='{html.escape(str(sname))}'>"

                    # include useful data attributes for client-side filtering and sorting
                    data_sources = html.escape("|".join(srcs))
                    data_label = html.escape(str(p.get("label", "")))
                    data_score = float(p.get("score", 0.0))
                    data_mentions = int(p.get("mentions", 0))
                    data_start = p.get("start", "")
                    data_start = (
                        data_start.isoformat()
                        if hasattr(data_start, "isoformat")
                        else str(data_start)
                    )
                    data_end = p.get("end", "")
                    data_end = (
                        data_end.isoformat()
                        if hasattr(data_end, "isoformat")
                        else str(data_end)
                    )
                    html_lines.append(
                        f"<td colspan='{span}'><a class='event' data-label='{data_label}' data-sources='{data_sources}' data-score='{data_score:.3f}' data-mentions='{data_mentions}' data-start='{data_start}' data-end='{data_end}' data-multi='{is_multi}' href='{html.escape(fname)}' style='background:{bg};{size_style}' title='{html.escape(', '.join(srcs))}'>{icons_html}{html.escape(title)}</a></td>"
                    )
                else:
                    html_lines.append("<td></td>")
            html_lines.append("</tr>")

    html_lines.append("</table>")
    # Embed cluster metadata and add interactive controls (search, filters, sort, view)
    clusters_json = (
        json.dumps(clusters, default=str)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )
    html_lines.append(f"<script>window.CLUSTERS = {clusters_json};</script>")
    html_lines.append(
        "<script>\n"
        "(function(){\n"
        "  // helper to select elements\n"
        "  function qs(sel){ return document.querySelector(sel); }\n"
        "  function qsa(sel){ return Array.from(document.querySelectorAll(sel)); }\n"
        "  const searchInput = document.createElement('input'); searchInput.placeholder='Search titles...'; searchInput.id='searchBox'; searchInput.style.marginRight='8px';\n"
        "  const sourceSelect = document.createElement('select'); sourceSelect.id='sourceFilter'; sourceSelect.style.marginRight='8px'; sourceSelect.multiple=true; sourceSelect.size=3;\n"
        "  const multiCheckbox = document.getElementById('multiToggle');\n"
        "  const sortSelect = document.createElement('select'); sortSelect.id='sortSelect'; sortSelect.style.marginLeft='8px';\n"
        "  ['score','mentions','date'].forEach(function(v){ const opt = document.createElement('option'); opt.value = v; opt.textContent = 'Sort: ' + v; sortSelect.appendChild(opt); });\n"
        "  const controls = document.createElement('div'); controls.style.marginBottom='8px'; controls.appendChild(searchInput); controls.appendChild(sourceSelect); controls.appendChild(sortSelect);\n"
        "  const legend = qs('.legend'); if(legend && legend.parentNode){ legend.parentNode.insertBefore(controls, legend.nextSibling); } else { document.body.insertBefore(controls, document.body.firstChild); }\n"
        "  // populate sources from clusters\n"
        "  const sourcesSet = new Set(); window.CLUSTERS.forEach(c=> (c.sources||[]).forEach(s=> sourcesSet.add(s)));\n"
        "  Array.from(sourcesSet).sort().forEach(s=>{ const opt = document.createElement('option'); opt.value=s; opt.text = s; sourceSelect.appendChild(opt); });\n"
        "  // filtering logic\n"
        "  function applyFilters(){\n"
        "    const q = (searchInput.value||'').toLowerCase();\n"
        "    const selectedSources = Array.from(sourceSelect.selectedOptions).map(o=>o.value);\n"
        "    const onlyMulti = multiCheckbox? multiCheckbox.checked : false;\n"
        "    qsa('.event').forEach(function(el){\n"
        "      const title = el.textContent.toLowerCase();\n"
        "      const sources = (el.getAttribute('data-sources')||'').split('|').filter(Boolean);\n"
        "      const score = parseFloat(el.getAttribute('data-score')||'0');\n"
        "      const mentions = parseInt(el.getAttribute('data-mentions')||'0');\n"
        "      const start = el.getAttribute('data-start')||'';\n"
        "      let visible = true;\n"
        "      if(q && !title.includes(q)) visible = false;\n"
        "      if(onlyMulti && el.getAttribute('data-multi') !== '1') visible = false;\n"
        "      if(selectedSources.length){ if(!selectedSources.some(s=> sources.includes(s))) visible = false; }\n"
        "      el.style.display = visible? 'inline-block' : 'none';\n"
        "    });\n"
        "  }\n"
        "  searchInput.addEventListener('input', applyFilters); sourceSelect.addEventListener('change', applyFilters); if(multiCheckbox) multiCheckbox.addEventListener('change', applyFilters);\n"
        "  // list view and sorting\n"
        "  const listBtn = document.createElement('button'); listBtn.textContent='List View'; listBtn.style.marginLeft='8px'; controls.appendChild(listBtn);\n"
        "  const listPane = document.createElement('div'); listPane.id='listPane'; listPane.style.marginTop='8px'; listPane.style.display='none'; listPane.style.maxHeight='60vh'; listPane.style.overflow='auto'; document.body.insertBefore(listPane, document.body.firstChild.nextSibling);\n"
        "  listBtn.addEventListener('click', function(){ if(listPane.style.display==='none'){ renderList(); listPane.style.display='block'; listBtn.textContent='Hide List'; } else { listPane.style.display='none'; listBtn.textContent='List View'; } });\n"
        "  sortSelect.addEventListener('change', function(){ if(listPane.style.display!=='none') renderList(); });\n"
        "  function renderList(){\n"
        "    const sortBy = sortSelect.value;\n"
        "    const filtered = window.CLUSTERS.filter(function(c){\n"
        "      // apply current filters to clusters\n"
        "      const q = (searchInput.value||'').toLowerCase();\n"
        "      if(q && !(String(c.rep_title||'').toLowerCase().includes(q))) return false;\n"
        "      if(multiCheckbox && multiCheckbox.checked && ( (c.sources||[]).length <= 1)) return false;\n"
        "      const selectedSources = Array.from(sourceSelect.selectedOptions).map(o=>o.value);\n"
        "      if(selectedSources.length){ if(!selectedSources.some(s=> (c.sources||[]).includes(s))) return false; }\n"
        "      return true;\n"
        "    });\n"
        "    filtered.sort(function(a,b){ if(sortBy==='score') return (b.score||0)-(a.score||0); if(sortBy==='mentions') return (b.mentions||0)-(a.mentions||0); if(sortBy==='date'){ return (b.start? Date.parse(b.start):0) - (a.start? Date.parse(a.start):0);} return 0; });\n"
        "    listPane.innerHTML = '';\n"
        "    filtered.forEach(function(c){ const div = document.createElement('div'); div.className='cluster-card'; div.style.border='1px solid #e6e6e6'; div.style.padding='8px'; div.style.margin='6px 0'; div.innerHTML = `<strong>${escapeHtml(c.rep_title||'')}</strong> <small>(${(c.sources||[]).join(', ')})</small><div>Score: ${(c.score||0).toFixed(3)} — Mentions: ${c.mentions||0}</div>`; listPane.appendChild(div); });\n"
        "  }\n"
        "  function escapeHtml(s){ return String(s).replace(/[&<>\"']/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[c]; }); }\n"
        "  // initial apply\n"
        "  applyFilters();\n"
        "})();\n"
        "</script>"
    )
    # Modal detail pane for event clusters
    html_lines.append("""
<div id='mm-modal' style='display:none;position:fixed;inset:0;background:rgba(0,0,0,0.5);align-items:center;justify-content:center;z-index:9999'>
    <div id='mm-modal-box' style='background:white;color:#111;padding:18px;border-radius:8px;max-width:900px;width:94%;max-height:80vh;overflow:auto;box-shadow:0 8px 24px rgba(0,0,0,0.2)'>
        <button id='mm-modal-close' style='float:right;border:none;background:#eee;padding:6px 10px;border-radius:4px;cursor:pointer'>Close</button>
        <h2 id='mm-modal-title' style='margin-top:8px'></h2>
        <div id='mm-modal-meta' style='color:#555;margin-bottom:8px'></div>
        <div id='mm-modal-items'></div>
    </div>
</div>
<script>
;(function(){
    function by(selector){ return document.querySelector(selector); }
    function byAll(selector){ return Array.from(document.querySelectorAll(selector)); }
    function safeUrl(url){
        if(typeof url !== 'string') return '#';
        const value = url.trim();
        try {
            const parsed = new URL(value);
            if(parsed.protocol === 'http:' || parsed.protocol === 'https:') return value;
        } catch(e) {}
        return '#';
    }
    const modal = by('#mm-modal');
    const box = by('#mm-modal-box');
    const closeBtn = by('#mm-modal-close');
    const titleEl = by('#mm-modal-title');
    const metaEl = by('#mm-modal-meta');
    const itemsEl = by('#mm-modal-items');

    function openModalForLabel(label){
        const clusters = window.CLUSTERS || [];
        let cluster = clusters.find(c=> String(c.label)==String(label) || String(c.rep_title||'').toLowerCase().includes(String(label).toLowerCase()));
        if(!cluster){
            // fallback: try to match by title substring
            cluster = clusters.find(c=> String(c.rep_title||'').toLowerCase().includes(String(label).toLowerCase()));
        }
        if(!cluster) return;
        titleEl.textContent = cluster.rep_title || 'Story';
        metaEl.textContent = `Score: ${(cluster.score||0).toFixed(3)} — Mentions: ${cluster.mentions||0} — Sources: ${(cluster.sources||[]).join(', ')}`;
        itemsEl.innerHTML = '';
        (cluster.items||[]).forEach(function(it){
            const d = document.createElement('div'); d.style.marginBottom='8px';
            const a = document.createElement('a'); a.href = safeUrl(it.link); a.textContent = it.title || it.link || 'link'; a.target='_blank'; a.rel='noopener'; a.style.fontWeight='600';
            const meta = document.createElement('div'); meta.style.color='#444'; meta.textContent = `${it.feed||''} — ${it.date||''}`;
            d.appendChild(a); d.appendChild(meta); itemsEl.appendChild(d);
        });
        modal.style.display = 'flex';
        window.scrollTo(0,0);
    }

    function closeModal(){ modal.style.display = 'none'; }
    closeBtn.addEventListener('click', closeModal);
    modal.addEventListener('click', function(e){ if(e.target===modal) closeModal(); });

    // attach handlers to event anchors
    byAll('.event').forEach(function(el){
        el.addEventListener('click', function(ev){
            try{ ev.preventDefault(); ev.stopPropagation(); }catch(e){}
            const label = el.getAttribute('data-label') || el.textContent || el.getAttribute('title') || '';
            openModalForLabel(label);
        });
    });
})();
</script>
</body></html>
""")

    (output_dir / "calendar.html").write_text("\n".join(html_lines), encoding="utf-8")


def write_review_ui(clusters: list[dict[str, Any]], output_dir: Path) -> None:
    """Write a small static review UI (JSON + HTML) for manual annotation.

    The page loads `review.json`, shows each cluster with score and items,
    lets the reviewer mark `important` or add `notes`, and export annotations
    as JSON for downstream analysis.
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    # Prepare JSON data
    review_data = []
    for c in clusters:
        review_data.append(
            {
                "label": c.get("label"),
                "rep_title": c.get("rep_title"),
                "score": float(c.get("score", 0.0)),
                "mentions": int(c.get("mentions", 0)),
                "sources": c.get("sources", []),
                "start": str(c.get("start")),
                "end": str(c.get("end")),
                "items": c.get("items", []),
            }
        )

    for cluster in review_data:
        safe_items = []
        for item in cluster["items"]:
            if isinstance(item, dict):
                item = {**item, "link": safe_http_url(item.get("link"))}
            safe_items.append(item)
        cluster["items"] = safe_items

    (output_dir / "review.json").write_text(
        json.dumps(review_data, indent=2), encoding="utf-8"
    )

    # Simple HTML UI
    html_lines = [
        "<!doctype html>",
        "<html><head><meta charset='utf-8'><title>Review: Multi-source Stories</title>",
        "<style>body{font-family:Arial,Helvetica,sans-serif;padding:12px} .cluster{border:1px solid #ddd;padding:8px;margin:8px 0;border-radius:6px} .meta{font-size:12px;color:#555}</style>",
        "</head><body>",
        "<h1>Review Multi-source Stories</h1>",
        "<p>Mark clusters as important, add notes, and export annotations.</p>",
        "<div id='list'></div>",
        "<p><button id='export'>Export Annotations</button> <a id='download' style='display:none'>Download</a></p>",
        "<script>",
        "async function load(){",
        "  const resp = await fetch('review.json');",
        "  const data = await resp.json();",
        "  function safeUrl(url){",
        "    if(typeof url !== 'string') return '#';",
        "    const value = url.trim();",
        "    if(!/^https?:\\/\\//i.test(value)) return '#';",
        "    return value;",
        "  }",
        "  const list = document.getElementById('list');",
        "  data.forEach(function(c, idx){",
        "    const div = document.createElement('div'); div.className='cluster';",
        "    const heading = document.createElement('h3'); heading.textContent = c.rep_title || ''; div.appendChild(heading);",
        "    const meta = document.createElement('div'); meta.className='meta'; meta.textContent = `Score: ${Number(c.score||0).toFixed(3)} — Mentions: ${c.mentions||0} — Sources: ${(c.sources||[]).join(', ')} — ${c.start||''} → ${c.end||''}`; div.appendChild(meta);",
        "    const imp = document.createElement('label'); imp.innerHTML = '<input type=checkbox class=imp> Important';",
        "    const notes = document.createElement('div'); notes.innerHTML = '<textarea class=notes style=\"width:100%;height:60px\" placeholder=\"notes\"></textarea>';",
        "    div.appendChild(imp); div.appendChild(notes);",
        "    // items list",
        "    const ul = document.createElement('ul'); c.items.forEach(function(it){",
        "      const li = document.createElement('li');",
        "      const a = document.createElement('a'); a.href = safeUrl(it.link); a.target='_blank'; a.rel='noopener'; a.textContent = it.title || it.link || '';",
        "      li.appendChild(a);",
        "      li.appendChild(document.createTextNode(' — ' + (it.feed||'') + ' — ' + (it.date||'')));",
        "      ul.appendChild(li);",
        "    });",
        "    div.appendChild(ul);",
        "    list.appendChild(div);",
        "  });",
        "}",
        "document.getElementById('export').addEventListener('click', async function(){",
        "  const clusters = document.querySelectorAll('.cluster');",
        "  const out = [];",
        "  clusters.forEach(function(div, idx){",
        "    const title = div.querySelector('h3').innerText;",
        "    const imp = div.querySelector('.imp').checked;",
        "    const notes = div.querySelector('.notes').value;",
        "    out.push({index:idx,title,important:imp,notes});",
        "  });",
        "  const blob = new Blob([JSON.stringify(out, null, 2)], {type:'application/json'});",
        "  const url = URL.createObjectURL(blob);",
        "  const a = document.getElementById('download'); a.href = url; a.download='annotations.json'; a.style.display='inline'; a.textContent='Download annotations.json';",
        "});",
        "load();",
        "</script>",
    ]

    (output_dir / "review.html").write_text("\n".join(html_lines), encoding="utf-8")
