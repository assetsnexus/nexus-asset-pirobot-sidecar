/* anx-actions — "Actions" panel with a servo calibration-position button. */
(function () {
  var MARKER = "anx-actions";
  var state = { busy: false };

  function css() {
    if (document.getElementById(MARKER + "-css")) return;
    var s = document.createElement("style");
    s.id = MARKER + "-css";
    s.textContent =
      "#" + MARKER + "{" +
      "margin-top:10px;border-radius:6px;background:rgba(0,0,0,.35);" +
      "color:#e8e8e8;font:13px/1.35 system-ui,sans-serif;overflow:hidden}" +
      "#" + MARKER + " > summary{" +
      "list-style:none;cursor:pointer;user-select:none;padding:10px 12px;" +
      "display:flex;align-items:center;justify-content:space-between;gap:8px;" +
      "font-weight:600;letter-spacing:.02em}" +
      "#" + MARKER + " > summary::-webkit-details-marker{display:none}" +
      "#" + MARKER + " > summary .chev{" +
      "opacity:.75;font-size:11px;transition:transform .15s ease}" +
      "#" + MARKER + "[open] > summary .chev{transform:rotate(90deg)}" +
      "#" + MARKER + " .body{padding:0 12px 12px}" +
      "#" + MARKER + " .act{display:block;width:100%;margin:6px 0;padding:9px 12px;" +
      "border:1px solid #3a4656;border-radius:6px;background:#1d2632;color:#e8e8e8;" +
      "font:inherit;font-weight:600;cursor:pointer;text-align:left}" +
      "#" + MARKER + " .act:hover:not(:disabled){border-color:#51bcda;background:#22303f}" +
      "#" + MARKER + " .act:disabled{opacity:.6;cursor:progress}" +
      "#" + MARKER + " .act small{display:block;font-weight:400;opacity:.7;margin-top:2px}" +
      "#" + MARKER + " .status{font-size:11px;margin-top:6px;min-height:1em;opacity:.85}" +
      "#" + MARKER + " .status.err{color:#e74c3c}" +
      "#" + MARKER + " .status.ok{color:#7dcea0}";
    document.head.appendChild(s);
  }

  function findArmSheet() {
    var titles = document.querySelectorAll(".mod-title");
    for (var i = 0; i < titles.length; i++) {
      if ((titles[i].textContent || "").trim() === "Arm Control") {
        return titles[i].parentElement || titles[i];
      }
    }
    var nodes = document.querySelectorAll("h1,h2,h3,h4,h5,h6,div,span,p");
    for (var j = 0; j < nodes.length; j++) {
      var el = nodes[j];
      if ((el.textContent || "").trim() === "Arm Control") {
        return el.closest(".v-card, .v-sheet, [class*='sheet'], [class*='Sheet']")
          || el.parentElement
          || el;
      }
    }
    return null;
  }

  function mountPoint(sheet) {
    if (!sheet) return null;
    return sheet.querySelector(".mod-wrapper") || sheet;
  }

  function setStatus(text, kind) {
    var box = document.getElementById(MARKER);
    var el = box && box.querySelector(".status");
    if (!el) return;
    el.textContent = text || "";
    el.className = "status" + (kind ? " " + kind : "");
  }

  function calibrate() {
    if (state.busy) return;
    var ok = window.confirm(
      "Move all servos to the calibration position (90°)?\n\n" +
        "Use this only BEFORE the arm is assembled — the shoulder calibration " +
        "angle is past its mechanical stop."
    );
    if (!ok) return;
    state.busy = true;
    var box = document.getElementById(MARKER);
    var btn = box && box.querySelector(".act-calibrate");
    if (btn) btn.disabled = true;
    setStatus("Moving to calibration position…", "");
    fetch("/anx/servos/calibrate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
      cache: "no-store",
    })
      .then(function (r) {
        return r.json().then(function (body) {
          if (!r.ok || body.ok === false) throw new Error(body.error || "http " + r.status);
          var pos = body.positions || {};
          var parts = Object.keys(pos)
            .sort()
            .map(function (ch) {
              return "ch" + ch + "=" + pos[ch] + "°";
            });
          setStatus("Calibration position: " + (parts.join(", ") || "applied"), "ok");
        });
      })
      .catch(function (err) {
        setStatus("Calibration failed: " + (err && err.message ? err.message : err), "err");
      })
      .finally(function () {
        state.busy = false;
        var b = document.getElementById(MARKER);
        var button = b && b.querySelector(".act-calibrate");
        if (button) button.disabled = false;
      });
  }

  function release() {
    if (state.busy) return;
    state.busy = true;
    var box = document.getElementById(MARKER);
    var btn = box && box.querySelector(".act-release");
    if (btn) btn.disabled = true;
    setStatus("Releasing servos…", "");
    fetch("/anx/servos/release", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
      cache: "no-store",
    })
      .then(function (r) {
        return r.json().then(function (body) {
          if (!r.ok || body.ok === false) throw new Error(body.error || "http " + r.status);
          setStatus("Servos released (limp)", "ok");
        });
      })
      .catch(function (err) {
        setStatus("Release failed: " + (err && err.message ? err.message : err), "err");
      })
      .finally(function () {
        state.busy = false;
        var b = document.getElementById(MARKER);
        var button = b && b.querySelector(".act-release");
        if (button) button.disabled = false;
      });
  }

  function ensurePanel(anchor) {
    css();
    var box = document.getElementById(MARKER);
    if (box && box.isConnected) {
      if (anchor && box.parentElement === anchor.parentElement && anchor.nextSibling !== box) {
        anchor.parentElement.insertBefore(box, anchor.nextSibling);
      }
      return box;
    }
    if (box && !box.isConnected) box.remove();
    box = document.createElement("details");
    box.id = MARKER;
    box.innerHTML =
      '<summary><span>Actions</span><span class="chev">▸</span></summary>' +
      '<div class="body">' +
      '<button type="button" class="act act-calibrate">Calibration position' +
      "<small>Move all servos to 90° for horn alignment (before assembly)</small></button>" +
      '<button type="button" class="act act-release">Release servos' +
      "<small>Drop torque so the arm goes limp</small></button>" +
      '<div class="status"></div>' +
      "</div>";
    var btn = box.querySelector(".act-calibrate");
    if (btn) btn.addEventListener("click", calibrate);
    var rel = box.querySelector(".act-release");
    if (rel) rel.addEventListener("click", release);
    if (anchor && anchor.parentElement) {
      anchor.parentElement.insertBefore(box, anchor.nextSibling);
    } else if (anchor) {
      anchor.appendChild(box);
    }
    return box;
  }

  function attach() {
    var sheet = findArmSheet();
    if (!sheet) return false;
    var anchor = mountPoint(sheet);
    return !!ensurePanel(anchor);
  }

  function boot() {
    if (attach()) {
      var obs = new MutationObserver(function () {
        var el = document.getElementById(MARKER);
        if (!el || !el.isConnected) attach();
      });
      obs.observe(document.documentElement, { childList: true, subtree: true });
      return;
    }
    var tries = 0;
    var obsWait = new MutationObserver(function () {
      if (attach() || ++tries > 80) {
        obsWait.disconnect();
        if (document.getElementById(MARKER)) {
          var obs = new MutationObserver(function () {
            var el = document.getElementById(MARKER);
            if (!el || !el.isConnected) attach();
          });
          obs.observe(document.documentElement, { childList: true, subtree: true });
        }
      }
    });
    obsWait.observe(document.documentElement, { childList: true, subtree: true });
    setTimeout(function () {
      obsWait.disconnect();
      attach();
    }, 20000);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})();
