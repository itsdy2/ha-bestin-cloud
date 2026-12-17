const summaryPaths = new Set(["/light", "/climate", "/fan", "/dashboard-our-home", "/dashboard-our-home/home"]);
let ventilationDialog = false;
let pending;

function refresh(retries = 20) {
  clearTimeout(pending);
  const path = location.pathname.replace(/\/$/, "");
  if (document.hidden || (!summaryPaths.has(path) && !ventilationDialog)) return;

  const hass = document.querySelector("home-assistant")?.hass;
  if (!hass?.connected || !hass.services?.bestin?.refresh_dashboard_status) {
    if (retries > 0) pending = setTimeout(() => refresh(retries - 1), 500);
    return;
  }

  hass.callService("bestin", "refresh_dashboard_status").catch((error) => {
    console.debug("BESTIN dashboard refresh failed", error);
  });
}

function onNavigation() {
  ventilationDialog = false;
  refresh();
}

window.addEventListener("location-changed", onNavigation);
window.addEventListener("popstate", onNavigation);
window.addEventListener("hass-more-info", (event) => {
  ventilationDialog = event.detail?.entityId?.startsWith("fan.") ?? false;
  if (ventilationDialog) refresh();
}, { capture: true });
window.addEventListener("dialog-closed", (event) => {
  if (event.detail?.dialog === "ha-more-info-dialog") ventilationDialog = false;
});
document.addEventListener("visibilitychange", () => refresh());
refresh();
