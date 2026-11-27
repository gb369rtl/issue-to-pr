// While a run is queued or in progress: append new events as they are stored,
// keep the stage counts and the phase line current, and tick the active
// stage's elapsed time. When the run ends, reload for the full sheet.
(function () {
  const body = document.getElementById("events");
  if (!body || body.dataset.live !== "yes") return;
  const run = body.dataset.run;
  let last = Number(body.dataset.last || 0);
  let status = body.dataset.status;
  let failures = 0;

  function cell(text, cls) {
    const td = document.createElement("td");
    if (cls) td.className = cls;
    td.textContent = text;
    return td;
  }

  function setStage(stage, count) {
    const view = document.getElementById(`view-${stage}`);
    if (!view) return;
    const n = view.querySelector(".count .n");
    if (n && n.textContent !== String(count)) {
      n.textContent = String(count);
      const small = view.querySelector(".count small");
      if (small) small.textContent = count === 1 ? "event" : "events";
    }
  }

  function markActive(stage) {
    for (const view of document.querySelectorAll(".view")) {
      const state = view.querySelector(".state");
      if (view.dataset.stage === stage) {
        if (!view.classList.contains("active")) {
          view.classList.remove("idle", "done");
          view.classList.add("active");
          if (state) {
            state.textContent = "";
            const el = document.createElement("span");
            el.className = "elapsed";
            el.dataset.since = String(Date.now() / 1000);
            state.appendChild(el);
            startTicking(el);
          }
        }
      } else if (view.classList.contains("active")) {
        view.classList.remove("active");
        view.classList.add("done");
        if (state) state.textContent = "done";
      }
    }
  }

  async function poll() {
    try {
      const res = await fetch(`/runs/${encodeURIComponent(run)}/events?after=${last}`, { cache: "no-store" });
      if (!res.ok) throw new Error(String(res.status));
      failures = 0;
      const data = await res.json();
      const placeholder = body.querySelector("tr.placeholder");
      if (placeholder && data.events.length) placeholder.remove();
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
        markActive(e.stage);
      }
      for (const [stage, count] of Object.entries(data.counts || {})) setStage(stage, count);
      const phase = document.getElementById("phase");
      if (phase && data.phase && phase.textContent !== data.phase) phase.textContent = data.phase;
      const title = document.getElementById("verdict-title");
      if (title && data.status !== status) title.textContent = data.status === "running" ? "Running" : title.textContent;
      const stop = document.getElementById("stop");
      if (stop && data.stopping) { stop.disabled = true; stop.textContent = "Stopping after the current step"; }
      status = data.status;
      if (data.status !== "queued" && data.status !== "running") location.reload();
    } catch (_) {
      failures += 1;
      const phase = document.getElementById("phase");
      if (phase && failures === 3) phase.textContent = "Lost contact with the server. Still trying…";
    }
  }

  function startTicking(el) {
    const since = Number(el.dataset.since) * 1000;
    const tick = () => { el.textContent = `${Math.max(0, Math.floor((Date.now() - since) / 1000))} s`; };
    tick();
    setInterval(tick, 1000);
  }

  for (const el of document.querySelectorAll(".elapsed[data-since]")) startTicking(el);
  setInterval(poll, 2000);
})();
