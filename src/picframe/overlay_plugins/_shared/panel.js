/*
 * Helpers shared by the built-in overlay panels (Wi-Fi, Settings, address).
 *
 * Loaded like keyboard.js, with a classic script tag:
 * `<script src="../_shared/panel.js"></script>`.
 *
 * Usage:
 *   PicframePanel.drawQr(canvas, rows, 200);   // true when a code was drawn
 *   PicframePanel.closePanel();                 // ask the shell to close this panel
 *   var request = PicframePanel.createRequester({
 *     type: "picframe:settings", dataKey: "settings", idPrefix: "settings",
 *     timeoutMs: 20000
 *   });
 *   request("status", null, function (result) { ... });
 *   var idle = PicframePanel.createIdleClose(closingEl, { isBusy: function () { return busy; } });
 *   idle.arm();
 *   PicframePanel.renderUploadAddresses(container, hosts, port, "pf-set__address");
 */
(function (global) {
  "use strict";

  // White border phone cameras need around a QR code, in modules.
  var QR_QUIET_ZONE = 4;
  // The panel closes itself after this long without a touch or key press, so
  // a panel left open does not cover the photos.
  var IDLE_CLOSE_MS = 60000;
  // A countdown shows for this last stretch so the close is not a surprise.
  var CLOSE_WARNING_MS = 10000;

  // Draws the QR rows sent by the frame ("1" dark, "0" light) on a canvas no
  // larger than maxSize pixels. Returns false when there is nothing to draw.
  function drawQr(canvas, rows, maxSize) {
    if (!rows || !rows.length) return false;
    var total = rows.length + QR_QUIET_ZONE * 2;
    var module = Math.max(1, Math.floor(maxSize / total));
    var size = module * total;
    canvas.width = size;
    canvas.height = size;
    var context = canvas.getContext ? canvas.getContext("2d") : null;
    if (!context) return true;
    context.fillStyle = "#ffffff";
    context.fillRect(0, 0, size, size);
    context.fillStyle = "#000000";
    rows.forEach(function (row, y) {
      for (var x = 0; x < row.length; x++) {
        if (row.charAt(x) === "1") {
          context.fillRect((x + QR_QUIET_ZONE) * module, (y + QR_QUIET_ZONE) * module, module, module);
        }
      }
    });
    return true;
  }

  // Asks the overlay shell to close this panel (it only honors the request
  // from the built-in interactive plugins).
  function closePanel() {
    global.parent.postMessage({ type: "picframe:close" }, "*");
  }

  // Sends requests to the frame through the overlay shell as
  // { type: options.type, request_id, request, ... } and routes each answer,
  // which arrives as { type: "picframe:data", key: options.dataKey }, to its
  // callback. A request with no answer in time gets an error result.
  function createRequester(options) {
    // The shell replays the last cached answer into a freshly loaded panel,
    // so ids carry a per-load prefix that a stale answer cannot match.
    var idPrefix = options.idPrefix + "-" + Date.now().toString(36) + "-";
    var pending = {};
    var nextId = 1;

    global.addEventListener("message", function (event) {
      var data = event.data || {};
      if (data.type !== "picframe:data" || data.key !== options.dataKey || !data.value) return;
      var handler = pending[data.value.request_id];
      if (handler) {
        delete pending[data.value.request_id];
        handler(data.value);
      }
    });

    return function request(name, extra, callback) {
      var id = idPrefix + (nextId++);
      var timer = setTimeout(function () {
        delete pending[id];
        callback({ ok: false, error: "The frame did not answer. Try again." });
      }, options.timeoutMs);
      pending[id] = function (result) { clearTimeout(timer); callback(result); };
      var message = { type: options.type, request_id: id, request: name };
      Object.keys(extra || {}).forEach(function (k) { message[k] = extra[k]; });
      global.parent.postMessage(message, "*");
    };
  }

  // Closes the panel after a minute without a touch or key press, showing a
  // countdown in closingEl for the last ten seconds. Any touch, click or key
  // press inside the panel restarts it. It never closes while isBusy() says
  // a request is running.
  function createIdleClose(closingEl, options) {
    var isBusy = (options && options.isBusy) || function () { return false; };
    var idleTimer = null;
    var countdownTimer = null;
    var closeAt = 0;

    function stopCountdown() {
      clearInterval(countdownTimer);
      countdownTimer = null;
      closingEl.hidden = true;
    }

    function showCountdown() {
      var left = closeAt - Date.now();
      if (left <= 0) {
        stopCountdown();
        closePanel();
        return;
      }
      closingEl.innerHTML = "";
      closingEl.appendChild(document.createTextNode("Closing in " + Math.ceil(left / 1000) + "s"));
      closingEl.appendChild(document.createElement("br"));
      closingEl.appendChild(document.createTextNode("Tap to keep open"));
      closingEl.hidden = false;
    }

    function arm() {
      clearTimeout(idleTimer);
      stopCountdown();
      closeAt = Date.now() + IDLE_CLOSE_MS;
      idleTimer = setTimeout(function () {
        if (isBusy()) {
          arm();
          return;
        }
        showCountdown();
        countdownTimer = setInterval(showCountdown, 250);
      }, IDLE_CLOSE_MS - CLOSE_WARNING_MS);
    }

    document.addEventListener("pointerdown", arm, true);
    document.addEventListener("keydown", arm, true);
    return { arm: arm };
  }

  function uploadUrl(host, port) {
    return "http://" + host + (port && port !== 80 ? ":" + port : "") + "/upload";
  }

  // One "Upload photos at <url>" line for the first host, "or <url>" for the
  // rest (the .local name, then the IP address).
  function renderUploadAddresses(container, hosts, port, addressClass) {
    hosts.forEach(function (host, index) {
      var line = document.createElement("div");
      line.appendChild(document.createTextNode(index === 0 ? "Upload photos at " : "or "));
      var url = document.createElement("span");
      url.className = addressClass;
      url.textContent = uploadUrl(host, port);
      line.appendChild(url);
      container.appendChild(line);
    });
  }

  global.PicframePanel = {
    drawQr: drawQr,
    closePanel: closePanel,
    createRequester: createRequester,
    createIdleClose: createIdleClose,
    renderUploadAddresses: renderUploadAddresses
  };
})(window);
