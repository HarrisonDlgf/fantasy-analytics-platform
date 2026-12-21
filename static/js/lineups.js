/* Eye icon on a bracket game -> a dialog with both starting lineups.
   The markup is already in the page, so this is show/hide only: no fetch, and
   it works identically from the static export. */
(function () {
  const buttons = document.querySelectorAll("[data-lineup]");
  if (!buttons.length) return;
  let lastFocused = null;

  function close(modal) {
    modal.hidden = true;
    document.body.style.overflow = "";
    if (lastFocused) lastFocused.focus();
  }

  function open(modal, trigger) {
    lastFocused = trigger;
    modal.hidden = false;
    document.body.style.overflow = "hidden";
    const closer = modal.querySelector(".lineup-modal__close");
    if (closer) closer.focus();
  }

  buttons.forEach((button) => {
    const modal = document.getElementById(button.dataset.lineup);
    if (!modal) return;

    button.addEventListener("click", (e) => {
      e.stopPropagation();
      open(modal, button);
    });

    // Click the backdrop, but not the panel itself.
    modal.addEventListener("click", (e) => {
      if (e.target === modal) close(modal);
    });
    const closer = modal.querySelector(".lineup-modal__close");
    if (closer) closer.addEventListener("click", () => close(modal));
  });

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    document.querySelectorAll(".lineup-modal:not([hidden])").forEach(close);
  });
})();
