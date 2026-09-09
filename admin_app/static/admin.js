(() => {
  function renderUsageChart(canvas) {
    if (!canvas || typeof Chart === "undefined") return;
    let data;
    try {
      data = JSON.parse(canvas.getAttribute("data-usage") || "{}");
    } catch (e) {
      return;
    }
    const compact = canvas.getAttribute("data-compact") === "1";
    const ctx = canvas.getContext("2d");
    new Chart(ctx, {
      type: "line",
      data: {
        labels: data.labels || [],
        datasets: compact
          ? [
              {
                label: "All",
                data: data.all || [],
                borderColor: "#500000",
                backgroundColor: "rgba(80,0,0,0.12)",
                tension: 0.25,
                fill: true,
                pointRadius: 0,
                borderWidth: 1.5,
              },
            ]
          : [
              {
                label: "All",
                data: data.all || [],
                borderColor: "#500000",
                backgroundColor: "rgba(80,0,0,0.08)",
                tension: 0.25,
                fill: false,
              },
              {
                label: "Automated",
                data: data.automated || [],
                borderColor: "#1f6b3a",
                tension: 0.25,
                fill: false,
              },
              {
                label: "User-requested",
                data: data.user || [],
                borderColor: "#8b5a2b",
                tension: 0.25,
                fill: false,
              },
            ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { display: !compact, labels: { boxWidth: 12, font: { size: 11 } } },
          tooltip: { enabled: true },
        },
        scales: {
          x: {
            display: !compact,
            ticks: { maxRotation: 0, autoSkip: true, maxTicksLimit: compact ? 6 : 12, font: { size: 10 } },
          },
          y: {
            beginAtZero: true,
            display: !compact,
            ticks: { precision: 0, font: { size: 10 } },
          },
        },
      },
    });
  }

  function attachLogStream(el) {
    if (!el || typeof EventSource === "undefined") return;
    const source = el.getAttribute("data-source") || "bot";
    const es = new EventSource(`/api/logs/stream?source=${encodeURIComponent(source)}`);
    es.onmessage = (ev) => {
      try {
        const payload = JSON.parse(ev.data);
        if (payload.text != null) {
          el.textContent = payload.text;
        } else if (payload.append) {
          el.textContent += payload.append;
        }
        el.scrollTop = el.scrollHeight;
      } catch (e) {
        /* ignore */
      }
    };
    es.onerror = () => {
      /* browser will retry */
    };
  }

  function formatPollRemaining(totalSeconds) {
    const seconds = Math.max(0, Math.floor(totalSeconds));
    if (seconds <= 0) return "due now";
    const hours = Math.floor(seconds / 3600);
    const minutes = Math.floor((seconds % 3600) / 60);
    const secs = seconds % 60;
    if (hours > 0) {
      return `${hours}:${String(minutes).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
    }
    return `${minutes}:${String(secs).padStart(2, "0")}`;
  }

  function attachPollCountdowns() {
    const els = document.querySelectorAll(".js-poll-countdown");
    if (!els.length) return;
    let reloadAt = null;
    els.forEach((el) => {
      const due = Number(el.getAttribute("data-due-ms"));
      if (Number.isFinite(due) && due > Date.now() + 500) {
        const candidate = due + 20000;
        if (reloadAt == null || candidate < reloadAt) reloadAt = candidate;
      }
    });
    function tick() {
      const now = Date.now();
      els.forEach((el) => {
        const due = Number(el.getAttribute("data-due-ms"));
        if (!Number.isFinite(due)) return;
        const sec = Math.max(0, Math.floor((due - now) / 1000));
        el.textContent = formatPollRemaining(sec);
        el.classList.toggle("is-due", sec <= 0);
      });
      if (reloadAt != null && now >= reloadAt) {
        reloadAt = null;
        window.location.reload();
      }
    }
    tick();
    setInterval(tick, 1000);
  }

  function formatRangeMiles(value) {
    const n = Number(value);
    if (!Number.isFinite(n)) return String(value);
    return `${parseFloat(n.toFixed(2))} mi`;
  }

  function formatLookahead(minutes) {
    const m = Number(minutes);
    if (!Number.isFinite(m)) return String(minutes);
    const hours = Math.floor(m / 60);
    const rem = m % 60;
    const parts = [];
    if (hours) parts.push(hours === 1 ? "1 Hour" : `${hours} Hours`);
    if (rem || !parts.length) parts.push(`${rem} Minutes`);
    return parts.join(" ");
  }

  function formatDbz(value) {
    const n = Number(value);
    if (!Number.isFinite(n)) return String(value);
    return `${n} dBZ`;
  }

  function attachRangeSliders() {
    document.querySelectorAll(".js-range-slider").forEach((input) => {
      const label = input.parentElement && input.parentElement.querySelector(".slider-value");
      if (!label) return;
      const kind = input.getAttribute("data-format");
      function update() {
        if (kind === "lookahead") label.textContent = formatLookahead(input.value);
        else if (kind === "miles") label.textContent = formatRangeMiles(input.value);
        else if (kind === "dbz") label.textContent = formatDbz(input.value);
        else label.textContent = input.value;
      }
      input.addEventListener("input", update);
      update();
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll(".usage-chart").forEach(renderUsageChart);
    document.querySelectorAll(".log-pane").forEach(attachLogStream);
    attachPollCountdowns();
    attachRangeSliders();
  });
})();
