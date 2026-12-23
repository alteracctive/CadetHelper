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
  if (tocLinks.length > 0 && "IntersectionObserver" in window) {
    const sections = tocLinks
      .map((link) => {
        const id = link.getAttribute("href").slice(1);
        return document.getElementById(id);
      })
      .filter(Boolean);

      const setCurrent = (id) => {
        tocLinks.forEach((link) => {
          link.classList.toggle("is-current", link.getAttribute("href") === `#${id}`);
        });
      };

      if (sections[0]) {
        setCurrent(sections[0].id);
      }

      const observer = new IntersectionObserver(
        (entries) => {
          const visible = entries
            .filter((entry) => entry.isIntersecting)
            .sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top);
          if (visible[0]) {
            setCurrent(visible[0].target.id);
          }
        },
        { rootMargin: "-80px 0px -65% 0px", threshold: 0.05 }
      );

      sections.forEach((sec) => observer.observe(sec));
    }
  }) ();
