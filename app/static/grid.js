/* One grid for the whole app: Tabulator in "fitColumns" layout, the same component WebTools/LogFinder uses.

   apcloudGrid(element, {filterValues?: {field: text}, data, columns, filters?, panel?, height?, maxHeight?, pageSize?, selectedId?, placeholder?, sort?})

   Column specs are plain JSON from the server:
     {title, field, type, href?, width?}
   with type one of: text (default), link (href = row field holding the URL), datetime (ISO string,
   shown in the browser's local time, UTC in the tooltip), duration (seconds), km (metres), size (bytes),
   number, ref (an id shown as prefix+id, e.g. #7, linked via href), image (row field holds a URL).
   filters: true puts a filter box in every column header.
   Everything is written with textContent / DOM nodes, never innerHTML, so row data cannot inject markup.
   A row with a "url" field is clickable as a whole. */
(function () {
  const pad = (n) => String(n).padStart(2, "0");

  function localTime(iso) {
    const d = new Date(iso);
    if (isNaN(d)) return "";
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  }
  function duration(s) {
    s = Math.round(s);
    return s >= 3600 ? `${Math.floor(s / 3600)}h ${pad(Math.floor((s % 3600) / 60))}m` : `${Math.floor(s / 60)}m ${pad(s % 60)}s`;
  }
  function size(n) {
    const units = ["B", "KB", "MB", "GB", "TB"];
    let i = 0;
    while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
    return i === 0 ? `${n} B` : `${n.toFixed(1)} ${units[i]}`;
  }
  const empty = (v) => v === null || v === undefined || v === "";
  const dash = () => document.createTextNode("—");

  // The text a cell shows, so that header filters match what the user sees (local time, "1.25 km", "#7"...).
  function displayText(col, v) {
    if (v === null || v === undefined || v === "") return "";
    switch (col.type || "text") {
      case "datetime": return localTime(v);
      case "duration": return duration(v);
      case "km": return `${(v / 1000).toFixed(2)} km`;
      case "size": return size(v);
      case "ref": return (col.prefix || "") + v;
      default: return String(v);
    }
  }

  function formatterFor(col) {
    const type = col.type || "text";
    return function (cell) {
      const v = cell.getValue();
      const row = cell.getData();
      if (type === "image") {
        const url = row[col.field];
        if (!url) return "";
        const img = document.createElement("img");
        img.src = url; img.alt = ""; img.className = "grid-thumb";
        return img;
      }
      if (empty(v)) return dash();
      let text;
      switch (type) {
        case "datetime": text = localTime(v); cell.getElement().title = String(v).replace("T", " ").replace("+00:00", " UTC"); break;
        case "duration": text = duration(v); break;
        case "km": text = `${(v / 1000).toFixed(2)} km`; break;
        case "size": text = size(v); break;
        case "ref": text = (col.prefix || "") + v; break;
        default: text = String(v);
      }
      const href = (type === "link" || type === "ref") ? row[col.href] : null;
      if (href) {
        const a = document.createElement("a");
        a.href = href; a.textContent = text;
        return a;
      }
      return document.createTextNode(text);
    };
  }

  function toTabulatorColumn(col, filters) {
    const type = col.type || "text";
    const numeric = ["duration", "km", "size", "number", "ref"].includes(type);
    const c = {
      title: col.title, field: col.field, formatter: formatterFor(col),
      sorter: type === "image" ? undefined : (numeric ? "number" : "string"),
      headerSort: type !== "image" && col.sortable !== false,
      hozAlign: numeric ? "right" : "left", headerHozAlign: numeric ? "right" : "left",
      sorterParams: { alignEmptyValues: "bottom" },  // rows without a value sort last, either direction
    };
    if (filters && type !== "image") {  // a filter box in every column: a substring of what the cell shows
      c.headerFilter = "input"; c.headerFilterPlaceholder = T("filter");
      c.headerFilterFunc = function (term, value) {
        // "-" (or "--", "—") finds the rows where this column is empty
        if (/^\s*[-—]+\s*$/.test(term)) return value === null || value === undefined || value === "";
        return displayText(col, value).toLowerCase().includes(String(term).toLowerCase());
      };
    }
    if (col.width) c.width = col.width;
    if (col.minWidth) c.minWidth = col.minWidth;
    return c;
  }

  // ↑/↓ move the selection of the grid last used (or the one that opened with a row selected)
  const grids = [];
  let activeGrid = null;
  document.addEventListener("keydown", function (e) {
    if ((e.key !== "ArrowUp" && e.key !== "ArrowDown") || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    if (e.target.closest && e.target.closest("input, select, textarea, [contenteditable]")) return;  // let typing/choosing work
    const g = activeGrid || grids.find((x) => x.hasSelection());
    if (g && g.move(e.key === "ArrowDown" ? 1 : -1)) e.preventDefault();
  });
  // a form in a details panel that has been touched is not replaced behind the user's back
  document.addEventListener("input", function (e) {
    const f = e.target.closest && e.target.closest(".metaform");
    if (f) f.classList.add("dirty");
  });

  window.apcloudGrid = function (el, opts) {
    let selected = opts.selectedId != null ? opts.selectedId : null;
    let seq = 0;
    const cfg = {
      data: opts.data || [],
      columns: opts.columns.map((c) => toTabulatorColumn(c, opts.filters)),
      layout: "fitColumns",
      placeholder: opts.placeholder || T("Nothing to show"),
      initialSort: opts.sort ? [opts.sort] : [],
      rowFormatter: function (row) {
        const d = row.getData();
        row.getElement().classList.toggle("selected", selected !== null && d.id === selected);
        if (d.url || opts.panel) row.getElement().classList.add("clickable");
      },
    };
    if (opts.height) cfg.height = opts.height;        // fixed height: rows scroll, scrollbar on the right
    else cfg.height = "fit-content";                   // as LogFinder: as tall as its rows
    if (opts.maxHeight) cfg.maxHeight = opts.maxHeight; // as tall as its rows, up to a limit, then scroll
    if (opts.pageSize) {
      cfg.pagination = true;
      cfg.paginationSize = opts.pageSize;
      cfg.paginationSizeSelector = [10, 25, 50, 100];
      cfg.paginationCounter = "rows";
      if (document.documentElement.lang === "ja") {  // Tabulator's own labels
        cfg.locale = "ja";
        cfg.langs = {ja: {pagination: {page_size: "表示件数", first: "最初", first_title: "最初のページ", last: "最後", last_title: "最後のページ",
          prev: "前へ", prev_title: "前のページ", next: "次へ", next_title: "次のページ", all: "すべて",
          counter: {showing: "表示中", of: "/", rows: "件", pages: "ページ"}}}};
      }
    }
    const table = new Tabulator(el, cfg);

    function mark() {
      table.getRows().forEach((r) => r.getElement().classList.toggle("selected", selected !== null && r.getData().id === selected));
    }
    // opts.panel = {url: "/file-panel/{id}", target: "file-panel"}: clicking a row (anywhere but on a link) loads
    // that URL into the element below the grid, which shows and edits the row's details.
    function select(id) {
      selected = id;
      activeGrid = table;
      mark();
      if (!opts.panel) return Promise.resolve();
      const target = document.getElementById(opts.panel.target);
      if (!target) return Promise.resolve();
      const mine = ++seq;  // holding an arrow key asks for many panels: only the last one is shown
      return fetch(opts.panel.url.replace("{id}", encodeURIComponent(id)), {credentials: "same-origin"})
        .then((r) => r.ok ? r.text() : Promise.reject(new Error(r.status)))
        .then((html) => {
          if (mine !== seq) return;
          target.innerHTML = html;
          // scripts in HTML set through innerHTML do not run: re-create them (a panel may hold a grid of its own)
          target.querySelectorAll("script").forEach(function (old) {
            const s = document.createElement("script");
            s.text = old.text;
            old.replaceWith(s);
          });
          if (window.htmx) window.htmx.process(target);
          target.dataset.id = String(id);
          target.dispatchEvent(new CustomEvent("panelLoaded", {bubbles: true}));
        })
        .catch(() => { if (mine === seq) target.textContent = T("Could not load the details."); });
    }
    table.on("rowClick", function (e, row) {
      if (e.target.closest("a")) return;
      const d = row.getData();
      if (opts.panel && d.id !== undefined && !String(d.id).startsWith("d:")) select(d.id);
      else if (d.url) window.location.href = d.url;
    });
    // move the selection to the next/previous row of the (filtered, sorted) list; folder rows are skipped
    table.hasSelection = () => selected !== null;
    table.move = function (delta) {
      if (selected === null) return false;
      const rows = table.getRows("active");
      const i = rows.findIndex((r) => r.getData().id === selected);
      if (i < 0) return false;
      let j = i + delta;
      while (rows[j] && String(rows[j].getData().id).startsWith("d:")) j += delta;
      const next = rows[j];
      if (!next) return true;  // already at the end: keep the page from scrolling instead
      const d = next.getData();
      const show = () => {
        if (opts.panel) select(d.id);
        else if (d.url) { window.location.href = d.url; return; }  // e.g. the vehicles list: the page shows the vehicle
        else return;
        table.scrollToRow(next, "nearest", false).catch(function () {});
      };
      if (opts.pageSize) table.setPageToRow(next).then(show).catch(show); else show();
      return true;
    };
    el.addEventListener("mousedown", () => { activeGrid = table; });
    grids.push(table);
    // any details panel can say "this row changed": {target: <panel element id>, row: {...}}
    document.body.addEventListener("rowSaved", function (e) {
      const v = e.detail && e.detail.value !== undefined ? e.detail.value : e.detail;
      if (!v || !v.row || !opts.panel || v.target !== opts.panel.target) return;
      table.updateData([v.row]).then(mark).catch(function () {});
    });
    // file events only concern grids of files (a flight or vehicle row may share the same number)
    const filesGrid = !!(opts.panel && opts.panel.url.indexOf("/file-panel/") === 0);
    // the details form saved a change: show it in the row without reloading the page
    document.body.addEventListener("fileSaved", function (e) {
      if (!filesGrid) return;
      const row = e.detail && e.detail.value !== undefined ? e.detail.value : e.detail;
      if (row && row.id !== undefined) table.updateData([row]).then(mark).catch(function () {});
    });
    document.body.addEventListener("fileDeleted", function (e) {
      if (!filesGrid) return;
      const row = e.detail && e.detail.value !== undefined ? e.detail.value : e.detail;
      if (!row || row.id === undefined) return;
      if (selected === row.id) selected = null;
      table.deleteRow(row.id).catch(function () {});
    });
    // deleting a flight's last file removes the flight: drop its row from the Flights list
    const flightsGrid = !!(opts.panel && opts.panel.url.indexOf("/flight-panel/") === 0);
    document.body.addEventListener("flightDeleted", function (e) {
      if (!flightsGrid) return;
      const row = e.detail && e.detail.value !== undefined ? e.detail.value : e.detail;
      if (!row || row.id === undefined) return;
      if (selected === row.id) selected = null;
      table.deleteRow(row.id).catch(function () {});
    });
    // processing in the panel finished: show the file's new details, unless the user has begun editing
    document.body.addEventListener("jobsFinished", function (e) {
      const row = e.detail && e.detail.value !== undefined ? e.detail.value : e.detail;
      const target = opts.panel && document.getElementById(opts.panel.target);
      if (row && target && target.dataset.id === String(row.id) && selected === row.id && !target.querySelector("form.dirty")) select(row.id);
    });
    table.on("tableBuilt", function () {
      Object.entries(opts.filterValues || {}).forEach(([field, text]) => table.setHeaderFilterValue(field, text));
      if (selected !== null) {
        const rows = table.getRows().filter((r) => r.getData().id === selected);
        if (rows.length) table.scrollToRow(rows[0], "center", false).catch(function () {});
      }
    });
    table.select = select;
    return table;
  };
})();

// Share buttons: the link is copied to the clipboard when it appears (data-autocopy), and the Copy button copies it again.
(function () {
  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text);
    return new Promise(function (ok) {  // an address that is not https: select and copy through the page
      const ta = document.createElement("textarea");
      ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      try { document.execCommand("copy"); } catch (e) { /* the Copy button can be tried again */ }
      ta.remove(); ok();
    });
  }
  function copied(button) {
    if (!button || button.dataset.busy) return;
    const was = button.innerHTML;
    button.dataset.busy = "1"; button.textContent = T("Copied");
    setTimeout(function () { button.innerHTML = was; delete button.dataset.busy; }, 1500);
  }
  document.addEventListener("click", function (e) {
    const button = e.target.closest("[data-copy]");
    const input = button && button.parentElement.querySelector("input[data-autocopy]");
    if (input) copyText(input.value).then(function () { copied(button); });
  });
  document.addEventListener("htmx:afterSwap", function (e) {
    const input = e.detail.target && e.detail.target.querySelector && e.detail.target.querySelector("input[data-autocopy]");
    if (!input) return;
    input.select();
    copyText(input.value).then(function () { copied(input.parentElement.querySelector("[data-copy]")); }).catch(function () {});
  });
})();
