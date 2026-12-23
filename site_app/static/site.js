(() => {
  const shortEl = document.getElementById("short-invite-url");
  const fullLinks = document.querySelectorAll(".js-full-invite-link");
  const inlineShortlinks = document.querySelectorAll(".inline-shortlink");
  const inviteFullUrl = `${window.location.origin}/invite`;

  if (shortEl) {
    shortEl.textContent = inviteFullUrl;
  }
  fullLinks.forEach((el) => {
    el.textContent = inviteFullUrl;
  });
  inlineShortlinks.forEach((el) => {
    el.textContent = `${window.location.host}/invite`;
  });

  const copyBtn = document.getElementById("copy-invite-btn");
  const copyStatus = document.getElementById("copy-invite-status");
  if (copyBtn) {
    copyBtn.addEventListener("click", async () => {
      const target = `${window.location.origin}${copyBtn.dataset.path || "/invite"}`;
      let copied = false;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        try {
          await navigator.clipboard.writeText(target);
          copied = true;
        } catch {
          copied = false;
        }
      }
      if (!copied) {
        const temp = document.createElement("textarea");
        temp.value = target;
        temp.setAttribute("readonly", "");
        temp.style.position = "absolute";
        temp.style.left = "-9999px";
        document.body.appendChild(temp);
        temp.select();
        copied = document.execCommand("copy");
        document.body.removeChild(temp);
      }
      if (copyStatus) {
        copyStatus.textContent = copied ? "Copied!" : "Copy failed";
        window.setTimeout(() => {
          copyStatus.textContent = "";
        }, 2200);
      }
    });
  }

  const tabs = Array.from(document.querySelectorAll(".cmd-tab"));
  const panels = Array.from(document.querySelectorAll(".cmd-panel"));

  function activateTab(tabName) {
    tabs.forEach((tab) => {
      const active = tab.dataset.tab === tabName;
      tab.classList.toggle("is-active", active);
      tab.setAttribute("aria-selected", active ? "true" : "false");
    });
    panels.forEach((panel) => {
      const active = panel.dataset.panel === tabName;
      panel.classList.toggle("is-active", active);
      panel.hidden = !active;
    });
  }

  tabs.forEach((tab) => {
    tab.addEventListener("click", () => {
      if (tab.dataset.tab) {
        activateTab(tab.dataset.tab);
      }
    });
  });
})();
