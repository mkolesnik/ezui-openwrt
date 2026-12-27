function feedRowsFor(feedRoot, tag) {
  return [...feedRoot.querySelectorAll(`[data-tags~="${tag}"]`)];
}

function syncFeedBundles(feedRoot) {
  feedRoot.querySelectorAll("[data-bundle]").forEach((input) => {
    const tag = input.dataset.bundle;
    const boxes = feedRowsFor(feedRoot, tag)
      .map((row) => row.querySelector("input[data-list]"))
      .filter(Boolean);
    const on = boxes.length > 0 && boxes.every((box) => box.checked);
    input.checked = on;
  });
}

function feedGridCols() {
  return window.matchMedia("(max-width: 768px)").matches ? 1 : 3;
}

function feedCellsInGrid(grid) {
  const cells = [];
  grid.querySelectorAll(":scope > .feed-cell, :scope > .fold > .feed-cell").forEach((el) => {
    if (el.classList.contains("hidden")) return;
    const fold = el.parentElement;
    if (fold?.classList.contains("fold") && fold.hidden) return;
    cells.push(el);
  });
  return cells;
}

function layoutFeedGrid(grid) {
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
}

function layoutAllFeedGrids(feedRoot = document) {
  feedRoot.querySelectorAll(".feed-grid").forEach(layoutFeedGrid);
}

function syncFeedShowAdvanced(feedRoot) {
  const showAdvanced = feedRoot.querySelector("#show-advanced");
  const refresh = feedRoot.querySelector("[data-feed-refresh]");
  const on = !!showAdvanced?.checked;
  const catalog = feedRoot.querySelector("[data-feed-catalog]");
  catalog?.classList.toggle("hidden", !on);
  refresh?.classList.toggle("hidden", !on);
  layoutAllFeedGrids(feedRoot);
}

function fitFeedNames(feedRoot = document) {
  feedRoot.querySelectorAll(".feed-name .marquee").forEach(fitMarquee);
}

function initFeedsUi(feedRoot) {
  if (!feedRoot || feedRoot.dataset.feedsUiBound === "1") return;
  feedRoot.dataset.feedsUiBound = "1";
  let lock = false;

  feedRoot.querySelectorAll("[data-bundle]").forEach((input) => {
    input.addEventListener("change", () => {
      if (lock) return;
      lock = true;
      const tag = input.dataset.bundle;
      const on = input.checked;
      feedRowsFor(feedRoot, tag).forEach((row) => {
        const box = row.querySelector("input[data-list]");
        if (box) box.checked = on;
      });
      layoutAllFeedGrids(feedRoot);
      syncFeedBundles(feedRoot);
      lock = false;
    });
  });

  feedRoot.addEventListener("change", (event) => {
    if (lock || !event.target.matches("input[data-list]")) return;
    lock = true;
    layoutAllFeedGrids(feedRoot);
    syncFeedBundles(feedRoot);
    lock = false;
  });

  feedRoot.querySelector("#show-advanced")?.addEventListener("change", () => {
    syncFeedShowAdvanced(feedRoot);
  });
  feedRoot.querySelector("[data-feed-refresh]")?.addEventListener("click", async (event) => {
    const refresh = event.currentTarget;
    if (refresh.disabled) return;
    refresh.disabled = true;
    let failure = null;
    const data = await window.submitAction(
      feedRoot,
      "/adblock/feeds/refresh",
      {},
      {
        waitMessage: feedRoot.dataset.waitSave || t("adblock.will_restart"),
        stay: true,
        noToast: true,
        onFailure: async (problem) => {
          failure = problem;
          return true;
        },
      },
    );
    if (!data) {
      refresh.disabled = false;
      window.toast(adblockFailureText(failure, t("adblock.refresh_failed")));
      return;
    }
    const next = await window.refreshCardFromServer(feedRoot, { extras: [".feed-init"] });
    if (!next) {
      window.location.reload();
      return;
    }
    window.toast(t("common.changes_saved"));
  });

  syncFeedBundles(feedRoot);
  syncFeedShowAdvanced(feedRoot);
  layoutAllFeedGrids(feedRoot);
  syncEmptyLists();
  fitFeedNames(feedRoot);
  const banner = document.querySelector("[data-feed-init]");
  if (banner) syncFeedBanner(banner);
}

function syncFeedBanner(banner) {
  if (!banner || banner.dataset.feedBannerBound === "1") return;
  banner.dataset.feedBannerBound = "1";
  const fill = banner.querySelector(".feed-init-fill");
  const pct = banner.querySelector(".feed-init-pct");
  const track = banner.querySelector(".feed-init-track");
  const note = banner.querySelector("[data-feed-init-text]");
  const currentRoot = () => document.querySelector('form[action="/adblock/feeds"]') || document;
  const currentRefresh = () => currentRoot().querySelector("[data-feed-refresh]");
  const apply = (data) => {
    const value = Math.max(0, Math.min(100, Number(data.pct) || 0));
    if (fill) fill.style.width = `${value}%`;
    if (pct) pct.textContent = `${value}%`;
    if (track) track.setAttribute("aria-valuenow", String(value));
    const tagOrder = ["recommended", "privacy", "threat", "kids", "social"];
    const tagIcon = (tag) => {
      const svg = currentRoot().querySelector(
        `[data-bundle-label="${tag}"] .feed-tag-icon`,
      );
      return svg ? svg.cloneNode(true) : null;
    };
    const cellFor = (id) => {
      const name = [...currentRoot().querySelectorAll("[data-feed-label]")].find(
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
      const root = currentRoot();
      syncFeedShowAdvanced(root);
      syncFeedBundles(root);
      layoutAllFeedGrids(root);
      syncEmptyLists();
    }
    fitFeedNames(currentRoot());
  };
  let timer = 0;
  const clearPoll = () => {
    if (timer) clearInterval(timer);
    timer = 0;
  };
  banner._cleanup = clearPoll;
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
        const refresh = currentRefresh();
        if (refresh) refresh.disabled = false;
        reveal();
        if (note) note.textContent = trMsg(data.error);
        clearPoll();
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
    clearPoll();
    const refresh = currentRefresh();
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
  timer = setInterval(tick, 2000);
  tick();
}

const initialFeedRoot = document.querySelector('form[action="/adblock/feeds"]');
if (initialFeedRoot) {
  initFeedsUi(initialFeedRoot);
  window.addEventListener("resize", () => {
    const root = document.querySelector('form[action="/adblock/feeds"]');
    if (!root) return;
    layoutAllFeedGrids(root);
    fitFeedNames(root);
  });
}

document.addEventListener("ezui:card-refreshed", (event) => {
  const form = event.detail?.form;
  if (form?.matches("form[action='/adblock/feeds']")) initFeedsUi(form);
  const banner = document.querySelector("[data-feed-init]");
  if (banner) syncFeedBanner(banner);
});
