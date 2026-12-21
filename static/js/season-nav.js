/* Champion banner strip: show where you are, and where the strip runs out.

   Two rules, both learned the hard way:

   1. Nothing here ever scrolls the *page*. Sliding the strip sideways is the
      whole job. An earlier version called scrollIntoView on the season grid
      near the footer, which yanked the reader to the bottom of the page on
      every season load.
   2. The strip is wider than the viewport for most of the league's history, so
      it needs to say so. `data-edge` tells the CSS which sides to fade. */
(function () {
  const strip = document.querySelector(".banners__inner");
  if (!strip) return;

  const year = document.body.dataset.season;
  if (year) {
    const banner = strip.querySelector(`[data-year="${year}"]`);
    if (banner) {
      banner.classList.add("is-current");
      // `behavior: auto` on load — a smooth scroll on first paint reads as jitter.
      strip.scrollTo({
        left: Math.max(
          0,
          banner.offsetLeft - strip.clientWidth / 2 + banner.offsetWidth / 2
        ),
        behavior: "auto",
      });
    }
  }
  // With no season in context the strip stays where it starts: banners run
  // newest-first, so the most recent champion is already the leftmost one.

  function markEdges() {
    const max = strip.scrollWidth - strip.clientWidth;
    if (max <= 1) return strip.setAttribute("data-edge", "none");
    const atStart = strip.scrollLeft <= 1;
    const atEnd = strip.scrollLeft >= max - 1;
    strip.setAttribute(
      "data-edge",
      atStart ? "start" : atEnd ? "end" : "both"
    );
  }

  markEdges();
  strip.addEventListener("scroll", markEdges, { passive: true });
  addEventListener("resize", markEdges, { passive: true });
})();
