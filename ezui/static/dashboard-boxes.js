function writeDashLayout() {
  const keep = readDashParts().filter((part) => {
    if (part.startsWith("seen:") || part.startsWith("iot:")) return true;
    if (part.includes(".basic=")) return true;
    return false;
  });
  const layout = [...document.querySelectorAll("main .box")].map(
    (box) => `${box.dataset.box}:${box.classList.contains("collapsed") ? "0" : "1"}`,
  );
  writeDashParts([...layout, ...keep]);
}

function applyDashLayout() {
  const main = document.querySelector("main");
  if (!main) return;
  const saved = readDashParts();
  if (!saved.length) return;
  const boxes = new Map([...main.querySelectorAll(".box")].map((box) => [box.dataset.box, box]));
  for (const part of saved) {
    const colon = part.indexOf(":");
    if (colon < 0) continue;
    const id = part.slice(0, colon);
    const open = part.slice(colon + 1);
    if (id === "seen" || id === "iot" || id.includes(".basic=")) continue;
    const box = boxes.get(id);
    if (!box) continue;
    main.append(box);
    const closed = open === "0";
    box.classList.toggle("collapsed", closed);
    const body = box.querySelector(".box-body");
    if (body && typeof window.setShown === "function") window.setShown(body, !closed, false);
    else if (body) body.hidden = closed;
    const fold = box.querySelector("[data-fold]");
    if (fold) {
      const label = closed ? t("common.show") : t("common.hide");
      fold.setAttribute("aria-label", label);
      const text = fold.querySelector(".btn-label");
      if (text) text.textContent = label;
    }
  }
}

function mountDashboardBoxes() {
  const main = document.querySelector("main");
  if (!main || !main.querySelector(".box[data-box]")) return;
  applyDashLayout();
  let dragged = null;
  let dragTimer = 0;
  main.querySelectorAll(".box[data-box]").forEach((box) => {
    const handle = box.querySelector("[data-drag]");
    const fold = box.querySelector("[data-fold]");
    if (handle) {
      handle.addEventListener("pointerdown", () => {
        box.draggable = true;
      });
      handle.addEventListener("pointerup", () => {
        if (!box.classList.contains("dragging")) box.draggable = false;
      });
      box.addEventListener("dragstart", (event) => {
        dragged = box;
        const rect = box.getBoundingClientRect();
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/plain", box.dataset.box || "");
        event.dataTransfer.setDragImage(box, event.clientX - rect.left, event.clientY - rect.top);
        dragTimer = window.setTimeout(() => box.classList.add("dragging"), 0);
      });
      box.addEventListener("dragend", () => {
        window.clearTimeout(dragTimer);
        box.draggable = false;
        box.classList.remove("dragging");
        dragged = null;
        writeDashLayout();
      });
      box.addEventListener("dragover", (event) => {
        if (!dragged || dragged === box) return;
        event.preventDefault();
        const rect = box.getBoundingClientRect();
        const after = event.clientY > rect.top + rect.height / 2;
        const next = after ? box.nextElementSibling : box;
        if (next !== dragged) box.parentNode.insertBefore(dragged, next);
      });
      box.addEventListener("drop", (event) => {
        event.preventDefault();
      });
    }
    if (fold) {
      fold.addEventListener("click", () => {
        const body = box.querySelector(".box-body");
        const show = box.classList.contains("collapsed");
        box.classList.toggle("collapsed", !show);
        if (body && typeof window.setShown === "function") window.setShown(body, show, true);
        else if (body) body.hidden = !show;
        const label = show ? t("common.hide") : t("common.show");
        fold.setAttribute("aria-label", label);
        const text = fold.querySelector(".btn-label");
        if (text) text.textContent = label;
        writeDashLayout();
      });
    }
  });
}

mountDashboardBoxes();
