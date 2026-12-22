function captureAdblockGlobal(form) {
  return {
    boxes: [...form.querySelectorAll('input[type="checkbox"]')].map((box) => box.checked),
    key: form.querySelector('input[name="pollinations_key"]')?.value || "",
  };
}

function renderAdblockGlobal(form, state) {
  [...form.querySelectorAll('input[type="checkbox"]')].forEach((box, index) => {
    box.checked = !!state.boxes[index];
    box.dispatchEvent(new Event("change", { bubbles: true }));
  });
  const key = form.querySelector('input[name="pollinations_key"]');
  if (key) {
    key.value = state.key || "";
  }
}

function syncAdblockAiToggle(form) {
  const box = form.querySelector('input[name="ai_descriptions"][type="checkbox"]');
  const key = form.querySelector('input[name="pollinations_key"]');
  if (!box || !key) return;
  key.disabled = !box.checked;
}

const adblockGlobal = document.querySelector("form[action='/adblock/global']");
if (adblockGlobal) {
  const aiToggle = adblockGlobal.querySelector('input[name="ai_descriptions"][type="checkbox"]');
  aiToggle?.addEventListener("change", () => syncAdblockAiToggle(adblockGlobal));
  syncAdblockAiToggle(adblockGlobal);
  window.bindEditableCard(adblockGlobal, {
    capture: captureAdblockGlobal,
    render: (form, state) => {
      renderAdblockGlobal(form, state);
      syncAdblockAiToggle(form);
    },
  });
}

function captureAdblockFeeds(form) {
  return {
    feeds: [...form.querySelectorAll("input[data-list]")].map((box) => [box.value, box.checked]),
    advanced: !!form.querySelector("#show-advanced")?.checked,
  };
}

function renderAdblockFeeds(form, state) {
  const boxes = [...form.querySelectorAll("input[data-list]")];
  const checked = new Map(state.feeds);
  boxes.forEach((box) => {
    if (checked.has(box.value)) box.checked = checked.get(box.value);
  });
  boxes[0]?.dispatchEvent(new Event("change", { bubbles: true }));
  const advanced = form.querySelector("#show-advanced");
  if (advanced) {
    advanced.checked = !!state.advanced;
    advanced.dispatchEvent(new Event("change", { bubbles: true }));
  }
}

const adblockFeeds = document.querySelector("form[action='/adblock/feeds']");
if (adblockFeeds) {
  window.bindEditableCard(adblockFeeds, {
    capture: captureAdblockFeeds,
    render: renderAdblockFeeds,
  });
}

function captureAdblockNames(form) {
  return {
    names: [...form.querySelectorAll("table[data-kind='domain'] tr[data-set]")]
      .map((row) => row.children[0]?.textContent.trim() || "")
      .filter(Boolean),
  };
}

function renderAdblockNames(form, state) {
  const table = form.querySelector("table[data-kind='domain']");
  const draft = table?.querySelector("tr[data-draft]");
  if (!table || !draft) return;
  draft.querySelectorAll("input").forEach((field) => {
    field.value = "";
    field.classList.remove("bad");
  });
  table.querySelectorAll("tr[data-set]").forEach((row) => row.remove());
  state.names.forEach((name) => {
    const row = document.createElement("tr");
    row.dataset.set = "";
    row.innerHTML = `<td data-h="${t('table.domain')}"></td><td>${rowViewButtons()}</td>`;
    row.children[0].textContent = name;
    draft.before(row);
  });
}

document.querySelectorAll("form[action^='/adblock/names/']").forEach((form) => {
  window.bindEditableCard(form, {
    capture: captureAdblockNames,
    render: renderAdblockNames,
    pack: (card) => window.packDomains?.(card),
    afterCancel: (card) => window.packDomains?.(card),
  });
});
