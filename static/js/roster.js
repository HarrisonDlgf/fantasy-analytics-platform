/* Expand a season's standings row to show that team's final-week lineup.
   The roster row is already in the page (hidden), so this is a visibility
   toggle rather than a fetch — no request, nothing to fail. */
(function () {
  const rows = document.querySelectorAll("[data-roster]");
  if (!rows.length) return;

  function toggle(row) {
    const target = document.getElementById(row.dataset.roster);
    if (!target) return;
    const open = !target.hidden;
    target.hidden = open;
    row.setAttribute("aria-expanded", String(!open));
    row.classList.toggle("is-open", !open);
  }

  rows.forEach((row) => {
    row.addEventListener("click", (e) => {
      // Let the manager link do its own thing.
      if (e.target.closest("a")) return;
      toggle(row);
    });
    row.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        toggle(row);
      }
    });
  });
})();

/* Week 1 / championship week / side-by-side, inside an expanded roster.
   Scoped to the roster it lives in, so opening several teams at once doesn't
   make one team's tabs drive another's. */
(function () {
  document.addEventListener("click", function (event) {
    const tab = event.target.closest(".roster__tab");
    if (!tab) return;
    event.stopPropagation();          // don't collapse the row we're inside
    const roster = tab.closest(".roster");
    if (!roster) return;
    const wanted = tab.dataset.pane;
    roster.querySelectorAll(".roster__tab").forEach(function (t) {
      t.classList.toggle("is-active", t === tab);
    });
    roster.querySelectorAll(".roster__pane").forEach(function (pane) {
      pane.hidden = pane.dataset.pane !== wanted;
    });
  });
})();
