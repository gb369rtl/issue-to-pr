// The New run form works without this script; it only keeps the choices consistent:
// the demo's issue fills in when the demo is chosen and clears when it is not, a model id
// field is only active for its own provider, and the stand-in is flagged on a real repository.
(function () {
  const form = document.querySelector("form.request");
  if (!form) return;
  const hint = document.getElementById("demo-hint");
  const title = document.getElementById("title");
  const body = document.getElementById("body");
  const number = document.getElementById("number");
  const standInNote = document.getElementById("stand-in-local");
  const demo = hint ? { title: hint.dataset.demoTitle, body: hint.dataset.demoBody, number: "7" } : null;

  const checked = (name) => form.querySelector(`input[name="${name}"]:checked`);
  const untouched = () => demo && title.value === demo.title && body.value.trim() === demo.body.trim();

  function onRepo() {
    const repo = checked("repo");
    const isDemo = repo && repo.dataset.kind === "demo";
    if (hint) hint.hidden = !isDemo;
    if (demo && isDemo && !title.value && !body.value) {
      title.value = demo.title; body.value = demo.body; number.value = demo.number;
    } else if (demo && !isDemo && untouched()) {
      title.value = ""; body.value = ""; if (number.value === demo.number) number.value = "";
    }
    onModel();
  }

  function onModel() {
    const model = checked("model");
    for (const input of form.querySelectorAll('input[id^="model_id_"]')) {
      const provider = input.id.slice("model_id_".length);
      input.disabled = !(model && model.value === `${provider}:`);
    }
    const repo = checked("repo");
    if (standInNote) {
      standInNote.hidden = !(model && model.dataset.standIn === "yes" && repo && repo.dataset.kind !== "demo");
    }
  }

  form.addEventListener("change", (e) => {
    if (e.target.name === "repo") onRepo();
    if (e.target.name === "model") onModel();
  });
  onRepo();

  const errors = document.getElementById("form-errors");
  if (errors) {
    const first = form.querySelector('[aria-invalid="true"]');
    (first || errors).focus();
  }
})();
