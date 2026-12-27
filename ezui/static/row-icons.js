function svgIcon(id, box) {
  const v = document.querySelector('meta[name="ezui-asset"]')?.content || "";
  const q = v ? `?v=${encodeURIComponent(v)}` : "";
  return `<svg viewBox="${box || "0 0 24 24"}" aria-hidden="true"><use href="/static/icons.svg${q}#${id}"></use></svg>`;
}
const ICON_TRASH = svgIcon("trash", "0 0 18 18");
const ICON_PIN_OFF = svgIcon("pin-off");
const PENCIL = svgIcon("edit");
const ICON_OK = svgIcon("ok");
const ICON_X = svgIcon("cancel");

function rowViewButtons() {
  return `<button type="button" class="icon" data-row-edit aria-label="${t('common.edit')}">${PENCIL}</button><button type="button" class="icon icon-trash" data-row-del aria-label="${t('common.delete')}">${ICON_TRASH}</button>`;
}

function fixedRowButtons() {
  return `<button type="button" class="icon" data-row-edit aria-label="${t('common.edit')}">${PENCIL}</button><button type="button" class="icon icon-unpin" data-row-del aria-label="${t('dashboard.unpin_ip')}">${ICON_PIN_OFF}</button>`;
}

function rowEditButtons() {
  return `<button type="button" class="icon icon-ok" data-row-save aria-label="${t('common.save')}">${ICON_OK}</button><button type="button" class="icon icon-x" data-row-cancel aria-label="${t('common.cancel')}">${ICON_X}</button>`;
}
