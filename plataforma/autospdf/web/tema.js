// Aplica o tema salvo antes da primeira pintura (evita o "piscar" do tema claro). Sem módulos de propósito.
(function () {
  var t = null;
  try { t = localStorage.getItem("autospdf.tema"); } catch (e) { t = null; }
  document.documentElement.setAttribute("data-theme", t === "dark" ? "dark" : "light");
})();
