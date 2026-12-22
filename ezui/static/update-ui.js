"use strict";

(function () {
  const form = document.querySelector("#general-form");
  if (!form) return;
  const autoUpdate = form.querySelector("#auto-update");
  const autoSchedule = form.querySelector("[data-auto-update-schedule]");
  const autoCadence = form.querySelector("#auto-update-cadence");
  const autoWeekly = form.querySelector("[data-auto-update-weekly]");
  const autoMonthly = form.querySelector("[data-auto-update-monthly]");
  const autoCustom = form.querySelector("[data-auto-update-custom]");
  const autoWeekday = form.querySelector("#auto-update-weekday");
  const autoMonthDay = form.querySelector("#auto-update-month-day");
  const autoInterval = form.querySelector("#auto-update-interval");
  const autoUnit = form.querySelector("#auto-update-unit");
  const autoTime = form.querySelector("#auto-update-time");
  const autoCadenceView = form.querySelector("[data-auto-update-cadence-view]");
  const autoWeekdayView = form.querySelector("[data-auto-update-weekday-view]");
  const autoMonthDayView = form.querySelector("[data-auto-update-month-day-view]");
  const autoIntervalView = form.querySelector("[data-auto-update-interval-view]");
  const autoTimeView = form.querySelector("[data-auto-update-time-view]");
  let initialized = false;

  function selectedText(select) {
    return select?.selectedOptions?.[0]?.textContent || "";
  }

  function syncAutoUpdate() {
    const animate = initialized;
    const enabled = !!autoUpdate?.checked;
    const cadence = autoCadence?.value || "daily";
    if (typeof window.setShown === "function") {
      window.setShown(autoSchedule, enabled, animate);
      window.setShown(autoWeekly, cadence === "weekly", animate);
      window.setShown(autoMonthly, cadence === "monthly", animate);
      window.setShown(autoCustom, cadence === "custom", animate);
    } else {
      autoSchedule?.classList.toggle("hidden", !enabled);
      autoWeekly?.classList.toggle("hidden", cadence !== "weekly");
      autoMonthly?.classList.toggle("hidden", cadence !== "monthly");
      autoCustom?.classList.toggle("hidden", cadence !== "custom");
    }
    if (autoCadenceView) autoCadenceView.textContent = selectedText(autoCadence);
    if (autoWeekdayView) autoWeekdayView.textContent = selectedText(autoWeekday);
    if (autoMonthDayView) autoMonthDayView.textContent = selectedText(autoMonthDay);
    if (autoIntervalView) {
      autoIntervalView.textContent = `${autoInterval?.value || ""} ${selectedText(autoUnit)}`.trim();
    }
    if (autoTimeView) autoTimeView.textContent = autoTime?.value || "";
    initialized = true;
  }

  [autoUpdate, autoCadence].forEach((control) => {
    control?.addEventListener("change", syncAutoUpdate);
  });
  [autoWeekday, autoMonthDay, autoInterval, autoUnit].forEach((control) => {
    control?.addEventListener("change", syncAutoUpdate);
  });
  autoTime?.addEventListener("input", syncAutoUpdate);
  autoTime?.addEventListener("change", syncAutoUpdate);
  syncAutoUpdate();
})();
