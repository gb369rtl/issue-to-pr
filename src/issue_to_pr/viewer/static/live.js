// While a run is in progress: append new events as they are stored, and tick
// the active stage's elapsed time. When the run ends, reload for the full sheet.
(function () {
  const body = document.getElementById("events");
  if (!body || body.dataset.status !== "running") return;
  const run = body.dataset.run;
  let last = Number(body.dataset.last || 0);

  function cell(text, cls) {
    const td = document.createElement("td");
    if (cls) td.className = cls;
    td.textContent = text;
    return td;
  }

  async function poll() {
    try {
      const res = await fetch(`/runs/${encodeURIComponent(run)}/events?after=${last}`);
      if (!res.ok) return;
      const data = await res.json();
      for (const e of data.events) {
        const tr = document.createElement("tr");
        tr.id = e.zone;
        tr.className = "new" + (e.is_error ? " err" : "");
        const zone = document.createElement("td");
        const a = document.createElement("a");
        a.href = `#${e.zone}`;
        a.textContent = e.zone;
        zone.appendChild(a);
        tr.append(zone, cell(e.t.toFixed(1), "num"), cell(e.name, "mono"), cell(e.arguments, "args"), cell(e.summary), cell(e.ms == null ? "" : Math.round(e.ms), "num"));
        body.appendChild(tr);
        last = e.seq;
      }
      if (data.status !== "running") location.reload();
    } catch (_) { /* the next poll tries again */ }
  }

  for (const el of document.querySelectorAll(".elapsed[data-since]")) {
    const since = Number(el.dataset.since) * 1000;
    const tick = () => { el.textContent = `${Math.floor((Date.now() - since) / 1000)} s`; };
    tick();
    setInterval(tick, 1000);
  }
  setInterval(poll, 2000);
})();
