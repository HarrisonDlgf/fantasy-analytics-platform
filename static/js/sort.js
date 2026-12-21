/* Click-to-sort for the records table.
   Numeric cells carry data-v so the sort reads the raw value rather than the
   formatted label (a cell rendering "3" inside a badge still sorts as 3). */
(function () {
  const table = document.getElementById("records-table");
  if (!table) return;

  const headers = Array.from(table.tHead.rows[0].cells);
  const body = table.tBodies[0];

  function valueOf(row, index, type) {
    const cell = row.cells[index];
    if (!cell) return type === "num" ? -Infinity : "";
    const raw = cell.dataset.v ?? cell.textContent.trim();
    if (type !== "num") return raw.toLowerCase();
    const n = parseFloat(raw);
    return Number.isNaN(n) ? -Infinity : n;
  }

  headers.forEach((th, index) => {
    if (!th.classList.contains("sortable")) return;
    th.setAttribute("role", "button");
    th.tabIndex = 0;

    const sort = () => {
      const type = th.dataset.type || "text";
      const dir = th.dataset.dir === "desc" ? "asc" : "desc";
      headers.forEach((h) => h.removeAttribute("data-dir"));
      th.dataset.dir = dir;

      const rows = Array.from(body.rows);
      rows.sort((a, b) => {
        const av = valueOf(a, index, type);
        const bv = valueOf(b, index, type);
        if (av === bv) return 0;
        const cmp = av > bv ? 1 : -1;
        return dir === "asc" ? cmp : -cmp;
      });
      rows.forEach((row, i) => {
        const rank = row.cells[0];
        if (rank && rank.classList.contains("rank")) rank.textContent = i + 1;
        body.appendChild(row);
      });
    };

    th.addEventListener("click", sort);
    th.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        sort();
      }
    });
  });
})();
