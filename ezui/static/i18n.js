/* EZUI UI translations: catalogs in /static/i18n/{lang}.json. */
(function () {
  var SUPPORTED = { en: 1, ru: 1 };
  var enCatalog = {};
  var catalog = {};
  var englishKeys = {};
  var templates = [];

  function normalizeLang(code) {
    if (!code) return null;
    var base = String(code).replace(/_/g, "-").split("-")[0].toLowerCase();
    return SUPPORTED[base] ? base : null;
  }

  function loadJson(url) {
    var xhr = new XMLHttpRequest();
    xhr.open("GET", url, false);
    xhr.send(null);
    if (xhr.status < 200 || xhr.status >= 300) throw new Error("HTTP " + xhr.status);
    return JSON.parse(xhr.responseText);
  }

  function fill(value, vars) {
    if (!vars) return value;
    return String(value).replace(/\{(\w+)\}/g, function (_match, key) {
      return vars[key] != null ? String(vars[key]) : "{" + key + "}";
    });
  }

  function t(key, vars) {
    var value = catalog[key];
    if (value == null || value === "") value = enCatalog[key];
    if (value == null || value === "") value = key;
    return fill(value, vars);
  }

  function escapeRe(value) {
    return String(value).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }

  function buildReverse() {
    Object.keys(enCatalog).forEach(function (key) {
      englishKeys[enCatalog[key]] = key;
      var value = enCatalog[key];
      if (value.indexOf("{") === -1) return;
      var names = [];
      var source = escapeRe(value).replace(/\\\{(\w+)\\\}/g, function (_match, name) {
        names.push(name);
        return "([\\s\\S]+?)";
      });
      templates.push({ re: new RegExp("^" + source + "$"), key: key, names: names });
    });
  }

  function translateMessage(text) {
    if (!text) return text;
    if (typeof text !== "string") return text;
    var key = englishKeys[text];
    if (key) return t(key);
    for (var i = 0; i < templates.length; i += 1) {
      var match = text.match(templates[i].re);
      if (!match) continue;
      var vars = {};
      templates[i].names.forEach(function (name, index) {
        vars[name] = match[index + 1];
      });
      return t(templates[i].key, vars);
    }
    var split = text.split("\n\n");
    if (split.length > 1) {
      var titleKey = englishKeys[split[0]];
      if (titleKey) {
        return [t(titleKey)].concat(split.slice(1)).join("\n\n");
      }
    }
    return text;
  }

  function applyI18n(root) {
    root = root || document;
    root.querySelectorAll("[data-i18n]").forEach(function (el) {
      var key = el.getAttribute("data-i18n");
      if (!key) return;
      var value = t(key);
      if (el.tagName === "TITLE") el.textContent = value;
      else if (
        el.tagName === "INPUT" &&
        (el.type === "text" || el.type === "password" || el.type === "search")
      ) {
        el.placeholder = value;
      } else {
        el.textContent = value;
      }
    });
    root.querySelectorAll("[data-i18n-placeholder]").forEach(function (el) {
      el.placeholder = t(el.getAttribute("data-i18n-placeholder"));
    });
    root.querySelectorAll("[data-i18n-title]").forEach(function (el) {
      el.setAttribute("title", t(el.getAttribute("data-i18n-title")));
    });
    root.querySelectorAll("[data-i18n-aria]").forEach(function (el) {
      el.setAttribute("aria-label", t(el.getAttribute("data-i18n-aria")));
    });
  }

  var lang = normalizeLang(document.documentElement.lang);
  if (!lang) {
    var cookie = document.cookie.match(/(?:^|;\s*)ezui_lang=([^;]+)/);
    lang = normalizeLang(cookie && cookie[1]);
  }
  if (!lang) {
    var nav = navigator.languages || [navigator.language || ""];
    for (var i = 0; i < nav.length; i += 1) {
      lang = normalizeLang(nav[i]);
      if (lang) break;
    }
  }
  lang = lang || "en";

  try {
    enCatalog = loadJson("/static/i18n/en.json");
  } catch (error) {
    enCatalog = {};
  }
  if (lang !== "en") {
    try {
      catalog = loadJson("/static/i18n/" + lang + ".json") || {};
    } catch (error) {
      catalog = {};
    }
  } else {
    catalog = enCatalog;
  }
  buildReverse();

  document.documentElement.lang = lang;

  function setLang(next) {
    var code = normalizeLang(next);
    if (!code) return;
    document.cookie =
      "ezui_lang=" + code + "; Path=/; Max-Age=31536000; SameSite=Lax";
    window.location.reload();
  }

  document.querySelectorAll("[data-lang-picker]").forEach(function (picker) {
    var toggle = picker.querySelector("[data-lang-toggle]");
    var panel = picker.querySelector("[data-lang-panel]");
    if (!toggle || !panel) return;
    function closePanel() {
      panel.hidden = true;
      toggle.setAttribute("aria-expanded", "false");
    }
    toggle.addEventListener("click", function (event) {
      event.stopPropagation();
      var open = panel.hidden;
      panel.hidden = !open;
      toggle.setAttribute("aria-expanded", open ? "true" : "false");
    });
    picker.querySelectorAll("[data-lang-option]").forEach(function (option) {
      option.addEventListener("click", function (event) {
        event.stopPropagation();
        var code = option.getAttribute("data-lang-option");
        if (code === lang) {
          closePanel();
          return;
        }
        setLang(code);
      });
    });
    document.addEventListener("click", function (event) {
      if (!panel.hidden && !picker.contains(event.target)) closePanel();
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && !panel.hidden) {
        closePanel();
        toggle.focus();
      }
    });
  });

  window.ezuiLang = lang;
  window.ezuiI18n = {
    t: t,
    trMsg: translateMessage,
    apply: applyI18n,
    setLang: setLang,
  };
  window.t = t;
  window.trMsg = translateMessage;
  window.ezuiApplyI18n = applyI18n;

  applyI18n(document);
})();
