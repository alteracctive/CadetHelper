(() => {
  function renderUsageChart(canvas) {
    if (!canvas || typeof Chart === "undefined") return;
    let data;
    try {
      data = JSON.parse(canvas.getAttribute("data-usage") || "{}");
    } catch (e) {
      return;
    }
    const ctx = canvas.getContext("2d");
    new Chart(ctx, {
      type: "line",
      data: {
        labels: data.labels || [],
        datasets: [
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
        interaction: { mode: "index", intersect: false },
        scales: {
          y: { beginAtZero: true, ticks: { precision: 0 } },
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
    document.querySelectorAll("#usage-chart").forEach(renderUsageChart);
    document.querySelectorAll(".log-pane").forEach(attachLogStream);
  });
})();
