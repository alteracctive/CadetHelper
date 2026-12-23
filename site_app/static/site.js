(() => {
  const root = document.documentElement;
  const toggleBtn = document.getElementById("theme-toggle");
  const toggleLabel = toggleBtn ? toggleBtn.querySelector(".theme-toggle-label") : null;

  function syncThemeButton() {
    const isDark = root.dataset.theme === "dark";
    if (toggleBtn) {
      toggleBtn.setAttribute("aria-pressed", isDark ? "true" : "false");
    }
    if (toggleLabel) {
      toggleLabel.textContent = isDark ? "Light" : "Dark";
    }
  }

  syncThemeButton();

  if (toggleBtn) {
    toggleBtn.addEventListener("click", () => {
      const next = root.dataset.theme === "dark" ? "light" : "dark";
      root.dataset.theme = next;
      try {
        localStorage.setItem("cadethelper-theme", next);
      } catch {
        // Ignore storage errors in restricted browsing modes.
      }
      syncThemeButton();
    });
  }

  const shortEl = document.getElementById("short-invite-url");
  const inlineShortlinks = document.querySelectorAll(".inline-shortlink");
  if (shortEl) {
    shortEl.textContent = `${window.location.origin}/invite`;
  }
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
        copyStatus.textContent = copied ? "Copied to clipboard" : "Copy failed";
        window.setTimeout(() => {
          copyStatus.textContent = "";
        }, 2200);
      }
    });
  }

  const tocLinks = Array.from(document.querySelectorAll(".docs-toc a[href^='#']"));
  if (tocLinks.length > 0) {
    const sections = tocLinks
      .map((link) => {
        const id = link.getAttribute("href").slice(1);
        return document.getElementById(id);
      })
      .filter(Boolean);

    if (sections.length > 0) {
      const setCurrent = (id) => {
        tocLinks.forEach((link) => {
          link.classList.toggle("is-current", link.getAttribute("href") === `#${id}`);
        });
      };

      let suppressScrollUntil = 0;

      const updateActiveFromScroll = () => {
        if (Date.now() < suppressScrollUntil) {
          return;
        }
        const doc = document.documentElement;
        const canScroll = doc.scrollHeight > window.innerHeight + 2;
        const atBottom =
          canScroll &&
          window.scrollY > 0 &&
          window.innerHeight + window.scrollY >= doc.scrollHeight - 4;
        if (atBottom) {
          setCurrent(sections[sections.length - 1].id);
          return;
        }

        const activationTop = 110;
        let currentId = sections[0].id;
        for (const sec of sections) {
          if (sec.getBoundingClientRect().top <= activationTop) {
            currentId = sec.id;
          } else {
            break;
          }
        }
        setCurrent(currentId);
      };

      tocLinks.forEach((link) => {
        link.addEventListener("click", () => {
          const id = link.getAttribute("href").slice(1);
          if (id) {
            suppressScrollUntil = Date.now() + 700;
            setCurrent(id);
          }
        });
      });

      let rafPending = false;
      const scheduleUpdate = () => {
        if (rafPending) {
          return;
        }
        rafPending = true;
        window.requestAnimationFrame(() => {
          rafPending = false;
          updateActiveFromScroll();
        });
      };

      window.addEventListener("scroll", scheduleUpdate, { passive: true });
      window.addEventListener("resize", scheduleUpdate, { passive: true });

      const initialHash = window.location.hash ? window.location.hash.slice(1) : "";
      if (initialHash && sections.some((sec) => sec.id === initialHash)) {
        setCurrent(initialHash);
      } else {
        updateActiveFromScroll();
      }
    }
  }
})();
