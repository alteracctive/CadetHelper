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

  document.addEventListener("DOMContentLoaded", () => {
    document.querySelectorAll(".usage-chart").forEach(renderUsageChart);
    document.querySelectorAll(".log-pane").forEach(attachLogStream);
  });
})();
