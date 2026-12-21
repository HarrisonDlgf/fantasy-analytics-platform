/* The rivalry picker submits as a GET form, which would produce ?a=1&b=2 --
   a query string a static host can't route. Rewrite it to the path form so the
   same page works identically served from files or from Django. */
(function () {
  const form = document.getElementById("rivalry-form");
  if (!form) return;
  form.addEventListener("submit", (e) => {
    const a = form.elements.a.value;
    const b = form.elements.b.value;
    if (!a || !b) {
      e.preventDefault();
      return;
    }
    e.preventDefault();
    window.location.href = `${form.dataset.base}${a}/${b}/`;
  });
})();
