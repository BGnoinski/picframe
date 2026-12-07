/*
 * On-screen keyboard shared by the built-in overlay plugins (Wi-Fi password,
 * web password in Settings).
 *
 * Plugins load it with a classic script tag, `<script src="../_shared/keyboard.js">`.
 * The overlay opens plugins from `file://`, where a classic script from a
 * sibling directory loads fine (only module scripts are blocked there). This
 * directory has no plugin.json, so the plugin loader does not list it as a
 * plugin; the bootstrapper still copies it next to the plugins.
 *
 * Usage:
 *   var keyboard = PicframeKeyboard.create(containerEl, {
 *     maxLength: 63,
 *     onChange: function (value) { ... }
 *   });
 *   keyboard.value();        // current text
 *   keyboard.setValue("x");  // replace the text (e.g. when switching fields)
 *   keyboard.clear();        // empty the text and reset Shift / symbols
 *
 * The keys are plain <button>s, so they pick up the plugin's own button style.
 * Sizes are in the plugin's design pixels; keys stay at least 76px tall.
 */
(function (global) {
  "use strict";

  var LETTERS = ["1234567890", "qwertyuiop", "asdfghjkl", "zxcvbnm"];
  var SYMBOLS = ["1234567890", "!@#$%^&*()", "-_=+[]{};:", "'\",.<>/?\\|`~"];
  var STYLE_ID = "pf-kb-style";
  var STYLE = [
    ".pf-kb { margin-top: 20px; display: flex; flex-direction: column; gap: 10px; }",
    ".pf-kb__row { display: flex; gap: 8px; justify-content: center; }",
    ".pf-kb__row button { flex: 1; min-width: 0; padding: 0; min-height: 76px; font-size: 32px; }",
    ".pf-kb__row button.pf-kb__wide { flex: 1.6; font-size: 24px; }",
    ".pf-kb__row button.pf-kb__space { flex: 4; font-size: 24px; }",
    ".pf-kb__row button.pf-kb__on { background: var(--key-active, rgba(56,189,248,0.45)); }",
  ].join("\n");

  function injectStyle(doc) {
    if (doc.getElementById(STYLE_ID)) return;
    var style = doc.createElement("style");
    style.id = STYLE_ID;
    style.textContent = STYLE;
    doc.head.appendChild(style);
  }

  function create(container, options) {
    var opts = options || {};
    var maxLength = opts.maxLength > 0 ? opts.maxLength : 63;
    var onChange =
      typeof opts.onChange === "function" ? opts.onChange : function () {};
    var doc = container.ownerDocument;
    var value = "";
    var shift = false;
    var symbols = false;

    function key(label, onPress, extraClass) {
      var btn = doc.createElement("button");
      btn.type = "button";
      btn.textContent = label;
      if (extraClass) btn.className = extraClass;
      btn.addEventListener("click", onPress);
      return btn;
    }

    function type(ch) {
      if (value.length >= maxLength) return;
      value += ch;
      // Shift applies to one letter, like a phone keyboard.
      if (shift && !symbols) {
        shift = false;
        render();
      }
      onChange(value);
    }

    function render() {
      container.innerHTML = "";
      var rows = symbols ? SYMBOLS : LETTERS;
      rows.forEach(function (chars, index) {
        var row = doc.createElement("div");
        row.className = "pf-kb__row";
        var last = index === rows.length - 1;
        if (last) {
          row.appendChild(
            key(
              symbols ? "abc" : "Shift",
              function () {
                if (symbols) {
                  symbols = false;
                } else {
                  shift = !shift;
                }
                render();
              },
              "pf-kb__wide" + (shift && !symbols ? " pf-kb__on" : ""),
            ),
          );
        }
        chars.split("").forEach(function (ch) {
          var out = shift && !symbols ? ch.toUpperCase() : ch;
          row.appendChild(
            key(out, function () {
              type(out);
            }),
          );
        });
        if (last) {
          row.appendChild(
            key(
              "Del",
              function () {
                value = value.slice(0, -1);
                onChange(value);
              },
              "pf-kb__wide",
            ),
          );
        }
        container.appendChild(row);
      });
      var bottom = doc.createElement("div");
      bottom.className = "pf-kb__row";
      bottom.appendChild(
        key(
          symbols ? "abc" : "#+=",
          function () {
            symbols = !symbols;
            shift = false;
            render();
          },
          "pf-kb__wide",
        ),
      );
      bottom.appendChild(
        key(
          "Space",
          function () {
            type(" ");
          },
          "pf-kb__space",
        ),
      );
      container.appendChild(bottom);
    }

    injectStyle(doc);
    container.classList.add("pf-kb");
    render();

    return {
      value: function () {
        return value;
      },
      setValue: function (next) {
        value = String(next || "").slice(0, maxLength);
        shift = false;
        symbols = false;
        render();
      },
      clear: function () {
        value = "";
        shift = false;
        symbols = false;
        render();
        onChange(value);
      },
    };
  }

  global.PicframeKeyboard = { create: create };
})(window);
