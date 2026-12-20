/* "Connect to your PS4" screen, the same in all three apps. Link.start(api) once, Link.update(state.link, state.online) with every news. */
/* a file or link dropped anywhere else must not open in the window (the spots that take toys handle their own drops) */
addEventListener("dragover", ev => ev.preventDefault()); addEventListener("drop", ev => ev.preventDefault());
const Link = (() => {
  let L = null, online = null, open = false, send = null;
  const mk = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  const box = mk("div"), form = mk("form"), ip = mk("input"), port = mk("input"), auto = mk("input"), say = mk("div", "s"), hits = mk("div", "h");
  const find = mk("button", "", "Find my PS4"), close = mk("button", "", "Close"), go = mk("button", "go", "Connect");
  const what = () => ({host:ip.value, port:port.value, auto:auto.checked});
  function build() {
    box.id = "link"; form.noValidate = true; form.autocomplete = "off";
    const h = mk("h2", "", "Connect to your PS4"), f = mk("div", "f"), a = mk("label", "a"), b = mk("div", "b");
    const field = (text, e, ph) => { const l = mk("label", "", text); e.placeholder = ph; e.spellcheck = false; l.append(e); return l; };
    ip.name = "ps4ip"; port.name = "ps4port"; ip.inputMode = "decimal"; port.inputMode = "numeric"; ip.maxLength = 15; port.maxLength = 5;
    f.append(field("IP address", ip, "192.168.1.50"), field("Port", port, "2121"));
    auto.type = "checkbox"; a.append(auto, "Auto connect when the app opens");
    find.type = close.type = "button"; b.append(find, close, go); say.setAttribute("role", "status");
    form.append(h, mk("p", "", "Turn on your PS4, GoldHEN and the FTP server. Your IP is on the PS4 in Settings > Network > View Connection Status"), f, a, say, hits, b);
    box.append(form); document.body.append(box);
    form.onsubmit = ev => { ev.preventDefault(); open = true; send("connect", what()); };
    find.onclick = () => { open = true; send("find", what()); };
    auto.onchange = () => send("auto", {auto:auto.checked});
    close.onclick = () => { open = false; draw(); };
    addEventListener("keydown", ev => { if (ev.key === "Escape" && shown() && !close.hidden) { open = false; draw(); } });
    const pill = document.getElementById("conn"); pill.tabIndex = 0; pill.title = "Change the IP"; pill.setAttribute("role", "button");
    pill.onclick = () => show(); pill.onkeydown = ev => { if (ev.key === "Enter") show(); };
  }
  const need = () => L && !online && !L.on;              // nothing to connect to, or it waits for a click
  const shown = () => open || need();
  function show() { open = true; fill(); draw(); ip.focus(); ip.select(); }
  function fill() { ip.value = L.host; port.value = L.port; auto.checked = L.auto; }
  function draw() {
    const was = box.classList.contains("on"); box.classList.toggle("on", !!shown());
    if (!L) return;
    say.textContent = L.text || (online && open ? "Connected" : ""); say.className = "s " + L.kind;
    go.disabled = find.disabled = L.busy || L.finding; close.hidden = !L.host;
    hits.replaceChildren(...L.found.map(x => { const b = mk("button", "", x); b.type = "button"; b.onclick = () => { ip.value = x; send("connect", what()); }; return b; }));
    if (shown() && !was) ip.focus();
  }
  return {
    start(api) { send = api; build(); },
    update(l, on) {
      const first = !L, was = L || {}, up = on && !online; L = l; online = on;
      if (first || l.host !== was.host || l.port !== was.port) fill();
      if (up && !l.busy) open = false;                   // connected: out of the way
      const c = document.getElementById("conn"), how = on ? "ok" : l.busy ? "" : !l.on || on === false ? "off" : "";
      c.className = "pill " + how; c.lastElementChild.textContent = on ? "PS4 connected" : l.busy ? "Connecting..." : !l.on ? "Not connected" : on === false ? "PS4 is off" : "Connecting...";
      draw();
    },
  };
})();
