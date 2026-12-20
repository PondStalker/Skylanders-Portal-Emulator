/* The "Theme" button, the same in all three apps. Theme.start(api, stop, title) once; the list of looks comes with the page (B.themes), the choice is kept in settings.ini */
const Theme = (() => {
  const mk = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  const $ = id => document.getElementById(id), menu = mk("div");
  let now = "", last = null, line = Promise.resolve(), send = null, stop = null, title = "";
  function wear(id) {                                    // the new look is loaded first, then the old one goes: no flicker
    const old = $("theme"), css = mk("link"); css.rel = "stylesheet"; css.href = `/${id}.css`; css.dataset.look = id; last = css;
    css.onload = () => {                                 // (clicked through them fast? only the last one stays)
      if (css !== last) return css.remove();
      document.querySelectorAll("#theme,link[data-look]").forEach(l => { if (l !== css) l.remove(); }); css.id = "theme";
    };
    css.onerror = () => css.remove();
    old.after(css); now = id; mark();
    document.querySelector('link[rel="icon"]').href = `/${id}.svg`;
  }
  const tell = (name, a) => { line = line.then(() => send(name, a)); };      // one after the other, so the last click is the one that gets saved
  const mark = () => menu.querySelectorAll("button").forEach(b => { const on = b.dataset.id === now; b.classList.toggle("on", on); b.setAttribute("aria-checked", on); });
  const isOpen = () => menu.classList.contains("on");
  /* light mode was picked last time: everything is white until another look is picked */
  const root = document.documentElement, white = mk("button", "", "Choose a new theme");
  const rest = off => [...document.body.children].forEach(e => { if (e !== menu && e !== white) e.inert = off; });
  function dark() { root.classList.remove("light"); white.remove(); rest(false); open(false); }
  function open(on) {
    menu.classList.toggle("on", on); $("look").setAttribute("aria-expanded", on);
    if (on) { menu.style.top = white.isConnected ? "calc(50% + 44px)" : $("look").getBoundingClientRect().bottom + 8 + "px"; (menu.querySelector(".on") || menu.firstChild).focus(); }
  }
  function light() {                                     // light mode? no. Says so, then closes the app
    open(false); stop(); tell("light"); tell("bye");
    const ew = mk("div"), p = mk("p", "", "Ew.... light mode, really?"); ew.id = "ew"; ew.setAttribute("role", "alert");
    ew.append(p); document.body.append(ew);
    setTimeout(() => { window.close(); setTimeout(() => ew.append(mk("small", "", `App closed. Open "${title}" again`)), 600); }, 2500);   // a normal browser tab may stay open: then it says so
  }
  return {
    start(api, stopNews, name) {
      send = api; stop = stopNews; title = name; now = B.theme; menu.id = "looks"; menu.setAttribute("role", "menu");
      const item = (id, text, pic) => { const b = mk("button"); b.type = "button"; b.dataset.id = id; b.setAttribute("role", "menuitemradio"); b.append(pic, mk("span", "", text)); menu.append(b); return b; };
      for (const t of B.themes) { const i = mk("i"); i.style.background = t.pic; item(t.id, t.name, i).onclick = () => { if (white.isConnected) dark(); else if (t.id === now) return; if (t.id !== now) wear(t.id); tell("theme", {id:t.id}); }; }
      item("light", "Light mode", mk("i")).onclick = light;
      document.body.append(menu); mark();
      if (B.light) { white.id = "white"; white.type = "button"; white.onclick = () => open(!isOpen()); document.body.append(white); rest(true); white.focus(); }
      const b = $("look"); b.setAttribute("aria-haspopup", "menu"); b.setAttribute("aria-expanded", "false"); b.onclick = () => open(!isOpen());
      addEventListener("pointerdown", ev => { if (isOpen() && !menu.contains(ev.target) && ev.target !== b && ev.target !== white) open(false); });
      addEventListener("keydown", ev => { if (ev.key === "Escape" && isOpen()) { open(false); (white.isConnected ? white : b).focus(); } });
      addEventListener("resize", () => open(false));
    },
  };
})();
