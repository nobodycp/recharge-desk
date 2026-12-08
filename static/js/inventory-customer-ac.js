/**
 * Customer name autocomplete for SIM inventory forms.
 *
 * Each root is marked `data-rd-customer-ac` and names its parts by id:
 *   data-api-customer-lookup  lookup endpoint (customers:api_customer_lookup)
 *   data-ac-input             visible text input
 *   data-ac-list              suggestions listbox
 *   data-ac-hidden            hidden input that receives the picked customer id
 *   data-ac-exclude           optional customer id left out of the suggestions
 *
 * Shipped inside the page content, so it runs again on every boosted visit
 * and page-scope.js drops its document listeners when the page is left.
 */
(function () {
  var DEBOUNCE_NAME_MS = 280;
  var MIN_NAME_QUERY = 2;

  function initCustomerAc(root) {
    var searchInput = document.getElementById(root.dataset.acInput || "");
    var listEl = document.getElementById(root.dataset.acList || "");
    var hiddenInput = root.dataset.acHidden
      ? document.getElementById(root.dataset.acHidden)
      : null;
    if (!searchInput || !listEl) return;

    var apiSuggest = root.dataset.apiCustomerLookup;
    var excludeId = root.dataset.acExclude || "";
    var nameTimer = null;
    var nameReqId = 0;
    var lastNameAbort = null;
    var lastNLName;
    var suggestions = [];
    var activeIdx = -1;
    var listOpen = false;

    function closeList() {
      listOpen = false;
      activeIdx = -1;
      root.classList.remove("is-ac-open");
      listEl.innerHTML = "";
      listEl.hidden = true;
    }

    function updateActiveHighlight() {
      var btns = listEl.querySelectorAll(".rd-payer-ac-item");
      btns.forEach(function (b, j) {
        b.classList.toggle("is-active", j === activeIdx);
        b.setAttribute("aria-selected", j === activeIdx ? "true" : "false");
      });
    }

    function selectSuggestion(idx) {
      var item = suggestions[idx];
      if (!item) return;
      searchInput.value = item.name;
      lastNLName = item.name;
      if (hiddenInput) hiddenInput.value = String(item.id);
      closeList();
      searchInput.focus();
    }

    function renderList(items) {
      if (!items.length) {
        closeList();
        return;
      }
      listOpen = true;
      root.classList.add("is-ac-open");
      listEl.hidden = false;
      listEl.innerHTML = "";
      items.forEach(function (item, i) {
        var btn = document.createElement("button");
        btn.type = "button";
        btn.className = "rd-payer-ac-item";
        btn.setAttribute("role", "option");
        var main = document.createElement("span");
        main.className = "rd-payer-ac-item-name";
        main.textContent = item.name;
        btn.appendChild(main);
        if (item.balance) {
          var meta = document.createElement("span");
          meta.className = "rd-payer-ac-item-meta";
          meta.textContent = item.balance;
          btn.appendChild(meta);
        }
        btn.addEventListener("mousedown", function (ev) {
          ev.preventDefault();
        });
        btn.addEventListener("click", function () {
          selectSuggestion(i);
        });
        listEl.appendChild(btn);
      });
      activeIdx = 0;
      updateActiveHighlight();
    }

    function runNameSuggest() {
      var q = searchInput.value.trim();
      nameReqId += 1;
      var myId = nameReqId;
      if (q.length < MIN_NAME_QUERY) {
        closeList();
        return;
      }
      if (lastNameAbort) lastNameAbort.abort();
      lastNameAbort = new AbortController();
      var u = new URL(apiSuggest, window.location.origin);
      u.searchParams.set("q", q);
      fetch(u.toString(), {
        signal: lastNameAbort.signal,
        credentials: "same-origin",
        headers: { Accept: "application/json" },
      })
        .then(function (res) {
          if (myId !== nameReqId) return null;
          if (!res.ok) return null;
          return res.json();
        })
        .then(function (data) {
          if (!data || myId !== nameReqId) return;
          suggestions = (data.results || [])
            .filter(function (s) {
              return !excludeId || String(s.id) !== excludeId;
            })
            .map(function (s) {
              return { id: s.id, name: s.name, balance: s.balance };
            })
            .slice(0, 10);
          renderList(suggestions);
        })
        .catch(function (e) {
          if (e.name === "AbortError") return;
        });
    }

    searchInput.addEventListener("input", function () {
      if (nameTimer) window.clearTimeout(nameTimer);
      var p = searchInput.value.trim();
      if (hiddenInput && p === "") hiddenInput.value = "";
      if (p.length < MIN_NAME_QUERY) {
        closeList();
        return;
      }
      if (lastNLName !== undefined && p === lastNLName) {
        closeList();
        if (lastNameAbort) lastNameAbort.abort();
        return;
      }
      nameTimer = window.setTimeout(runNameSuggest, DEBOUNCE_NAME_MS);
    });

    searchInput.addEventListener("keydown", function (ev) {
      if (!listOpen || !suggestions.length) return;
      if (ev.key === "ArrowDown") {
        ev.preventDefault();
        activeIdx = (activeIdx + 1) % suggestions.length;
        updateActiveHighlight();
      } else if (ev.key === "ArrowUp") {
        ev.preventDefault();
        activeIdx = (activeIdx - 1 + suggestions.length) % suggestions.length;
        updateActiveHighlight();
      } else if (ev.key === "Enter" && activeIdx >= 0) {
        ev.preventDefault();
        selectSuggestion(activeIdx);
      } else if (ev.key === "Escape") {
        closeList();
      }
    });

    searchInput.addEventListener("blur", function () {
      window.setTimeout(closeList, 200);
    });

    document.addEventListener("click", function (ev) {
      if (!listEl.isConnected || listEl.hidden) return;
      if (listEl.contains(ev.target)) return;
      if (ev.target === searchInput || searchInput.contains(ev.target)) return;
      closeList();
    });
  }

  function init() {
    document.querySelectorAll("[data-rd-customer-ac]").forEach(initCustomerAc);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
