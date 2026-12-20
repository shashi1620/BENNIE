const API_BASE = "http://127.0.0.1:8000";
const SENSITIVE_PARAMS = new Set([
  "token", "access_token", "id_token", "refresh_token", "auth", "code",
  "session", "session_id", "sid", "jsessionid", "api_key", "apikey",
  "password", "passwd", "secret", "sig", "signature", "cookie",
]);

function sanitizeTabUrl(rawUrl) {
  let parsed;
  try {
    parsed = new URL(rawUrl);
  } catch {
    return { ok: false, error: "Invalid tab URL." };
  }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
    return { ok: false, error: `Unsupported protocol '${parsed.protocol}'. Only http/https tabs can be handed over.` };
  }
  parsed.username = "";
  parsed.password = "";
  parsed.hash = "";
  const cleanParams = new URLSearchParams();
  for (const [k, v] of parsed.searchParams.entries()) {
    if (!SENSITIVE_PARAMS.has(k.toLowerCase())) {
      cleanParams.append(k, v);
    }
  }
  parsed.search = cleanParams.toString();
  return { ok: true, url: parsed.toString() };
}

document.addEventListener("DOMContentLoaded", async () => {
  const urlEl = document.getElementById("tabUrl");
  const goalEl = document.getElementById("goalInput");
  const approveEl = document.getElementById("approveCheck");
  const btn = document.getElementById("sendBtn");
  const statusEl = document.getElementById("statusMsg");

  let activeTab = null;
  if (typeof chrome !== "undefined" && chrome.tabs) {
    try {
      const tabs = await chrome.tabs.query({ active: true, currentWindow: true });
      activeTab = tabs[0] || null;
    } catch (err) {
      statusEl.textContent = `Tab query failed: ${err.message}`;
    }
  }

  const sanitized = activeTab && activeTab.url ? sanitizeTabUrl(activeTab.url) : { ok: false };
  urlEl.textContent = sanitized.ok
    ? `${activeTab.title || ""}\n${sanitized.url}`
    : (activeTab && activeTab.url ? `Blocked URL: ${activeTab.url}` : "Open an HTTP/HTTPS tab.");

  btn.addEventListener("click", async () => {
    if (!activeTab || !activeTab.url) {
      statusEl.textContent = "No active tab URL detected.";
      return;
    }
    const check = sanitizeTabUrl(activeTab.url);
    if (!check.ok) {
      statusEl.textContent = `Rejected: ${check.error}`;
      return;
    }
    const approved = Boolean(approveEl && approveEl.checked);
    const instruction = (goalEl.value || `Inspect and summarize ${check.url}`).trim();
    statusEl.textContent = "Checking local Bennie bridge...";
    try {
      const resp = await fetch(`${API_BASE}/api/extension/handover`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          url: check.url,
          title: activeTab.title || "",
          instruction,
          auto_start: approved,
          user_approved: approved,
        }),
      });
      const data = await resp.json();
      if (!resp.ok) {
        statusEl.textContent = `Rejected: ${data.detail || resp.status}`;
        return;
      }
      statusEl.textContent = approved
        ? `Started task ${data.task_id} (${data.status}).`
        : `Staged task ${data.task_id} (${data.status}) awaiting approval.`;
    } catch (err) {
      statusEl.textContent = `Local Bennie unreachable: ${err.message}`;
    }
  });
});

