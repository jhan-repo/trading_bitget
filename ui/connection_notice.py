"""
엔진을 중지하면 Streamlit 기본 영문 연결 오류가 브라우저에 남는다.
이미 떠 있는 화면에 한글 안내를 덮어쓴다.
"""
from __future__ import annotations

import streamlit as st

_NOTICE_JS = """
<div id="bitget-disconnect-boot" style="display:none"></div>
<script>
(function () {
  var boot = document.getElementById("bitget-disconnect-boot");
  if (boot) {
    var box = boot.closest("[data-testid='stElementContainer']") || boot.parentElement;
    if (box) box.style.display = "none";
  }
  if (window.__bitgetDisconnectNotice) return;
  window.__bitgetDisconnectNotice = true;

  var NOTICE = "해당 서비스가 중지되었거나 연결이 끊겼습니다.";
  var TITLE = "연결이 끊겼습니다";

  function replaceText(root, match, next) {
    var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    var node;
    while ((node = walker.nextNode())) {
      var value = node.nodeValue || "";
      if (value.indexOf(match) !== -1) node.nodeValue = next;
    }
  }

  function localizeDialog(dialog) {
    var text = dialog.innerText || "";
    var lost = text.indexOf("Is Streamlit still running") !== -1
      || text.indexOf("accidentally stopped Streamlit") !== -1
      || text.indexOf("Streamlit server is not responding") !== -1
      || text.indexOf("Cannot connect to Streamlit") !== -1
      || text.indexOf("Connection failed") !== -1
      || text.indexOf("Connection error") !== -1;
    if (!lost) return;
    replaceText(dialog, "Connection error", TITLE);
    replaceText(dialog, "Is Streamlit still running", NOTICE);
    replaceText(dialog, "accidentally stopped Streamlit", NOTICE);
    replaceText(dialog, "Streamlit server is not responding", NOTICE);
    replaceText(dialog, "Cannot connect to Streamlit", NOTICE);
    replaceText(dialog, "Connection failed", NOTICE);
    dialog.querySelectorAll("pre, code, [data-testid='stCodeBlock']").forEach(function (el) {
      if ((el.innerText || "").indexOf("streamlit run") !== -1) el.style.display = "none";
    });
  }

  function localizeStatus(widget) {
    var text = widget.innerText || "";
    if (text.indexOf("Error") === -1 && text.indexOf("Unable to connect") === -1) return;
    replaceText(widget, "Unable to connect to Streamlit server", NOTICE);
    replaceText(widget, "Error", NOTICE);
    widget.title = NOTICE;
  }

  function sweep() {
    document.querySelectorAll("[data-testid='stDialog']").forEach(localizeDialog);
    document.querySelectorAll("[data-testid='stStatusWidget']").forEach(localizeStatus);
  }

  var observer = new MutationObserver(sweep);
  observer.observe(document.body, { childList: true, subtree: true, characterData: true });
  sweep();
})();
</script>
"""


def install_disconnect_notice() -> None:
    """페이지가 살아있는 동안 연결 끊김 안내를 한글로 유지한다."""
    st.html(_NOTICE_JS, unsafe_allow_javascript=True, width="content")
