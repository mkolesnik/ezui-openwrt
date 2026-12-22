const feedRoot = document.querySelector('form[action="/adblock/feeds"]');
if (feedRoot) {
  const rowsFor = (tag) => [...feedRoot.querySelectorAll(`[data-tags~="${tag}"]`)];
  let lock = false;

  const syncBundles = () => {
    feedRoot.querySelectorAll("[data-bundle]").forEach((input) => {
      const tag = input.dataset.bundle;
      const boxes = rowsFor(tag).map((row) => row.querySelector("input[data-list]")).filter(Boolean);
      const on = boxes.length > 0 && boxes.every((box) => box.checked);
      input.checked = on;
    });
  };

  feedRoot.querySelectorAll("[data-bundle]").forEach((input) => {
    input.addEventListener("change", () => {
      if (lock) return;
      lock = true;
      const tag = input.dataset.bundle;
      const on = input.checked;
      rowsFor(tag).forEach((row) => {
        const box = row.querySelector("input[data-list]");
        if (box) box.checked = on;
      });
      layoutAllFeedGrids();
      syncBundles();
      lock = false;
    });
  });

  feedRoot.addEventListener("change", (event) => {
    if (lock || !event.target.matches("input[data-list]")) return;
    lock = true;
    layoutAllFeedGrids();
    syncBundles();
    lock = false;
  });

  const feedGridCols = () => (window.matchMedia("(max-width: 768px)").matches ? 1 : 3);

  const feedCellsInGrid = (grid) => {
    const cells = [];
    grid.querySelectorAll(":scope > .feed-cell, :scope > .fold > .feed-cell").forEach((el) => {
      if (el.classList.contains("hidden")) return;
      const fold = el.parentElement;
      if (fold?.classList.contains("fold") && fold.hidden) return;
      cells.push(el);
    });
    return cells;
  };

  const layoutFeedGrid = (grid) => {
    if (!grid) return;
    const items = feedCellsInGrid(grid);
    const cols = feedGridCols();
    if (cols <= 1 || !items.length) {
      grid.style.gridAutoFlow = "";
      grid.style.gridTemplateRows = "";
      grid.style.gridTemplateColumns = "";
      return;
    }
    const rows = Math.max(1, Math.ceil(items.length / cols));
    grid.style.gridTemplateColumns = `repeat(${cols}, minmax(0, 1fr))`;
    grid.style.gridAutoFlow = "column";
    grid.style.gridTemplateRows = `repeat(${rows}, auto)`;
  };

  const layoutAllFeedGrids = () => {
    feedRoot.querySelectorAll(".feed-grid").forEach(layoutFeedGrid);
  };

  const showAdvanced = feedRoot.querySelector("#show-advanced");
  const refresh = feedRoot.querySelector("[data-feed-refresh]");
  const syncShowAdvanced = () => {
    const on = !!showAdvanced?.checked;
    const catalog = feedRoot.querySelector("[data-feed-catalog]");
    catalog?.classList.toggle("hidden", !on);
    refresh?.classList.toggle("hidden", !on);
    layoutAllFeedGrids();
  };
  showAdvanced?.addEventListener("change", syncShowAdvanced);
  if (refresh) {
    refresh.addEventListener("click", async () => {
      if (refresh.disabled) return;
      refresh.disabled = true;
      const body = new FormData();
      body.set(
        "csrf",
        document.querySelector('meta[name="ezui-csrf"]')?.getAttribute("content") || "",
      );
      let res = null;
      let data = null;
      try {
        res = await fetch("/adblock/feeds/refresh", {
          method: "POST",
          body,
          credentials: "same-origin",
          headers: { "X-EZUI-Submit": "1", Accept: "application/json" },
        });
        data = await res.json().catch(() => null);
      } catch {}
      if (!res || !res.ok || !data?.ok) {
        refresh.disabled = false;
        if (typeof window.toast === "function") {
          window.toast(data?.error || t("adblock.refresh_failed"));
        }
        return;
      }
      window.location.reload();
    });
  }
  window.addEventListener("resize", layoutAllFeedGrids);
  syncBundles();
  syncShowAdvanced();
  layoutAllFeedGrids();
  if (typeof syncEmptyLists === "function") syncEmptyLists();

  const fitFeedNames = () => {
    if (typeof fitMarquee !== "function") return;
    feedRoot.querySelectorAll(".feed-name .marquee").forEach(fitMarquee);
  };
  fitFeedNames();
  window.addEventListener("resize", fitFeedNames);

  const banner = document.querySelector("[data-feed-init]");
  if (banner) {
    const fill = banner.querySelector(".feed-init-fill");
    const pct = banner.querySelector(".feed-init-pct");
    const track = banner.querySelector(".feed-init-track");
    const note = banner.querySelector("[data-feed-init-text]");
    const apply = (data) => {
      const value = Math.max(0, Math.min(100, Number(data.pct) || 0));
      if (fill) fill.style.width = `${value}%`;
      if (pct) pct.textContent = `${value}%`;
      if (track) track.setAttribute("aria-valuenow", String(value));
      const tagOrder = ["recommended", "privacy", "threat", "kids", "social"];
      const tagIcon = (tag) => {
        const svg = feedRoot.querySelector(`[data-bundle-label="${tag}"] .feed-tag-icon`);
        return svg ? svg.cloneNode(true) : null;
      };
      const cellFor = (id) => {
        const name = [...feedRoot.querySelectorAll("[data-feed-label]")].find(
          (el) => el.dataset.feedLabel === id,
        );
        return name ? name.closest(".feed-cell") : null;
      };
      const sameTags = (cell, tags) => {
        const have = new Set((cell.dataset.tags || "").split(/\s+/).filter(Boolean));
        const want = new Set(tags);
        if (have.size !== want.size) return false;
        for (const tag of want) if (!have.has(tag)) return false;
        return true;
      };
      let tagsChanged = false;
      (data.feeds || []).forEach((feed) => {
        const cell = cellFor(feed.id);
        const name = cell?.querySelector("[data-feed-label]");
        if (name && feed.label) name.textContent = feed.label;
        const help = document.getElementById(`feed-${feed.id}`);
        if (help && feed.help) help.textContent = feed.help;
        if (!cell || !Array.isArray(feed.tags) || sameTags(cell, feed.tags)) return;
        const tags = feed.tags.filter((tag) => typeof tag === "string");
        cell.dataset.tags = tags.join(" ");
        const box = cell.querySelector(".feed-tag-icons");
        if (box) {
          const icons = tagOrder.filter((tag) => tags.includes(tag)).map(tagIcon).filter(Boolean);
          box.replaceChildren(...icons);
        }
        tagsChanged = true;
      });
      if (tagsChanged) {
        syncShowAdvanced();
        syncBundles();
        layoutAllFeedGrids();
        if (typeof syncEmptyLists === "function") syncEmptyLists();
      }
      fitFeedNames();
    };
    const tick = async () => {
      try {
        const res = await fetch("/adblock/feeds/progress.json", {
          headers: { Accept: "application/json" },
          cache: "no-store",
        });
        if (!res.ok) return;
        const data = await res.json();
        apply(data);
        if (data.error) {
          if (refresh) refresh.disabled = false;
          reveal();
          if (note) note.textContent = typeof trMsg === "function" ? trMsg(data.error) : data.error;
          clearInterval(timer);
          return;
        }
        if (data.done) {
          dismiss();
          return;
        }
        reveal();
      } catch {
        /* keep polling; the page stays usable */
      }
    };
    let shown = false;
    const reveal = () => {
      if (shown) return;
      shown = true;
      banner.classList.add("is-open");
      banner.classList.remove("is-shut");
    };
    const dismiss = () => {
      clearInterval(timer);
      if (refresh) refresh.disabled = false;
      if (!shown) {
        banner.remove();
        return;
      }
      banner.classList.remove("is-open");
      banner.classList.add("is-shut");
      let removed = false;
      const remove = () => {
        if (removed) return;
        removed = true;
        banner.remove();
      };
      banner.addEventListener("transitionend", (event) => {
        if (event.target === banner && event.propertyName === "max-height") remove();
      });
      window.setTimeout(remove, 500);
    };
    const timer = setInterval(tick, 2000);
    tick();
  }
}
