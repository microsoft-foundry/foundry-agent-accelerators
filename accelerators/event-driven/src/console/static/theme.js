// Adds a light/dark toggle to the page header. The theme itself is applied before first paint by the inline
// bootstrap that server.console_page() injects; this file only switches it, remembers it and tells the page.
(() => {
  const KEY = "console-theme", root = document.documentElement;
  const label = t => (t === "dark" ? "☀ Light" : "☾ Dark");
  function set(theme) {
    root.dataset.theme = theme;
    try { localStorage.setItem(KEY, theme); } catch (_) { /* storage blocked: theme lasts for this page only */ }
    document.querySelectorAll(".theme-toggle").forEach(b => {
      b.textContent = label(theme);
      b.setAttribute("aria-label", `Switch to ${theme === "dark" ? "light" : "dark"} theme`);
    });
    window.dispatchEvent(new CustomEvent("themechange", { detail: { theme } }));
  }
  function mount() {
    const header = document.querySelector("header");
    if (!header || header.querySelector(".theme-toggle")) return;
    const b = document.createElement("button");
    b.type = "button"; b.className = "theme-toggle";
    b.onclick = () => set(root.dataset.theme === "dark" ? "light" : "dark");
    header.appendChild(b);
    b.textContent = label(root.dataset.theme);
    b.setAttribute("aria-label", `Switch to ${root.dataset.theme === "dark" ? "light" : "dark"} theme`);
  }
  window.consoleTheme = { set, get: () => root.dataset.theme || "light" };
  document.readyState === "loading" ? document.addEventListener("DOMContentLoaded", mount) : mount();
})();
