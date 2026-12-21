/* Platform avatars are team logos, and some of them 404 or are dark artwork on a
   transparent background. Any image that fails to load is swapped for the
   manager's initials so a card never shows an empty circle. */
(function () {
  function fallback(img) {
    const div = document.createElement("div");
    div.className = img.className;
    div.setAttribute("style", img.getAttribute("style") || "");
    div.textContent = img.dataset.initials || "?";
    img.replaceWith(div);
  }

  document.querySelectorAll("img.avatar").forEach((img) => {
    if (img.complete) {
      if (!img.naturalWidth) fallback(img);
    } else {
      img.addEventListener("error", () => fallback(img));
    }
  });
})();
