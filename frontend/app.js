// Bennie Frontend Desktop Application Logic

let activeTaskId = null;
let taskWebSocket = null;
let wsReconnectAttempts = 0;
let wsMaxReconnectAttempts = 10;
let wsReconnectDelay = 1000;
let wsSequenceNumber = 0;
let wsPendingEvents = new Map(); // For event replay
let isSubmittingTask = false; // Request deduplication
let tasksHistoryCache = [];
let tasksHistoryParams = {
  search: '',
  filter: '',
  sort: 'created_desc',
  page: 1,
  pageSize: 25
};
let isLoadingTasks = false;
let voiceRecognitionActive = false;
let technicalDetailsVisible = false;

// Task isolation: track if final result has been rendered to prevent duplicates on replay
let finalResultRendered = false;

// WebSocket event deduplication: track processed event sequences per task
// Key format: "taskId:sequence" or "taskId:eventType:dataHash"
let wsProcessedEvents = new Set();
const MAX_PROCESSED_EVENTS = 5000; // Prevent memory leaks

// Auth session state
const AUTH_TOKEN_STORAGE_KEY = "bennie_auth_token";
let currentAuthUser = null;

function getAuthToken() {
  try {
    return localStorage.getItem(AUTH_TOKEN_STORAGE_KEY) || "";
  } catch (e) {
    return "";
  }
}

function setAuthToken(token) {
  try {
    if (token) {
      localStorage.setItem(AUTH_TOKEN_STORAGE_KEY, token);
    } else {
      localStorage.removeItem(AUTH_TOKEN_STORAGE_KEY);
    }
  } catch (e) {}
}

function applyAuthenticatedUser(user) {
  currentAuthUser = user || null;
  const overlay = document.getElementById("authGateOverlay");
  const nameEl = document.getElementById("authUserName");
  const subEl = document.getElementById("authUserSubtitle");
  const avatarBtn = document.getElementById("userAvatarBtn");

  if (!user) {
    if (overlay) overlay.style.display = "flex";
    return;
  }

  if (overlay) overlay.style.display = "none";
  const displayName = user.name || (user.is_guest ? "Guest" : "User");
  if (nameEl) nameEl.textContent = displayName;
  if (subEl) subEl.textContent = user.is_guest ? "Guest session" : (user.email || "Signed in");
  if (avatarBtn) avatarBtn.textContent = displayName.charAt(0).toUpperCase();
}

function showAuthGateError(msg) {
  const errEl = document.getElementById("authGateError");
  if (!errEl) return;
  if (!msg) {
    errEl.style.display = "none";
    errEl.textContent = "";
  } else {
    errEl.textContent = msg;
    errEl.style.display = "block";
  }
}

async function initAuthGate() {
  const tabSignup = document.getElementById("authTabSignup");
  const tabLogin = document.getElementById("authTabLogin");
  const signupForm = document.getElementById("authSignupForm");
  const loginForm = document.getElementById("authLoginForm");
  const guestBtn = document.getElementById("authGuestBtn");
  const logoutBtn = document.getElementById("logoutMenuItem");

  tabSignup?.addEventListener("click", () => {
    tabSignup.classList.add("active");
    tabLogin?.classList.remove("active");
    if (signupForm) signupForm.style.display = "block";
    if (loginForm) loginForm.style.display = "none";
    showAuthGateError("");
  });

  tabLogin?.addEventListener("click", () => {
    tabLogin.classList.add("active");
    tabSignup?.classList.remove("active");
    if (loginForm) loginForm.style.display = "block";
    if (signupForm) signupForm.style.display = "none";
    showAuthGateError("");
  });

  signupForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    showAuthGateError("");
    const name = document.getElementById("authSignupName")?.value.trim() || "";
    const email = document.getElementById("authSignupEmail")?.value.trim() || "";
    const organization = document.getElementById("authSignupOrg")?.value.trim() || "";
    const btn = document.getElementById("authSignupSubmitBtn");
    if (btn) btn.disabled = true;
    try {
      const res = await fetch("/api/auth/signup", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name, email, organization: organization || null }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "Sign up failed.");
      setAuthToken(data.token || "");
      applyAuthenticatedUser(data.user);
      if (typeof loadChatSessions === "function") loadChatSessions().catch(() => {});
    } catch (err) {
      showAuthGateError(err.message || "Sign up failed.");
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  loginForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    showAuthGateError("");
    const email = document.getElementById("authLoginEmail")?.value.trim() || "";
    const btn = document.getElementById("authLoginSubmitBtn");
    if (btn) btn.disabled = true;
    try {
      const res = await fetch("/api/auth/login", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ email }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "Log in failed.");
      setAuthToken(data.token || "");
      applyAuthenticatedUser(data.user);
      if (typeof setMode === "function" && data.user?.preferred_mode) {
        setMode(data.user.preferred_mode, { persist: false });
      }
      if (typeof loadChatSessions === "function") loadChatSessions().catch(() => {});
    } catch (err) {
      showAuthGateError(err.message || "Log in failed.");
    } finally {
      if (btn) btn.disabled = false;
    }
  });

  guestBtn?.addEventListener("click", async () => {
    showAuthGateError("");
    guestBtn.disabled = true;
    try {
      const res = await fetch("/api/auth/guest", {
        method: "POST",
        credentials: "same-origin",
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "Guest entry failed.");
      setAuthToken(data.token || "");
      applyAuthenticatedUser(data.user);
    } catch (err) {
      showAuthGateError(err.message || "Guest entry failed.");
    } finally {
      guestBtn.disabled = false;
    }
  });

  logoutBtn?.addEventListener("click", async () => {
    try {
      await fetch("/api/auth/logout", {
        method: "POST",
        credentials: "same-origin",
        headers: getAuthHeaders(),
      });
    } catch (e) {}
    setAuthToken("");
    currentChatSessionId = null;
    applyAuthenticatedUser(null);
    if (typeof resetWorkspace === "function") resetWorkspace();
    const dd = document.getElementById("userDropdown");
    if (dd) dd.style.display = "none";
  });

  // Validate existing session on startup
  try {
    const res = await fetch("/api/auth/me", {
      credentials: "same-origin",
      headers: getAuthHeaders(),
    });
    if (res.ok) {
      const data = await res.json();
      if (data?.authenticated && data?.user) {
        applyAuthenticatedUser(data.user);
        if (typeof setMode === "function" && data.user?.preferred_mode) {
          setMode(data.user.preferred_mode, { persist: false });
        }
        try { sessionStorage.removeItem("bennie_active_task_id"); } catch (_) {}
        return;
      }
    }
  } catch (e) {}
  setAuthToken("");
  applyAuthenticatedUser(null);
}

// Mode tracking: 'chat' or 'work'
let currentMode = 'work';

// Browser preview: track if we have a live screenshot to avoid showing placeholder during active task
let hasLiveScreenshot = false;

let taskPollTimer = null;

function stopTaskPolling() {
  if (taskPollTimer) {
    clearInterval(taskPollTimer);
    taskPollTimer = null;
  }
}

function startTaskPolling(taskId, opts = {}) {
  stopTaskPolling();
  if (!taskId) return;
  const ignoreWaitingUntil = opts.ignoreWaitingUntil || 0;
  const terminalOnly = ["COMPLETED", "PARTIALLY_COMPLETED", "FAILED", "BLOCKED", "CANCELLED"];
  const terminalOrWaiting = [
    ...terminalOnly,
    "AWAITING_APPROVAL", "AWAITING_CONFIRMATION", "AWAITING_CLARIFICATION", "CLARIFICATION_REQUIRED", "NEEDS_USER_INPUT"
  ];
  taskPollTimer = setInterval(async () => {
    if (!activeTaskId || activeTaskId !== taskId) {
      stopTaskPolling();
      return;
    }
    try {
      const res = await fetch(`/api/tasks/${taskId}`, {
        credentials: "same-origin",
        headers: getAuthHeaders(),
      });
      if (!res.ok) return;
      const t = await res.json();
      if (t.id !== activeTaskId) return;
      if (Date.now() < ignoreWaitingUntil && !terminalOnly.includes(t.status) && (t.status === "AWAITING_CLARIFICATION" || t.status === "CLARIFICATION_REQUIRED")) {
        return;
      }
      syncTaskStatus(t.status, { message: t.result_summary || undefined });
      if (t.steps && t.steps.length > 0) {
        t.steps.forEach((s) => appendTimelineStep(s));
        const lastWithShot = [...t.steps].reverse().find((s) => s.screenshot_path);
        if (lastWithShot && lastWithShot.screenshot_path) {
          updateBrowserPreview(lastWithShot.screenshot_path);
        }
      }
      if (t.status === "AWAITING_CONFIRMATION") {
        showApprovalBanner({
          action: "Proceed with requested action",
          reason: t.result_summary || "Explicit user approval is required before proceeding.",
        });
      } else if (t.status === "AWAITING_APPROVAL") {
        stopTaskPolling();
        if (t.structured_result) {
          renderStructuredResultCard(t.structured_result);
        }
      } else if (terminalOrWaiting.includes(t.status)) {
        stopTaskPolling();
        updateBrowserIndicator(t.status === "FAILED" ? "failed" : "closed");
        const urlDisp = document.getElementById("browserUrlDisplay");
        if (urlDisp && (urlDisp.innerText === "Preparing execution…" || urlDisp.innerText === "Initializing..." || urlDisp.innerText === "Starting...")) {
          urlDisp.innerText = t.status === "AWAITING_CLARIFICATION" ? "Awaiting clarification" : (t.status === "FAILED" ? "Task failed" : "Completed");
        }
        if (t.structured_result) {
          renderStructuredResultCard(t.structured_result);
        }
      }
    } catch (e) {}
  }, 1500);
}

// Task isolation: fully reset workspace for a new task
function resetWorkspace() {
  console.log("Resetting workspace for new task...");
  stopTaskPolling();
  const previousTaskId = activeTaskId;

  // Cancel any prior active task & reset browser tabs (without wiping cookies)
  if (previousTaskId) {
    fetch(`/api/tasks/${previousTaskId}/cancel`, {
      method: "POST",
      credentials: "same-origin",
      headers: getAuthHeaders(),
    }).catch(() => {});
  }
  if (currentAuthUser) {
    fetch(`/api/browser/reset${previousTaskId ? `?session_id=${encodeURIComponent(previousTaskId)}` : ""}`, {
      method: "POST",
      credentials: "same-origin",
      headers: getAuthHeaders(),
    }).catch(() => {});
  }

  // 1. Disconnect from previous WebSocket
  if (taskWebSocket) {
    taskWebSocket.close();
    taskWebSocket = null;
  }
  wsSequenceNumber = 0;
  wsPendingEvents.clear();
  wsReconnectAttempts = 0;

  // 2. Clear active task ID, close WS & takeover state
  activeTaskId = null;
  if (typeof taskWebSocket !== "undefined" && taskWebSocket) {
    try { taskWebSocket.close(); } catch (_) {}
    taskWebSocket = null;
  }
  try { sessionStorage.removeItem("bennie_active_task_id"); } catch (_) {}
  const takeOverBtn = document.getElementById("takeOverBtn");
  const resumeBennieBtn = document.getElementById("resumeBennieBtn");
  const handoverBanner = document.getElementById("handoverBanner");
  if (takeOverBtn) takeOverBtn.style.display = "inline-block";
  if (resumeBennieBtn) resumeBennieBtn.style.display = "none";
  if (handoverBanner) handoverBanner.style.display = "none";

  // 3. Reset final result tracking & hide structured Result Card
  finalResultRendered = false;
  const srcCard = document.getElementById("structuredResultCard");
  if (srcCard) srcCard.style.display = "none";

  // 4. Reset browser preview tracking
  hasLiveScreenshot = false;

  // 5. Clear task input
  const taskInput = document.getElementById("taskInput");
  if (taskInput) {
    taskInput.value = "";
  }

  // 6. Clear displayed result (evidence list)
  const evidenceList = document.getElementById("evidenceList");
  if (evidenceList) {
    evidenceList.innerHTML = "";
  }

  // 7. Clear progress/error/loading UI
  const subtasksList = document.getElementById("subtasksList");
  if (subtasksList) {
    subtasksList.innerHTML = "";
  }
  const stepsTimeline = document.getElementById("stepsTimeline");
  if (stepsTimeline) {
    stepsTimeline.innerHTML = "";
  }
  const verSec = document.getElementById("verificationChecksSection");
  const verList = document.getElementById("verificationChecksList");
  if (verList) verList.innerHTML = "";
  if (verSec) verSec.style.display = "none";
  ["srcDeliverableSection", "srcSourcesSection", "srcFilesSection", "srcWarningsSection"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.style.display = "none";
  });

  // 8. Reset compact status indicator
  updateCompactStatus({ status: "IDLE", progress: 0 });

  // 9. Reset browser indicator
  updateBrowserIndicator("closed");
  const urlDisp = document.getElementById("browserUrlDisplay");
  if (urlDisp) {
    urlDisp.innerText = "about:blank";
  }

  // 10. Reset browser preview to neutral empty state (never show Bennie logo as fake website)
  const liveScreenshotImg = document.getElementById("liveScreenshotImg");
  const previewEmpty = document.getElementById("browserPreviewEmpty");
  if (liveScreenshotImg) {
    liveScreenshotImg.removeAttribute("src");
    liveScreenshotImg.alt = "Browser preview idle — no active page";
    liveScreenshotImg.style.display = "none";
  }
  if (previewEmpty) previewEmpty.style.display = "flex";

  // 11. Reset workspace title and task ID display
  const wsTaskTitle = document.getElementById("wsTaskTitle");
  if (wsTaskTitle) {
    wsTaskTitle.innerText = "Task in progress";
  }
  const wsTaskId = document.getElementById("wsTaskId");
  if (wsTaskId) {
    wsTaskId.innerText = "task_id";
  }

  // 12. Reset status badge
  const wsStatusBadge = document.getElementById("wsStatusBadge");
  if (wsStatusBadge) {
    wsStatusBadge.innerText = "STARTING";
    wsStatusBadge.className = "status-badge";
  }

  // 13. Hide all banners (approval, clarification, verdict, recovery, reconciliation)
  hideAllBanners();

  // 14. Hide plan understanding box
  const planUnderstandingBox = document.getElementById("planUnderstandingBox");
  if (planUnderstandingBox) {
    planUnderstandingBox.style.display = "none";
  }

  // 15. Reset workspace controls (hide pause/resume/cancel)
  const pauseBtn = document.getElementById("pauseTaskBtn");
  const resumeBtn = document.getElementById("resumeTaskBtn");
  const cancelBtn = document.getElementById("cancelTaskBtn");
  if (pauseBtn) pauseBtn.style.display = "none";
  if (resumeBtn) resumeBtn.style.display = "none";
  if (cancelBtn) cancelBtn.style.display = "none";

  // 16. Clear approval banner stored data
  const approvalBanner = document.getElementById("approvalBanner");
  if (approvalBanner) {
    delete approvalBanner.dataset.action;
    delete approvalBanner.dataset.parameters;
  }

  // 17. Switch back to Home view
  document.querySelectorAll(".content-view").forEach((v) => v.classList.remove("active"));
  document.getElementById("view-home").classList.add("active");
  document.querySelectorAll(".nav-item").forEach((b) => {
    b.classList.toggle("active", b.getAttribute("data-tab") === "home");
  });

  // 18. Focus the task input for immediate new task entry
  setTimeout(() => {
    if (taskInput) {
      taskInput.focus();
      taskInput.select();
    }
  }, 50);
}

// Module name mapping for observability sanitization
const MODULE_NAME_MAP = {
  'nexus': 'Manager',
  'cortex': 'Planner',
  'striker': 'Executor',
  'oculus': 'Vision',
  'crosshair': 'Targeting',
  'aegis': 'Safety',
  'verdict': 'Verifier',
  'phoenix': 'Self-Heal',
  'recall': 'Memory',
  'celery_worker': 'Worker'
};

// Terminal statuses that indicate task completion
const TERMINAL_STATUSES = ["COMPLETED", "PARTIALLY_COMPLETED", "FAILED", "BLOCKED", "CANCELLED"];

// Status display mapping for user-friendly labels
const STATUS_DISPLAY_MAP = {
  "IDLE": "Idle",
  "UNDERSTANDING": "Understanding…",
  "PLANNING": "Planning…",
  "PLAN_READY": "Plan Ready",
  "AWAITING_APPROVAL": "Awaiting Approval",
  "AWAITING_CONFIRMATION": "Awaiting Confirmation",
  "AWAITING_CLARIFICATION": "Clarification Needed",
  "STARTING_BROWSER": "Starting Browser…",
  "OBSERVING": "Observing…",
  "GROUNDING": "Grounding…",
  "EXECUTING": "Executing…",
  "VERIFYING": "Verifying…",
  "RECOVERING": "Recovering…",
  "IN_PROGRESS": "In Progress",
  "RUNNING": "Running…",
  "CLARIFICATION_REQUIRED": "Clarification Needed",
  "PAUSED_BY_USER": "Paused",
  "COMPLETED": "Completed",
  "PARTIALLY_COMPLETED": "Partially Completed",
  "FAILED": "Failed",
  "BLOCKED": "Blocked",
  "CANCELLED": "Cancelled",
  "RECONCILIATION_REQUIRED": "Reconciliation Needed",
  "REPLANNING": "Replanning…",
  "NEEDS_USER_INPUT": "Needs User Input",
  "INCONCLUSIVE": "Inconclusive"
};

// Statuses that require user action
const INTERACTION_REQUIRED_STATUSES = ["AWAITING_APPROVAL", "AWAITING_CONFIRMATION", "AWAITING_CLARIFICATION", "CLARIFICATION_REQUIRED", "RECONCILIATION_REQUIRED", "PAUSED_BY_USER", "NEEDS_USER_INPUT"];

// Browser preview state - compact by default
let browserPreviewCompact = true;

document.addEventListener("DOMContentLoaded", () => {
  initAuthGate();
  initModeSwitch();
  initNavigation();
  initComposer();
  initShortcuts();
  initWorkspaceControls();
  initApprovalControls();
  initBrowserControllerControls();
  initNotificationsCenter();
  initSettingsRoutingView();
  initObservabilityView();
  checkSystemHealth();
  initProgressiveDisclosure();
  initKeyboardShortcuts();
  initMobileSidebar();
  initTechnicalDetailsToggle();
  initVoiceFeedback();
  initTasksHistoryToolbar();
  initCompactStatusIndicator();
  initUserMenu();
  syncTechnicalDetailsUI(); // Apply initial hidden state for technical details
});

// Navigation
function initNavigation() {
  const navButtons = document.querySelectorAll(".nav-item");
  navButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      const targetTab = btn.getAttribute("data-tab");
      switchTab(targetTab);
    });
  });
}

function switchTab(tabName) {
  // Update sidebar active state
  document.querySelectorAll(".nav-item").forEach((b) => {
    b.classList.toggle("active", b.getAttribute("data-tab") === tabName);
  });

  // Switch views
  document.querySelectorAll(".content-view").forEach((view) => {
    view.classList.remove("active");
  });

  const targetView = document.getElementById(`view-${tabName}`);
  if (targetView) {
    targetView.classList.add("active");
  }

  if (tabName === "tasks") {
    loadTasksHistory();
  } else if (tabName === "chats") {
    loadChatsView();
  } else if (tabName === "browser") {
    loadBrowserStatus();
  } else if (tabName === "observability") {
    loadObservabilityTab();
  } else if (tabName === "settings") {
    loadOptimizationSettings();
  }

  // Close mobile sidebar when switching tabs
  closeMobileSidebar();
}

// Shortcuts
function initShortcuts() {
  const pills = document.querySelectorAll(".shortcut-pill");
  const taskInput = document.getElementById("taskInput");

  pills.forEach((pill) => {
    pill.addEventListener("click", () => {
      const prompt = pill.getAttribute("data-prompt");
      if (prompt) {
        taskInput.value = prompt;
        taskInput.focus();
      }
    });
  });
}

// ============================================================================
// Workstream E (P0): Progressive Disclosure, Keyboard Shortcuts, Voice Feedback,
// Mobile Responsive, Search/Filter, Loading Skeletons, Module Name Sanitization
// ============================================================================

// Progressive Disclosure / Collapsible Sections
function initProgressiveDisclosure() {
  // Handle both .collapsible-trigger[data-target] and .collapse-toggle[aria-controls] patterns
  document.querySelectorAll(".collapsible-trigger, .collapse-toggle").forEach((trigger) => {
    trigger.addEventListener("click", () => {
      // Support both data-target and aria-controls attributes
      const targetId = trigger.getAttribute("data-target") || trigger.getAttribute("aria-controls");
      const target = document.getElementById(targetId);
      const isExpanded = trigger.getAttribute("aria-expanded") === "true";

      if (target) {
        target.hidden = isExpanded;
        target.classList.toggle("collapsed", isExpanded);
        trigger.setAttribute("aria-expanded", !isExpanded);
        trigger.querySelector(".collapse-icon, .collapsible-icon")?.classList.toggle("expanded", !isExpanded);
        trigger.querySelector(".collapse-icon, .collapsible-icon")?.classList.toggle("collapsed", isExpanded);
      }
    });
  });
}

// Keyboard Shortcuts
function initKeyboardShortcuts() {
  document.addEventListener("keydown", (e) => {
    const isMac = navigator.platform.toUpperCase().indexOf("MAC") >= 0;
    const metaKey = isMac ? e.metaKey : e.ctrlKey;

    // Cmd/Ctrl+K: Focus task input
    if (metaKey && e.key === "k") {
      e.preventDefault();
      const taskInput = document.getElementById("taskInput");
      if (taskInput) {
        taskInput.focus();
        taskInput.select();
      }
    }

    // Cmd/Ctrl+Enter: Submit task
    if (metaKey && e.key === "Enter") {
      e.preventDefault();
      const form = document.getElementById("taskComposerForm");
      if (form) {
        const event = new Event("submit", { cancelable: true });
        form.dispatchEvent(event);
      }
    }

    // Escape: Close modals/drawers/banners
    if (e.key === "Escape") {
      closeMobileSidebar();
      closeAllDropdowns();
      hideAllBanners();
      const popover = document.getElementById("notificationsPopover");
      if (popover) popover.style.display = "none";
    }

    // Cmd/Ctrl+U: Toggle technical details
    if (metaKey && e.key === "u") {
      e.preventDefault();
      toggleTechnicalDetails();
    }

    // Cmd/Ctrl+Shift+V: Start voice input
    if (metaKey && e.shiftKey && e.key === "V") {
      e.preventDefault();
      startVoiceInput();
    }

    // Cmd/Ctrl+N: New Task
    if (metaKey && e.key === "n") {
      e.preventDefault();
      resetWorkspace();
    }

    // Cmd/Ctrl+M: Toggle Chat/Work Mode
    if (metaKey && e.key === "m") {
      e.preventDefault();
      toggleMode();
    }
  });
}

// Mobile Sidebar
function initMobileSidebar() {
  const toggleBtn = document.getElementById("mobileSidebarToggle");
  const sidebar = document.querySelector(".sidebar");
  const overlay = document.getElementById("sidebarOverlay");

  if (toggleBtn && sidebar) {
    toggleBtn.addEventListener("click", () => {
      const isOpen = sidebar.classList.toggle("open");
      toggleBtn.setAttribute("aria-expanded", isOpen);
      if (overlay) overlay.style.display = isOpen ? "block" : "none";
    });
  }

  if (overlay) {
    overlay.addEventListener("click", closeMobileSidebar);
  }

  // Close sidebar on window resize if desktop
  window.addEventListener("resize", () => {
    if (window.innerWidth >= 768) {
      closeMobileSidebar();
    }
  });
}

function closeMobileSidebar() {
  const sidebar = document.querySelector(".sidebar");
  const toggleBtn = document.getElementById("mobileSidebarToggle");
  const overlay = document.getElementById("sidebarOverlay");

  if (sidebar) sidebar.classList.remove("open");
  if (toggleBtn) toggleBtn.setAttribute("aria-expanded", "false");
  if (overlay) overlay.style.display = "none";
}

// Chat/Work Mode Toggle - see implementation at line 1341

// Demo Signup Modal
function openDemoSignupModal() {
  const modal = document.getElementById('demoSignupModal');
  if (modal) {
    modal.style.display = 'flex';
    document.body.style.overflow = 'hidden';
    // Focus first input
    setTimeout(() => {
      const nameInput = document.getElementById('demoName');
      if (nameInput) nameInput.focus();
    }, 100);
  }
}

function closeDemoSignupModal() {
  const modal = document.getElementById('demoSignupModal');
  if (modal) {
    modal.style.display = 'none';
    document.body.style.overflow = '';
    // Reset form
    const form = document.getElementById('demoSignupForm');
    const successDiv = document.getElementById('demoSignupSuccess');
    if (form) {
      form.reset();
      form.style.display = 'block';
    }
    if (successDiv) {
      successDiv.style.display = 'none';
    }
  }
}

async function submitDemoSignup(event) {
  event.preventDefault();

  const form = event.target;
  const submitBtn = form.querySelector('button[type="submit"]');
  const name = document.getElementById('demoName').value.trim();
  const email = document.getElementById('demoEmail').value.trim();
  const company = document.getElementById('demoCompany').value.trim();
  const useCase = document.getElementById('demoUseCase').value;
  const message = document.getElementById('demoMessage').value.trim();

  if (!name || !email || !useCase) {
    alert('Please fill in all required fields.');
    return;
  }

  if (submitBtn) {
    submitBtn.disabled = true;
    submitBtn.textContent = 'Submitting...';
  }

  try {
    const res = await fetch("/api/demo/signup", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Bennie-Owner": "local_user" },
      body: JSON.stringify({ name, email, company, use_case: useCase, message })
    });

    if (!res.ok) {
      const errorData = await res.json().catch(() => ({ detail: res.statusText }));
      throw new Error(errorData.detail || `Failed to submit: ${res.statusText}`);
    }

    const data = await res.json();

    // Show success state
    form.style.display = 'none';
    const successDiv = document.getElementById('demoSignupSuccess');
    if (successDiv) {
      successDiv.style.display = 'block';
    }

    console.log('Demo signup submitted:', data);

    // Auto-close after 3 seconds
    setTimeout(() => {
      closeDemoSignupModal();
    }, 3000);

  } catch (err) {
    console.error('Demo signup failed:', err);
    alert(`Failed to submit: ${err.message}`);
  } finally {
    if (submitBtn) {
      submitBtn.disabled = false;
      submitBtn.textContent = 'Request Access';
    }
  }
}

// Technical Details Toggle
function initTechnicalDetailsToggle() {
  const toggleBtn = document.getElementById("toggleTechnicalDetails");
  const toggleCheckbox = document.getElementById("showTechDetailsToggle");

  if (toggleBtn) {
    toggleBtn.addEventListener("click", toggleTechnicalDetails);
  }

  if (toggleCheckbox) {
    toggleCheckbox.addEventListener("change", () => {
      technicalDetailsVisible = toggleCheckbox.checked;
      syncTechnicalDetailsUI();
    });
  }
}

function toggleTechnicalDetails() {
  technicalDetailsVisible = !technicalDetailsVisible;
  syncTechnicalDetailsUI();
}

function syncTechnicalDetailsUI() {
  const btn = document.getElementById("toggleTechnicalDetails");
  const checkbox = document.getElementById("showTechDetailsToggle");
  const mainCanvas = document.querySelector(".main-canvas");

  if (btn) {
    btn.setAttribute("aria-expanded", technicalDetailsVisible);
    btn.querySelector(".toggle-label").textContent = technicalDetailsVisible
      ? "Hide Technical Details"
      : "Show Technical Details";
  }

  if (checkbox) {
    checkbox.checked = technicalDetailsVisible;
  }

  if (mainCanvas) {
    if (technicalDetailsVisible) {
      mainCanvas.classList.add("show-technical-details");
    } else {
      mainCanvas.classList.remove("show-technical-details");
    }
  }
}

// Voice Input Feedback
function initVoiceFeedback() {
  const micBtn = document.querySelector(".mic-btn");
  if (micBtn) {
    // Replace the existing click handler with enhanced version
    micBtn.replaceWith(micBtn.cloneNode(true));
    document.querySelector(".mic-btn")?.addEventListener("click", startVoiceInput);
  }
}

function startVoiceInput() {
  const taskInput = document.getElementById("taskInput");
  const micBtn = document.querySelector(".mic-btn");
  const feedback = document.getElementById("voiceFeedback");

  if (!taskInput || !micBtn || !feedback) return;

  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SpeechRec) {
    alert("Voice dictation is not supported in this browser. Please type your instruction directly.");
    return;
  }

  voiceRecognitionActive = true;
  micBtn.classList.add("recording");
  micBtn.setAttribute("aria-pressed", "true");
  feedback.hidden = false;
  feedback.querySelector(".voice-status-text").textContent = "Listening...";

  const rec = new SpeechRec();
  rec.lang = "en-US";
  rec.interimResults = true;
  rec.continuous = false;

  rec.onresult = (evt) => {
    const transcript = Array.from(evt.results)
      .map((r) => r[0].transcript)
      .join("");
    const isFinal = evt.results[0].isFinal;

    if (isFinal && transcript) {
      taskInput.value = taskInput.value.trim()
        ? `${taskInput.value.trim()} ${transcript}`
        : transcript;
      taskInput.focus();
      stopVoiceInput();
    } else if (transcript) {
      feedback.querySelector(".voice-status-text").textContent = `Hearing: "${transcript}"`;
    }
  };

  rec.onerror = (e) => {
    console.warn("Voice recognition error:", e.error);
    feedback.querySelector(".voice-status-text").textContent = `Error: ${e.error}`;
    setTimeout(stopVoiceInput, 2000);
  };

  rec.onend = () => {
    if (voiceRecognitionActive) {
      stopVoiceInput();
    }
  };

  rec.start();
  micBtn._recognition = rec;
}

function stopVoiceInput() {
  const micBtn = document.querySelector(".mic-btn");
  const feedback = document.getElementById("voiceFeedback");

  voiceRecognitionActive = false;
  if (micBtn) {
    micBtn.classList.remove("recording");
    micBtn.setAttribute("aria-pressed", "false");
    if (micBtn._recognition) {
      micBtn._recognition.stop();
      micBtn._recognition = null;
    }
  }
  if (feedback) {
    feedback.hidden = true;
  }
}

// Tasks History Toolbar: Search, Filter, Sort, Pagination
function initTasksHistoryToolbar() {
  const searchInput = document.getElementById("tasksSearchInput");
  const filterTypeSelect = document.getElementById("tasksFilterType");
  const filterStatusSelect = document.getElementById("tasksFilterStatus");
  const sortSelect = document.getElementById("tasksSortSelect");
  const pageSizeSelect = document.getElementById("tasksPageSizeSelect");
  const prevBtn = document.getElementById("tasksPrevPageBtn");
  const nextBtn = document.getElementById("tasksNextPageBtn");

  let searchDebounceTimer = null;

  if (searchInput) {
    searchInput.addEventListener("input", (e) => {
      clearTimeout(searchDebounceTimer);
      searchDebounceTimer = setTimeout(() => {
        tasksHistoryParams.search = e.target.value.trim();
        tasksHistoryParams.page = 1;
        loadTasksHistory();
      }, 300);
    });
  }

  // Combine type and status filters
  const updateFilter = () => {
    const type = filterTypeSelect?.value || "";
    const status = filterStatusSelect?.value || "";
    tasksHistoryParams.filter = type ? (status ? `${type},${status}` : type) : (status || "");
    tasksHistoryParams.page = 1;
    loadTasksHistory();
  };

  if (filterTypeSelect) {
    filterTypeSelect.addEventListener("change", updateFilter);
  }

  if (filterStatusSelect) {
    filterStatusSelect.addEventListener("change", updateFilter);
  }

  if (sortSelect) {
    sortSelect.addEventListener("change", (e) => {
      tasksHistoryParams.sort = e.target.value;
      tasksHistoryParams.page = 1;
      loadTasksHistory();
    });
  }

  if (pageSizeSelect) {
    pageSizeSelect.addEventListener("change", (e) => {
      tasksHistoryParams.pageSize = parseInt(e.target.value, 10);
      tasksHistoryParams.page = 1;
      loadTasksHistory();
    });
  }

  if (prevBtn) {
    prevBtn.addEventListener("click", () => {
      if (tasksHistoryParams.page > 1) {
        tasksHistoryParams.page--;
        loadTasksHistory();
      }
    });
  }

  if (nextBtn) {
    nextBtn.addEventListener("click", () => {
      tasksHistoryParams.page++;
      loadTasksHistory();
    });
  }
}

// Compact Status Indicator
function initCompactStatusIndicator() {
  // This will be updated via WebSocket events
  updateCompactStatus({ status: "IDLE", progress: 0 });
}

// User Avatar Dropdown & Demo Signup
function initUserMenu() {
  // User avatar dropdown toggle
  const avatarBtn = document.getElementById('userAvatarBtn');
  const dropdown = document.getElementById('userDropdown');

  if (avatarBtn && dropdown) {
    avatarBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      const isOpen = dropdown.style.display !== 'none';
      dropdown.style.display = isOpen ? 'none' : 'block';
      avatarBtn.setAttribute('aria-expanded', !isOpen);
    });

    // Close dropdown on click outside
    document.addEventListener('click', (e) => {
      if (!avatarBtn.contains(e.target) && !dropdown.contains(e.target)) {
        dropdown.style.display = 'none';
        avatarBtn.setAttribute('aria-expanded', 'false');
      }
    });
  }

  // Demo signup from dropdown
  const demoSignupMenuItem = document.getElementById('demoSignupMenuItem');
  if (demoSignupMenuItem) {
    demoSignupMenuItem.addEventListener('click', () => {
      openDemoSignupModal();
      dropdown.style.display = 'none';
      avatarBtn.setAttribute('aria-expanded', 'false');
    });
  }

  // Settings menu item - switch to settings tab
  const settingsMenuItem = document.getElementById('settingsMenuItem');
  if (settingsMenuItem) {
    settingsMenuItem.addEventListener('click', () => {
      switchTab('settings');
      dropdown.style.display = 'none';
      avatarBtn.setAttribute('aria-expanded', 'false');
    });
  }

  // Close modal on overlay click
  const modal = document.getElementById('demoSignupModal');
  if (modal) {
    modal.addEventListener('click', (e) => {
      if (e.target === modal) {
        closeDemoSignupModal();
      }
    });
  }
}

function updateCompactStatus(data) {
  const statusText = document.getElementById("compactStatusText");
  const progressFill = document.getElementById("compactProgressFill");
  const progressPercent = document.getElementById("compactProgressPercent");
  const indicator = document.querySelector(".compact-status-indicator");
  const statusDot = document.querySelector(".compact-status-dot");

  const displayStatus = STATUS_DISPLAY_MAP[data.status] || data.status;

  if (statusText) {
    statusText.textContent = data.message || displayStatus || "Idle";
  }

  const terminalStatuses = ["COMPLETED", "PARTIALLY_COMPLETED", "FAILED", "BLOCKED", "CANCELLED"];
  const isTerminal = terminalStatuses.includes(data.status);

  if (progressFill && progressPercent) {
    const rawProg = Number(data.progress || 0);
    const progress = isTerminal ? Math.max(rawProg, 100) : rawProg;
    progressFill.style.width = `${progress}%`;
    progressPercent.textContent = `${progress}%`;
  }

  if (indicator) {
    indicator.className = "compact-status-indicator";
  }

  if (statusDot) {
    statusDot.className = "compact-status-dot";
  }

  if (isTerminal) {
    document.querySelectorAll("#stepsTimeline .timeline-step.running, #stepsTimeline .step-status-badge, #timelineList .timeline-step.running, #timelineList .step-status-badge").forEach((el) => {
      if (el.classList.contains("running")) el.classList.remove("running");
      if (el.classList.contains("step-status-badge") && el.textContent.trim().toLowerCase() === "running") {
        el.textContent = data.status === "FAILED" || data.status === "CANCELLED" ? "Stopped" : "Done";
      }
    });
    if (data.status === "COMPLETED") {
      indicator?.classList.add("completed");
      statusDot?.classList.add("completed");
    } else if (data.status === "PARTIALLY_COMPLETED") {
      indicator?.classList.add("blocked"); // Use blocked style for partial
      statusDot?.classList.add("blocked");
    } else if (data.status === "FAILED") {
      indicator?.classList.add("failed");
      statusDot?.classList.add("failed");
    } else if (data.status === "BLOCKED") {
      indicator?.classList.add("blocked");
      statusDot?.classList.add("blocked");
    } else if (data.status === "CANCELLED") {
      indicator?.classList.add("cancelled");
      statusDot?.classList.add("cancelled");
    }
  } else if (data.status === "RUNNING" || data.status === "IN_PROGRESS" || data.status === "EXECUTING" || data.status === "PLANNING" || data.status === "PLAN_READY") {
    indicator?.classList.add("running");
    statusDot?.classList.add("active");
  } else if (data.status === "PAUSED_BY_USER") {
    indicator?.classList.add("paused");
    statusDot?.classList.add("paused");
  } else if (data.status === "AWAITING_APPROVAL" || data.status === "CLARIFICATION_REQUIRED") {
    indicator?.classList.add("blocked");
    statusDot?.classList.add("blocked");
  } else if (data.status === "RECONNECTING") {
    indicator?.classList.add("reconnecting");
    statusDot?.classList.add("paused");
  }
}

// Utility: Close all dropdowns
function closeAllDropdowns() {
  document.querySelectorAll(".dropdown-menu").forEach((menu) => {
    menu.style.display = "none";
  });
}

// Utility: Hide all banners
function hideAllBanners() {
  document.querySelectorAll(".approval-banner, .clarification-banner, .verdict-banner, .recovery-banner, .reconciliation-banner").forEach((banner) => {
    banner.style.display = "none";
  });
}

function hidePlanConfirmBanner() {
  const banner = document.getElementById("planConfirmBanner");
  if (banner) banner.style.display = "none";
}

// Auth headers for API requests
function getAuthHeaders(additionalHeaders = {}) {
  const headers = {
    "X-Bennie-Owner": currentAuthUser?.id || "local_user",
    "X-Requested-With": "XMLHttpRequest",
    ...additionalHeaders
  };
  const tok = getAuthToken();
  if (tok) {
    headers["Authorization"] = `Bearer ${tok}`;
  }
  return headers;
}

// Module Name Sanitization for Observability
function sanitizeModuleName(internalName) {
  return MODULE_NAME_MAP[internalName] || internalName;
}

function renderSanitizedModuleName(internalName) {
  const displayName = sanitizeModuleName(internalName);
  return `<span class="sanitized-module-name" data-internal="${escapeHtml(internalName)}" title="Internal: ${escapeHtml(internalName)}">${escapeHtml(displayName)}</span>`;
}

// Adaptive Result Rendering for 7 Task Types
function renderAdaptiveResult(taskType, resultData) {
  const container = document.createElement("div");
  container.className = `adaptive-result adaptive-result--${taskType}`;

  switch (taskType) {
    case "research":
      return renderResearchResult(resultData);
    case "comparison":
      return renderComparisonResult(resultData);
    case "extraction":
      return renderExtractionResult(resultData);
    case "file_operation":
      return renderFileOperationResult(resultData);
    case "browser_task":
      return renderBrowserTaskResult(resultData);
    case "partial":
      return renderPartialResult(resultData);
    case "blocked":
      return renderBlockedResult(resultData);
    default:
      return renderGenericResult(resultData);
  }
}

function renderResearchResult(data) {
  const html = `
    <div class="adaptive-result-header">
      <span class="adaptive-result-type-badge research">📊 Research</span>
      <span class="adaptive-result-confidence">Confidence: ${Math.round((data.confidence || 0) * 100)}%</span>
    </div>
    <div class="adaptive-result-summary">${escapeHtml(data.summary || "Research completed")}</div>
    ${data.sources && data.sources.length > 0 ? `
      <div class="adaptive-result-sources">
        <h5>Sources (${data.sources.length})</h5>
        <ul>${data.sources.map(s => `<li><a href="${escapeHtml(s.url)}" target="_blank" rel="noopener">${escapeHtml(s.title)}</a></li>`).join("")}</ul>
      </div>
    ` : ""}
    ${data.claims && data.claims.length > 0 ? `
      <div class="adaptive-result-claims">
        <h5>Key Claims</h5>
        <ul>${data.claims.map(c => `<li class="${escapeHtml(c.verification_status).toLowerCase()}">${escapeHtml(c.claim_text)}</li>`).join("")}</ul>
      </div>
    ` : ""}
    ${data.contradictions && data.contradictions.length > 0 ? `
      <div class="adaptive-result-contradictions warning">
        <h5>⚠️ Contradictions Found (${data.contradictions.length})</h5>
        <ul>${data.contradictions.map(c => `<li>${escapeHtml(c.description)}</li>`).join("")}</ul>
      </div>
    ` : ""}
  `;
  container.innerHTML = html;
  return container;
}

function renderComparisonResult(data) {
  const html = `
    <div class="adaptive-result-header">
      <span class="adaptive-result-type-badge comparison">⚖️ Comparison</span>
    </div>
    <div class="adaptive-result-summary">${escapeHtml(data.summary || "Comparison completed")}</div>
    ${data.criteria && data.criteria.length > 0 ? `
      <div class="adaptive-result-comparison-table">
        <table>
          <thead><tr><th>Criterion</th><th>Option A</th><th>Option B</th><th>Winner</th></tr></thead>
          <tbody>
            ${data.criteria.map(c => `
              <tr>
                <td>${escapeHtml(c.name)}</td>
                <td>${escapeHtml(c.option_a_value)}</td>
                <td>${escapeHtml(c.option_b_value)}</td>
                <td class="winner-${escapeHtml(c.winner).toLowerCase()}">${escapeHtml(c.winner)}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    ` : ""}
    ${data.recommendation ? `<div class="adaptive-result-recommendation"><strong>Recommendation:</strong> ${escapeHtml(data.recommendation)}</div>` : ""}
  `;
  container.innerHTML = html;
  return container;
}

function renderExtractionResult(data) {
  const html = `
    <div class="adaptive-result-header">
      <span class="adaptive-result-type-badge extraction">📥 Extraction</span>
      <span class="adaptive-result-count">${data.items?.length || 0} items extracted</span>
    </div>
    ${data.items && data.items.length > 0 ? `
      <div class="adaptive-result-extracted-items">
        ${data.items.map(item => `
          <div class="extracted-item">
            ${Object.entries(item).map(([key, value]) => `
              <div class="extracted-field">
                <span class="field-label">${escapeHtml(key)}:</span>
                <span class="field-value">${escapeHtml(String(value))}</span>
              </div>
            `).join("")}
          </div>
        `).join("")}
      </div>
    ` : "<p>No data extracted</p>"}
    ${data.export_formats && data.export_formats.length > 0 ? `
      <div class="adaptive-result-exports">
        <strong>Export formats:</strong> ${data.export_formats.join(", ")}
      </div>
    ` : ""}
  `;
  container.innerHTML = html;
  return container;
}

function renderFileOperationResult(data) {
  const html = `
    <div class="adaptive-result-header">
      <span class="adaptive-result-type-badge file-operation">📁 File Operation</span>
      <span class="adaptive-result-status ${data.success ? 'success' : 'error'}">${data.success ? "Completed" : "Failed"}</span>
    </div>
    <div class="adaptive-result-summary">${escapeHtml(data.message || (data.success ? "File operation completed" : "File operation failed"))}</div>
    ${data.files && data.files.length > 0 ? `
      <div class="adaptive-result-files">
        <ul>${data.files.map(f => `
          <li>
            <span class="file-icon">${f.type === "directory" ? "📁" : "📄"}</span>
            <span class="file-path">${escapeHtml(f.path)}</span>
            ${f.size ? `<span class="file-size">(${formatBytes(f.size)})</span>` : ""}
          </li>
        `).join("")}</ul>
      </div>
    ` : ""}
    ${data.error ? `<div class="adaptive-result-error">${escapeHtml(data.error)}</div>` : ""}
  `;
  container.innerHTML = html;
  return container;
}

function renderBrowserTaskResult(data) {
  const html = `
    <div class="adaptive-result-header">
      <span class="adaptive-result-type-badge browser-task">🌐 Browser Task</span>
      <span class="adaptive-result-status ${data.success ? 'success' : 'error'}">${data.success ? "Completed" : "Failed"}</span>
    </div>
    <div class="adaptive-result-summary">${escapeHtml(data.summary || "Browser task completed")}</div>
    ${data.final_url ? `<div class="adaptive-result-url">Final URL: <a href="${escapeHtml(data.final_url)}" target="_blank" rel="noopener">${escapeHtml(data.final_url)}</a></div>` : ""}
    ${data.screenshots && data.screenshots.length > 0 ? `
      <div class="adaptive-result-screenshots">
        ${data.screenshots.map(s => `<img src="${escapeHtml(s)}" alt="Screenshot" style="max-width: 100%; margin: 4px;">`).join("")}
      </div>
    ` : ""}
    ${data.actions && data.actions.length > 0 ? `
      <div class="adaptive-result-actions">
        <strong>Actions performed:</strong>
        <ul>${data.actions.map(a => `<li>${escapeHtml(a)}</li>`).join("")}</ul>
      </div>
    ` : ""}
  `;
  container.innerHTML = html;
  return container;
}

function renderPartialResult(data) {
  const html = `
    <div class="adaptive-result-header">
      <span class="adaptive-result-type-badge partial">⚠️ Partial Completion</span>
      <span class="adaptive-result-completion">${Math.round((data.completion_percentage || 0))}% complete</span>
    </div>
    <div class="adaptive-result-summary">${escapeHtml(data.summary || "Task partially completed")}</div>
    ${data.completed_steps && data.completed_steps.length > 0 ? `
      <div class="adaptive-result-completed">
        <strong>Completed:</strong>
        <ul>${data.completed_steps.map(s => `<li>${escapeHtml(s)}</li>`).join("")}</ul>
      </div>
    ` : ""}
    ${data.remaining_steps && data.remaining_steps.length > 0 ? `
      <div class="adaptive-result-remaining warning">
        <strong>Remaining:</strong>
        <ul>${data.remaining_steps.map(s => `<li>${escapeHtml(s)}</li>`).join("")}</ul>
      </div>
    ` : ""}
    ${data.blocking_reason ? `<div class="adaptive-result-blocking"><strong>Blocking:</strong> ${escapeHtml(data.blocking_reason)}</div>` : ""}
  `;
  container.innerHTML = html;
  return container;
}

function renderBlockedResult(data) {
  const html = `
    <div class="adaptive-result-header">
      <span class="adaptive-result-type-badge blocked">🚫 Blocked</span>
      <span class="adaptive-result-status error">Requires Intervention</span>
    </div>
    <div class="adaptive-result-summary">${escapeHtml(data.summary || "Task blocked")}</div>
    ${data.blocking_reason ? `<div class="adaptive-result-blocking-reason"><strong>Reason:</strong> ${escapeHtml(data.blocking_reason)}</div>` : ""}
    ${data.required_action ? `<div class="adaptive-result-required-action"><strong>Required:</strong> ${escapeHtml(data.required_action)}</div>` : ""}
    ${data.approval_needed ? `<div class="adaptive-result-approval"><strong>Approval needed:</strong> ${escapeHtml(data.approval_needed)}</div>` : ""}
  `;
  container.innerHTML = html;
  return container;
}

function renderGenericResult(data) {
  const html = `
    <div class="adaptive-result-header">
      <span class="adaptive-result-type-badge generic">📋 Result</span>
    </div>
    <div class="adaptive-result-summary">${escapeHtml(data.summary || JSON.stringify(data))}</div>
  `;
  container.innerHTML = html;
  return container;
}

function formatBytes(bytes) {
  if (bytes === 0) return "0 Bytes";
  const k = 1024;
  const sizes = ["Bytes", "KB", "MB", "GB"];
  const i = Math.floor(Math.log(bytes) / Math.log(k));
  return parseFloat((bytes / Math.pow(k, i)).toFixed(2)) + " " + sizes[i];
}

// Loading Skeletons
function showLoadingSkeleton(containerId, type = "card") {
  const container = document.getElementById(containerId);
  if (!container) return;

  const skeletons = {
    card: `
      <div class="skeleton-card">
        <div class="skeleton skeleton-text skeleton-text--long"></div>
        <div class="skeleton skeleton-text skeleton-text--short"></div>
        <div class="skeleton skeleton-text"></div>
      </div>
    `.repeat(3),
    table: `
      <tr><td colspan="5"><div class="skeleton skeleton-text"></div></td></tr>
    `.repeat(5),
    list: `
      <div class="skeleton-card">
        <div class="skeleton skeleton-text skeleton-text--long"></div>
        <div class="skeleton skeleton-text"></div>
      </div>
    `.repeat(4),
    chart: `
      <div class="skeleton skeleton-chart"></div>
    `,
    text: `
      <div class="skeleton skeleton-text skeleton-text--long"></div>
      <div class="skeleton skeleton-text"></div>
    `
  };

  container.innerHTML = skeletons[type] || skeletons.card;
  container.classList.add("loading");
}

function hideLoadingSkeleton(containerId) {
  const container = document.getElementById(containerId);
  if (container) {
    container.classList.remove("loading");
  }
}

// XSS Sanitization
function sanitizeHtml(html) {
  const div = document.createElement("div");
  div.textContent = html;
  return div.innerHTML;
}

// Safe innerHTML setter
function safeSetInnerHTML(element, html) {
  element.innerHTML = sanitizeHtml(html);
}

// Enhanced escapeHtml with more thorough sanitization
function escapeHtml(str) {
  if (!str) return "";
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");
}

// Composer
function initComposer() {
  const form = document.getElementById("taskComposerForm");
  const input = document.getElementById("taskInput");
  const clipBtn = document.querySelector(".clip-btn");
  const micBtn = document.querySelector(".mic-btn");

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const instruction = input.value.trim();
    if (!instruction) return;

    await submitTask(instruction);
  });

  if (clipBtn && input) {
    clipBtn.addEventListener("click", () => {
      const url = window.prompt("Enter a target URL to include in your task (https://...):");
      if (url && url.trim()) {
        const clean = url.trim();
        input.value = input.value.trim() ? `${input.value.trim()} ${clean}` : `Inspect ${clean} and `;
        input.focus();
      }
    });
  }

  if (micBtn && input) {
    micBtn.addEventListener("click", () => {
      const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (!SpeechRec) {
        alert("Voice dictation is not supported in this browser. Please type your instruction directly.");
        return;
      }
      const rec = new SpeechRec();
      rec.lang = "en-US";
      rec.interimResults = false;
      rec.onresult = (evt) => {
        const transcript = evt.results?.[0]?.[0]?.transcript || "";
        if (transcript) {
          input.value = input.value.trim() ? `${input.value.trim()} ${transcript}` : transcript;
          input.focus();
        }
      };
      rec.onerror = () => {
        alert("Voice recognition could not capture audio. Please type your instruction.");
      };
      rec.start();
    });
  }
}

async function submitTask(instruction) {
  // Request deduplication: prevent double submission
  if (isSubmittingTask) {
    console.log("Task submission already in progress, skipping duplicate");
    return;
  }

  // Chat mode: use chat API
  if (currentMode === 'chat') {
    await submitChatMessage(instruction);
    return;
  }

  // Task overlap prevention: if there's an active task, auto-reset workspace first
  if (activeTaskId) {
    console.log("Active task detected, resetting workspace before new submission");
    resetWorkspace();
  }

  isSubmittingTask = true;
  const submitBtn = document.querySelector("#taskComposerForm button[type='submit']");
  if (submitBtn) {
    submitBtn.disabled = true;
    submitBtn.textContent = "Submitting...";
  }

  try {
    const res = await fetch("/api/tasks", {
      method: "POST",
      credentials: "same-origin",
      headers: getAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ instruction, mode: currentMode })
    });

    if (!res.ok) {
      throw new Error(`Failed to submit task: ${res.statusText}`);
    }

    const task = await res.json();
    activeTaskId = task.id;
    try { sessionStorage.setItem("bennie_active_task_id", task.id); } catch (_) {}

    // Switch to workspace view
    openWorkspace(task);
    connectTaskWebSocket(task.id);
  } catch (err) {
    alert(`Error creating task: ${err.message}`);
  } finally {
    isSubmittingTask = false;
    if (submitBtn) {
      submitBtn.disabled = false;
      submitBtn.textContent = "Submit Task";
    }
  }
}

// Chat Mode: Submit message to chat API
let currentChatSessionId = null;

function _ensureChatContainer() {
  let chatContainer = document.getElementById("chatMessagesContainer");
  const homeView = document.getElementById("view-home");
  const homeHero = homeView ? homeView.querySelector(".home-hero") : null;
  if (!chatContainer) {
    chatContainer = document.createElement("div");
    chatContainer.id = "chatMessagesContainer";
    chatContainer.className = "chat-messages-container";
    if (homeView) {
      const composerContainer = homeView.querySelector(".composer-container");
      if (composerContainer) {
        composerContainer.parentNode.insertBefore(chatContainer, composerContainer);
      }
    }
  }
  chatContainer.style.display = "flex";
  if (homeHero) homeHero.classList.add("chat-active");
  return chatContainer;
}

function _appendChatBubble(chatContainer, role, text) {
  const msgDiv = document.createElement("div");
  msgDiv.className = `chat-message ${role}`;
  msgDiv.style.cssText = "margin-bottom: 12px; padding: 12px; border-radius: 8px; white-space: pre-wrap; background: " +
    (role === 'user' ? 'var(--color-primary-100)' : 'var(--color-bg-tertiary)') + ";";
  const label = document.createElement("strong");
  label.textContent = role === 'user' ? 'You: ' : 'Bennie: ';
  const body = document.createElement("span");
  body.textContent = text;
  msgDiv.appendChild(label);
  msgDiv.appendChild(body);
  chatContainer.appendChild(msgDiv);
  chatContainer.scrollTop = chatContainer.scrollHeight;
  return body;
}

async function submitChatMessage(message) {
  isSubmittingTask = true;
  const submitBtn = document.querySelector("#taskComposerForm button[type='submit']");
  if (submitBtn) {
    submitBtn.disabled = true;
    submitBtn.textContent = "Streaming...";
  }

  const taskInput = document.getElementById("taskInput");
  if (taskInput) taskInput.value = "";

  const chatContainer = _ensureChatContainer();
  _appendChatBubble(chatContainer, "user", message);
  const assistantBody = _appendChatBubble(chatContainer, "assistant", "Thinking...");

  try {
    const res = await fetch("/api/chat/stream", {
      method: "POST",
      credentials: "same-origin",
      headers: getAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({
        session_id: currentChatSessionId,
        message: message,
        mode: "chat"
      })
    });

    if (!res.ok || !res.body) {
      const errJson = await res.json().catch(() => ({}));
      throw new Error(errJson.detail || res.statusText || "Chat request failed");
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    let streamedText = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n\n");
      buffer = lines.pop() || "";
      for (const block of lines) {
        const line = block.trim();
        if (!line.startsWith("data:")) continue;
        try {
          const evt = JSON.parse(line.slice(5).trim());
          if (evt.session_id) currentChatSessionId = evt.session_id;
          if (evt.token) {
            streamedText += evt.token;
            assistantBody.innerHTML = renderSafeMarkdown(streamedText);
            chatContainer.scrollTop = chatContainer.scrollHeight;
          }
          if (evt.done && evt.response && !streamedText) {
            assistantBody.innerHTML = renderSafeMarkdown(evt.response);
          }
        } catch (e) {}
      }
    }
  } catch (err) {
    assistantBody.textContent = `Error: ${err.message}`;
  } finally {
    isSubmittingTask = false;
    if (submitBtn) {
      submitBtn.disabled = false;
      submitBtn.textContent = "Send";
    }
  }
}

function renderSafeMarkdown(rawText) {
  const safe = escapeHtml(String(rawText || ""));
  const lines = safe.split(/\r?\n/);
  const out = [];
  let inUl = false;
  let inOl = false;
  let inCode = false;
  let tableRows = [];
  const closeLists = () => {
    if (inUl) { out.push("</ul>"); inUl = false; }
    if (inOl) { out.push("</ol>"); inOl = false; }
  };
  const inlineFmt = (s) => s
    .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
    .replace(/\*([^*\n]+)\*/g, "<em>$1</em>")
    .replace(/`([^`\n]+)`/g, "<code>$1</code>");
  const flushTable = () => {
    if (!tableRows.length) return;
    const isSep = (r) => r.every((c) => /^:?-{2,}:?$/.test(c.trim()));
    const hasHeader = tableRows.length >= 2 && isSep(tableRows[1]);
    let html = '<div class="rc-table-wrap"><table class="rc-table">';
    if (hasHeader) {
      html += "<thead><tr>" + tableRows[0].map((c) => `<th>${inlineFmt(c.trim())}</th>`).join("") + "</tr></thead><tbody>";
      tableRows.slice(2).forEach((r) => {
        if (!isSep(r)) html += "<tr>" + r.map((c) => `<td>${inlineFmt(c.trim())}</td>`).join("") + "</tr>";
      });
      html += "</tbody>";
    } else {
      html += "<tbody>" + tableRows.map((r) => "<tr>" + r.map((c) => `<td>${inlineFmt(c.trim())}</td>`).join("") + "</tr>").join("") + "</tbody>";
    }
    html += "</table></div>";
    out.push(html);
    tableRows = [];
  };
  for (const line of lines) {
    const t = line.trim();
    if (t.startsWith("```")) {
      closeLists();
      flushTable();
      if (!inCode) { out.push('<pre class="md-code"><code>'); inCode = true; }
      else { out.push("</code></pre>"); inCode = false; }
      continue;
    }
    if (inCode) {
      out.push(line + "\n");
      continue;
    }
    if (t.startsWith("|") && t.endsWith("|") && t.length > 2) {
      closeLists();
      const cells = t.slice(1, -1).split("|");
      tableRows.push(cells);
      continue;
    }
    flushTable();
    if (!t) {
      closeLists();
      continue;
    }
    const hMatch = t.match(/^(#{1,3})\s+(.+)$/);
    if (hMatch) {
      closeLists();
      const lvl = Math.min(4, hMatch[1].length + 1);
      out.push(`<h${lvl} class="md-heading">${inlineFmt(hMatch[2])}</h${lvl}>`);
      continue;
    }
    const ulMatch = t.match(/^[-*]\s+(.+)$/);
    if (ulMatch) {
      if (inOl) { out.push("</ol>"); inOl = false; }
      if (!inUl) { out.push('<ul class="md-list">'); inUl = true; }
      out.push(`<li>${inlineFmt(ulMatch[1])}</li>`);
      continue;
    }
    const olMatch = t.match(/^\d+\.\s+(.+)$/);
    if (olMatch) {
      if (inUl) { out.push("</ul>"); inUl = false; }
      if (!inOl) { out.push('<ol class="md-list">'); inOl = true; }
      out.push(`<li>${inlineFmt(olMatch[1])}</li>`);
      continue;
    }
    closeLists();
    out.push(`<p class="md-para">${inlineFmt(t)}</p>`);
  }
  if (inCode) out.push("</code></pre>");
  flushTable();
  closeLists();
  return out.join("");
}

function displayChatResponse(data) {
  // For now, show the response in a toast/notification
  // In a full implementation, this would render in a chat view
  const response = data.response;
  const sessionId = data.session_id;

  // Create or update chat display
  let chatContainer = document.getElementById("chatMessagesContainer");
  if (!chatContainer) {
    // Create chat container in home view or workspace
    chatContainer = document.createElement("div");
    chatContainer.id = "chatMessagesContainer";
    chatContainer.className = "chat-messages-container";
    chatContainer.style.cssText = "max-height: 400px; overflow-y: auto; padding: 16px; background: var(--color-bg-secondary); border-radius: 8px; margin-top: 16px;";

    // Add to home view
    const homeView = document.getElementById("view-home");
    if (homeView) {
      const composerContainer = homeView.querySelector(".composer-container");
      if (composerContainer) {
        composerContainer.parentNode.insertBefore(chatContainer, composerContainer.nextSibling);
      }
    }
  }

  // Add messages
  const messages = data.messages || [];
  chatContainer.innerHTML = ""; // Clear and rebuild
  messages.forEach(msg => {
    const msgDiv = document.createElement("div");
    msgDiv.className = `chat-message ${msg.role}`;
    msgDiv.style.cssText = "margin-bottom: 12px; padding: 12px; border-radius: 8px; background: " +
      (msg.role === 'user' ? 'var(--color-primary-100)' : 'var(--color-bg-tertiary)') + ";";
    msgDiv.innerHTML = `<strong>${msg.role === 'user' ? 'You' : 'Bennie'}:</strong> ${msg.role === 'assistant' ? renderSafeMarkdown(msg.content) : escapeHtml(msg.content)}`;
    chatContainer.appendChild(msgDiv);
  });

  // Scroll to bottom
  chatContainer.scrollTop = chatContainer.scrollHeight;
}

function initModeSwitch() {
  document.getElementById("modeBtnChat")?.addEventListener("click", () => setMode("chat"));
  document.getElementById("modeBtnWork")?.addEventListener("click", () => setMode("work"));
}

function setMode(targetMode, { persist = true } = {}) {
  const normalized = (targetMode || "work").toLowerCase() === "chat" ? "chat" : "work";
  currentMode = normalized;
  isSubmittingTask = false;
  const submitBtn = document.querySelector("#taskComposerForm button[type='submit']");
  if (submitBtn) {
    submitBtn.disabled = false;
    submitBtn.textContent = currentMode === "chat" ? "Send" : "Submit Task";
  }

  const btnChat = document.getElementById("modeBtnChat");
  const btnWork = document.getElementById("modeBtnWork");
  if (btnChat) btnChat.classList.toggle("active", currentMode === "chat");
  if (btnWork) btnWork.classList.toggle("active", currentMode === "work");

  const modeBadge = document.getElementById('modeIndicator');
  if (modeBadge) {
    modeBadge.textContent = currentMode === 'work' ? 'Work Mode' : 'Chat Mode';
  }

  const taskInput = document.getElementById('taskInput');
  const chatContainer = document.getElementById("chatMessagesContainer");
  const homeHero = document.querySelector("#view-home .home-hero");
  if (taskInput) {
    if (currentMode === 'chat') {
      taskInput.placeholder = 'Chat with Bennie... (press Enter to send)';
      taskInput.removeAttribute('required');
      if (chatContainer) {
        chatContainer.style.display = "flex";
        if (homeHero) homeHero.classList.add("chat-active");
      }
    } else {
      taskInput.placeholder = 'Tell Bennie what you want done...';
      taskInput.setAttribute('required', 'true');
      if (chatContainer) chatContainer.style.display = "none";
      if (homeHero) homeHero.classList.remove("chat-active");
      // Pre-warm Chromium only when entering Work mode (never in Chat mode)
      if (currentAuthUser) {
        fetch("/api/browser/prewarm", {
          method: "POST",
          credentials: "same-origin",
          headers: getAuthHeaders(),
        }).catch(() => {});
      }
    }
  }

  if (persist) {
    try { localStorage.setItem("bennie_preferred_mode", currentMode); } catch (e) {}
  }
  if (persist && currentAuthUser) {
    fetch("/api/auth/mode", {
      method: "PUT",
      credentials: "same-origin",
      headers: getAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ mode: currentMode }),
    }).catch(() => {});
  }
}

// Reset chat session when mode changes
function toggleMode() {
  setMode(currentMode === 'work' ? 'chat' : 'work');
  if (currentMode === 'chat') {
    currentChatSessionId = null;
  }
  console.log(`Mode switched to: ${currentMode}`);
}

function updateBrowserIndicator(state) {
  const ind = document.querySelector(".tab-indicator");
  if (!ind) return;
  ind.className = "tab-indicator";
  if (state === "active") {
    ind.innerText = "● Live Browser";
  } else if (state === "starting") {
    ind.classList.add("starting");
    ind.innerText = "◌ Starting Browser...";
  } else if (state === "failed") {
    ind.classList.add("failed");
    ind.innerText = "✕ Browser Failed";
  } else {
    ind.classList.add("closed");
    ind.innerText = "○ Browser Closed";
  }
}

function updateWorkspaceControls(status) {
  const pauseBtn = document.getElementById("pauseTaskBtn");
  const resumeBtn = document.getElementById("resumeTaskBtn");
  const cancelBtn = document.getElementById("cancelTaskBtn");
  if (!pauseBtn || !resumeBtn || !cancelBtn) return;

  const terminalStatuses = ["COMPLETED", "PARTIALLY_COMPLETED", "FAILED", "BLOCKED", "CANCELLED"];
  if (terminalStatuses.includes(status) || status === "AWAITING_CLARIFICATION" || status === "CLARIFICATION_REQUIRED") {
    pauseBtn.style.display = "none";
    resumeBtn.style.display = "none";
    cancelBtn.style.display = "none";
  } else if (status === "PAUSED_BY_USER") {
    pauseBtn.style.display = "none";
    resumeBtn.style.display = "inline-block";
    cancelBtn.style.display = "inline-block";
  } else {
    pauseBtn.style.display = "inline-block";
    resumeBtn.style.display = "none";
    cancelBtn.style.display = "inline-block";
  }
}

function openWorkspace(task) {
  document.querySelectorAll(".content-view").forEach((v) => v.classList.remove("active"));
  document.getElementById("view-workspace").classList.add("active");

  document.getElementById("wsTaskTitle").innerText = task.instruction;
  document.getElementById("wsTaskId").innerText = task.id;
  syncTaskStatus(task.status);

  // Clear previous data
  const stL = document.getElementById("subtasksList");
  if (stL) stL.innerHTML = "";
  const tlL = document.getElementById("stepsTimeline");
  if (tlL) tlL.innerHTML = "";
  const evL = document.getElementById("evidenceList");
  if (evL) evL.innerHTML = "";

  const terminalStatuses = ["COMPLETED", "PARTIALLY_COMPLETED", "FAILED", "BLOCKED", "CANCELLED"];
  const isClar = task.status === "AWAITING_CLARIFICATION" || task.status === "CLARIFICATION_REQUIRED";
  const isWaitApproval = task.status === "AWAITING_APPROVAL";
  const urlDisp = document.getElementById("browserUrlDisplay");
  const isWeatherTask = /\b(?:weather|temperature|forecast|mausam|baarish|barish)\b/i.test(task.instruction || "");
  if (task.structured_result) {
    const srToRender = task.status === "CANCELLED"
      ? { ...task.structured_result, status: "Cancelled", status_label: "Cancelled", summary: task.result_summary || "Cancelled by user.", deliverable: null }
      : task.structured_result;
    renderStructuredResultCard(srToRender);
  }
  if (terminalStatuses.includes(task.status)) {
    updateBrowserIndicator(task.status === "FAILED" ? "failed" : "closed");
    urlDisp.innerText = task.result_summary || (task.status === "FAILED" ? "Task Failed" : (task.status === "CANCELLED" ? "Cancelled" : "Task Complete"));
  } else if (isClar || isWaitApproval) {
    updateBrowserIndicator("closed");
    urlDisp.innerText = isWaitApproval ? "Awaiting human approval" : "Browser Idle";
  } else if (isWeatherTask) {
    updateBrowserIndicator("closed");
    urlDisp.innerText = "Open-Meteo Weather API (no browser needed)";
    startTaskPolling(task.id);
  } else {
    updateBrowserIndicator("starting");
    urlDisp.innerText = "Preparing execution…";
    startTaskPolling(task.id);
  }
}

let currentTaskStatus = "IDLE";
let clarificationJustSubmittedUntil = 0;

function syncTaskStatus(status, opts = {}) {
  currentTaskStatus = status || "IDLE";
  updateStatusBadge(status);
  updateWorkspaceControls(status);
  const isTerminal = TERMINAL_STATUSES.includes(status);
  const isClar = status === "AWAITING_CLARIFICATION" || status === "CLARIFICATION_REQUIRED";
  const defaultMsg = isClar
    ? "Waiting for your response"
    : (STATUS_DISPLAY_MAP[status] || status);
  updateCompactStatus({
    status,
    message: opts.message || defaultMsg,
    progress: opts.progress !== undefined ? opts.progress : (isTerminal ? 100 : (isClar ? 25 : 50)),
  });
  if (isTerminal || isClar) {
    updateBrowserIndicator(status === "FAILED" ? "failed" : "closed");
    const urlDisp = document.getElementById("browserUrlDisplay");
    if (urlDisp) {
      urlDisp.innerText = isClar ? "Browser Idle" : (opts.browserLabel || (status === "CANCELLED" ? "Cancelled" : (status === "FAILED" ? "Stopped" : "Completed")));
    }
  }
}

function updateStatusBadge(status) {
  const badge = document.getElementById("wsStatusBadge");
  const displayStatus = STATUS_DISPLAY_MAP[status] || status;
  badge.innerText = displayStatus;
  badge.className = "status-badge";

  const terminalStatuses = ["COMPLETED", "PARTIALLY_COMPLETED", "FAILED", "BLOCKED", "CANCELLED"];

  if (terminalStatuses.includes(status)) {
    if (status === "COMPLETED") badge.classList.add("completed");
    else if (status === "PARTIALLY_COMPLETED") badge.classList.add("partially_completed");
    else if (status === "FAILED") badge.classList.add("failed");
    else if (status === "BLOCKED") badge.classList.add("blocked");
    else if (status === "CANCELLED") badge.classList.add("cancelled");
  } else if (status === "PLAN_READY" || status === "PLANNING" || status === "IN_PROGRESS" || status === "EXECUTING" || status === "RUNNING" || status === "STARTING_BROWSER" || status === "OBSERVING" || status === "GROUNDING" || status === "VERIFYING" || status === "UNDERSTANDING") {
    badge.classList.add("in_progress");
  } else if (status === "AWAITING_CLARIFICATION" || status === "CLARIFICATION_REQUIRED") {
    badge.classList.add("clarification");
  } else if (status === "AWAITING_APPROVAL" || status === "AWAITING_CONFIRMATION" || status === "NEEDS_USER_INPUT") {
    badge.classList.add("blocked");
  } else if (status === "PAUSED_BY_USER") {
    badge.classList.add("cancelled"); // Use cancelled style for paused
  } else if (status === "RECOVERING" || status === "REPLANNING" || status === "RECONCILIATION_REQUIRED") {
    badge.classList.add("in_progress");
  }
}

// WebSocket Connection with Exponential Backoff Reconnection & Event Replay
let lastWsTaskId = null;
function connectTaskWebSocket(taskId) {
  if (taskWebSocket) {
    try {
      taskWebSocket.onopen = null;
      taskWebSocket.onmessage = null;
      taskWebSocket.onerror = null;
      taskWebSocket.onclose = null;
      taskWebSocket.close();
    } catch (_) {}
    taskWebSocket = null;
  }

  if (lastWsTaskId !== taskId) {
    wsSequenceNumber = 0;
    wsPendingEvents.clear();
    wsProcessedEvents.clear();
    finalResultRendered = false;
    lastWsTaskId = taskId;
  }
  wsReconnectAttempts = 0;

  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  const tok = getAuthToken();
  const wsUrl = `${protocol}//${window.location.host}/api/ws/tasks/${taskId}${tok ? `?token=${encodeURIComponent(tok)}` : ""}`;
  const ws = new WebSocket(wsUrl);
  taskWebSocket = ws;

  ws.onopen = () => {
    if (taskWebSocket !== ws) return;
    console.log("WebSocket connected for task", taskId);
    wsReconnectAttempts = 0;
    wsReconnectDelay = 1000;
    // Request event replay from last known sequence
    try {
      ws.send(JSON.stringify({
        type: "replay_request",
        from_sequence: wsSequenceNumber
      }));
    } catch (_) {}
  };

  ws.onmessage = (event) => {
    if (taskWebSocket !== ws) return;
    try {
      if (taskId !== activeTaskId) return;
      const msg = JSON.parse(event.data);

      // Part E: Ignore late/stale messages from any older task_id
      if (msg.task_id && activeTaskId && msg.task_id !== activeTaskId) {
        console.debug("Ignoring stale WS event from older task:", msg.task_id);
        return;
      }

      // Handle sequence numbers for event replay
      if (msg.sequence !== undefined) {
        wsSequenceNumber = msg.sequence;
      }

      // Handle replay response
      if (msg.type === "replay_response" && msg.events) {
        msg.events.forEach((replayEvent) => {
          if (replayEvent.task_id && activeTaskId && replayEvent.task_id !== activeTaskId) return;
          if (!isEventProcessed(replayEvent)) {
            markEventProcessed(replayEvent);
            handleTaskEvent(replayEvent.event, replayEvent.data);
          }
        });
        return;
      }

      // Handle event ordering - queue events that arrive out of order
      if (msg.sequence !== undefined && msg.sequence > wsSequenceNumber + 1) {
        // Event is from the future - queue it
        wsPendingEvents.set(msg.sequence, { event: msg.event, data: msg.data });
        return;
      }

      // Check for duplicate events before processing
      if (!isEventProcessed(msg)) {
        markEventProcessed(msg);
        handleTaskEvent(msg.event, msg.data);
      } else {
        console.debug("Skipping duplicate event:", msg.event, msg.sequence);
      }

      // Process any queued events that are now in order
      processPendingEvents();
    } catch (e) {
      console.error("WS Parse error", e);
    }
  };

  ws.onerror = (e) => console.warn("WebSocket error", e);

  ws.onclose = () => {
    if (taskWebSocket !== ws) return;
    console.log("WebSocket disconnected for task", taskId);
    if (!activeTaskId || activeTaskId !== taskId) return;
    attemptReconnect(taskId);
  };
}

function processPendingEvents() {
  let processed = true;
  while (processed) {
    processed = false;
    const nextSeq = wsSequenceNumber + 1;
    if (wsPendingEvents.has(nextSeq)) {
      const pending = wsPendingEvents.get(nextSeq);
      wsPendingEvents.delete(nextSeq);
      wsSequenceNumber = nextSeq;
      // Check for duplicates when processing queued events too
      if (!isEventProcessed(pending)) {
        markEventProcessed(pending);
        handleTaskEvent(pending.event, pending.data);
      }
      processed = true;
    }
  }
}

/**
 * Generate a unique key for an event to track if it's been processed.
 * Uses sequence number if available, otherwise falls back to a hash of event type + data.
 */
function getEventKey(msg) {
  if (msg.sequence !== undefined && msg.sequence !== null) {
    return `${activeTaskId}:seq:${msg.sequence}`;
  }
  // Fallback: hash of event type + JSON stringified data (first 100 chars)
  const dataStr = JSON.stringify(msg.data || {}).substring(0, 100);
  let hash = 0;
  for (let i = 0; i < dataStr.length; i++) {
    hash = ((hash << 5) - hash) + dataStr.charCodeAt(i);
    hash |= 0; // Convert to 32bit integer
  }
  return `${activeTaskId}:hash:${msg.event}:${hash}`;
}

/**
 * Check if an event has already been processed.
 */
function isEventProcessed(msg) {
  const key = getEventKey(msg);
  return wsProcessedEvents.has(key);
}

/**
 * Mark an event as processed to prevent duplicate handling.
 */
function markEventProcessed(msg) {
  const key = getEventKey(msg);
  wsProcessedEvents.add(key);

  // Trim set if it grows too large to prevent memory leaks
  if (wsProcessedEvents.size > MAX_PROCESSED_EVENTS) {
    // Remove oldest entries (first items in the set)
    const toRemove = wsProcessedEvents.size - MAX_PROCESSED_EVENTS;
    let count = 0;
    for (const oldKey of wsProcessedEvents) {
      wsProcessedEvents.delete(oldKey);
      count++;
      if (count >= toRemove) break;
    }
  }
}

function attemptReconnect(taskId) {
  if (wsReconnectAttempts >= wsMaxReconnectAttempts) {
    console.error("Max reconnection attempts reached");
    updateCompactStatus({ status: "FAILED", message: "Connection lost", progress: 0 });
    return;
  }

  wsReconnectAttempts++;
  const delay = Math.min(wsReconnectDelay * Math.pow(1.5, wsReconnectAttempts - 1), 30000);
  console.log(`Reconnecting in ${delay}ms (attempt ${wsReconnectAttempts}/${wsMaxReconnectAttempts})`);

  updateCompactStatus({
    status: "RECONNECTING",
    message: `Reconnecting... (${wsReconnectAttempts}/${wsMaxReconnectAttempts})`,
    progress: Math.min((wsReconnectAttempts / wsMaxReconnectAttempts) * 100, 90)
  });

  setTimeout(() => {
    connectTaskWebSocket(taskId);
  }, delay);
}

function handleTaskEvent(eventType, data) {
  console.log("Event:", eventType, data);

  if (eventType === "task.status_changed") {
    const status = data.status;
    const isTerminal = TERMINAL_STATUSES.includes(status);
    const isInteractionRequired = INTERACTION_REQUIRED_STATUSES.includes(status);
    const progress = data.progress !== undefined ? data.progress : (isTerminal ? 100 : 50);
    const message = data.message || data.result_summary || STATUS_DISPLAY_MAP[status] || status;

    syncTaskStatus(status, {
      message: message,
      progress: progress
    });

    // Hide approval banner if no longer awaiting approval/action confirmation
    if (status !== "AWAITING_APPROVAL" && status !== "AWAITING_CONFIRMATION") {
      document.getElementById("approvalBanner").style.display = "none";
    }
    // Hide plan confirmation banner if no longer awaiting confirmation
    if (status !== "AWAITING_CONFIRMATION") {
      hidePlanConfirmBanner();
    }
    // Hide clarification banner if no longer requiring clarification
    if (status !== "CLARIFICATION_REQUIRED") {
      hideClarificationBanner();
    }
    // Hide reconciliation banner if no longer requiring reconciliation
    if (status !== "RECONCILIATION_REQUIRED") {
      hideReconciliationBanner();
    }

    // Show approval or plan confirmation banner if awaiting confirmation
    if (status === "AWAITING_CONFIRMATION") {
      if (data.action || data.approval_needed) {
        showApprovalBanner({ action: data.action || "Proceed", reason: data.approval_needed || data.message });
      } else if (document.getElementById("approvalBanner").style.display === "none") {
        showPlanConfirmBanner(data);
      }
    }

    if (isTerminal || isInteractionRequired) {
      updateBrowserIndicator(status === "FAILED" ? "failed" : "closed");
      const urlDisp = document.getElementById("browserUrlDisplay");
      if (
        urlDisp.innerText === "Initializing..." ||
        urlDisp.innerText === "Preparing execution…" ||
        urlDisp.innerText === "Starting..." ||
        urlDisp.innerText === "Task in progress"
      ) {
        urlDisp.innerText = data.result_summary || data.message || (status === "FAILED" ? "Task Failed" : `Task ${status}`);
      }

      // Show final result if available - prevent duplicate rendering on replay
      if (data.structured_result && status === "AWAITING_CLARIFICATION" && !finalResultRendered) {
        finalResultRendered = true;
        renderStructuredResultCard(data.structured_result);
      } else if (data.result && (status === "COMPLETED" || status === "PARTIALLY_COMPLETED" || status === "AWAITING_CLARIFICATION") && !finalResultRendered) {
        finalResultRendered = true;
        setTimeout(() => renderFinalResult(data.result), 500);
      }
    }
  } else if (eventType === "task.progress") {
    // Progress updates from long-running tasks with meaningful context
    updateCompactStatus({
      status: "RUNNING",
      message: data.message || data.current_step || "Processing…",
      progress: data.progress || 0,
      details: data.details
    });

    // Also update the research progress if this is a research task
    if (data.current_step) {
      updateResearchProgress(data.current_step);
    }
  } else if (eventType === "browser.state_changed") {
    updateBrowserIndicator(data.state);
    const urlDisp = document.getElementById("browserUrlDisplay");
    if (data.url && data.url !== "about:blank") {
      urlDisp.innerText = data.url;
    } else if (data.state === "failed") {
      urlDisp.innerText = data.error || "Browser initialization failed";
    } else if (data.state === "closed") {
      urlDisp.innerText = "Closed / Idle";
    }
    if (data.screenshot) {
      updateBrowserPreview(data.screenshot);
    }
  } else if (eventType === "research.provider_fallback") {
    const urlDisp = document.getElementById("browserUrlDisplay");
    urlDisp.innerText = data.message || `${data.display_name} rate-limited. Trying fallback...`;
    updateCompactStatus({
      status: "RUNNING",
      message: `Switching to fallback provider…`,
      progress: data.progress || 30
    });
  } else if (eventType === "research.provider_blocked") {
    const urlDisp = document.getElementById("browserUrlDisplay");
    urlDisp.innerText = `${data.message} ${data.suggestion || ""}`;
    updateCompactStatus({
      status: "BLOCKED",
      message: data.message || "Provider blocked",
      progress: 0
    });
  } else if (eventType === "approval.required") {
    if (data && data.aegis_review) {
      const cardEl = document.getElementById("structuredResultCard");
      if (cardEl) {
        cardEl.style.display = "block";
        renderAegisActionPrepCard(cardEl, _aegisRecordToPrep(data.aegis_review, null));
      }
      syncTaskStatus("AWAITING_APPROVAL", {
        message: "Human review required before handoff",
        progress: 85
      });
    } else {
      showApprovalBanner(data);
      syncTaskStatus("AWAITING_APPROVAL", {
        message: `Approval required: ${data.action}`,
        progress: 50
      });
    }
  } else if (eventType === "task.clarification_required") {
    if (TERMINAL_STATUSES.includes(currentTaskStatus) || Date.now() < clarificationJustSubmittedUntil) {
      return;
    }
    showClarificationBanner(data);
    syncTaskStatus("AWAITING_CLARIFICATION", {
      message: "Waiting for your response",
      progress: 40
    });
  } else if (eventType === "task.plan_created") {
    hideClarificationBanner();
    renderPlan(data.plan, data.understanding);
    updateCompactStatus({
      status: "PLAN_READY",
      message: "Plan created",
      progress: 25
    });
  } else if (eventType === "step.started") {
    const stepObj = data.step || {};
    const seq = stepObj.sequence ?? data.sequence;
    const actionType = stepObj.action_type || data.action_type || "action";
    if (actionType === "clarify_intent") return;
    updateBrowserIndicator("active");
    if (typeof updateMissionInspector === "function") updateMissionInspector(data);
    const summaryText = stepObj.action_summary || data.summary || (seq ? `Step ${seq}: ${actionType}` : String(actionType));
    const stepMsg = (stepObj.action_type === "navigate" || data.action === "navigate")
      ? summaryText.replace("Navigating to ", "")
      : summaryText;
    const urlEl = document.getElementById("browserUrlDisplay");
    if (urlEl && stepMsg) urlEl.innerText = stepMsg;
    appendTimelineStep({
      step_id: stepObj.step_id || (seq ? `seq_${seq}` : undefined),
      sequence: seq || 1,
      action_type: actionType,
      action_summary: summaryText,
      status: "running",
    });
    updateCompactStatus({
      status: "EXECUTING",
      message: summaryText,
      progress: data.progress || 0
    });
  } else if (eventType === "step.completed") {
    appendTimelineStep(data.step, data.verification);
    updateBrowserIndicator("active");
    if (data.step && data.step.screenshot_path) {
      updateBrowserPreview(data.step.screenshot_path);
    }
    const seq = data.step?.sequence;
    const summary = data.step?.action_summary || "Step completed";
    updateCompactStatus({
      status: "EXECUTING",
      message: seq ? `Step ${seq} completed: ${summary}` : summary,
      progress: data.progress || 0
    });
  } else if (eventType === "step.failed") {
    const stepObj = data.step || {};
    appendTimelineStep({
      ...stepObj,
      status: "failed",
      action_summary: stepObj.action_summary || data.error || "Step failed",
    });
  } else if (eventType === "task.replanning" || eventType === "recovery.attempted") {
    appendTimelineStep({
      step_id: `retry_${Date.now()}`,
      sequence: "•",
      action_type: "recovery",
      action_summary: data.message || "Recovering and adjusting plan",
      status: "retrying",
    });
  } else if (eventType === "evidence.added") {
    appendEvidence(data.evidence);
    updateCompactStatus({
      status: "EXECUTING",
      message: `Evidence collected: ${data.evidence?.source_title || 'source'}`,
      progress: data.progress || 0
    });
  } else if (eventType === "subtask.started") {
    markSubtaskInProgress(data.subtask_id);
    updateCompactStatus({
      status: "EXECUTING",
      message: `Starting subtask ${data.subtask_id}`,
      progress: data.progress || 0
    });
  } else if (eventType === "research.planned") {
    updateResearchProgress(`Planned ${data.target_urls ? data.target_urls.length : 0} source(s) to inspect…`);
    updateCompactStatus({
      status: "PLANNING",
      message: `Planning research across ${data.target_urls?.length || 0} sources`,
      progress: 10
    });
  } else if (eventType === "research.source_retrieved") {
    appendLiveResearchSource(data);
    if (data.url) {
      document.getElementById("browserUrlDisplay").innerText = data.url;
    }
    updateResearchProgress(`Retrieved: ${data.title} (${data.status})`);
    updateCompactStatus({
      status: "EXECUTING",
      message: `Source retrieved: ${data.title}`,
      progress: data.progress || 0
    });
  } else if (eventType === "research.claims_verified") {
    updateResearchProgress(`Verified ${data.claim_count} claim(s); detected ${data.contradiction_count} contradiction(s).`);
    updateCompactStatus({
      status: "EXECUTING",
      message: `Verifying claims… (${data.claim_count} verified, ${data.contradiction_count} contradictions)`,
      progress: data.progress || 70
    });
  } else if (eventType === "research.report_generated") {
    if (activeResearchTaskId) {
      loadResearchReport(activeResearchTaskId);
    }
    updateCompactStatus({
      status: "COMPLETED",
      message: "Research report generated",
      progress: 100
    });
  } else if (eventType === "research.deliverable_generated") {
    const progressEl = document.getElementById("deliverableProgress");
    if (progressEl) {
      progressEl.innerText = `Deliverable generated: ${data.format.toUpperCase()} (${data.file_size_bytes} bytes)`;
      setTimeout(() => { progressEl.innerText = ""; }, 3000);
    }
  } else if (eventType === "verdict.final") {
    handleVerdictFinal(data);
    // Update status based on verdict
    updateCompactStatus({
      status: data.satisfied ? "COMPLETED" : "FAILED",
      message: data.satisfied ? "Goal satisfied" : "Goal not satisfied",
      progress: 100
    });
  } else if (eventType === "goal_integrity.recovery_hint") {
    handleGoalIntegrityRecoveryHint(data);
    updateCompactStatus({
      status: "REPLANNING",
      message: "Goal integrity issue detected, replanning…",
      progress: 50
    });
  } else if (eventType === "task.reconciliation_required") {
    handleTaskReconciliationRequired(data);
    updateCompactStatus({
      status: "RECONCILIATION_REQUIRED",
      message: "Goal reconciliation required",
      progress: 50
    });
  } else if (eventType === "task.paused") {
    updateCompactStatus({
      status: "PAUSED_BY_USER",
      message: data.message || "Task paused by user",
      progress: data.progress || 0
    });
  } else if (eventType === "task.resumed") {
    updateCompactStatus({
      status: "EXECUTING",
      message: data.message || "Task resumed",
      progress: data.progress || 0
    });
  } else if (eventType === "task.cancelled") {
    updateCompactStatus({
      status: "CANCELLED",
      message: data.message || "Task cancelled",
      progress: 100
    });
  }

  // Part F: Render unified structured result card when provided for terminal states
  if (data && data.structured_result && data.status !== "AWAITING_CONFIRMATION" && data.status !== "AWAITING_APPROVAL") {
    renderStructuredResultCard(data.structured_result);
  }
}

function _renderDeliverableBlock(container, d) {
  if (!d || !d.type) return false;
  if (d.type === "clarification" && d.question && currentTaskStatus !== "CANCELLED") {
    const box = document.createElement("div");
    box.className = "card clarification-card";
    box.style.cssText = "padding:16px;border-radius:14px;border:1px solid var(--accent-purple, #8B5CF6);background:var(--surface-elevated, #f8fafc);display:flex;flex-direction:column;gap:10px;";
    box.innerHTML = `
      <div style="font-weight:700;color:var(--text-primary);">Clarification Needed</div>
      <div style="font-size:14px;color:var(--text-primary);">${escapeHtml(d.question)}</div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
        <input type="text" id="clarificationAnswerInput" class="setting-input" placeholder="Provide missing details (e.g. Delhi to Tokyo next month)..." style="flex:1;min-width:240px;" />
        <button type="button" id="clarificationSubmitBtn" class="btn btn-primary">Continue Task</button>
        <button type="button" id="clarificationCancelBtn" class="btn btn-secondary">Cancel</button>
      </div>
      <div id="clarificationFeedback" style="font-size:12px;color:var(--text-secondary);display:none;"></div>
    `;
    const inp = box.querySelector("#clarificationAnswerInput");
    const subBtn = box.querySelector("#clarificationSubmitBtn");
    const canBtn = box.querySelector("#clarificationCancelBtn");
    const fb = box.querySelector("#clarificationFeedback");
    subBtn.disabled = true;
    inp.addEventListener("input", () => {
      subBtn.disabled = !inp.value.trim();
    });

    const submitClarification = async () => {
      const val = (inp.value || "").trim();
      if (!val || !activeTaskId) return;
      subBtn.disabled = true;
      canBtn.disabled = true;
      fb.style.display = "block";
      fb.textContent = "Resuming task with your clarification…";
      try {
        const res = await fetch(`/api/tasks/${encodeURIComponent(activeTaskId)}/clarify`, {
          method: "POST",
          headers: getAuthHeaders({ "Content-Type": "application/json" }),
          credentials: "include",
          body: JSON.stringify({ answer: val }),
        });
        if (!res.ok) {
          const err = await res.json().catch(() => ({}));
          fb.textContent = err.detail || "Could not submit clarification.";
          subBtn.disabled = false;
          canBtn.disabled = false;
          return;
        }
        finalResultRendered = false;
        clarificationJustSubmittedUntil = Date.now() + 12000;
        syncTaskStatus("PLANNING", { message: "Resuming task with your clarification…", progress: 15 });
        if (typeof connectTaskWebSocket === "function") connectTaskWebSocket(activeTaskId);
        startTaskPolling(activeTaskId, { ignoreWaitingUntil: clarificationJustSubmittedUntil });
      } catch (e) {
        fb.textContent = "Network error while resuming task.";
        subBtn.disabled = false;
        canBtn.disabled = false;
      }
    };
    subBtn.addEventListener("click", submitClarification);
    inp.addEventListener("keydown", (e) => { if (e.key === "Enter" && inp.value.trim()) { e.preventDefault(); submitClarification(); } });
    canBtn.addEventListener("click", async () => {
      if (!activeTaskId) return;
      const tidCancel = activeTaskId;
      subBtn.disabled = true;
      canBtn.disabled = true;
      stopTaskPolling();
      await fetch(`/api/tasks/${encodeURIComponent(tidCancel)}/clarify`, {
        method: "POST",
        headers: getAuthHeaders({ "Content-Type": "application/json" }),
        credentials: "include",
        body: JSON.stringify({ answer: "__cancel__", clarification_data: { cancel: true } }),
      }).catch(() => {});
      syncTaskStatus("CANCELLED", { message: "Task cancelled", progress: 100, browserLabel: "Cancelled" });
      const titleEl = document.getElementById("srcTitle");
      const durEl = document.getElementById("srcDuration");
      renderStructuredResultCard({
        task_id: tidCancel,
        status: "Cancelled",
        title: (titleEl && titleEl.textContent) || "Task Cancelled",
        summary: "Task cancelled by user before execution.",
        duration_ms: 0,
        deliverable: null,
        sources: [],
        files: [],
        verification_checks: [],
      });
    });
    container.appendChild(box);
    return true;
  }
  if (d.type === "mixed_domain" && Array.isArray(d.sections)) {
    const wrap = document.createElement("div");
    wrap.style.cssText = "display:flex;flex-direction:column;gap:14px;";
    d.sections.forEach((sec) => {
      const box = document.createElement("div");
      box.className = "card";
      box.style.cssText = "padding:14px 16px;border-radius:14px;border:1px solid var(--border-color, #e2e8f0);";
      const h = document.createElement("h4");
      h.style.cssText = "margin:0 0 8px 0;font-size:14.5px;";
      h.textContent = sec.heading || sec.sub_goal || "Sub-objective";
      box.appendChild(h);
      if (sec.deliverable && _renderDeliverableBlock(box, sec.deliverable)) {
        // rendered sub-deliverable
      } else if (sec.summary) {
        const p = document.createElement("p");
        p.style.margin = "0";
        p.textContent = sec.summary;
        box.appendChild(p);
      }
      wrap.appendChild(box);
    });
    container.appendChild(wrap);
    return true;
  }
  if (d.type === "markdown" && d.content) {
    const mdDiv = document.createElement("div");
    mdDiv.className = "chat-markdown";
    mdDiv.innerHTML = renderSafeMarkdown(d.content);
    container.appendChild(mdDiv);
    return true;
  }
  if (d.type === "failure_summary") {
    const box = document.createElement("div");
    box.className = "htl-empty-box";
    const ext = Array.isArray(d.external_search_links) ? d.external_search_links : [];
    box.innerHTML = `
      ${d.understood ? `<div><strong>Understood:</strong> ${escapeHtml(d.understood)}</div>` : ""}
      ${d.attempted ? `<div style="margin-top:4px;"><strong>Attempted:</strong> ${escapeHtml(d.attempted)}</div>` : ""}
      ${d.reason ? `<div style="margin-top:4px;"><strong>Why it stopped:</strong> ${escapeHtml(d.reason)}</div>` : ""}
      ${ext.length ? `<div style="margin-top:8px;"><strong>Alternative sources:</strong><ul class="htl-ext-links">${ext.map((l) => `<li><a href="${escapeHtml(l.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(l.title || l.url)}</a></li>`).join("")}</ul></div>` : ""}
    `;
    container.appendChild(box);
    return true;
  }
  if (d.type === "entity_cards" && Array.isArray(d.items) && d.items.length > 0) {
    const h4 = document.createElement("h4");
    const et = d.entity_type ? `${d.entity_type.charAt(0).toUpperCase() + d.entity_type.slice(1)}s` : "Results";
    h4.textContent = d.title || `Verified ${et}`;
    const grid = document.createElement("div");
    grid.className = "src-cards-grid";
    d.items.forEach((item, idx) => {
      const card = document.createElement("div");
      card.className = "src-entity-card";
      const urlVal = item.link || item.source_url || item.url || "";
      let hostVal = "";
      try { if (urlVal) hostVal = new URL(urlVal).hostname.replace(/^www\./, ""); } catch (e) {}
      const head = document.createElement("div");
      head.className = "src-entity-card-head";
      const titleEl = document.createElement("div");
      titleEl.className = "src-entity-title";
      titleEl.textContent = `${idx + 1}. ${item.name || item.text || "Result"}`;
      head.appendChild(titleEl);
      if (item.platform || hostVal) {
        const domEl = document.createElement("span");
        domEl.className = "src-entity-domain";
        domEl.textContent = item.platform || hostVal;
        head.appendChild(domEl);
      }
      card.appendChild(head);

      if (item.image && /^https?:\/\//i.test(item.image)) {
        const img = document.createElement("img");
        img.src = item.image;
        img.alt = item.name || item.text || "Item image";
        img.loading = "lazy";
        img.style.cssText = "width:100%;max-height:130px;object-fit:contain;border-radius:8px;margin:6px 0;background:#f8fafc;";
        img.onerror = () => { img.style.display = "none"; };
        card.appendChild(img);
      }

      const pills = document.createElement("div");
      pills.className = "entity-meta-pills";
      const etype = d.entity_type || item.entity_type || "generic";
      const pillSpecs = [];
      if (etype === "course") {
        if (item.free_status) pillSpecs.push({ label: item.free_status, cls: item.free_status.toLowerCase().includes("trial") ? "pill-gray" : "pill-green" });
        if (item.duration) pillSpecs.push({ label: item.duration, cls: "pill-purple" });
      } else if (etype === "product" || etype === "hotel") {
        if (item.price) pillSpecs.push({ label: item.price, cls: "pill-blue" });
        if (item.brand) pillSpecs.push({ label: item.brand, cls: "pill-gray" });
        if (item.availability) pillSpecs.push({ label: item.availability, cls: "pill-green" });
      } else if (etype === "flight") {
        if (item.price) pillSpecs.push({ label: item.price, cls: "pill-blue" });
        if (item.timing) pillSpecs.push({ label: item.timing, cls: "pill-gray" });
      }
      pillSpecs.forEach((p) => {
        const sp = document.createElement("span");
        sp.className = `entity-meta-pill ${p.cls}`;
        sp.textContent = p.label;
        pills.appendChild(sp);
      });
      if (pills.children.length > 0) card.appendChild(pills);

      const rawDescTxt = item.specs || item.attribution || item.description || "";
      const descTxt = String(rawDescTxt).replace(/#{1,6}\s+/g, "").replace(/\*\*([^*]+)\*\*/g, "$1").replace(/^\s*[-*]\s+/gm, "").trim();
      if (descTxt) {
        const descEl = document.createElement("div");
        descEl.className = "src-entity-desc";
        descEl.textContent = descTxt;
        card.appendChild(descEl);
      }
      if (urlVal) {
        const actRow = document.createElement("div");
        actRow.style.cssText = "display:flex;align-items:center;justify-content:space-between;gap:8px;margin-top:6px;flex-wrap:wrap;";
        const a = document.createElement("a");
        a.className = "src-entity-link";
        a.href = urlVal;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.textContent = d.entity_type === "course" ? "Open Course →" : (d.entity_type === "product" ? "View Product →" : "Open Source →");
        actRow.appendChild(a);
        if (d.entity_type === "product" && activeTaskId) {
          const revBtn = document.createElement("button");
          revBtn.type = "button";
          revBtn.className = "btn btn-sm btn-secondary";
          revBtn.textContent = "Review Product";
          revBtn.addEventListener("click", () => {
            renderAegisActionPrepCard(container, {
              category: "shopping",
              state: "READY_FOR_REVIEW",
              title: item.name || item.text || "Product",
              variant: item.specs || item.brand || "Standard",
              seller: item.seller || item.platform || "Official Retailer",
              quantity: 1,
              price: item.price || "Check listing",
              delivery: "Verify on retailer checkout",
              taxes: "Verify on retailer checkout",
              estimated_total: item.price || "Check listing",
              official_url: u,
              verified_at: new Date().toLocaleTimeString(),
            });
          });
          actRow.appendChild(revBtn);
        }
        card.appendChild(actRow);
      }
      grid.appendChild(card);
    });
    container.appendChild(h4);
    container.appendChild(grid);
    if (d.recommendation) {
      const recBox = document.createElement("div");
      recBox.className = "src-exec-summary";
      recBox.style.background = "#eff6ff";
      recBox.style.borderColor = "#bfdbfe";
      recBox.style.color = "#1e3a8a";
      recBox.textContent = d.recommendation;
      container.appendChild(recBox);
    }
    if (d.comparison_table && Array.isArray(d.comparison_table.headers) && Array.isArray(d.comparison_table.rows)) {
      const tblWrap = document.createElement("div");
      tblWrap.style.cssText = "overflow-x:auto;margin-top:14px;";
      const tbl = document.createElement("table");
      tbl.className = "src-comparison-table";
      const thead = document.createElement("thead");
      const htr = document.createElement("tr");
      d.comparison_table.headers.forEach((hd) => {
        const th = document.createElement("th");
        th.textContent = String(hd);
        htr.appendChild(th);
      });
      thead.appendChild(htr);
      tbl.appendChild(thead);
      const tbody = document.createElement("tbody");
      d.comparison_table.rows.forEach((rw) => {
        const tr = document.createElement("tr");
        rw.forEach((cell) => {
          const td = document.createElement("td");
          td.textContent = String(cell ?? "");
          tr.appendChild(td);
        });
        tbody.appendChild(tr);
      });
      tbl.appendChild(tbody);
      tblWrap.appendChild(tbl);
      container.appendChild(tblWrap);
    }
    return true;
  }
  if ((d.type === "list_records" || d.type === "numbered_list" || d.type === "bullet_list" || d.type === "search_results") && Array.isArray(d.items) && d.items.length > 0) {
    const h4 = document.createElement("h4");
    h4.textContent = d.title || "Extracted Results";
    const hasRichLinks = d.items.some((it) => it && typeof it === "object" && (it.link || it.source_url || it.url));
    if (hasRichLinks && d.type !== "bullet_list") {
      const grid = document.createElement("div");
      grid.className = "src-cards-grid";
      d.items.forEach((item, idx) => {
        const card = document.createElement("div");
        card.className = "src-entity-card";
        const urlVal = item.link || item.source_url || item.url || "";
        let hostVal = "";
        try { if (urlVal) hostVal = new URL(urlVal).hostname.replace(/^www\./, ""); } catch (e) {}
        const head = document.createElement("div");
        head.className = "src-entity-card-head";
        const titleEl = document.createElement("div");
        titleEl.className = "src-entity-title";
        titleEl.textContent = `${idx + 1}. ${item.title || item.text || "Result"}`;
        head.appendChild(titleEl);
        if (hostVal) {
          const domEl = document.createElement("span");
          domEl.className = "src-entity-domain";
          domEl.textContent = hostVal;
          head.appendChild(domEl);
        }
        card.appendChild(head);

      if (item.image && /^https?:\/\//i.test(item.image)) {
        const img = document.createElement("img");
        img.src = item.image;
        img.alt = item.name || item.text || "Item image";
        img.loading = "lazy";
        img.style.cssText = "width:100%;max-height:130px;object-fit:contain;border-radius:8px;margin:6px 0;background:#f8fafc;";
        img.onerror = () => { img.style.display = "none"; };
        card.appendChild(img);
      }
        const descTxt = item.description || item.attribution || "";
        if (descTxt) {
          const descEl = document.createElement("div");
          descEl.className = "src-entity-desc";
          descEl.textContent = descTxt;
          card.appendChild(descEl);
        }
        if (urlVal) {
          const a = document.createElement("a");
          a.className = "src-entity-link";
          a.href = urlVal;
          a.target = "_blank";
          a.rel = "noopener noreferrer";
          a.textContent = "Open Source →";
          card.appendChild(a);
        }
        grid.appendChild(card);
      });
      container.appendChild(h4);
      container.appendChild(grid);
      return true;
    }
    const listEl = document.createElement(d.type === "bullet_list" ? "ul" : "ol");
    listEl.className = d.type === "bullet_list" ? "src-bullet-list" : "src-numbered-list";
    d.items.forEach((item) => {
      const li = document.createElement("li");
      const textVal = typeof item === "string" ? item : (item.text || "");
      const quoteEl = document.createElement("div");
      quoteEl.className = "src-item-text";
      quoteEl.textContent = textVal;
      li.appendChild(quoteEl);
      if (item && typeof item === "object" && item.attribution) {
        const attrEl = document.createElement("div");
        attrEl.className = "src-item-attr";
        attrEl.textContent = `— ${item.attribution}`;
        li.appendChild(attrEl);
      }
      listEl.appendChild(li);
    });
    container.appendChild(h4);
    container.appendChild(listEl);
    return true;
  }
  if (d.type === "research_report") {
    const cleanMd = (t) => String(t || "").replace(/#{1,6}\s+/g, "").replace(/\*\*([^*]+)\*\*/g, "$1").trim();
    const wrap = document.createElement("div");
    wrap.className = "src-research-report";
    if (d.title) {
      const h4 = document.createElement("h4");
      h4.textContent = cleanMd(d.title);
      wrap.appendChild(h4);
    }
    if (d.executive_summary) {
      const execP = document.createElement("p");
      execP.className = "src-research-exec";
      execP.textContent = cleanMd(d.executive_summary);
      wrap.appendChild(execP);
    }
    if (Array.isArray(d.sections)) {
      d.sections.forEach((sec) => {
        if (!sec || (!sec.heading && (!Array.isArray(sec.bullets) || sec.bullets.length === 0))) return;
        const secDiv = document.createElement("div");
        secDiv.className = "src-research-section";
        if (sec.heading) {
          const sh = document.createElement("h5");
          sh.textContent = cleanMd(sec.heading);
          secDiv.appendChild(sh);
        }
        if (Array.isArray(sec.bullets) && sec.bullets.length > 0) {
          const ul = document.createElement("ul");
          sec.bullets.forEach((b) => {
            const li = document.createElement("li");
            li.textContent = cleanMd(b);
            ul.appendChild(li);
          });
          secDiv.appendChild(ul);
        }
        wrap.appendChild(secDiv);
      });
    }
    if ((Array.isArray(d.advantages) && d.advantages.length > 0) || (Array.isArray(d.disadvantages) && d.disadvantages.length > 0)) {
      const pcGrid = document.createElement("div");
      pcGrid.className = "src-pros-cons-grid";
      if (Array.isArray(d.advantages) && d.advantages.length > 0) {
        const advBox = document.createElement("div");
        advBox.className = "src-pros-box";
        advBox.innerHTML = "<h5>Advantages</h5>";
        const ul = document.createElement("ul");
        d.advantages.forEach((a) => { const li = document.createElement("li"); li.textContent = cleanMd(a); ul.appendChild(li); });
        advBox.appendChild(ul);
        pcGrid.appendChild(advBox);
      }
      if (Array.isArray(d.disadvantages) && d.disadvantages.length > 0) {
        const disBox = document.createElement("div");
        disBox.className = "src-cons-box";
        disBox.innerHTML = "<h5>Disadvantages</h5>";
        const ul = document.createElement("ul");
        d.disadvantages.forEach((a) => { const li = document.createElement("li"); li.textContent = cleanMd(a); ul.appendChild(li); });
        disBox.appendChild(ul);
        pcGrid.appendChild(disBox);
      }
      wrap.appendChild(pcGrid);
    }
    if (d.comparison_table && Array.isArray(d.comparison_table.headers) && Array.isArray(d.comparison_table.rows)) {
      const tblWrap = document.createElement("div");
      tblWrap.style.cssText = "overflow-x:auto;margin-top:12px;";
      const tbl = document.createElement("table");
      tbl.className = "src-comparison-table";
      const thead = document.createElement("thead");
      const htr = document.createElement("tr");
      d.comparison_table.headers.forEach((hd) => { const th = document.createElement("th"); th.textContent = String(hd); htr.appendChild(th); });
      thead.appendChild(htr);
      tbl.appendChild(thead);
      const tbody = document.createElement("tbody");
      d.comparison_table.rows.forEach((rw) => {
        const tr = document.createElement("tr");
        (Array.isArray(rw) ? rw : []).forEach((cell) => { const td = document.createElement("td"); td.textContent = cleanMd(cell); tr.appendChild(td); });
        tbody.appendChild(tr);
      });
      tbl.appendChild(tbody);
      tblWrap.appendChild(tbl);
      wrap.appendChild(tblWrap);
    }
    if (d.conclusion) {
      const conc = document.createElement("p");
      conc.className = "src-conclusion";
      conc.textContent = cleanMd(d.conclusion);
      wrap.appendChild(conc);
    }
    if (Array.isArray(d.citations) && d.citations.length > 0) {
      const citBox = document.createElement("div");
      citBox.className = "src-research-citations";
      citBox.innerHTML = "<h5>Inline Citations</h5>";
      const ul = document.createElement("ul");
      d.citations.forEach((c) => {
        const li = document.createElement("li");
        const a = document.createElement("a");
        a.href = c.url || "#";
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.textContent = `[${c.index || ""}] ${c.title || c.url || "Source"}`;
        li.appendChild(a);
        ul.appendChild(li);
      });
      citBox.appendChild(ul);
      wrap.appendChild(citBox);
    }
    container.appendChild(wrap);
    return true;
  }
  if ((d.type === "table" || d.type === "comparison") && Array.isArray(d.headers) && Array.isArray(d.rows)) {
    const h4 = document.createElement("h4");
    h4.textContent = d.title || (d.type === "comparison" ? "Comparison" : "Results Table");
    const wrap = document.createElement("div");
    wrap.className = "src-table-wrap";
    const table = document.createElement("table");
    table.className = "src-fields-table";
    const thead = document.createElement("thead");
    const htr = document.createElement("tr");
    d.headers.forEach((h) => {
      const th = document.createElement("th");
      th.textContent = String(h || "");
      htr.appendChild(th);
    });
    thead.appendChild(htr);
    table.appendChild(thead);
    const tbody = document.createElement("tbody");
    d.rows.forEach((row) => {
      const tr = document.createElement("tr");
      (Array.isArray(row) ? row : []).forEach((cell) => {
        const td = document.createElement("td");
        td.textContent = String(cell ?? "");
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    wrap.appendChild(table);
    container.appendChild(h4);
    container.appendChild(wrap);
    if (d.conclusion) {
      const conc = document.createElement("p");
      conc.className = "src-conclusion";
      conc.textContent = d.conclusion;
      container.appendChild(conc);
    }
    return true;
  }
  if (d.type === "steps" && Array.isArray(d.items) && d.items.length > 0) {
    const h4 = document.createElement("h4");
    h4.textContent = d.title || "Step-by-Step Guide";
    const ol = document.createElement("ol");
    ol.className = "src-ordered-steps";
    d.items.forEach((st) => {
      const li = document.createElement("li");
      const titleSpan = document.createElement("strong");
      titleSpan.textContent = st.title || "";
      li.appendChild(titleSpan);
      if (st.detail) {
        const p = document.createElement("div");
        p.className = "src-step-detail";
        p.textContent = st.detail;
        li.appendChild(p);
      }
      ol.appendChild(li);
    });
    container.appendChild(h4);
    container.appendChild(ol);
    return true;
  }
  if ((d.type === "travel_options" || d.type === "ranked_options") && Array.isArray(d.options || d.items) && (d.options || d.items).length > 0) {
    const h4 = document.createElement("h4");
    h4.textContent = d.title || "Available Options";
    container.appendChild(h4);
    const list = document.createElement("div");
    list.className = "src-ranked-options";
    (d.options || d.items).forEach((opt, idx) => {
      const card = document.createElement("div");
      card.className = "src-option-card";
      const head = document.createElement("div");
      head.innerHTML = `<strong>#${idx + 1} ${escapeHtml(opt.airline || opt.name || opt.title || "Option")}</strong>` +
        (opt.price ? ` <span class="src-option-price">${escapeHtml(opt.price)}</span>` : "");
      card.appendChild(head);

      if (item.image && /^https?:\/\//i.test(item.image)) {
        const img = document.createElement("img");
        img.src = item.image;
        img.alt = item.name || item.text || "Item image";
        img.loading = "lazy";
        img.style.cssText = "width:100%;max-height:130px;object-fit:contain;border-radius:8px;margin:6px 0;background:#f8fafc;";
        img.onerror = () => { img.style.display = "none"; };
        card.appendChild(img);
      }
      const details = [opt.route, opt.departure && opt.arrival ? `${opt.departure} → ${opt.arrival}` : "", opt.duration, opt.stops]
        .filter(Boolean).join(" • ");
      if (details) {
        const metaEl = document.createElement("div");
        metaEl.className = "src-step-detail";
        metaEl.textContent = details;
        card.appendChild(metaEl);
      }
      if (opt.url || opt.source_url) {
        const a = document.createElement("a");
        a.href = opt.url || opt.source_url;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.textContent = "Source";
        card.appendChild(a);
      }
      list.appendChild(card);
    });
    container.appendChild(list);
    return true;
  }
  if (d.type === "hotel_results") {
    const st = d.stay || {};
    const allHotels = Array.isArray(d.hotels) ? d.hotels : (Array.isArray(d.items) ? d.items : []);
    const wrap = document.createElement("div");
    wrap.className = "htl-dashboard";

    const banner = document.createElement("div");
    banner.className = "htl-stay-banner";
    const dateSpan = st.check_in ? `${st.check_in}${st.check_out ? ` → ${st.check_out}` : ""}` : "Flexible dates";
    const budScope = st.budget_scope === "total" ? "total stay" : "/ night";
    banner.innerHTML = `
      <div class="htl-stay-main">
        <span class="htl-city">🏨 ${escapeHtml(st.destination || "Hotel Search")}</span>
        ${st.hotel_category ? `<span class="htl-cat-badge">${escapeHtml(st.hotel_category)}</span>` : ""}
      </div>
      <div class="htl-stay-meta">
        <span>Dates: <strong>${escapeHtml(dateSpan)}</strong>${st.nights ? ` (${escapeHtml(String(st.nights))} night${st.nights > 1 ? "s" : ""}${st.is_default_nights ? " default" : ""})` : ""}</span>
        <span>${escapeHtml(String(st.guests || 2))} Guests${st.is_default_guests ? " (default)" : ""} • ${escapeHtml(String(st.rooms || 1))} Room</span>
        ${st.max_budget ? `<span>Budget: <strong>≤ ${escapeHtml(String(st.currency || "INR"))} ${escapeHtml(String(st.max_budget))} ${escapeHtml(budScope)}</strong></span>` : ""}
      </div>
    `;
    wrap.appendChild(banner);

    if (d.cheapest_name || d.top_rated_name) {
      const hi = document.createElement("div");
      hi.className = "htl-highlights";
      if (d.cheapest_name) {
        hi.innerHTML += `<span class="htl-pill htl-pill-best">Best Value: <strong>${escapeHtml(d.cheapest_name)}</strong> (${escapeHtml(d.cheapest_price || "—")})</span>`;
      }
      if (d.top_rated_name) {
        hi.innerHTML += `<span class="htl-pill htl-pill-rate">Top Rated: <strong>${escapeHtml(d.top_rated_name)}</strong> (${escapeHtml(String(d.top_rated_score || "—"))})</span>`;
      }
      wrap.appendChild(hi);
    }

    const ctrlBar = document.createElement("div");
    ctrlBar.className = "htl-controls";
    const uniqueAmens = Array.from(new Set(allHotels.flatMap((h) => Array.isArray(h.amenities) ? h.amenities : []))).slice(0, 8);
    const hasRatings = allHotels.some((h) => Boolean(h.guest_rating));
    ctrlBar.innerHTML = `
      ${allHotels.length >= 2 ? `<label class="htl-ctrl-lbl">Sort:
        <select class="htl-select" data-htl-sort>
          <option value="default">Relevance</option>
          <option value="price_asc">Price: Low to High</option>
          ${hasRatings ? `<option value="rating_desc">Rating: High to Low</option>` : ""}
        </select>
      </label>` : ""}
      ${uniqueAmens.length ? `<label class="htl-ctrl-lbl">Amenity:
        <select class="htl-select" data-htl-amen>
          <option value="all">All Amenities</option>
          ${uniqueAmens.map((a) => `<option value="${escapeHtml(a)}">${escapeHtml(a)}</option>`).join("")}
        </select>
      </label>` : ""}
    `;
    if (ctrlBar.innerHTML.trim()) wrap.appendChild(ctrlBar);

    const listEl = document.createElement("div");
    listEl.className = "htl-cards-list";
    wrap.appendChild(listEl);

    const parsePrice = (p) => {
      const m = String(p || "").replace(/,/g, "").match(/\d+(?:\.\d+)?/);
      return m ? parseFloat(m[0]) : 9999999;
    };
    const parseRating = (r) => {
      const m = String(r || "").match(/(\d+(?:\.\d+)?)/);
      return m ? parseFloat(m[1]) : 0;
    };

    const renderHotelList = () => {
      const sortMode = ctrlBar.querySelector("[data-htl-sort]")?.value || "default";
      const amenFilter = ctrlBar.querySelector("[data-htl-amen]")?.value || "all";
      let filtered = allHotels.slice();
      if (amenFilter !== "all") {
        filtered = filtered.filter((h) => Array.isArray(h.amenities) && h.amenities.includes(amenFilter));
      }
      if (sortMode === "price_asc") {
        filtered.sort((a, b) => parsePrice(a.price) - parsePrice(b.price));
      } else if (sortMode === "rating_desc") {
        filtered.sort((a, b) => parseRating(b.guest_rating) - parseRating(a.guest_rating));
      }

      listEl.innerHTML = "";
      if (!filtered.length) {
        const ext = Array.isArray(d.external_search_links) ? d.external_search_links : [];
        const emptyDiv = document.createElement("div");
        emptyDiv.className = "htl-empty-box";
        emptyDiv.innerHTML = `
          <div>No verified hotel listings matched your constraints without fabricating availability.</div>
          ${ext.length ? `<ul class="htl-ext-links">${ext.map((l) => `<li><a href="${escapeHtml(l.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(l.title || l.url)}</a></li>`).join("")}</ul>` : ""}
        `;
        listEl.appendChild(emptyDiv);
        return;
      }

      filtered.forEach((h) => {
        const card = document.createElement("div");
        card.className = "htl-card";
        const amens = Array.isArray(h.amenities) && h.amenities.length ? h.amenities : [];
        const amenChips = amens.map((a) => `<span class="htl-amen-chip">${escapeHtml(a)}</span>`).join("");
        const ratingBadge = h.guest_rating ? `<span class="htl-rating-badge">★ ${escapeHtml(String(h.guest_rating))}${h.review_count ? ` (${escapeHtml(String(h.review_count))})` : ""}</span>` : "";
        const starText = h.star_category ? `<span class="htl-star-tag">${escapeHtml(String(h.star_category))}</span>` : "";
        const srcHref = h.link || h.source_url || "#";
        const extraBits = [
          h.room_type ? escapeHtml(h.room_type) : "",
          h.breakfast_status && h.breakfast_status !== "Unverified" ? `Breakfast: ${escapeHtml(h.breakfast_status)}` : "",
          h.cancellation_policy ? escapeHtml(h.cancellation_policy) : "",
          h.taxes_status ? escapeHtml(h.taxes_status) : "",
          h.landmark_distance ? escapeHtml(h.landmark_distance) : "",
        ].filter(Boolean).join(" • ");
        const perNightLbl = h.price_indicative ? "indicative / night" : "/ night";
        card.innerHTML = `
          <div class="htl-card-left">
            <div class="htl-name-row">
              <span class="htl-name">${escapeHtml(h.name || "Hotel")}</span>
              ${starText}
            </div>
            <div class="htl-loc">${escapeHtml(h.location || st.destination || "")}${h.platform ? ` • <span>${escapeHtml(h.platform)}</span>` : ""}</div>
            ${extraBits ? `<div class="htl-loc">${extraBits}</div>` : ""}
            ${amenChips ? `<div class="htl-amen-row">${amenChips}</div>` : ""}
          </div>
          <div class="htl-card-right">
            ${h.image ? `<img src="${escapeHtml(h.image)}" alt="${escapeHtml(h.name || "Hotel")}" style="width:96px;height:64px;object-fit:cover;border-radius:8px;margin-bottom:4px;" onerror="this.style.display='none'" />` : ""}
            <div class="htl-price">${escapeHtml(h.price || "Check listing")}<span class="htl-per-night"> ${perNightLbl}</span></div>
            ${h.total_price ? `<div class="htl-total-price">Est. total: ${escapeHtml(h.total_price)}</div>` : ""}
            <div class="htl-meta-right">${ratingBadge}</div>
            ${srcHref.startsWith("http") ? `<a class="htl-src-link" href="${escapeHtml(srcHref)}" target="_blank" rel="noopener noreferrer">View Listing ↗</a>` : ""}
            ${activeTaskId ? `<button type="button" class="btn btn-sm btn-secondary" data-htl-rev>Review Stay</button>` : ""}
          </div>
        `;
        const revHBtn = card.querySelector("[data-htl-rev]");
        if (revHBtn) {
          revHBtn.addEventListener("click", () => {
            renderAegisActionPrepCard(wrap, {
              category: "hotel",
              state: "READY_FOR_REVIEW",
              title: h.name || "Hotel",
              dates: st.check_in && st.check_out ? `${st.check_in} → ${st.check_out}` : (st.check_in || "Flexible"),
              guests: `${st.guests || 2} guest(s), ${st.rooms || 1} room(s)`,
              room_type: h.room_type || "Standard Room",
              price: h.price_indicative ? `${h.price || "—"} (Indicative)` : (h.price || "—"),
              taxes: h.taxes_status || "Check booking site",
              cancellation: h.cancellation_policy || "Check booking site",
              estimated_total: h.total_price || h.price || "—",
              official_url: srcHref.startsWith("http") ? srcHref : "",
              verified_at: new Date().toLocaleTimeString(),
            });
          });
        }
        listEl.appendChild(card);
      });
    };

    ctrlBar.querySelectorAll("select").forEach((sel) => sel.addEventListener("change", renderHotelList));
    renderHotelList();

    if (d.comparison_table && Array.isArray(d.comparison_table.headers) && Array.isArray(d.comparison_table.rows) && d.comparison_table.rows.length) {
      const tblWrap = document.createElement("div");
      tblWrap.className = "rc-table-wrap";
      const tbl = document.createElement("table");
      tbl.className = "rc-table";
      const thead = document.createElement("thead");
      const trh = document.createElement("tr");
      d.comparison_table.headers.forEach((hd) => {
        const th = document.createElement("th");
        th.textContent = hd;
        trh.appendChild(th);
      });
      thead.appendChild(trh);
      tbl.appendChild(thead);
      const tbody = document.createElement("tbody");
      d.comparison_table.rows.forEach((row) => {
        const tr = document.createElement("tr");
        row.forEach((cell) => {
          const td = document.createElement("td");
          td.textContent = String(cell ?? "—");
          tr.appendChild(td);
        });
        tbody.appendChild(tr);
      });
      tbl.appendChild(tbody);
      tblWrap.appendChild(tbl);
      wrap.appendChild(tblWrap);
    }

    if (d.recommendation) {
      const recBox = document.createElement("div");
      recBox.className = "rc-recommendation-box";
      recBox.textContent = d.recommendation;
      wrap.appendChild(recBox);
    }
    if (d.disclaimer) {
      const disc = document.createElement("div");
      disc.className = "htl-disclaimer";
      disc.textContent = d.disclaimer;
      wrap.appendChild(disc);
    }

    container.appendChild(wrap);
    return true;
  }
  if (d.type === "flight_results") {
    const rt = d.route || {};
    const allFlights = Array.isArray(d.flights) ? d.flights : (Array.isArray(d.items) ? d.items : []);
    const wrap = document.createElement("div");
    wrap.className = "flt-dashboard";

    const banner = document.createElement("div");
    banner.className = "flt-route-banner";
    const origLabel = rt.origin ? `${rt.origin}${rt.origin_code ? ` (${rt.origin_code})` : ""}` : "Origin";
    const destLabel = rt.destination ? `${rt.destination}${rt.dest_code ? ` (${rt.dest_code})` : ""}` : "Destination";
    banner.innerHTML = `
      <div class="flt-route-main">
        <span class="flt-city">${escapeHtml(origLabel)}</span>
        <span class="flt-arrow">✈ →</span>
        <span class="flt-city">${escapeHtml(destLabel)}</span>
      </div>
      <div class="flt-route-meta">
        <span>Date: <strong>${escapeHtml(rt.date || "Flexible")}</strong>${rt.return_date ? ` → ${escapeHtml(rt.return_date)}` : ""}</span>
        <span>${escapeHtml(rt.trip_type || "one-way")} • ${escapeHtml(String(rt.passengers || 1))} Pax • ${escapeHtml(rt.cabin_class || "Economy")}</span>
        ${rt.max_budget ? `<span>Budget: <strong>≤ ${escapeHtml(String(rt.currency || "INR"))} ${escapeHtml(String(rt.max_budget))}</strong></span>` : ""}
      </div>
    `;
    wrap.appendChild(banner);

    if (allFlights.length === 0) {
      const emptyBox = document.createElement("div");
      emptyBox.className = "flt-empty-box";
      emptyBox.innerHTML = `<p>No date-specific individual flight listings with verified fares could be extracted automatically for this route.</p>`;
      const exLinks = Array.isArray(d.external_search_links) ? d.external_search_links : [];
      if (exLinks.length > 0) {
        const ul = document.createElement("ul");
        ul.className = "flt-ext-links";
        exLinks.forEach((lk) => {
          const li = document.createElement("li");
          const a = document.createElement("a");
          a.href = lk.url; a.target = "_blank"; a.rel = "noopener noreferrer";
          a.textContent = lk.title || lk.url;
          li.appendChild(a); ul.appendChild(li);
        });
        emptyBox.appendChild(ul);
      }
      wrap.appendChild(emptyBox);
      container.appendChild(wrap);
      return true;
    }

    const summaryBar = document.createElement("div");
    summaryBar.className = "flt-summary-pills";
    if (d.cheapest_name) summaryBar.innerHTML += `<span class="entity-meta-pill pill-blue">Cheapest: ${escapeHtml(d.cheapest_name)} (${escapeHtml(d.cheapest_price || "")})</span>`;
    if (d.fastest_name) summaryBar.innerHTML += `<span class="entity-meta-pill pill-purple">Fastest: ${escapeHtml(d.fastest_name)} (${escapeHtml(d.fastest_duration || "")})</span>`;
    summaryBar.innerHTML += `<span class="entity-meta-pill pill-green">Direct Flights: ${escapeHtml(String(d.direct_count || 0))}</span>`;
    wrap.appendChild(summaryBar);

    // Interactive client-side Sort & Filter controls (only show controls applicable to retrieved data)
    const airlines = Array.from(new Set(allFlights.map((f) => f.airline).filter(Boolean)));
    const ctrlBar = document.createElement("div");
    ctrlBar.className = "flt-controls";
    const showDurSort = Boolean(d.fastest_name);
    const showStopsFilter = allFlights.length >= 2 && Number(d.direct_count || 0) > 0 && Number(d.direct_count || 0) < allFlights.length;
    const showAirlineFilter = airlines.length >= 2;
    ctrlBar.innerHTML = `
      ${allFlights.length >= 2 ? `<select class="flt-select" id="fltSortSel" aria-label="Sort flights">
        <option value="price">Sort: Price (Low → High)</option>
        ${showDurSort ? `<option value="duration">Sort: Duration (Fastest)</option>` : ""}
      </select>` : ""}
      ${showStopsFilter ? `<select class="flt-select" id="fltStopsSel" aria-label="Filter stops">
        <option value="all">Stops: All</option>
        <option value="direct">Direct / Non-stop Only</option>
      </select>` : ""}
      ${showAirlineFilter ? `<select class="flt-select" id="fltAirlineSel" aria-label="Filter airline">
        <option value="all">Airlines: All</option>
        ${airlines.map((a) => `<option value="${escapeHtml(a)}">${escapeHtml(a)}</option>`).join("")}
      </select>` : ""}
    `;
    if (ctrlBar.innerHTML.trim()) wrap.appendChild(ctrlBar);

    const cardsList = document.createElement("div");
    cardsList.className = "flt-cards-list";
    wrap.appendChild(cardsList);

    const pNum = (p) => { const m = String(p || "").match(/[\d,]+(?:\.\d+)?/); return m ? Number(m[0].replace(/,/g, "")) : 1e12; };
    const dMin = (ds) => { const m = String(ds || "").match(/(\d+)\s*h(?:\s*(\d+)\s*m)?/i); return m ? Number(m[1]) * 60 + Number(m[2] || 0) : 1e6; };

    const renderFlightCards = () => {
      const sortBy = ctrlBar.querySelector("#fltSortSel")?.value || "price";
      const stopsF = ctrlBar.querySelector("#fltStopsSel")?.value || "all";
      const airF = ctrlBar.querySelector("#fltAirlineSel")?.value || "all";
      let list = allFlights.slice();
      if (stopsF === "direct") list = list.filter((f) => /non[- ]?stop|direct/i.test(String(f.stops || "")));
      if (airF !== "all") list = list.filter((f) => f.airline === airF);
      list.sort((a, b) => sortBy === "duration" ? dMin(a.duration) - dMin(b.duration) : pNum(a.price) - pNum(b.price));

      cardsList.innerHTML = "";
      if (list.length === 0) {
        cardsList.innerHTML = `<div class="flt-empty-box">No flights match the selected filters.</div>`;
        return;
      }
      list.forEach((f) => {
        const card = document.createElement("div");
        card.className = "flt-card";
        const u = f.link || f.source_url || "#";
        const fltExtras = [
          f.baggage ? `Baggage: ${escapeHtml(f.baggage)}` : "",
          f.refundability ? escapeHtml(f.refundability) : "",
          f.layover ? `via ${escapeHtml(f.layover)}` : "",
        ].filter(Boolean).join(" • ");
        card.innerHTML = `
          <div class="flt-card-left">
            <div class="flt-airline-name" style="display:flex;align-items:center;gap:6px;">
              ${f.airline_logo ? `<img src="${escapeHtml(f.airline_logo)}" alt="" style="width:18px;height:18px;object-fit:contain;border-radius:3px;" onerror="this.style.display='none'" />` : ""}
              <span>${escapeHtml(f.airline || f.name || "Flight")}</span>
            </div>
            <div class="flt-flight-num">${escapeHtml(f.flight_number || "")} • ${escapeHtml(f.cabin_class || "Economy")}</div>
            ${fltExtras ? `<div class="flt-flight-num">${fltExtras}</div>` : ""}
          </div>
          <div class="flt-card-mid">
            <div class="flt-time-col"><strong>${escapeHtml(f.departure_time || f.timing || "—")}</strong><span>${escapeHtml(f.origin_code || rt.origin_code || "")}</span></div>
            <div class="flt-timeline"><span>${escapeHtml(f.duration || "—")}</span><div class="flt-line"></div><span>${escapeHtml(f.stops || "Unverified")}</span></div>
            <div class="flt-time-col"><strong>${escapeHtml(f.arrival_time || "—")}</strong><span>${escapeHtml(f.dest_code || rt.dest_code || "")}</span></div>
          </div>
          ${f.return_leg ? `<div class="flt-card-mid" style="grid-column:1 / -1;border-top:1px dashed #e2e8f0;padding-top:8px;margin-top:4px;">
            <div style="font-size:11.5px;font-weight:600;color:#475569;">Return ${f.return_leg.return_date ? `(${escapeHtml(f.return_leg.return_date)})` : ""}: ${escapeHtml(f.return_leg.airline || "")} ${escapeHtml(f.return_leg.flight_number || "")}</div>
            <div class="flt-time-col"><strong>${escapeHtml(f.return_leg.departure_time || "—")}</strong><span>${escapeHtml(f.return_leg.origin_code || "")}</span></div>
            <div class="flt-timeline"><span>${escapeHtml(f.return_leg.duration || "—")}</span><div class="flt-line"></div><span>${escapeHtml(f.return_leg.stops || "Unverified")}</span></div>
            <div class="flt-time-col"><strong>${escapeHtml(f.return_leg.arrival_time || "—")}</strong><span>${escapeHtml(f.return_leg.dest_code || "")}</span></div>
          </div>` : ""}
          <div class="flt-card-right">
            <div class="flt-fare">${escapeHtml(f.price || "—")}</div>
            ${f.total_fare ? `<div class="flt-flight-num">${escapeHtml(f.total_fare)}</div>` : ""}
            <a class="src-entity-link" href="${escapeHtml(u)}" target="_blank" rel="noopener noreferrer">View Flight →</a>
            ${activeTaskId ? `<button type="button" class="btn btn-sm btn-secondary" data-flt-rev>Review Flight</button>` : ""}
          </div>
        `;
        const revFBtn = card.querySelector("[data-flt-rev]");
        if (revFBtn) {
          revFBtn.addEventListener("click", () => {
            renderAegisActionPrepCard(wrap, {
              category: "flight",
              state: "READY_FOR_REVIEW",
              title: `${f.airline || "Flight"} ${f.flight_number || f.name || ""}`.trim(),
              route: `${f.origin_code || rt.origin_code || ""} → ${f.dest_code || rt.dest_code || ""}`,
              dates: f.travel_date || rt.date || "Flexible",
              passengers: `${rt.passengers || 1} passenger(s) • ${f.cabin_class || "Economy"}`,
              price: f.price || "—",
              baggage: f.baggage || "Check airline fare rules",
              estimated_total: f.total_fare || f.price || "—",
              official_url: u && u.startsWith("http") ? u : "",
              verified_at: new Date().toLocaleTimeString(),
            });
          });
        }
        cardsList.appendChild(card);
      });
    };
    ctrlBar.querySelectorAll("select").forEach((s) => s.addEventListener("change", renderFlightCards));
    renderFlightCards();

    if (d.recommendation) {
      const recBox = document.createElement("div");
      recBox.className = "src-exec-summary";
      recBox.style.cssText = "background:#eff6ff;border-color:#bfdbfe;color:#1e3a8a;";
      recBox.textContent = d.recommendation;
      wrap.appendChild(recBox);
    }
    if (d.comparison_table && Array.isArray(d.comparison_table.headers) && Array.isArray(d.comparison_table.rows)) {
      const tblWrap = document.createElement("div");
      tblWrap.style.cssText = "overflow-x:auto;";
      const tbl = document.createElement("table");
      tbl.className = "src-comparison-table";
      tbl.innerHTML = `<thead><tr>${d.comparison_table.headers.map((h) => `<th>${escapeHtml(h)}</th>`).join("")}</tr></thead><tbody>${d.comparison_table.rows.map((r) => `<tr>${r.map((c) => `<td>${escapeHtml(c)}</td>`).join("")}</tr>`).join("")}</tbody>`;
      tblWrap.appendChild(tbl);
      wrap.appendChild(tblWrap);
    }
    if (d.disclaimer) {
      const disc = document.createElement("div");
      disc.className = "flt-disclaimer";
      disc.textContent = d.disclaimer;
      wrap.appendChild(disc);
    }
    container.appendChild(wrap);
    return true;
  }
  if (d.type === "weather") {
    const primary = d.primary;
    if (!primary || !primary.current) {
      const h4 = document.createElement("h4");
      h4.textContent = `Weather: ${d.location || "Location"}`;
      const dl = document.createElement("dl");
      dl.className = "src-kv-list";
      [["Location", d.location], ["Temperature", d.temperature], ["Conditions", d.conditions]].forEach(([k, v]) => {
        if (!v) return;
        const dt = document.createElement("dt"); dt.textContent = k;
        const dd = document.createElement("dd"); dd.textContent = String(v);
        dl.appendChild(dt); dl.appendChild(dd);
      });
      container.appendChild(h4);
      container.appendChild(dl);
      return true;
    }

    const fmtVal = (v, unit = "") => (v === null || v === undefined || v === "" ? "—" : `${v}${unit}`);
    const wxSvg = (theme, isDay = true) => {
      if (theme === "rain" || theme === "storm") {
        return `<svg viewBox="0 0 64 64" class="atm-svg"><path d="M18 38h28a10 10 0 0 0 1-20 14 14 0 0 0-27-3A11 11 0 0 0 18 38z" fill="rgba(255,255,255,0.9)"/><line x1="22" y1="44" x2="19" y2="54" stroke="#93c5fd" stroke-width="3" stroke-linecap="round"/><line x1="33" y1="44" x2="30" y2="54" stroke="#93c5fd" stroke-width="3" stroke-linecap="round"/><line x1="44" y1="44" x2="41" y2="54" stroke="#93c5fd" stroke-width="3" stroke-linecap="round"/></svg>`;
      }
      if (theme === "snow") {
        return `<svg viewBox="0 0 64 64" class="atm-svg"><path d="M18 38h28a10 10 0 0 0 1-20 14 14 0 0 0-27-3A11 11 0 0 0 18 38z" fill="rgba(255,255,255,0.92)"/><circle cx="23" cy="48" r="2.5" fill="#e0f2fe"/><circle cx="33" cy="51" r="2.5" fill="#e0f2fe"/><circle cx="43" cy="47" r="2.5" fill="#e0f2fe"/></svg>`;
      }
      if (theme === "cloudy" || theme === "fog") {
        return `<svg viewBox="0 0 64 64" class="atm-svg"><circle cx="24" cy="24" r="9" fill="#fde047" opacity="0.85"/><path d="M18 44h28a10 10 0 0 0 1-20 14 14 0 0 0-27-3A11 11 0 0 0 18 44z" fill="rgba(255,255,255,0.92)"/></svg>`;
      }
      if (!isDay) {
        return `<svg viewBox="0 0 64 64" class="atm-svg"><path d="M38 14a16 16 0 1 0 14 23A13 13 0 0 1 38 14z" fill="#fef08a"/></svg>`;
      }
      return `<svg viewBox="0 0 64 64" class="atm-svg atm-sun-spin"><circle cx="32" cy="32" r="12" fill="#fde047"/><g stroke="#fde047" stroke-width="3" stroke-linecap="round"><line x1="32" y1="8" x2="32" y2="14"/><line x1="32" y1="50" x2="32" y2="56"/><line x1="8" y1="32" x2="14" y2="32"/><line x1="50" y1="32" x2="56" y2="32"/><line x1="15" y1="15" x2="19" y2="19"/><line x1="45" y1="45" x2="49" y2="49"/><line x1="49" y1="15" x2="45" y2="19"/><line x1="19" y1="45" x2="15" y2="49"/></g></svg>`;
    };

    const wrap = document.createElement("div");
    wrap.className = "atm-dashboard";
    const allCities = (Array.isArray(d.cities) && d.cities.length > 0) ? d.cities : [primary];
    const dayOff = Number(d.day_offset || 0);

    const renderActiveCity = (activeCity) => {
      wrap.innerHTML = "";
      if (allCities.length >= 2) {
        const tabs = document.createElement("div");
        tabs.className = "atm-city-tabs";
        allCities.forEach((ct) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = `atm-city-tab${ct === activeCity ? " active" : ""}`;
          btn.textContent = ct.city || String(ct.location || "").split(",")[0] || "City";
          btn.title = ct.location || "";
          btn.addEventListener("click", () => renderActiveCity(ct));
          tabs.appendChild(btn);
        });
        wrap.appendChild(tabs);
      }

      const cur = activeCity.current || {};
      const hourlyAll = Array.isArray(activeCity.hourly) ? activeCity.hourly : [];
      const sliderHours = dayOff === 1 && hourlyAll.length >= 48 ? hourlyAll.slice(24, 48) : hourlyAll.slice(0, 24);
      const initTheme = `atm-theme-${cur.theme || "cloudy"}-${cur.is_day ? "day" : "night"}`;

      // Determine current hour index in location timezone
      let curHourIdx = 0;
      if (dayOff !== 1 && sliderHours.length > 0) {
        const obsHour = String(activeCity.observed_time || "").slice(11, 13);
        const foundIdx = obsHour ? sliderHours.findIndex((h) => String(h.label || "").startsWith(obsHour)) : -1;
        curHourIdx = foundIdx >= 0 ? foundIdx : Math.min(sliderHours.length - 1, new Date().getHours());
      } else if (dayOff === 1 && sliderHours.length > 12) {
        curHourIdx = 12;
      }

      const hero = document.createElement("div");
      hero.className = `atm-hero ${initTheme}`;
      const renderHeroCurrent = () => {
        hero.className = `atm-hero ${initTheme}`;
        hero.innerHTML = `
          <div class="atm-hero-top">
            <div style="min-width:0;">
              <div class="atm-brand-pill">BENNIE Atmosphere • ${escapeHtml(dayOff === 1 ? "Tomorrow Forecast" : "Current Weather")}</div>
              <h3 class="atm-city-title">${escapeHtml(activeCity.location || "")}</h3>
              <div class="atm-tz-line">${escapeHtml(activeCity.timezone || "")} ${activeCity.timezone_abbr ? `(${escapeHtml(activeCity.timezone_abbr)})` : ""}${activeCity.observed_time ? ` • Observed ${escapeHtml(String(activeCity.observed_time).slice(11, 16))}` : ""}</div>
            </div>
            <div class="atm-hero-icon">${wxSvg(cur.theme, cur.is_day)}</div>
          </div>
          <div class="atm-hero-main">
            <div class="atm-temp-big">${escapeHtml(fmtVal(cur.temp_c, "°"))}</div>
            <div class="atm-cond-col">
              <div class="atm-cond-label">${escapeHtml(cur.condition || "—")}</div>
              <div class="atm-feels">Feels like ${escapeHtml(fmtVal(cur.feels_like_c, "°C"))} • H: ${escapeHtml(fmtVal(cur.temp_max_c, "°"))} / L: ${escapeHtml(fmtVal(cur.temp_min_c, "°"))}</div>
            </div>
          </div>
          <div class="atm-metrics-row">
            <div class="atm-metric"><span>Humidity</span><strong>${escapeHtml(fmtVal(cur.humidity, "%"))}</strong></div>
            <div class="atm-metric"><span>Wind</span><strong>${escapeHtml(fmtVal(cur.wind_kmh, " km/h"))}${cur.wind_dir ? ` ${escapeHtml(cur.wind_dir)}` : ""}</strong></div>
            <div class="atm-metric"><span>Rain Chance</span><strong>${escapeHtml(fmtVal(cur.rain_prob, "%"))}</strong></div>
            <div class="atm-metric"><span>Cloud Cover</span><strong>${escapeHtml(fmtVal(cur.cloud_cover, "%"))}</strong></div>
            <div class="atm-metric"><span>Sunrise / Sunset</span><strong>${escapeHtml(fmtVal(cur.sunrise))} / ${escapeHtml(fmtVal(cur.sunset))}</strong></div>
          </div>
        `;
      };
      renderHeroCurrent();
      wrap.appendChild(hero);

      // Weather Time Machine (Interactive Hourly Slider — defaults to current hour)
      if (sliderHours.length > 0) {
        const tm = document.createElement("div");
        tm.className = "atm-panel";
        const tmHead = document.createElement("div");
        tmHead.className = "atm-panel-head";
        const initH = sliderHours[curHourIdx] || sliderHours[0];
        tmHead.innerHTML = `<span>Weather Time Machine</span><span style="display:flex;align-items:center;gap:8px;"><button type="button" class="atm-now-btn">Current</button><span class="atm-tm-time">${escapeHtml(initH.date)} • ${escapeHtml(initH.label)} (Now)</span></span>`;
        const slider = document.createElement("input");
        slider.type = "range";
        slider.className = "atm-slider";
        slider.min = "0";
        slider.max = String(sliderHours.length - 1);
        slider.value = String(curHourIdx);
        slider.setAttribute("aria-label", "Weather Time Machine hourly slider");

        const applyHour = (idx) => {
          const h = sliderHours[idx];
          if (!h) return;
          const tmTimeEl = tm.querySelector(".atm-tm-time");
          if (tmTimeEl) tmTimeEl.textContent = `${h.date} • ${h.label}${idx === curHourIdx && dayOff !== 1 ? " (Now)" : " (Forecast)"}`;
          hero.className = `atm-hero atm-theme-${h.theme || "cloudy"}-${h.is_day ? "day" : "night"}`;
          hero.querySelector(".atm-temp-big").textContent = fmtVal(h.temp_c, "°");
          hero.querySelector(".atm-cond-label").textContent = h.condition || "—";
          hero.querySelector(".atm-feels").textContent = `Feels like ${fmtVal(h.feels_like_c, "°C")} • Selected time ${h.label}`;
          hero.querySelector(".atm-hero-icon").innerHTML = wxSvg(h.theme, h.is_day);
          const mVals = hero.querySelectorAll(".atm-metric strong");
          if (mVals[0]) mVals[0].textContent = fmtVal(h.humidity, "%");
          if (mVals[1]) mVals[1].textContent = fmtVal(h.wind_kmh, " km/h");
          if (mVals[2]) mVals[2].textContent = fmtVal(h.rain_prob, "%");
          if (mVals[3]) mVals[3].textContent = fmtVal(h.cloud_cover, "%");
        };
        slider.addEventListener("input", (e) => applyHour(Number(e.target.value)));
        tmHead.querySelector(".atm-now-btn").addEventListener("click", () => {
          slider.value = String(curHourIdx);
          renderHeroCurrent();
          const tmTimeEl = tm.querySelector(".atm-tm-time");
          if (tmTimeEl) tmTimeEl.textContent = `${initH.date} • ${initH.label} (Now)`;
        });
        tm.appendChild(tmHead);
        tm.appendChild(slider);
        wrap.appendChild(tm);
      }

      // 24h Temperature Trend Sparkline + Rain Probability (full 24h axis)
      if (sliderHours.length >= 4) {
        const temps = sliderHours.map((h) => Number(h.temp_c)).filter((n) => !Number.isNaN(n));
        if (temps.length >= 4) {
          const minT = Math.min(...temps);
          const maxT = Math.max(...temps);
          const span = Math.max(1, maxT - minT);
          const w = 600; const hPx = 72;
          const pts = sliderHours.map((hr, i) => {
            const x = Math.round((i / Math.max(1, sliderHours.length - 1)) * (w - 16)) + 8;
            const tVal = hr.temp_c !== null && hr.temp_c !== undefined ? Number(hr.temp_c) : minT;
            const y = Math.round(hPx - 12 - ((tVal - minT) / span) * (hPx - 24));
            return `${x},${y}`;
          }).join(" ");
          const trend = document.createElement("div");
          trend.className = "atm-panel";
          trend.innerHTML = `
            <div class="atm-panel-head"><span>24h Temperature & Rain Trend (${escapeHtml(activeCity.city || activeCity.location || "")})</span><span>${minT}°C – ${maxT}°C</span></div>
            <svg viewBox="0 0 ${w} ${hPx}" preserveAspectRatio="none" class="atm-trend-svg">
              <polyline fill="none" stroke="#2563eb" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" points="${pts}"/>
            </svg>
            <div class="atm-rain-bars">${sliderHours.filter((_, i) => i % 2 === 0).map((hr) => `<div class="atm-rain-col" title="${hr.label}: ${fmtVal(hr.rain_prob, "%")}"><div class="atm-rain-fill" style="height:${Math.max(4, Number(hr.rain_prob || 0))}%"></div><span>${hr.label.slice(0, 2)}</span></div>`).join("")}</div>
          `;
          wrap.appendChild(trend);
        }
      }

      // Smart Weather Insights
      if (Array.isArray(activeCity.insights) && activeCity.insights.length > 0) {
        const insBox = document.createElement("div");
        insBox.className = "atm-insights";
        activeCity.insights.forEach((txt) => {
          const pill = document.createElement("div");
          pill.className = "atm-insight-pill";
          pill.textContent = txt;
          insBox.appendChild(pill);
        });
        wrap.appendChild(insBox);
      }

      // City Comparison Cards (click to switch active city)
      if (allCities.length >= 2) {
        const cmp = document.createElement("div");
        cmp.className = "atm-compare-grid";
        allCities.forEach((ct) => {
          const cCur = ct.current || {};
          const card = document.createElement("div");
          card.className = `atm-compare-card${ct === activeCity ? " active" : ""}`;
          card.style.cursor = "pointer";
          card.innerHTML = `
            <div class="atm-cmp-head"><strong title="${escapeHtml(ct.location || "")}">${escapeHtml(ct.city || ct.location || "")}</strong><span>${escapeHtml(fmtVal(cCur.temp_c, "°C"))}</span></div>
            <div class="atm-cmp-sub">${escapeHtml(cCur.condition || "—")} • Feels ${escapeHtml(fmtVal(cCur.feels_like_c, "°C"))}</div>
            <div class="atm-cmp-meta">Humidity ${escapeHtml(fmtVal(cCur.humidity, "%"))} • Wind ${escapeHtml(fmtVal(cCur.wind_kmh, " km/h"))} • Rain ${escapeHtml(fmtVal(cCur.rain_prob, "%"))}</div>
          `;
          card.addEventListener("click", () => renderActiveCity(ct));
          cmp.appendChild(card);
        });
        wrap.appendChild(cmp);
      }

      // 7-Day Compact Forecast with explicit city label
      if (Array.isArray(activeCity.daily) && activeCity.daily.length > 0) {
        const d7Wrap = document.createElement("div");
        d7Wrap.className = "atm-panel";
        const d7Head = document.createElement("div");
        d7Head.className = "atm-panel-head";
        d7Head.innerHTML = `<span>7-Day Forecast • ${escapeHtml(activeCity.location || "")}</span><span>${escapeHtml(activeCity.timezone_abbr || "")}</span>`;
        d7Wrap.appendChild(d7Head);

        const d7 = document.createElement("div");
        d7.className = "atm-7day-grid";
        activeCity.daily.forEach((dy) => {
          const cell = document.createElement("div");
          cell.className = "atm-7day-card";
          cell.innerHTML = `
            <div class="atm-7d-date">${escapeHtml((dy.date || "").slice(5))}</div>
            <div class="atm-7d-cond">${escapeHtml(dy.condition || "—")}</div>
            <div class="atm-7d-temps"><strong>${escapeHtml(fmtVal(dy.temp_max_c, "°"))}</strong> / ${escapeHtml(fmtVal(dy.temp_min_c, "°"))}</div>
            <div class="atm-7d-rain">Rain ${escapeHtml(fmtVal(dy.rain_prob_max, "%"))}</div>
          `;
          d7.appendChild(cell);
        });
        d7Wrap.appendChild(d7);
        wrap.appendChild(d7Wrap);
      }

      const attrEl = document.createElement("div");
      attrEl.className = "atm-attribution";
      attrEl.innerHTML = `<a href="https://open-meteo.com/" target="_blank" rel="noopener noreferrer">${escapeHtml(d.attribution || "Weather data by Open-Meteo.com")}</a>`;
      wrap.appendChild(attrEl);
    };

    renderActiveCity(primary);

    const bUrlWx = document.getElementById("browserUrlDisplay");
    if (bUrlWx) bUrlWx.textContent = "Open-Meteo API";
    const bTabInd = document.querySelector(".browser-tab-info .tab-indicator");
    if (bTabInd) bTabInd.textContent = "● Direct Weather API";

    container.appendChild(wrap);
    return true;
  }
  if (d.type === "search_results" && Array.isArray(d.items) && d.items.length > 0) {
    const h4 = document.createElement("h4");
    h4.textContent = d.title || "Search Results";
    const list = document.createElement("div");
    list.className = "src-ranked-options";
    d.items.forEach((it) => {
      const card = document.createElement("div");
      card.className = "src-option-card";
      const strong = document.createElement("strong");
      strong.textContent = it.title || it.text || "Result";
      card.appendChild(strong);
      if (it.description) {
        const p = document.createElement("div");
        p.className = "src-step-detail";
        p.textContent = it.description;
        card.appendChild(p);
      }
      if (it.url) {
        const a = document.createElement("a");
        a.href = it.url; a.target = "_blank"; a.rel = "noopener noreferrer";
        a.textContent = "Source";
        card.appendChild(a);
      }
      list.appendChild(card);
    });
    container.appendChild(h4);
    container.appendChild(list);
    return true;
  }
  if (d.type === "key_value" && Array.isArray(d.fields) && d.fields.length > 0) {
    const h4 = document.createElement("h4");
    h4.textContent = d.title || "Extracted Details";
    const dl = document.createElement("dl");
    dl.className = "src-kv-list";
    d.fields.forEach((f) => {
      const dt = document.createElement("dt");
      dt.textContent = String(f.label || "");
      const dd = document.createElement("dd");
      dd.textContent = String(f.value ?? "");
      dl.appendChild(dt);
      dl.appendChild(dd);
    });
    container.appendChild(h4);
    container.appendChild(dl);
    return true;
  }
  if (d.type === "text" && Array.isArray(d.paragraphs) && d.paragraphs.length > 0) {
    const h4 = document.createElement("h4");
    h4.textContent = d.heading || d.title || "Summary";
    const prose = document.createElement("div");
    prose.className = "src-prose";
    d.paragraphs.forEach((para) => {
      const p = document.createElement("p");
      p.textContent = String(para || "");
      prose.appendChild(p);
    });
    container.appendChild(h4);
    container.appendChild(prose);
    return true;
  }
  if (d.type === "page_metadata" && d.metadata) {
    const h4 = document.createElement("h4");
    h4.textContent = "Extracted Information";
    const wrap = document.createElement("div");
    wrap.className = "src-table-wrap";
    const table = document.createElement("table");
    table.className = "src-fields-table";
    const tbody = document.createElement("tbody");
    [
      ["Title", d.metadata.title],
      ["Description", d.metadata.description],
    ].forEach(([lbl, val]) => {
      if (!val) return;
      const tr = document.createElement("tr");
      const td1 = document.createElement("td");
      td1.textContent = lbl;
      const td2 = document.createElement("td");
      td2.textContent = val;
      tr.appendChild(td1);
      tr.appendChild(td2);
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    wrap.appendChild(table);
    container.appendChild(h4);
    container.appendChild(wrap);
    return true;
  }
  if (d.type === "mixed" && Array.isArray(d.sections)) {
    let any = false;
    d.sections.forEach((sec) => {
      if (_renderDeliverableBlock(container, sec)) any = true;
    });
    return any;
  }
  return false;
}

function renderStructuredResultCard(sr) {
  if (!sr) return;
  const card = document.getElementById("structuredResultCard");
  if (!card) return;

  const badge = document.getElementById("srcStatusBadge");
  const titleEl = document.getElementById("srcTitle");
  const durEl = document.getElementById("srcDuration");
  const sumEl = document.getElementById("srcSummary");
  const delivSec = document.getElementById("srcDeliverableSection");
  const fieldsSec = document.getElementById("srcFieldsSection");
  const fieldsBody = document.getElementById("srcFieldsBody");
  const sourcesSec = document.getElementById("srcSourcesSection");
  const sourcesList = document.getElementById("srcSourcesList");
  const filesSec = document.getElementById("srcFilesSection");
  const filesList = document.getElementById("srcFilesList");
  const warnSec = document.getElementById("srcWarningsSection");
  const warnList = document.getElementById("srcWarningsList");

  const statusText = sr.status || "Failed";
  if (badge) {
    badge.textContent = statusText;
    const slug = statusText.toLowerCase().replace(/\s+/g, "-");
    badge.className = `src-status-pill src-status-pill--${slug}`;
  }
  if (titleEl) titleEl.textContent = sr.title || "Task Result";
  if (durEl) {
    const ms = Number(sr.duration_ms || 0);
    durEl.textContent = ms >= 1000 ? `${(ms / 1000).toFixed(2)}s` : `${Math.round(ms)} ms`;
  }
  if (sumEl) {
    const rawSum = String(sr.summary || "").trim();
    const isGenericStepSum = /^completed\s+\d+\/\d+\s+steps$/i.test(rawSum);
    const hasFields = Array.isArray(sr.fields) && sr.fields.length > 0;
    if (sr.deliverable && sr.deliverable.type === "clarification") {
      sumEl.textContent = "";
      sumEl.style.display = "none";
    } else {
      sumEl.style.display = "block";
      if ((!rawSum || isGenericStepSum) && !sr.deliverable && !hasFields) {
        sumEl.textContent = "No structured deliverable or extracted output was produced for this task.";
      } else {
        sumEl.textContent = rawSum;
      }
    }
  }

  let renderedDeliverable = false;
  if (delivSec) {
    delivSec.innerHTML = "";
    renderedDeliverable = _renderDeliverableBlock(delivSec, sr.deliverable);
    delivSec.style.display = renderedDeliverable ? "block" : "none";
  }

  if (fieldsSec && fieldsBody) {
    fieldsBody.innerHTML = "";
    const fields = !renderedDeliverable && Array.isArray(sr.fields) ? sr.fields : [];
    if (fields.length > 0) {
      fields.forEach((f) => {
        const tr = document.createElement("tr");
        const tdLabel = document.createElement("td");
        tdLabel.textContent = f.label || "";
        const tdVal = document.createElement("td");
        tdVal.textContent = f.value || "";
        tr.appendChild(tdLabel);
        tr.appendChild(tdVal);
        fieldsBody.appendChild(tr);
      });
      fieldsSec.style.display = "block";
    } else {
      fieldsSec.style.display = "none";
    }
  }

  if (sourcesSec && sourcesList) {
    sourcesList.innerHTML = "";
    const sources = Array.isArray(sr.sources) ? sr.sources : [];
    if (sources.length > 0) {
      sources.forEach((s) => {
        if (!s || !s.url) return;
        const li = document.createElement("li");
        const a = document.createElement("a");
        a.href = s.url;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        a.textContent = s.title ? `${s.title} (${s.url})` : s.url;
        li.appendChild(a);
        sourcesList.appendChild(li);
      });
    }
    const missingWrap = document.getElementById("srcMissingEvidenceWrap");
    const missingList = document.getElementById("srcMissingEvidenceList");
    const incList = Array.isArray(sr.incomplete_objectives) ? sr.incomplete_objectives : [];
    if (missingWrap && missingList) {
      missingList.innerHTML = "";
      incList.forEach((m) => {
        const li = document.createElement("li");
        li.textContent = String(m);
        missingList.appendChild(li);
      });
      missingWrap.style.display = incList.length > 0 ? "block" : "none";
    }
    const rejWrap = document.getElementById("srcRejectedSourcesWrap");
    const rejList = document.getElementById("srcRejectedSourcesList");
    const rejItems = Array.isArray(sr.rejected_sources) ? sr.rejected_sources.slice(0, 6) : [];
    if (rejWrap && rejList) {
      rejList.innerHTML = "";
      rejItems.forEach((r) => {
        const li = document.createElement("li");
        li.textContent = `${r.title || r.url || "Candidate"} — ${r.reason || "Rejected"}`;
        rejList.appendChild(li);
      });
      rejWrap.style.display = rejItems.length > 0 ? "block" : "none";
    }
    const hasAnyEvidence = sourcesList.children.length > 0 || incList.length > 0 || rejItems.length > 0;
    sourcesSec.style.display = hasAnyEvidence ? "block" : "none";
  }

  if (filesSec && filesList) {
    filesList.innerHTML = "";
    const files = Array.isArray(sr.files) ? sr.files : [];
    if (files.length > 0) {
      files.forEach((f) => {
        const li = document.createElement("li");
        const a = document.createElement("a");
        a.href = f.url || f.path || "#";
        a.download = f.filename || "";
        a.textContent = f.filename || f.url || "Download file";
        li.appendChild(a);
        filesList.appendChild(li);
      });
      filesSec.style.display = "block";
    } else {
      filesSec.style.display = "none";
    }
  }

  if (warnSec && warnList) {
    warnList.innerHTML = "";
    const notes = [
      ...(Array.isArray(sr.incomplete_objectives) ? sr.incomplete_objectives : []),
      ...(Array.isArray(sr.warnings) ? sr.warnings : []),
    ];
    if (notes.length > 0) {
      notes.forEach((n) => {
        const li = document.createElement("li");
        li.textContent = String(n);
        warnList.appendChild(li);
      });
      warnSec.style.display = "block";
    } else {
      warnSec.style.display = "none";
    }
  }

  const execSumEl = document.getElementById("srcExecSummary");
  if (execSumEl) {
    const srcCount = Array.isArray(sr.sources) ? sr.sources.length : 0;
    const stepCount = Array.isArray(sr.steps) ? sr.steps.length : 0;
    const checks = Array.isArray(sr.verification_checks) ? sr.verification_checks : [];
    const passedChecks = checks.filter((c) => c && c.passed).length;
    const durStr = Number(sr.duration_ms || 0) >= 1000 ? `${(Number(sr.duration_ms) / 1000).toFixed(2)}s` : `${Math.round(Number(sr.duration_ms || 0))} ms`;
    execSumEl.textContent = `Status: ${sr.status || "Unknown"} • Duration: ${durStr} • Sources: ${srcCount} • Actions: ${stepCount} • Checks: ${passedChecks}/${checks.length}`;
    execSumEl.style.display = "block";
  }

  // Populate Cortex Goal Understanding & Plan Card (or hide if no meaningful data)
  const cortexCard = document.getElementById("cortexPlanCard");
  if (cortexCard) {
    const ic = sr.intent_contract;
    const planArr = (Array.isArray(sr.planned_steps) && sr.planned_steps.length > 0)
      ? sr.planned_steps
      : (Array.isArray(sr.steps) ? sr.steps : []);
    const recArr = Array.isArray(sr.recovery_events) ? sr.recovery_events : [];
    if (ic || planArr.length > 0) {
      const box = document.getElementById("planUnderstandingBox");
      const badgeEl = document.getElementById("planIntentBadge");
      const goalEl = document.getElementById("planGoalText");
      const consEl = document.getElementById("planConstraintsGroup");
      const subEl = document.getElementById("subtasksList");
      if (box && ic) {
        box.style.display = "block";
        if (badgeEl) badgeEl.textContent = (ic.objective_type || "TASK").toUpperCase();
        if (goalEl) goalEl.textContent = ic.original_request || sr.title || "";
        if (consEl) {
          consEl.innerHTML = "";
          const reqs = [
            ...(ic.requested_count ? [`Count: ${ic.requested_count}`] : []),
            ...(ic.max_budget ? [`Max Budget: ${ic.max_budget}`] : []),
            ...(Array.isArray(ic.requested_fields) ? ic.requested_fields.map((f) => `Field: ${f}`) : []),
            ...(sr.entity_schema?.mandatory_fields ? [`Mandatory: ${sr.entity_schema.mandatory_fields.join(", ")}`] : []),
            ...recArr.map((rv) => `Phoenix Recovery: ${rv.recovered_url || "Recovered"}`),
          ];
          reqs.forEach((rTxt) => {
            const tag = document.createElement("span");
            tag.className = "kpi-tag tag-purple";
            tag.textContent = rTxt;
            consEl.appendChild(tag);
          });
        }
      }
      if (subEl && planArr.length > 0) {
        subEl.innerHTML = "";
        planArr.forEach((st, i) => {
          const row = document.createElement("div");
          row.className = "subtask-item";
          const stStatus = String(st.status || "COMPLETED").toUpperCase();
          row.innerHTML = `<span>${i + 1}. ${escapeHtml(st.summary || st.action_type || "Step")}</span><span class="badge-pill">${escapeHtml(stStatus)}</span>`;
          subEl.appendChild(row);
        });
      }
      cortexCard.style.display = "block";
    } else {
      cortexCard.style.display = "none";
    }
  }

  // Render Verification Checks inside Action Timeline & Verification (never inside Result Card)
  const verSec = document.getElementById("verificationChecksSection");
  const verList = document.getElementById("verificationChecksList");
  if (verSec && verList) {
    verList.innerHTML = "";
    const checks = Array.isArray(sr.verification_checks) ? sr.verification_checks : [];
    if (checks.length > 0) {
      checks.forEach((chk) => {
        const li = document.createElement("li");
        li.className = chk.passed ? "ver-check-pass" : "ver-check-fail";
        li.textContent = `${chk.passed ? "✓" : "✕"} ${chk.label || ""}`;
        verList.appendChild(li);
      });
      verSec.style.display = "block";
    } else {
      verSec.style.display = "none";
    }
  }

  if (sr.deliverable && sr.deliverable.type === "clarification" && statusText !== "Success" && statusText !== "Cancelled" && statusText !== "Failed") {
    syncTaskStatus("AWAITING_CLARIFICATION", { message: "Waiting for your response", progress: 25 });
  }
  // Collapse/hide browser preview when task reaches a terminal state & finalize progress/timeline
  if (statusText === "Success" || statusText === "Partial" || statusText === "Failed" || statusText === "Refused") {
    const browserPreviewContent = document.getElementById("browserPreviewContent");
    if (browserPreviewContent) browserPreviewContent.hidden = true;
    const browserToggle = document.getElementById("browserPreviewToggle");
    if (browserToggle) browserToggle.setAttribute("aria-expanded", "false");
    const pf = document.getElementById("compactProgressFill");
    const pp = document.getElementById("compactProgressPercent");
    const cst = document.getElementById("compactStatusText");
    let pctVal = 100;
    if (statusText === "Failed" || statusText === "Refused") {
      const stepsArr = Array.isArray(sr.steps) ? sr.steps : [];
      const doneSteps = stepsArr.filter((s) => String(s?.status || "").toUpperCase() === "COMPLETED").length;
      pctVal = stepsArr.length > 0 ? Math.min(90, Math.round((doneSteps / stepsArr.length) * 100)) : 0;
    }
    if (pf) pf.style.width = `${pctVal}%`;
    if (pp) pp.textContent = `${pctVal}%`;
    if (cst) cst.textContent = statusText;
    const bUrl = document.getElementById("browserUrlDisplay");
    if (bUrl && /^Step\s+\d+/i.test((bUrl.textContent || "").trim())) {
      bUrl.textContent = (statusText === "Failed" || statusText === "Refused") ? "Stopped" : "Completed";
    }
    const tl = document.getElementById("stepsTimeline");
    if (tl) {
      const items = Array.from(tl.children);
      items.sort((a, b) => {
        const na = parseInt((a.textContent.match(/#(\d+)/) || [0, 9999])[1], 10);
        const nb = parseInt((b.textContent.match(/#(\d+)/) || [0, 9999])[1], 10);
        return na - nb;
      });
      items.forEach((it) => tl.appendChild(it));
      tl.querySelectorAll("*").forEach((el) => {
        if (el.children.length === 0 && el.textContent.trim() === "Running") {
          el.textContent = statusText === "Failed" || statusText === "Refused" ? "Stopped" : "Completed";
        }
        if (el.classList.contains("running")) el.classList.remove("running");
      });
    }
  }

  const revRec = sr.aegis_review || (sr.deliverable && sr.deliverable.aegis_review) || null;
  if (revRec) {
    renderAegisActionPrepCard(card, _aegisRecordToPrep(revRec, sr.intent_contract));
  } else if (sr.raw_status === "AWAITING_APPROVAL" && sr.task_id) {
    fetch(`/api/aegis/review/task/${encodeURIComponent(sr.task_id)}`, {
      credentials: "include",
      headers: getAuthHeaders(),
    }).then((r) => (r.ok ? r.json() : null)).then((d) => {
      if (d && d.review) {
        renderAegisActionPrepCard(card, _aegisRecordToPrep(d.review, sr.intent_contract));
      }
    }).catch(() => {});
  } else {
    card.querySelector(".aegis-prep-card")?.remove();
  }
  if (sr.raw_status === "AWAITING_APPROVAL") {
    syncTaskStatus("AWAITING_APPROVAL", { message: "Human review required before handoff", progress: 85 });
  }

  const runAnotherBtn = document.getElementById("runAnotherTaskBtn");
  if (runAnotherBtn) {
    runAnotherBtn.onclick = () => {
      resetWorkspace();
      if (typeof switchTab === "function") switchTab("home");
    };
  }

  card.style.display = "block";
}

// Render Final Task Result - Professional Result Card
function renderFinalResult(result) {
  if (!result) return;

  const container = document.getElementById("evidenceList");
  if (!container) return;

  // Clear existing content
  container.innerHTML = "";

  // Determine result status
  const isSuccess = result.success === true || result.status === "COMPLETED";
  const isPartial = result.status === "PARTIALLY_COMPLETED" || result.completion_percentage !== undefined;
  const isFailed = result.status === "FAILED" || result.success === false;
  const isBlocked = result.status === "BLOCKED";

  // Create professional result card
  const resultCard = document.createElement("div");
  resultCard.className = `final-result-card ${isSuccess ? 'success' : (isPartial ? 'partial' : (isFailed ? 'failed' : (isBlocked ? 'blocked' : '')))}`;

  // Build result header
  const statusIcon = isSuccess ? '✅' : (isPartial ? '⚠️' : (isFailed ? '❌' : (isBlocked ? '🚫' : '📋')));
  const statusLabel = isSuccess ? 'Completed' : (isPartial ? 'Partially Completed' : (isFailed ? 'Failed' : (isBlocked ? 'Blocked' : 'Result')));

  let headerHtml = `
    <div class="final-result-header">
      <div class="final-result-status">
        <span class="status-icon">${statusIcon}</span>
        <div>
          <h3 class="result-title">${escapeHtml(result.summary || result.message || 'Task completed')}</h3>
          <span class="result-status-badge ${isSuccess ? 'success' : (isPartial ? 'partial' : (isFailed ? 'failed' : 'blocked'))}">${statusLabel}</span>
        </div>
      </div>
      ${result.task_type ? `<span class="result-type-tag">${escapeHtml(result.task_type)}</span>` : ''}
    </div>
  `;

  // Build result content based on type
  let contentHtml = '';

  if (result.type === 'research' || result.sources || result.claims) {
    contentHtml = buildResearchResultContent(result);
  } else if (result.type === 'comparison' || result.criteria) {
    contentHtml = buildComparisonResultContent(result);
  } else if (result.type === 'extraction' || result.items) {
    contentHtml = buildExtractionResultContent(result);
  } else if (result.type === 'file_operation' || result.files) {
    contentHtml = buildFileOperationResultContent(result);
  } else if (result.type === 'browser_task' || result.actions || result.final_url) {
    contentHtml = buildBrowserTaskResultContent(result);
  } else if (isPartial && (result.completed_steps || result.remaining_steps)) {
    contentHtml = buildPartialResultContent(result);
  } else if (isBlocked && (result.blocking_reason || result.required_action)) {
    contentHtml = buildBlockedResultContent(result);
  } else {
    // Generic fallback
    contentHtml = buildGenericResultContent(result);
  }

  // Build deliverables section if available
  let deliverablesHtml = '';
  if (result.deliverables && result.deliverables.length > 0) {
    deliverablesHtml = `
      <div class="final-result-deliverables">
        <h4>📥 Downloadable Deliverables</h4>
        <div class="deliverables-buttons">
          ${result.deliverables.map(d => `
            <button class="btn btn-secondary btn-sm" onclick="downloadDeliverableByUrl('${escapeHtml(d.url)}', '${escapeHtml(d.format)}')">
              ${d.format.toUpperCase()}
            </button>
          `).join('')}
        </div>
      </div>
    `;
  }

  // Build metrics footer
  let metricsHtml = '';
  if (result.metrics) {
    const m = result.metrics;
    metricsHtml = `
      <div class="final-result-metrics">
        ${m.total_duration_ms ? `<span class="metric"><strong>Duration:</strong> ${(m.total_duration_ms / 1000).toFixed(1)}s</span>` : ''}
        ${m.action_counts ? `<span class="metric"><strong>Actions:</strong> ${Object.values(m.action_counts).reduce((a, b) => a + b, 0)}</span>` : ''}
        ${m.verification_ms ? `<span class="metric"><strong>Verification:</strong> ${m.verification_ms.toFixed(0)}ms</span>` : ''}
        ${m.goal_evaluation ? `<span class="metric"><strong>Goal:</strong> ${m.goal_evaluation.overall || 'N/A'}</span>` : ''}
      </div>
    `;
  }

  resultCard.innerHTML = headerHtml + contentHtml + deliverablesHtml + metricsHtml;
  container.appendChild(resultCard);
}

function buildResearchResultContent(result) {
  return `
    <div class="final-result-section">
      ${result.summary ? `<p class="result-summary">${escapeHtml(result.summary)}</p>` : ''}
      ${result.sources && result.sources.length > 0 ? `
        <div class="result-subsection">
          <h5>📚 Sources (${result.sources.length})</h5>
          <ul class="sources-list">
            ${result.sources.map(s => `
              <li><a href="${escapeHtml(s.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(s.title || s.url)}</a> ${s.status ? `<span class="source-status ${s.status.toLowerCase()}">${s.status}</span>` : ''}</li>
            `).join('')}
          </ul>
        </div>
      ` : ''}
      ${result.claims && result.claims.length > 0 ? `
        <div class="result-subsection">
          <h5>🔍 Verified Claims</h5>
          <ul class="claims-list">
            ${result.claims.map(c => `
              <li class="claim-${(c.verification_status || '').toLowerCase()}">
                ${escapeHtml(c.claim_text)}
                ${c.support_type ? `<span class="support-badge ${c.support_type.toLowerCase()}">${c.support_type}</span>` : ''}
              </li>
            `).join('')}
          </ul>
        </div>
      ` : ''}
      ${result.contradictions && result.contradictions.length > 0 ? `
        <div class="result-subsection warning">
          <h5>⚠️ Contradictions Found (${result.contradictions.length})</h5>
          <ul>
            ${result.contradictions.map(c => `<li>${escapeHtml(c.description)}</li>`).join('')}
          </ul>
        </div>
      ` : ''}
    </div>
  `;
}

function buildComparisonResultContent(result) {
  return `
    <div class="final-result-section">
      ${result.summary ? `<p class="result-summary">${escapeHtml(result.summary)}</p>` : ''}
      ${result.criteria && result.criteria.length > 0 ? `
        <div class="result-subsection">
          <h5>⚖️ Comparison Results</h5>
          <table class="comparison-table">
            <thead><tr><th>Criterion</th><th>Option A</th><th>Option B</th><th>Winner</th></tr></thead>
            <tbody>
              ${result.criteria.map(c => `
                <tr>
                  <td>${escapeHtml(c.name)}</td>
                  <td>${escapeHtml(c.option_a_value)}</td>
                  <td>${escapeHtml(c.option_b_value)}</td>
                  <td class="winner winner-${(c.winner || '').toLowerCase()}">${escapeHtml(c.winner)}</td>
                </tr>
              `).join('')}
            </tbody>
          </table>
        </div>
      ` : ''}
      ${result.recommendation ? `<div class="result-subsection recommendation"><strong>Recommendation:</strong> ${escapeHtml(result.recommendation)}</div>` : ''}
    </div>
  `;
}

function buildExtractionResultContent(result) {
  return `
    <div class="final-result-section">
      <div class="result-header-info">
        <span class="extraction-count">${result.items?.length || 0} items extracted</span>
      </div>
      ${result.items && result.items.length > 0 ? `
        <div class="result-subsection">
          <h5>📥 Extracted Data</h5>
          <div class="extracted-items">
            ${result.items.map((item, i) => `
              <div class="extracted-item">
                <div class="item-index">#${i + 1}</div>
                <div class="item-fields">
                  ${Object.entries(item).map(([key, value]) => `
                    <div class="field-row">
                      <span class="field-label">${escapeHtml(key)}:</span>
                      <span class="field-value">${escapeHtml(String(value))}</span>
                    </div>
                  `).join('')}
                </div>
              </div>
            `).join('')}
          </div>
        </div>
      ` : '<p>No data extracted</p>'}
      ${result.export_formats && result.export_formats.length > 0 ? `
        <div class="result-subsection">
          <strong>Export formats:</strong> ${result.export_formats.join(', ')}
        </div>
      ` : ''}
    </div>
  `;
}

function buildFileOperationResultContent(result) {
  return `
    <div class="final-result-section">
      ${result.message ? `<p class="result-summary">${escapeHtml(result.message)}</p>` : ''}
      ${result.files && result.files.length > 0 ? `
        <div class="result-subsection">
          <h5>📁 Files Created</h5>
          <ul class="files-list">
            ${result.files.map(f => `
              <li>
                <span class="file-icon">${f.type === "directory" ? "📁" : "📄"}</span>
                <span class="file-path">${escapeHtml(f.path)}</span>
                ${f.size ? `<span class="file-size">(${formatBytes(f.size)})</span>` : ''}
              </li>
            `).join('')}
          </ul>
        </div>
      ` : ''}
      ${result.error ? `<div class="result-subsection error">${escapeHtml(result.error)}</div>` : ''}
    </div>
  `;
}

function buildBrowserTaskResultContent(result) {
  return `
    <div class="final-result-section">
      ${result.summary ? `<p class="result-summary">${escapeHtml(result.summary)}</p>` : ''}
      ${result.final_url ? `<div class="result-subsection"><strong>Final URL:</strong> <a href="${escapeHtml(result.final_url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(result.final_url)}</a></div>` : ''}
      ${result.screenshots && result.screenshots.length > 0 ? `
        <div class="result-subsection">
          <h5>📸 Screenshots</h5>
          <div class="screenshots-grid">
            ${result.screenshots.map(s => `<img src="${escapeHtml(s)}" alt="Screenshot" class="result-screenshot">`).join('')}
          </div>
        </div>
      ` : ''}
      ${result.actions && result.actions.length > 0 ? `
        <div class="result-subsection">
          <h5>Actions Performed</h5>
          <ul class="actions-list">
            ${result.actions.map(a => `<li>${escapeHtml(a)}</li>`).join('')}
          </ul>
        </div>
      ` : ''}
    </div>
  `;
}

function buildPartialResultContent(result) {
  return `
    <div class="final-result-section">
      ${result.summary ? `<p class="result-summary">${escapeHtml(result.summary)}</p>` : ''}
      <div class="result-header-info">
        <span class="completion-badge">${Math.round(result.completion_percentage || 0)}% complete</span>
      </div>
      ${result.completed_steps && result.completed_steps.length > 0 ? `
        <div class="result-subsection">
          <h5>✅ Completed Steps</h5>
          <ul>${result.completed_steps.map(s => `<li>${escapeHtml(s)}</li>`).join('')}</ul>
        </div>
      ` : ''}
      ${result.remaining_steps && result.remaining_steps.length > 0 ? `
        <div class="result-subsection warning">
          <h5>⏳ Remaining Steps</h5>
          <ul>${result.remaining_steps.map(s => `<li>${escapeHtml(s)}</li>`).join('')}</ul>
        </div>
      ` : ''}
      ${result.blocking_reason ? `<div class="result-subsection error"><strong>Blocking:</strong> ${escapeHtml(result.blocking_reason)}</div>` : ''}
    </div>
  `;
}

function buildBlockedResultContent(result) {
  return `
    <div class="final-result-section">
      ${result.summary ? `<p class="result-summary">${escapeHtml(result.summary)}</p>` : ''}
      ${result.blocking_reason ? `<div class="result-subsection error"><strong>Reason:</strong> ${escapeHtml(result.blocking_reason)}</div>` : ''}
      ${result.required_action ? `<div class="result-subsection"><strong>Required Action:</strong> ${escapeHtml(result.required_action)}</div>` : ''}
      ${result.approval_needed ? `<div class="result-subsection approval"><strong>Approval Needed:</strong> ${escapeHtml(result.approval_needed)}</div>` : ''}
    </div>
  `;
}

function buildGenericResultContent(result) {
  // Try to extract meaningful data from result
  let content = '';
  if (result.data) {
    try {
      content = JSON.stringify(result.data, null, 2);
    } catch {
      content = String(result.data);
    }
  } else if (result.content) {
    content = String(result.content);
  } else {
    content = JSON.stringify(result, null, 2);
  }
  return `
    <div class="final-result-section">
      <div class="result-subsection">
        <pre class="generic-result-json">${escapeHtml(content)}</pre>
      </div>
    </div>
  `;
}


async function downloadDeliverableByUrl(url, format) {
  try {
    const res = await fetch(url);
    if (!res.ok) throw new Error(`Failed to download: ${res.statusText}`);

    const blob = await res.blob();
    const downloadUrl = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = downloadUrl;
    a.download = `deliverable_${Date.now()}.${format}`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(downloadUrl);
  } catch (err) {
    alert(`Download failed: ${err.message}`);
  }
}

// Verdict Final Handler
function handleVerdictFinal(data) {
  console.log("Verdict Final:", data);
  const banner = document.getElementById("verdictBanner");
  if (!banner) return;

  const satisfied = data.satisfied === true;
  const goalSatisfaction = data.goal_satisfaction || "UNKNOWN";
  const evidenceValidity = data.evidence_validity || "UNKNOWN";
  const actionSuccess = data.action_success || "UNKNOWN";
  const mismatches = data.mismatches || [];
  const missingRequirements = data.missing_requirements || [];
  const recoveryHint = data.recovery_hint || "";

  // Apply not-satisfied class for styling
  if (satisfied) {
    banner.classList.remove("not-satisfied");
  } else {
    banner.classList.add("not-satisfied");
  }

  let html = `
    <div class="verdict-header">
      <div class="verdict-icon">${satisfied ? "✅" : "❌"}</div>
      <div>
        <strong>Task ${satisfied ? "Satisfied" : "Not Satisfied"}</strong>
        <p style="font-size: 12px; color: #64748B; margin-top: 4px;">Goal: ${goalSatisfaction} | Evidence: ${evidenceValidity} | Actions: ${actionSuccess}</p>
      </div>
    </div>
  `;

  if (mismatches.length > 0) {
    html += `<div class="verdict-section"><strong>⚠️ Mismatches Found:</strong><ul>`;
    mismatches.forEach(m => html += `<li>${escapeHtml(m)}</li>`);
    html += `</ul></div>`;
  }

  if (missingRequirements.length > 0) {
    html += `<div class="verdict-section"><strong>📋 Missing Requirements:</strong><ul>`;
    missingRequirements.forEach(m => html += `<li>${escapeHtml(m)}</li>`);
    html += `</ul></div>`;
  }

  if (recoveryHint) {
    html += `<div class="verdict-section recovery-hint"><strong>💡 Recovery Hint:</strong><p>${escapeHtml(recoveryHint)}</p></div>`;
  }

  const contentDiv = document.getElementById("verdictContent");
  if (contentDiv) contentDiv.innerHTML = html;
  banner.style.display = "block";
}

// Goal Integrity Recovery Hint Handler
function handleGoalIntegrityRecoveryHint(data) {
  console.log("Goal Integrity Recovery Hint:", data);
  const banner = document.getElementById("recoveryHintBanner");
  if (!banner) return;

  const hint = data.hint || data.recovery_hint || data.message || "Goal integrity check detected a mismatch. Consider replanning.";
  const mismatchedStep = data.mismatched_step || "";
  const expectedCategory = data.expected_category || "";
  const actualCategory = data.actual_category || "";

  let html = `
    <div class="recovery-hint-header">
      <div class="recovery-hint-icon">🔄</div>
      <div>
        <strong>Goal Integrity Recovery Required</strong>
      </div>
    </div>
    <div class="recovery-hint-message">${escapeHtml(hint)}</div>
  `;

  if (mismatchedStep || expectedCategory || actualCategory) {
    html += `<div class="recovery-hint-details">`;
    if (mismatchedStep) html += `<div><strong>Mismatched Step:</strong> ${escapeHtml(mismatchedStep)}</div>`;
    if (expectedCategory) html += `<div><strong>Expected:</strong> ${escapeHtml(expectedCategory)}</div>`;
    if (actualCategory) html += `<div><strong>Actual:</strong> ${escapeHtml(actualCategory)}</div>`;
    html += `</div>`;
  }

  const contentDiv = document.getElementById("recoveryHintContent");
  if (contentDiv) contentDiv.innerHTML = html;
  banner.style.display = "block";
}

// Task Reconciliation Required Handler
function handleTaskReconciliationRequired(data) {
  console.log("Task Reconciliation Required:", data);
  const banner = document.getElementById("reconciliationBanner");
  if (!banner) return;

  const reason = data.reason || "The goal understanding has drifted from the original intent. Reconciliation is required.";
  const originalGoal = data.original_goal || "";
  const currentGoal = data.current_goal || "";
  const driftType = data.drift_type || "semantic";

  let html = `
    <div class="reconciliation-header">
      <div class="reconciliation-icon">⚖️</div>
      <div>
        <strong>Goal Reconciliation Required</strong>
        <p style="font-size: 12px; color: #64748B; margin-top: 4px;">${escapeHtml(reason)}</p>
      </div>
    </div>
  `;

  if (originalGoal || currentGoal) {
    html += `<div class="reconciliation-comparison">`;
    if (originalGoal) html += `<div class="reconciliation-goal original"><strong>Original Goal:</strong> ${escapeHtml(originalGoal)}</div>`;
    if (currentGoal) html += `<div class="reconciliation-goal current"><strong>Current Understanding:</strong> ${escapeHtml(currentGoal)}</div>`;
    html += `</div>`;
  }

  html += `
    <div class="reconciliation-actions">
      <button class="btn btn-primary" onclick="requestReplanWithHint()">Replan with Recovery Hint</button>
      <button class="btn btn-secondary" onclick="provideReconciliationInput()">Provide Manual Input</button>
      <button class="btn btn-danger" onclick="cancelReconciliation()">Cancel Task</button>
    </div>
  `;

  const contentDiv = document.getElementById("reconciliationContent");
  if (contentDiv) contentDiv.innerHTML = html;
  banner.style.display = "block";
}

function showClarificationBanner(data) {
  const banner = document.getElementById("clarificationBanner");
  if (!banner) return;
  banner.style.display = "block";

  const list = document.getElementById("clarificationQuestionsList");
  if (list) {
    list.innerHTML = "";
    const questions = data.questions || ["Please provide additional parameters to proceed with your request."];
    questions.forEach((q) => {
      const li = document.createElement("li");
      li.innerText = `• ${q}`;
      list.appendChild(li);
    });
  }

  const input = document.getElementById("clarificationInput");
  if (input) {
    input.value = "";
    setTimeout(() => input.focus(), 100);
  }
}

function hideClarificationBanner() {
  const banner = document.getElementById("clarificationBanner");
  if (banner) banner.style.display = "none";
}

function hideVerdictBanner() {
  const banner = document.getElementById("verdictBanner");
  if (banner) banner.style.display = "none";
}

function hideRecoveryHintBanner() {
  const banner = document.getElementById("recoveryHintBanner");
  if (banner) banner.style.display = "none";
}

function hideReconciliationBanner() {
  const banner = document.getElementById("reconciliationBanner");
  if (banner) banner.style.display = "none";
}

async function requestReplanWithHint() {
  const taskId = document.getElementById("wsTaskId")?.innerText;
  if (!taskId) return;

  try {
    const resp = await fetch(`/api/tasks/${taskId}/replan`, {
      method: "POST",
      headers: getAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ use_recovery_hint: true }),
    });
    if (resp.ok) {
      hideReconciliationBanner();
    } else {
      console.error("Failed to request replan", await resp.text());
    }
  } catch (err) {
    console.error("Error requesting replan", err);
  }
}

async function provideReconciliationInput() {
  const input = prompt("Enter your clarification or corrected goal understanding:");
  if (!input) return;

  const taskId = document.getElementById("wsTaskId")?.innerText;
  if (!taskId) return;

  try {
    const resp = await fetch(`/api/tasks/${taskId}/clarify`, {
      method: "POST",
      headers: getAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ answer: input }),
    });
    if (resp.ok) {
      hideReconciliationBanner();
    } else {
      console.error("Failed to submit reconciliation input", await resp.text());
    }
  } catch (err) {
    console.error("Error submitting reconciliation input", err);
  }
}

async function cancelReconciliation() {
  const taskId = document.getElementById("wsTaskId")?.innerText;
  if (!taskId) return;

  try {
    const resp = await fetch(`/api/tasks/${taskId}/cancel`, { method: "POST", headers: getAuthHeaders() });
    if (resp.ok) {
      hideReconciliationBanner();
    }
  } catch (err) {
    console.error("Error cancelling task", err);
  }
}

async function submitClarification() {
  const input = document.getElementById("clarificationInput");
  const answer = (input ? input.value : "").trim();
  if (!answer) return;

  const taskId = document.getElementById("wsTaskId")?.innerText;
  if (!taskId) return;

  try {
    const resp = await fetch(`/api/tasks/${taskId}/clarify`, {
      method: "POST",
      headers: getAuthHeaders({ "Content-Type": "application/json" }),
      body: JSON.stringify({ answer: answer }),
    });
    if (resp.ok) {
      hideClarificationBanner();
    } else {
      console.error("Failed to submit clarification", await resp.text());
    }
  } catch (err) {
    console.error("Error submitting clarification", err);
  }
}

function renderPlan(plan, understanding) {
  const container = document.getElementById("subtasksList");
  container.innerHTML = "";

  const box = document.getElementById("planUnderstandingBox");
  if (understanding && box) {
    box.style.display = "block";
    const goalText = document.getElementById("planGoalText");
    if (goalText) goalText.innerText = understanding.goal_summary || understanding.original_user_goal || "";
    const badge = document.getElementById("planIntentBadge");
    if (badge) badge.innerText = understanding.intent_type || "RESEARCH";

    const tagsGroup = document.getElementById("planConstraintsGroup");
    if (tagsGroup) {
      tagsGroup.innerHTML = "";

      // Budgets
      if (understanding.budgets && understanding.budgets.max_amount) {
        const p = document.createElement("span");
        p.className = "constraint-pill budget";
        p.innerText = `💰 Max Budget: ${understanding.budgets.currency || "INR"} ${Number(understanding.budgets.max_amount).toLocaleString()}`;
        tagsGroup.appendChild(p);
      }
      // Quantities
      if (understanding.quantities && understanding.quantities.count) {
        const p = document.createElement("span");
        p.className = "constraint-pill quantity";
        p.innerText = `🔢 Count: ${understanding.quantities.count}`;
        tagsGroup.appendChild(p);
      }
      // Deliverables
      if (understanding.expected_deliverables && understanding.expected_deliverables.length) {
        understanding.expected_deliverables.forEach((d) => {
          const p = document.createElement("span");
          p.className = "constraint-pill deliverable";
          p.innerText = `📄 ${d}`;
          tagsGroup.appendChild(p);
        });
      }
      // Priorities
      if (understanding.priorities && understanding.priorities.length) {
        understanding.priorities.forEach((pr) => {
          const p = document.createElement("span");
          p.className = "constraint-pill quantity";
          p.innerText = `★ Priority: ${pr}`;
          tagsGroup.appendChild(p);
        });
      }
      // Positive constraints
      if (understanding.positive_constraints && understanding.positive_constraints.length) {
        understanding.positive_constraints.forEach((c) => {
          const p = document.createElement("span");
          p.className = "constraint-pill positive";
          p.innerText = `✓ ${c}`;
          tagsGroup.appendChild(p);
        });
      }
      // Negative constraints
      if (understanding.negative_constraints && understanding.negative_constraints.length) {
        understanding.negative_constraints.forEach((c) => {
          const p = document.createElement("span");
          p.className = "constraint-pill negative";
          p.innerText = `✕ ${c}`;
          tagsGroup.appendChild(p);
        });
      }
    }
  }

  if (!plan || !plan.subtasks) return;

  plan.subtasks.forEach((sub) => {
    const item = document.createElement("div");
    item.className = "subtask-item pending";
    item.id = `sub-${sub.id}`;
    item.innerHTML = `
      <div class="subtask-status-icon">○</div>
      <div>
        <strong>Step ${sub.sequence}:</strong> ${escapeHtml(sub.description)}
      </div>
    `;
    container.appendChild(item);
  });
}

function markSubtaskInProgress(subtaskId) {
  const el = document.getElementById(`sub-${subtaskId}`);
  if (el) {
    el.className = "subtask-item in_progress";
    el.querySelector(".subtask-status-icon").innerText = "▶";
  }
}

function appendTimelineStep(step, verification) {
  if (!step) return;

  // Mark corresponding subtask completed
  if (step.subtask_id) {
    const subEl = document.getElementById(`sub-${step.subtask_id}`);
    if (subEl) {
      subEl.className = "subtask-item completed";
      subEl.querySelector(".subtask-status-icon").innerText = "✓";
    }
  }

  const timeline = document.getElementById("stepsTimeline");
  if (!timeline || !step) return;
  const seq = step.sequence ?? "•";
  const stepKey = step.step_id || `seq_${seq}`;
  const rawStatus = String(step.status || "completed").toLowerCase();
  const statusIcon = rawStatus === "completed" ? "✓" : (rawStatus === "failed" ? "✕" : (rawStatus === "retrying" ? "↻" : "●"));
  const statusLabel = rawStatus === "completed" ? "Completed" : (rawStatus === "failed" ? "Failed" : (rawStatus === "retrying" ? "Retrying" : "Running"));

  let card = timeline.querySelector(`[data-step-key="${CSS.escape(String(stepKey))}"]`);
  if (!card) {
    card = document.createElement("div");
    card.dataset.stepKey = String(stepKey);
    timeline.appendChild(card);
  }
  card.className = `timeline-step-card timeline-step--${rawStatus}`;
  const actionLabel = step.action_type ? String(step.action_type).toUpperCase() : "STEP";
  const summaryLabel = step.action_summary || "Executing action";
  card.innerHTML = `
    <div class="timeline-step-header">
      <span class="timeline-step-title"><span class="timeline-status-icon">${statusIcon}</span> #${escapeHtml(String(seq))} [${escapeHtml(actionLabel)}]</span>
      <span class="timeline-step-badge">${statusLabel}</span>
    </div>
    <div class="timeline-step-desc">${escapeHtml(summaryLabel)}</div>
    ${verification ? `<div class="timeline-verification-tag">✓ ${escapeHtml(verification.evidence || "Verified")}</div>` : ""}
  `;
}

function appendEvidence(evidence) {
  if (!evidence) return;
  const list = document.getElementById("evidenceList");
  const item = document.createElement("div");
  item.className = "evidence-card-item";
  item.innerHTML = `
    <div class="evidence-source">${escapeHtml(evidence.source_title || evidence.source_url)}</div>
    <div class="evidence-content">${escapeHtml(evidence.content)}</div>
  `;
  list.appendChild(item);
}

function updateBrowserPreview(screenshotUrl) {
  const img = document.getElementById("liveScreenshotImg");
  if (!img || !screenshotUrl) return;
  const previewEmpty = document.getElementById("browserPreviewEmpty");
  const previewContent = document.getElementById("browserPreviewContent");
  const previewToggle = document.getElementById("browserPreviewToggle");

  let fullUrl = String(screenshotUrl).replace(/^\/+/, "/");
  if (!fullUrl.startsWith("http") && !fullUrl.startsWith("/")) {
    fullUrl = `/screenshots/${fullUrl}`;
  }

  hasLiveScreenshot = true;
  if (previewEmpty) previewEmpty.style.display = "none";
  if (previewContent && previewContent.hidden) {
    previewContent.hidden = false;
    previewContent.classList.remove("collapsed");
    if (previewToggle) previewToggle.setAttribute("aria-expanded", "true");
  }

  const separator = fullUrl.includes("?") ? "&" : "?";
  img.style.display = "block";
  img.src = `${fullUrl}${separator}t=${Date.now()}`;
  img.alt = "Browser live preview";
  img.onerror = () => {
    img.removeAttribute("src");
    img.style.display = "none";
    if (previewEmpty) previewEmpty.style.display = "flex";
    img.alt = "Browser preview unavailable";
    hasLiveScreenshot = false;
  };
  img.onload = () => {
    img.style.display = "block";
    if (previewEmpty) previewEmpty.style.display = "none";
    img.alt = "Browser live preview";
  };
}

// Workspace Controls: Pause, Resume, Stop
function initWorkspaceControls() {
  document.getElementById("wsTraceBtn")?.addEventListener("click", () => {
    if (activeTaskId) {
      openTaskObservability(activeTaskId, "trace");
    } else {
      alert("No active task loaded in workspace.");
    }
  });

  // New Task button - resets workspace for fresh task
  document.getElementById("newTaskBtn")?.addEventListener("click", () => {
    resetWorkspace();
  });

  document.getElementById("pauseTaskBtn").addEventListener("click", async () => {
    if (!activeTaskId) return;
    await fetch(`/api/tasks/${activeTaskId}/pause`, { method: "POST" });
    document.getElementById("pauseTaskBtn").style.display = "none";
    document.getElementById("resumeTaskBtn").style.display = "inline-block";
  });

  document.getElementById("resumeTaskBtn").addEventListener("click", async () => {
    if (!activeTaskId) return;
    await fetch(`/api/tasks/${activeTaskId}/resume`, { method: "POST" });
    document.getElementById("resumeTaskBtn").style.display = "none";
    document.getElementById("pauseTaskBtn").style.display = "inline-block";
  });

  document.getElementById("cancelTaskBtn").addEventListener("click", async () => {
    if (!activeTaskId) return;
    await fetch(`/api/tasks/${activeTaskId}/cancel`, { method: "POST" });
  });

  document.getElementById("submitClarificationBtn")?.addEventListener("click", async () => {
    await submitClarification();
  });

  document.getElementById("cancelClarificationBtn")?.addEventListener("click", async () => {
    const taskId = document.getElementById("wsTaskId")?.innerText;
    if (taskId) {
      await fetch(`/api/tasks/${taskId}/cancel`, { method: "POST", headers: getAuthHeaders() });
      hideClarificationBanner();
    }
  });

  document.getElementById("clarificationInput")?.addEventListener("keydown", async (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      await submitClarification();
    }
  });

  // Plan Confirmation Banner handlers
  document.getElementById("confirmPlanBtn")?.addEventListener("click", async () => {
    if (!activeTaskId) return;
    await fetch(`/api/tasks/${activeTaskId}/confirm_plan`, { method: "POST", headers: getAuthHeaders() });
    hidePlanConfirmBanner();
  });

  document.getElementById("rejectPlanBtn")?.addEventListener("click", async () => {
    const taskId = document.getElementById("wsTaskId")?.innerText;
    if (taskId) {
      await fetch(`/api/tasks/${taskId}/cancel`, { method: "POST", headers: getAuthHeaders() });
      hidePlanConfirmBanner();
    }
  });

  // Browser preview toggle - compact by default
  const browserPreviewToggle = document.getElementById("browserPreviewToggle");
  const browserPreviewContent = document.getElementById("browserPreviewContent");
  if (browserPreviewToggle && browserPreviewContent) {
    // Start compact (hidden)
    browserPreviewContent.hidden = true;
    browserPreviewToggle.setAttribute("aria-expanded", "false");
    browserPreviewToggle.querySelector(".collapse-icon")?.classList.add("collapsed");

    browserPreviewToggle.addEventListener("click", () => {
      browserPreviewCompact = !browserPreviewCompact;
      browserPreviewContent.hidden = browserPreviewCompact;
      browserPreviewToggle.setAttribute("aria-expanded", !browserPreviewCompact);
      browserPreviewToggle.querySelector(".collapse-icon")?.classList.toggle("collapsed", browserPreviewCompact);
      browserPreviewToggle.querySelector(".collapse-hint").textContent = browserPreviewCompact ? "Preview" : "Hide Preview";
    });
  }
}

// Tasks History with Search, Filter, Sort, Pagination
async function loadTasksHistory() {
  const tbody = document.getElementById("tasksTableBody");
  const paginationInfo = document.getElementById("tasksPaginationInfo");
  const prevBtn = document.getElementById("tasksPrevPageBtn");
  const nextBtn = document.getElementById("tasksNextPageBtn");

  if (isLoadingTasks) return;
  isLoadingTasks = true;

  // Show loading skeleton
  showLoadingSkeleton("tasksTableBody", "table");

  try {
    const params = new URLSearchParams({
      search: tasksHistoryParams.search,
      filter: tasksHistoryParams.filter,
      sort: tasksHistoryParams.sort,
      page: tasksHistoryParams.page,
      page_size: tasksHistoryParams.pageSize
    });

    const res = await fetch(`/api/tasks?${params.toString()}`, {
      headers: getAuthHeaders(),
      credentials: "include",
    });
    const data = await res.json();

    // Handle both array response and paginated response
    const tasks = Array.isArray(data) ? data : data.tasks || [];
    const total = Array.isArray(data) ? data.length : (data.total || tasks.length);
    const totalPages = Array.isArray(data) ? 1 : (data.total_pages || 1);

    tbody.innerHTML = "";

    if (tasks.length === 0) {
      tbody.innerHTML = "<tr><td colspan='7'>No tasks yet. Create one on the Home screen!</td></tr>";
    } else {
      tasks.forEach((t) => {
        const row = document.createElement("tr");
        row.innerHTML = `
          <td><strong>${escapeHtml(t.title || t.instruction || t.id)}</strong></td>
          <td>${escapeHtml(t.task_type || "general")}</td>
          <td><span class="status-badge ${(t.status || "unknown").toLowerCase()}">${escapeHtml(t.status || "UNKNOWN")}</span></td>
          <td>${new Date(t.created_at).toLocaleString()}</td>
          <td>${escapeHtml(t.duration_ms ? `${t.duration_ms}ms` : "--")}</td>
          <td>${escapeHtml(t.result_summary ? t.result_summary.substring(0, 50) + "..." : "--")}</td>
          <td>
            <div style="display:flex; gap:6px; flex-wrap:wrap;">
              <button class="btn btn-secondary btn-sm" onclick="viewTaskDetails('${escapeHtml(t.id)}')">Live View</button>
              <button class="btn btn-secondary btn-sm" onclick="openTaskObservability('${escapeHtml(t.id)}', 'trace')" title="Inspect distributed execution trace">Trace</button>
              <button class="btn btn-secondary btn-sm" onclick="openTaskObservability('${escapeHtml(t.id)}', 'replay')" title="Step through historical replay">Replay</button>
              <button class="btn btn-secondary btn-sm" onclick="openTaskObservability('${escapeHtml(t.id)}', 'diagnostics')" title="View automated diagnostics summary">Diagnostics</button>
            </div>
          </td>
        `;
        tbody.appendChild(row);
      });
    }

    // Update pagination UI
    if (paginationInfo) {
      paginationInfo.textContent = `Page ${tasksHistoryParams.page} of ${totalPages} (${total} total)`;
    }
    if (prevBtn) prevBtn.disabled = tasksHistoryParams.page <= 1;
    if (nextBtn) nextBtn.disabled = tasksHistoryParams.page >= totalPages;

    hideLoadingSkeleton("tasksTableBody");
  } catch (e) {
    tbody.innerHTML = `<tr><td colspan='7'>Error loading tasks: ${escapeHtml(e.message)}</td></tr>`;
    hideLoadingSkeleton("tasksTableBody");
  } finally {
    isLoadingTasks = false;
  }
}

async function viewTaskDetails(taskId) {
  try {
    const res = await fetch(`/api/tasks/${taskId}`);
    const task = await res.json();
    activeTaskId = task.id;
    try { sessionStorage.setItem("bennie_active_task_id", task.id); } catch (_) {}
    openWorkspace(task);

    if (task.plan) renderPlan(task.plan);
    if (task.steps) {
      task.steps.forEach((s) => appendTimelineStep(s));
      if (task.steps.length > 0 && task.steps[task.steps.length - 1].screenshot_path) {
        updateBrowserPreview(`/${task.steps[task.steps.length - 1].screenshot_path}`);
      }
    }
    const terminalStatuses = ["COMPLETED", "PARTIALLY_COMPLETED", "FAILED", "BLOCKED", "CANCELLED"];
    if (task.evidence && task.evidence.length > 0) {
      document.getElementById("browserUrlDisplay").innerText = task.evidence[task.evidence.length - 1].source_url || task.status;
    } else if (terminalStatuses.includes(task.status)) {
      document.getElementById("browserUrlDisplay").innerText = task.result_summary || (task.status === "FAILED" ? "Task Failed" : `Task ${task.status}`);
    } else if (task.status === "AWAITING_CLARIFICATION" || task.status === "CLARIFICATION_REQUIRED") {
      document.getElementById("browserUrlDisplay").innerText = "Browser Idle";
    } else if (task.status !== "IDLE") {
      document.getElementById("browserUrlDisplay").innerText = `Task ${task.status}`;
    }
    if (task.evidence) {
      task.evidence.forEach((e) => appendEvidence(e));
    }
    const repRes = await fetch(`/api/research/${encodeURIComponent(taskId)}`);
    if (repRes.ok) {
      const report = await repRes.json();
      const list = document.getElementById("evidenceList");
      const btnWrap = document.createElement("div");
      btnWrap.innerHTML = `<button class="btn btn-primary" style="margin-top:8px;" onclick="activeResearchTaskId='${escapeHtml(taskId)}'; loadResearchReport('${escapeHtml(taskId)}'); switchTab('research');">Open Research Synthesis Report</button>`;
      list.prepend(btnWrap);
    }
  } catch (e) {
    alert(`Failed to load task details: ${e.message}`);
  }
}

function showApprovalBanner(data) {
  const banner = document.getElementById("approvalBanner");
  const title = document.getElementById("approvalTitle");
  const desc = document.getElementById("approvalDesc");
  const actionStr = String((data && data.action) || "Proceed with action");
  const riskStr = String((data && data.risk_level) || "high");
  const reasonStr = String((data && data.reason) || "Explicit user approval is required before proceeding.");
  const paramsObj = (data && data.parameters) || {};
  title.innerText = `Approval Required: ${actionStr.toUpperCase()} (${riskStr.toUpperCase()} RISK)`;
  desc.innerText = Object.keys(paramsObj).length > 0
    ? `${reasonStr} | Parameters: ${JSON.stringify(paramsObj)}`
    : reasonStr;

  // Store the action for binding to the approve/reject buttons
  banner.dataset.action = actionStr;
  banner.dataset.parameters = JSON.stringify(paramsObj);

  banner.style.display = "flex";
}

function showPlanConfirmBanner(data) {
  const banner = document.getElementById("planConfirmBanner");
  const title = document.getElementById("planConfirmTitle");
  const desc = document.getElementById("planConfirmDesc");

  if (title) title.innerText = "Plan Ready for Confirmation";
  if (desc) desc.innerText = data.message || "Review the execution plan and confirm to start browser automation.";

  banner.style.display = "flex";
}

function initApprovalControls() {
  document.getElementById("approveBtn").addEventListener("click", async () => {
    if (!activeTaskId) return;
    const banner = document.getElementById("approvalBanner");
    const action = banner.dataset.action;
    const parameters = banner.dataset.parameters ? JSON.parse(banner.dataset.parameters) : {};
    try {
      const resp = await fetch(`/api/tasks/${activeTaskId}/approve`, {
        method: "POST",
        headers: getAuthHeaders({ "Content-Type": "application/json" }),
        credentials: "include",
        body: JSON.stringify({ decision: "approved", action, parameters })
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      banner.style.display = "none";
    } catch (err) {
      console.error("Approval failed:", err);
      alert(`Failed to approve: ${err.message}`);
    }
  });

  document.getElementById("rejectBtn").addEventListener("click", async () => {
    if (!activeTaskId) return;
    const banner = document.getElementById("approvalBanner");
    const action = banner.dataset.action;
    const parameters = banner.dataset.parameters ? JSON.parse(banner.dataset.parameters) : {};
    try {
      const resp = await fetch(`/api/tasks/${activeTaskId}/approve`, {
        method: "POST",
        headers: getAuthHeaders({ "Content-Type": "application/json" }),
        credentials: "include",
        body: JSON.stringify({ decision: "rejected", action, parameters })
      });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      banner.style.display = "none";
    } catch (err) {
      console.error("Rejection failed:", err);
      alert(`Failed to reject: ${err.message}`);
    }
  });
}

// Browser Controller Status & Tabs
async function loadBrowserStatus() {
  const box = document.getElementById("browserStatusDetails");
  const tabsBody = document.getElementById("browserTabsBody");
  if (!box && !tabsBody) return;

  try {
    const res = await fetch("/api/browser/status");
    const status = await res.json();
    if (box) {
      const ctrlText = status.user_takeover
        ? "<span style='color:#EF4444;font-weight:600;'>User Takeover Active</span>"
        : (status.active ? "<span style='color:#10B981;font-weight:600;'>Autonomous Agent Active</span>" : "<span style='color:#64748b;font-weight:600;'>Agent Idle</span>");
      box.innerHTML = `
        <p><strong>Active:</strong> ${status.active ? "Yes" : "Idle"}</p>
        <p><strong>Current URL:</strong> ${escapeHtml(status.url || "None")}</p>
        <p><strong>Page Title:</strong> ${escapeHtml(status.title || "None")}</p>
        <p><strong>Open Tabs:</strong> ${status.tabs_count || 0}</p>
        <p><strong>Control Mode:</strong> ${ctrlText}</p>
      `;
    }

    const takeoverBtn = document.getElementById("toggleTakeoverBtn");
    if (takeoverBtn) takeoverBtn.innerText = status.user_takeover ? "🤖 Return Control to Bennie" : "🎮 Take Over Control";

    if (!tabsBody) return;
    const tabsRes = await fetch("/api/browser/tabs");
    const tabs = await tabsRes.json();
    tabsBody.innerHTML = "";
    if (tabs.length === 0) {
      tabsBody.innerHTML = "<tr><td colspan='5'>No open tabs</td></tr>";
    } else {
      tabs.forEach((tab) => {
        const row = document.createElement("tr");
        row.innerHTML = `
          <td><strong>${tab.index}</strong></td>
          <td>${escapeHtml(tab.title || "New Tab")}</td>
          <td>${escapeHtml(tab.url)}</td>
          <td>${tab.is_active ? "● Active" : "○"}</td>
          <td>
            <button class="btn btn-secondary" onclick="switchTabItem(${tab.index})">Switch</button>
            <button class="btn btn-danger" onclick="closeTabItem(${tab.index})">Close</button>
          </td>
        `;
        tabsBody.appendChild(row);
      });
    }
  } catch (e) {
    box.innerHTML = `<p>Error reading browser status: ${e.message}</p>`;
  }
}

async function switchTabItem(index) {
  await fetch(`/api/browser/tabs/${index}/switch`, { method: "POST" });
  await loadBrowserStatus();
}

async function closeTabItem(index) {
  await fetch(`/api/browser/tabs/${index}`, { method: "DELETE" });
  await loadBrowserStatus();
}

function initBrowserControllerControls() {
  const tkBtn = document.getElementById("toggleTakeoverBtn");
  if (tkBtn) tkBtn.addEventListener("click", async () => {
    const statusRes = await fetch("/api/browser/status");
    const status = await statusRes.json();
    const newTakeover = !status.user_takeover;
    await fetch("/api/browser/takeover", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ takeover: newTakeover })
    });
    await loadBrowserStatus();
  });

  const ntBtn = document.getElementById("newTabBtn");
  if (ntBtn) ntBtn.addEventListener("click", async () => {
    const url = prompt("Enter URL for new tab:", "https://example.com");
    if (url) {
      await fetch("/api/browser/tabs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url })
      });
      await loadBrowserStatus();
    }
  });
}

// System Health Check
async function checkSystemHealth() {
  const badge = document.getElementById("systemStatusBadge");
  try {
    const res = await fetch("/api/health");
    const health = await res.json();
    if (health.status === "healthy") {
      badge.innerText = "● Bennie Engine Connected (Local-First)";
      badge.style.color = "#10B981";
    }
  } catch (e) {
    badge.innerText = "○ Connecting to Engine...";
    badge.style.color = "#F59E0B";
  }
}

function initNotificationsCenter() {
  const btn = document.getElementById("notificationsBtn");
  const pop = document.getElementById("notificationsPopover");
  const markBtn = document.getElementById("markNotificationsReadBtn");
  if (btn && pop) {
    btn.addEventListener("click", async () => {
      const opening = pop.style.display === "none";
      pop.style.display = opening ? "block" : "none";
      if (opening) await loadNotifications();
    });
  }
  if (markBtn) {
    markBtn.addEventListener("click", async () => {
      await fetch("/api/notifications/read", { method: "POST" });
      await loadNotifications();
    });
  }
  loadNotifications();
}

async function loadNotifications() {
  try {
    const res = await fetch("/api/notifications");
    if (!res.ok) return;
    const data = await res.json();
    const dot = document.getElementById("notificationsUnreadDot");
    if (dot) dot.style.display = (data.unread_count || 0) > 0 ? "block" : "none";
    const list = document.getElementById("notificationsList");
    if (!list) return;
    if (!data.items || !data.items.length) {
      list.innerHTML = '<div class="empty-muted">No notifications yet.</div>';
      return;
    }
    list.innerHTML = "";
    data.items.forEach((n) => {
      const item = document.createElement("div");
      item.className = `notification-item ${n.read ? "" : "unread"}`;
      item.innerHTML = `<strong>${escapeHtml(n.title)}</strong><div>${escapeHtml(n.message)}</div>`;
      list.appendChild(item);
    });
  } catch (e) {
    // ignore
  }
}

function initSettingsRoutingView() {
  const saveBtn = document.getElementById("saveRoutingBtn");
  const resetBtn = document.getElementById("resetCircuitBtn");
  if (saveBtn) {
    saveBtn.addEventListener("click", async () => {
      const policy = document.getElementById("routingPolicySelect")?.value || "auto";
      await fetch("/api/providers/routing", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ policy }),
      });
      await loadOptimizationSettings();
    });
  }
  if (resetBtn) {
    resetBtn.addEventListener("click", async () => {
      await fetch("/api/providers/routing", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reset_circuit: true }),
      });
      await loadOptimizationSettings();
    });
  }
}

async function loadOptimizationSettings() {
  try {
    const res = await fetch("/api/optimization/status");
    if (!res.ok) return;
    const data = await res.json();
    const hw = data.hardware || {};
    const rt = data.routing || {};
    const summaryEl = document.getElementById("optimizationSummaryLine");
    if (summaryEl) {
      summaryEl.textContent = `${hw.cpu_brand || "Host"} (${hw.total_ram_gb || "?"} GB RAM) — ${hw.feasibility_reason || ""}`;
    }
    const sel = document.getElementById("routingPolicySelect");
    if (sel && rt.policy) sel.value = rt.policy;
    const disp = document.getElementById("routingProvidersDisplay");
    if (disp) {
      disp.value = `Primary: ${rt.primary_model || "None"} | Fallback: ${rt.fallback_model} | Circuit Open: ${rt.circuit_open}`;
    }
  } catch (e) {
    // ignore
  }
}

async function loadChatsView() {
  const container = document.getElementById("chatsList");
  const newBtn = document.getElementById("newChatTaskBtn");
  if (newBtn && !newBtn.dataset.bound) {
    newBtn.dataset.bound = "1";
    newBtn.addEventListener("click", () => {
      switchTab("home");
      document.getElementById("taskInput")?.focus();
    });
  }
  if (!container) return;
  container.innerHTML = '<div class="empty-muted">Loading conversations &amp; task transcripts...</div>';
  try {
    const [chatRes, taskRes] = await Promise.all([
      fetch("/api/chat/sessions", { headers: getAuthHeaders(), credentials: "include" }).catch(() => null),
      fetch("/api/tasks?page_size=25", { headers: getAuthHeaders(), credentials: "include" }),
    ]);
    const chatData = chatRes && chatRes.ok ? await chatRes.json() : { sessions: [] };
    const sessions = Array.isArray(chatData?.sessions) ? chatData.sessions : [];
    const taskData = taskRes && taskRes.ok ? await taskRes.json() : { tasks: [] };
    const tasks = Array.isArray(taskData) ? taskData : (taskData.tasks || []);
    if (!sessions.length && !tasks.length) {
      container.innerHTML = '<div class="empty-muted">No chat sessions or task conversations yet. Start one on Home!</div>';
      return;
    }
    container.innerHTML = "";
    sessions.forEach((s) => {
      const card = document.createElement("div");
      card.className = "memory-item";
      card.innerHTML = `
        <div style="display:flex; justify-content:space-between; align-items:center; gap:10px;">
          <strong>Chat: ${escapeHtml(s.last_message || s.session_id)}</strong>
          <span class="badge-pill">${Number(s.message_count || 0)} msgs</span>
        </div>
        <div class="meta-caption" style="margin-top:4px;">Session: ${escapeHtml(s.session_id)} • ${escapeHtml(s.updated_at || s.created_at || "")}</div>
      `;
      container.appendChild(card);
    });
    tasks.forEach((t) => {
      const card = document.createElement("div");
      card.className = "memory-item";
      card.innerHTML = `
        <div style="display:flex; justify-content:space-between; align-items:center; gap:10px;">
          <strong>${escapeHtml(t.instruction || t.title || t.id)}</strong>
          <span class="badge-pill">${escapeHtml(t.status || "UNKNOWN")}</span>
        </div>
        <div class="meta-caption" style="margin-top:4px;">ID: ${escapeHtml(t.id)} • ${escapeHtml(t.created_at || "")}</div>
        <div style="margin-top:8px;">
          <button class="btn btn-sm btn-secondary open-chat-task-btn">Open Workspace Transcript</button>
        </div>
      `;
      card.querySelector(".open-chat-task-btn")?.addEventListener("click", () => openExistingTask(t.id));
      container.appendChild(card);
    });
  } catch (err) {
    container.innerHTML = `<div class="empty-muted">Failed to load task chats: ${escapeHtml(err.message)}</div>`;
  }
}

async function loadAppsView() {
  const grid = document.getElementById("appsGrid");
  const refreshBtn = document.getElementById("refreshAppsBtn");
  if (refreshBtn && !refreshBtn.dataset.bound) {
    refreshBtn.dataset.bound = "1";
    refreshBtn.addEventListener("click", loadAppsView);
  }
  if (!grid) return;
  grid.innerHTML = '<div class="card"><p class="empty-muted">Checking local services...</p></div>';
  try {
    const [healthRes, provRes, extRes] = await Promise.all([
      fetch("/api/health"),
      fetch("/api/providers/status"),
      fetch("/api/extension/status"),
    ]);
    const health = healthRes.ok ? await healthRes.json() : {};
    const prov = provRes.ok ? await provRes.json() : {};
    const ext = extRes.ok ? await extRes.json() : {};
    grid.innerHTML = `
      <div class="card">
        <h3 class="card-title">Bennie Local Runtime</h3>
        <p class="meta-caption">Status: <strong>${escapeHtml(health.status || "unknown")}</strong> • Version ${escapeHtml(health.version || "2.0.0")}</p>
        <p class="meta-caption">Checkpoints: <strong>${health.checkpoints?.is_durable ? "Durable (Redis)" : "Volatile (In-Memory Fallback)"}</strong></p>
        <p class="meta-caption">Browser: ${escapeHtml(JSON.stringify(health.browser || {}))}</p>
      </div>
      <div class="card">
        <h3 class="card-title">Model & Embedding Providers</h3>
        <p class="meta-caption">Model: <strong>${escapeHtml(prov.model_name || "local_heuristic")}</strong> (${escapeHtml(prov.model_provider || "")})</p>
        <p class="meta-caption">Embeddings: <strong>${escapeHtml(prov.embedding_model || "none")}</strong> (Available: ${prov.embedding_available ? "Yes" : "Fallback"})</p>
      </div>
      <div class="card">
        <h3 class="card-title">Chrome Extension Bridge</h3>
        <p class="meta-caption">Bridge Active: <strong>${ext.bridge_active ? "Yes (Local-Only)" : "No"}</strong></p>
        <p class="meta-caption">Manifest Present: <strong>${ext.manifest_present ? "Yes (extension/manifest.json)" : "No"}</strong></p>
        <p class="meta-caption">Endpoint: <code>${escapeHtml(ext.endpoint || "/api/extension/handover")}</code></p>
      </div>
    `;
  } catch (err) {
    grid.innerHTML = `<div class="card"><p class="empty-muted">Error checking apps: ${escapeHtml(err.message)}</p></div>`;
  }
}

document.addEventListener("DOMContentLoaded", () => {
  const bindCtrl = (id, action) => {
    const el = document.getElementById(id);
    if (el) {
      el.addEventListener("click", async () => {
        await fetch("/api/automations/control", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action }),
        });
        await refreshSchedulerControlBadge();
      });
    }
  };
  bindCtrl("pauseAllAutoBtn", "pause_all");
  bindCtrl("resumeAllAutoBtn", "resume_all");
  bindCtrl("emergencyStopAutoBtn", "emergency_stop");
  refreshSchedulerControlBadge();
});

async function refreshSchedulerControlBadge() {
  try {
    const res = await fetch("/api/automations/control");
    if (!res.ok) return;
    const state = await res.json();
    const badge = document.getElementById("schedulerControlBadge");
    if (!badge) return;
    if (state.emergency_stop) {
      badge.textContent = "EMERGENCY STOPPED";
    } else if (state.global_paused) {
      badge.textContent = "PAUSED";
    } else {
      badge.textContent = `Active (${(state.active_runs || []).length} running)`;
    }
  } catch (e) {
    // ignore
  }
}

/* ==========================================================================
   Phase 4 Stage 4: Observability, Trace Explorer, Replay & Diagnostics
   ========================================================================== */

let obsActiveTaskId = null;
let obsCurrentReplayStep = 1;
let obsTotalReplaySteps = 1;
let obsCurrentTracePage = 1;
let obsTraceAbortController = null;

const BENNIE_LOGICAL_MODULES = [
  { name: "nexus", label: "Nexus", role: "Manager", desc: "Goal intake & graph orchestrator" },
  { name: "cortex", label: "Cortex", role: "Planner", desc: "Plan decomposition & step routing" },
  { name: "oculus", label: "Oculus", role: "Eyes", desc: "DOM visual snapshot & element grounding" },
  { name: "crosshair", label: "Crosshair", role: "Target", desc: "Coordinate & element localization" },
  { name: "aegis", label: "Aegis", role: "Safety", desc: "Security guardrails & human approvals" },
  { name: "striker", label: "Striker", role: "Hands", desc: "Browser & tool execution primitives" },
  { name: "verdict", label: "Verdict", role: "Checker", desc: "Post-execution verification & quality gate" },
  { name: "phoenix", label: "Phoenix", role: "Fixer", desc: "Autonomous retry & self-healing engine" },
  { name: "recall", label: "Recall", role: "Memory", desc: "Persistent semantic task memories" },
  { name: "celery_worker", label: "Runtime", role: "Worker", desc: "Celery distributed queue worker" }
];

async function apiFetch(url, options = {}) {
  const defaultHeaders = {
    "X-Bennie-Owner": "local_user",
    "X-Requested-With": "XMLHttpRequest",
  };
  const headers = { ...defaultHeaders, ...(options.headers || {}) };
  const fetchOpts = {
    ...options,
    headers,
    credentials: "same-origin",
  };
  const res = await fetch(url, fetchOpts);
  if (!res.ok) {
    let detail = `HTTP ${res.status}: ${res.statusText}`;
    try {
      const errJson = await res.json();
      if (errJson && errJson.detail) {
        detail = errJson.detail;
      }
    } catch (_) {}
    const err = new Error(detail);
    err.status = res.status;
    if (res.status === 401 || res.status === 403) {
      showAuthBanner(detail);
    }
    throw err;
  }
  return await res.json();
}

function showAuthBanner(message) {
  const banner = document.getElementById("obsAuthBanner");
  const msgEl = document.getElementById("obsAuthMessage");
  if (banner) {
    banner.style.display = "flex";
    if (msgEl) {
      msgEl.textContent = `🔒 ${message}`;
    }
  }
}

function hideAuthBanner() {
  const banner = document.getElementById("obsAuthBanner");
  if (banner) banner.style.display = "none";
}

window.bennieSubmitAuth = async function () {
  const ownerInput = document.getElementById("obsAuthOwnerInput");
  const tokenInput = document.getElementById("obsAuthTokenInput");
  const owner = ownerInput ? ownerInput.value.trim() : "local_user";
  const authToken = tokenInput ? tokenInput.value.trim() : "";

  try {
    const res = await fetch("/api/auth/session", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-Requested-With": "XMLHttpRequest",
      },
      credentials: "same-origin",
      body: JSON.stringify({ owner, auth_token: authToken || undefined }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: "Authentication failed" }));
      alert(`Authentication failed: ${err.detail || res.statusText}`);
      return;
    }
    hideAuthBanner();
    if (tokenInput) tokenInput.value = "";
    loadObservabilityTab();
  } catch (err) {
    alert(`Authentication request error: ${err.message}`);
  }
};

function initObservabilityView() {
  // 1. Sub-Tab Switching
  const navPills = document.querySelectorAll(".obs-nav-pill");
  navPills.forEach((pill) => {
    pill.addEventListener("click", () => {
      const targetPane = pill.getAttribute("data-obs-pane");
      switchObsPane(targetPane);
    });
  });

  // 2. Task Selector
  const selector = document.getElementById("obsTaskSelector");
  if (selector) {
    selector.addEventListener("change", (e) => {
      obsActiveTaskId = e.target.value || null;
      loadActiveObsPaneData();
    });
  }

  // 3. Global Refresh
  const refreshBtn = document.getElementById("obsRefreshBtn");
  if (refreshBtn) {
    refreshBtn.addEventListener("click", () => {
      loadObservabilityTab();
    });
  }

  // 4. Trace Filters
  const modFilter = document.getElementById("traceFilterModule");
  const statFilter = document.getElementById("traceFilterStatus");
  if (modFilter) modFilter.addEventListener("change", () => loadTaskTrace(obsActiveTaskId, 1));
  if (statFilter) statFilter.addEventListener("change", () => loadTaskTrace(obsActiveTaskId, 1));

  // 5. Trace View Mode Toggle
  const btnTimeline = document.getElementById("traceViewModeTimeline");
  const btnTree = document.getElementById("traceViewModeTree");
  if (btnTimeline && btnTree) {
    btnTimeline.addEventListener("click", () => {
      btnTimeline.classList.add("active");
      btnTree.classList.remove("active");
      document.getElementById("traceTimelineContainer").style.display = "block";
      document.getElementById("traceTreeContainer").style.display = "none";
    });
    btnTree.addEventListener("click", () => {
      btnTree.classList.add("active");
      btnTimeline.classList.remove("active");
      document.getElementById("traceTimelineContainer").style.display = "none";
      document.getElementById("traceTreeContainer").style.display = "block";
    });
  }

  // 6. Trace Pagination
  const prevBtn = document.getElementById("tracePrevPageBtn");
  const nextBtn = document.getElementById("traceNextPageBtn");
  if (prevBtn) {
    prevBtn.addEventListener("click", () => {
      if (obsCurrentTracePage > 1) {
        loadTaskTrace(obsActiveTaskId, obsCurrentTracePage - 1);
      }
    });
  }
  if (nextBtn) {
    nextBtn.addEventListener("click", () => {
      loadTaskTrace(obsActiveTaskId, obsCurrentTracePage + 1);
    });
  }

  // 7. Replay Controls
  const replayFirst = document.getElementById("replayFirstBtn");
  const replayPrev = document.getElementById("replayPrevBtn");
  const replayNext = document.getElementById("replayNextBtn");
  const replayLast = document.getElementById("replayLastBtn");

  if (replayFirst) replayFirst.addEventListener("click", () => loadTaskReplay(obsActiveTaskId, 1));
  if (replayPrev) replayPrev.addEventListener("click", () => loadTaskReplay(obsActiveTaskId, Math.max(1, obsCurrentReplayStep - 1)));
  if (replayNext) replayNext.addEventListener("click", () => loadTaskReplay(obsActiveTaskId, Math.min(obsTotalReplaySteps, obsCurrentReplayStep + 1)));
  if (replayLast) replayLast.addEventListener("click", () => loadTaskReplay(obsActiveTaskId, obsTotalReplaySteps));
}

function switchObsPane(paneName) {
  document.querySelectorAll(".obs-nav-pill").forEach((p) => {
    p.classList.toggle("active", p.getAttribute("data-obs-pane") === paneName);
  });
  document.querySelectorAll(".obs-pane").forEach((pane) => {
    pane.classList.remove("active");
  });
  const target = document.getElementById(`obs-pane-${paneName}`);
  if (target) {
    target.classList.add("active");
  }
  loadActiveObsPaneData();
}

function getActiveObsPaneName() {
  const activePill = document.querySelector(".obs-nav-pill.active");
  return activePill ? activePill.getAttribute("data-obs-pane") : "metrics";
}

function loadActiveObsPaneData() {
  const pane = getActiveObsPaneName();
  if (pane === "metrics") {
    loadObservabilityMetrics();
  } else if (pane === "trace") {
    loadTaskTrace(obsActiveTaskId, 1);
  } else if (pane === "replay") {
    loadTaskReplay(obsActiveTaskId, 1);
  } else if (pane === "diagnostics") {
    loadTaskDiagnostics(obsActiveTaskId);
  }
}

async function loadObservabilityTab() {
  try {
    const tasksRes = await fetch("/api/tasks");
    if (tasksRes.ok) {
      const tasks = await tasksRes.json();
      populateTaskSelector(tasks);
    }
  } catch (e) {
    console.warn("Could not load tasks for selector:", e);
  }
  loadActiveObsPaneData();
}

function populateTaskSelector(tasks) {
  const selector = document.getElementById("obsTaskSelector");
  if (!selector) return;

  const currentVal = selector.value || obsActiveTaskId || (activeTaskId ? activeTaskId : "");
  selector.innerHTML = '<option value="">-- Select a task to inspect --</option>';

  tasks.forEach((t) => {
    const opt = document.createElement("option");
    opt.value = t.id;
    opt.textContent = `${t.title || t.original_instruction || "Untitled"} (${t.status}) — ${t.id.slice(0, 8)}`;
    selector.appendChild(opt);
  });

  if (currentVal && tasks.some((t) => t.id === currentVal)) {
    selector.value = currentVal;
    obsActiveTaskId = currentVal;
  } else if (tasks.length > 0 && !obsActiveTaskId) {
    selector.value = tasks[0].id;
    obsActiveTaskId = tasks[0].id;
  }
}

async function loadObservabilityMetrics() {
  const timeEl = document.getElementById("obsMetricsTimestamp");
  if (timeEl) {
    timeEl.textContent = `Measurement Window: Live Persisted Telemetry (${new Date().toLocaleTimeString()})`;
  }

  // 1. Summary Metrics
  try {
    const summary = await apiFetch("/api/metrics/summary");
    document.getElementById("kpiTotalTasks").textContent = summary.total_tasks_executed ?? summary.total_tasks ?? 0;
    document.getElementById("kpiCompletedTasks").textContent = summary.completed_tasks_count ?? summary.completed_tasks ?? 0;
    document.getElementById("kpiPartialTasks").textContent = summary.partially_completed_tasks_count ?? summary.partially_completed_tasks ?? 0;
    document.getElementById("kpiFailedTasks").textContent = summary.failed_tasks_count ?? summary.failed_tasks ?? 0;
    const blockedCount = summary.blocked_tasks_count ?? summary.blocked_tasks ?? 0;
    const cancelledCount = summary.cancelled_tasks_count ?? summary.cancelled_tasks ?? 0;
    document.getElementById("kpiBlockedCancelledTasks").textContent = blockedCount + cancelledCount;

    const rawRate = summary.task_success_rate_pct !== undefined 
      ? summary.task_success_rate_pct 
      : (summary.success_rate_percent !== undefined ? summary.success_rate_percent : summary.success_rate);
    const sRate = rawRate !== undefined && rawRate !== null ? Number(rawRate).toFixed(1) + "%" : "--%";
    document.getElementById("kpiSuccessRate").textContent = sRate;
    document.getElementById("kpiRetriesCount").textContent = summary.retries?.total_retries ?? summary.retry_count ?? 0;
    document.getElementById("kpiPhoenixCount").textContent = summary.retries?.phoenix_recoveries ?? summary.recovery_attempts ?? 0;
    document.getElementById("kpiRejectionsCount").textContent = summary.retries?.verdict_rejections ?? summary.reviewer_rejections ?? 0;

    const durations = summary.durations || {};
    const avgMs = durations.avg_ms ?? summary.avg_duration_ms ?? 0;
    const p50Ms = durations.median_ms ?? summary.median_duration_ms ?? 0;
    const p90Ms = durations.p90_ms ?? summary.p90_duration_ms ?? 0;
    const p95Ms = durations.p95_ms ?? summary.p95_duration_ms ?? 0;
    const p99Ms = durations.p99_ms ?? summary.p99_duration_ms ?? 0;

    document.getElementById("kpiAvgDuration").textContent = Number(avgMs).toFixed(0) + " ms";
    document.getElementById("kpiP50Duration").textContent = Number(p50Ms).toFixed(0) + " ms";
    document.getElementById("kpiP90Duration").textContent = Number(p90Ms).toFixed(0) + " ms";
    document.getElementById("kpiP95Duration").textContent = Number(p95Ms).toFixed(0) + " ms";
    document.getElementById("kpiP99Duration").textContent = Number(p99Ms).toFixed(0) + " ms";
  } catch (e) {
    console.error("Failed to load summary metrics:", e);
  }

  // 2. Telemetry Health
  try {
    const health = await apiFetch("/api/metrics/telemetry/health");
    const badge = document.getElementById("kpiTelemetryStatus");
    if (badge) {
      badge.textContent = health.status || "HEALTHY";
      badge.className = `status-badge ${health.status === "HEALTHY" ? "completed" : "failed"}`;
    }
    document.getElementById("kpiSpansIngested").textContent = health.persisted_spans_total ?? health.total_spans_ingested ?? 0;
    document.getElementById("kpiSpansQueue").textContent = health.pending_spans_in_memory ?? health.unpersisted_spans ?? 0;
  } catch (e) {
    console.warn("Telemetry health fetch issue:", e);
  }

  // 3. Resource Usage
  try {
    const resources = await apiFetch("/api/metrics/resources");
    const memMb = resources.memory_usage?.max_rss_mb ?? resources.memory_rss_mb ?? 0;
    document.getElementById("kpiMemoryRss").textContent = Number(memMb).toFixed(1) + " MB";
    document.getElementById("kpiCeleryConcurrency").textContent = resources.celery_concurrency ?? 1;
  } catch (e) {
    console.warn("Resource metrics fetch issue:", e);
  }

  // 4. Logical Modules (All 10 Bennie Modules)
  try {
    const modules = await apiFetch("/api/metrics/modules");
    const modMap = {};
    if (Array.isArray(modules)) {
      modules.forEach((m) => {
        const key = m.component || m.module_name || m.name;
        if (key) modMap[key] = m;
      });
    }
    const grid = document.getElementById("obsModulesGrid");
    grid.innerHTML = "";

    BENNIE_LOGICAL_MODULES.forEach((mod) => {
      const data = modMap[mod.name];
      const card = document.createElement("div");
      card.className = "obs-module-card";

      if (!data) {
        // Explicit unavailable state for unrecorded or missing data
        card.innerHTML = `
          <div class="obs-mod-header">
            <div>
              <div class="obs-mod-name">${escapeHtml(mod.label)}</div>
              <div class="obs-mod-role">${escapeHtml(mod.role)} · ${escapeHtml(mod.desc)}</div>
            </div>
            <span class="status-badge">Unavailable</span>
          </div>
          <div class="obs-mod-stats">
            <span>Spans: <b>--</b></span>
            <span>Avg: <b>-- ms</b></span>
            <span>Errors: <b>--</b></span>
          </div>
        `;
      } else {
        const count = data.execution_count ?? data.total_spans ?? 0;
        const avgLat = data.latency_ms?.avg ?? data.avg_duration_ms;
        const avgText = (avgLat !== undefined && avgLat !== null) ? Number(avgLat).toFixed(0) + " ms" : "-- ms";
        const fails = data.failure_count ?? data.error_count ?? 0;
        const failRate = data.failure_rate_pct ?? (data.error_rate !== undefined ? data.error_rate * 100 : (count > 0 ? (fails / count * 100) : 0));
        const failRateText = Number(failRate).toFixed(1) + "%";
        const badgeClass = fails > 0 ? "failed" : (count > 0 ? "completed" : "");
        const badgeText = fails > 0 ? "Degraded" : (count > 0 ? "Nominal" : "Idle");

        card.innerHTML = `
          <div class="obs-mod-header">
            <div>
              <div class="obs-mod-name">${escapeHtml(mod.label)}</div>
              <div class="obs-mod-role">${escapeHtml(mod.role)} · ${escapeHtml(mod.desc)}</div>
            </div>
            <span class="status-badge ${badgeClass}">${badgeText}</span>
          </div>
          <div class="obs-mod-stats">
            <span>Spans: <b>${count}</b></span>
            <span>Avg: <b>${avgText}</b></span>
            <span>Errors: <b>${fails}</b> (${failRateText})</span>
          </div>
        `;
      }
      grid.appendChild(card);
    });
  } catch (e) {
    console.error("Failed to load module metrics:", e);
    const grid = document.getElementById("obsModulesGrid");
    if (grid) {
      grid.innerHTML = `<div class="obs-empty-state"><p class="text-secondary" style="color:var(--status-failed);">Failed to load module performance benchmarks: ${escapeHtml(e.message)}</p></div>`;
    }
  }

  // 5. Tool Benchmarks Table
  try {
    const tools = await apiFetch("/api/metrics/tools");
    const tbody = document.getElementById("obsToolsTableBody");
    tbody.innerHTML = "";
    if (!tools || tools.length === 0) {
      tbody.innerHTML = '<tr><td colspan="5" class="empty-muted">No tool executions recorded yet.</td></tr>';
    } else {
      tools.forEach((t) => {
        const row = document.createElement("tr");
        const calls = t.execution_count ?? t.call_count ?? 0;
        const avgLat = (t.avg_latency_ms !== undefined && t.avg_latency_ms !== null) ? Number(t.avg_latency_ms).toFixed(1) + " ms" : "-- ms";
        const fails = t.failure_count ?? 0;
        const rateVal = t.failure_rate_pct ?? (t.failure_rate !== undefined ? t.failure_rate * 100 : (calls > 0 ? (fails / calls * 100) : 0));
        const rateText = (rateVal !== undefined && rateVal !== null && !isNaN(rateVal)) ? Number(rateVal).toFixed(1) + "%" : "0.0%";

        row.innerHTML = `
          <td><strong>${escapeHtml(t.tool_name || "Unknown Tool")}</strong></td>
          <td>${calls}</td>
          <td>${avgLat}</td>
          <td><span class="${fails > 0 ? 'stat-red' : ''}">${fails}</span></td>
          <td>${rateText}</td>
        `;
        tbody.appendChild(row);
      });
    }
  } catch (e) {
    console.error("Failed to load tool metrics:", e);
    const tbody = document.getElementById("obsToolsTableBody");
    if (tbody) {
      tbody.innerHTML = `<tr><td colspan="5" class="empty-muted" style="color:var(--status-failed);">Failed to load tool benchmarks: ${escapeHtml(e.message)}</td></tr>`;
    }
  }
}

async function loadTaskTrace(taskId, page = 1) {
  if (obsTraceAbortController) {
    obsTraceAbortController.abort();
  }
  obsTraceAbortController = new AbortController();

  const eventsList = document.getElementById("traceEventsList");
  const banner = document.getElementById("obsTraceBanner");
  const paginationBar = document.getElementById("tracePaginationBar");

  if (!taskId) {
    if (banner) banner.style.display = "none";
    if (paginationBar) paginationBar.style.display = "none";
    if (eventsList) eventsList.innerHTML = '<div class="empty-muted">Select a task in the dropdown above to load its execution trace.</div>';
    return;
  }

  obsCurrentTracePage = page;
  const modFilter = document.getElementById("traceFilterModule")?.value || "";
  const statFilter = document.getElementById("traceFilterStatus")?.value || "";

  eventsList.innerHTML = '<div class="empty-muted">Loading chronological execution timeline...</div>';

  try {
    let url = `/api/diagnostics/tasks/${encodeURIComponent(taskId)}/timeline?page=${page}&limit=50`;
    if (modFilter) url += `&component_name=${encodeURIComponent(modFilter)}`;
    if (statFilter) url += `&status=${encodeURIComponent(statFilter)}`;

    const data = await apiFetch(url, { signal: obsTraceAbortController.signal });

    // Render Banner
    banner.style.display = "block";
    document.getElementById("traceTaskTitle").textContent = data.task_title || "Untitled Task";
    document.getElementById("traceTaskIdText").textContent = data.task_id;
    document.getElementById("traceRootTraceId").textContent = data.root_trace_id || "N/A";

    const sBadge = document.getElementById("traceStatusBadge");
    sBadge.textContent = data.task_status || "UNKNOWN";
    sBadge.className = `status-badge ${(data.task_status || "").toLowerCase()}`;

    const cBadge = document.getElementById("traceCompletenessBadge");
    cBadge.textContent = data.trace_completeness || "COMPLETE";
    cBadge.className = `status-badge ${data.trace_completeness === "COMPLETE" ? "completed" : "failed"}`;

    const statsWrap = document.getElementById("traceStatsSummary");
    const s = data.summary || {};
    statsWrap.innerHTML = `
      <span class="kpi-tag">Spans: <b>${s.total_spans || 0}</b></span>
      <span class="kpi-tag">Tools: <b>${s.total_tool_executions || 0}</b></span>
      <span class="kpi-tag">Steps: <b>${s.total_steps || 0}</b></span>
      <span class="kpi-tag">Journals: <b>${s.total_journal_entries || 0}</b></span>
      <span class="kpi-tag">Audits: <b>${s.total_audit_events || 0}</b></span>
      <span class="kpi-tag ${s.orphan_spans_count > 0 ? 'tag-red' : ''}">Orphans: <b>${s.orphan_spans_count || 0}</b></span>
    `;

    // Render Events List
    eventsList.innerHTML = "";
    const events = data.events || [];
    if (events.length === 0) {
      eventsList.innerHTML = '<div class="empty-muted">No timeline events match the selected filters.</div>';
    } else {
      events.forEach((ev) => {
        const item = document.createElement("div");
        item.className = "obs-timeline-item";

        let statusClass = "completed";
        if (["ERROR", "FAILED"].includes(ev.status)) statusClass = "failed";
        else if (["REJECTED", "SECURITY_BLOCK", "BLOCKED"].includes(ev.status)) statusClass = "failed";
        else if (["AWAITING_APPROVAL", "UNLINKED"].includes(ev.status)) statusClass = "starting";

        let evidenceBadge = "";
        if (ev.evidence_status === "NO_CORRESPONDING_SPAN") {
          evidenceBadge = '<span class="kpi-tag tag-amber" title="Tool execution recorded without OpenTelemetry span">Unlinked Tool Execution</span>';
        } else if (ev.evidence_status === "DISCONNECTED_PARENT") {
          evidenceBadge = '<span class="kpi-tag tag-red" title="Parent span ID not found in trace">Disconnected Orphan</span>';
        } else if (ev.evidence_status === "CORRELATED_TOOL") {
          evidenceBadge = '<span class="kpi-tag tag-green">Correlated Tool</span>';
        }

        const durText = ev.duration_ms !== null && ev.duration_ms !== undefined ? `${ev.duration_ms.toFixed(1)} ms` : "--";
        const tsText = ev.timestamp ? new Date(ev.timestamp).toLocaleTimeString() : "--";

        item.innerHTML = `
          <div class="obs-tl-badge-col">
            <span class="module-badge">${escapeHtml(ev.component_name || "system")}</span>
            <span class="kpi-tag">${escapeHtml(ev.event_type)}</span>
            <span class="status-badge ${statusClass}">${escapeHtml(ev.status || "OK")}</span>
          </div>
          <div class="obs-tl-content-col">
            <div class="obs-tl-top-line">
              <span class="obs-tl-op">${escapeHtml(ev.operation_name || "operation")}</span>
              <span class="obs-tl-meta">${tsText} · <b>${durText}</b></span>
            </div>
            ${evidenceBadge}
            ${ev.error_details ? `<div class="obs-tl-details stat-red">⚠️ ${escapeHtml(ev.error_details)}</div>` : ""}
            ${ev.attributes ? `<div class="obs-tl-details"><pre class="obs-json-block" style="max-height:90px;margin-top:6px;">${escapeHtml(JSON.stringify(ev.attributes, null, 2))}</pre></div>` : ""}
          </div>
        `;
        eventsList.appendChild(item);
      });
    }

    // Render Pagination Bar
    const p = data.pagination || { page: 1, total_pages: 1, total_records: events.length };
    paginationBar.style.display = "flex";
    document.getElementById("tracePageInfo").textContent = `Page ${p.page} of ${p.total_pages} (${p.total_records} total events)`;
    document.getElementById("tracePrevPageBtn").disabled = p.page <= 1;
    document.getElementById("traceNextPageBtn").disabled = p.page >= p.total_pages;

    // Render Span Tree
    renderSpanTree(data.span_tree || [], data.events || []);

  } catch (e) {
    if (e.name === "AbortError") return;
    eventsList.innerHTML = `<div class="empty-muted stat-red">Failed to load execution trace: ${escapeHtml(e.message)}</div>`;
  }
}

function renderSpanTree(nodes, events = []) {
  const treeContainer = document.getElementById("traceTreeView");
  if (!treeContainer) return;
  treeContainer.innerHTML = "";

  // 1. If nodes are provided (from span_tree)
  let treeRoots = Array.isArray(nodes) ? [...nodes] : [];

  // 2. Fallback: If span_tree is empty but events contain span or tool records, synthesize flat roots
  if (treeRoots.length === 0 && Array.isArray(events) && events.length > 0) {
    const spanEvents = events.filter((ev) => ev.event_type === "SPAN" || ev.component_name);
    if (spanEvents.length > 0) {
      treeRoots = spanEvents.map((ev) => ({
        span_id: ev.span_id || ev.id || "unlinked",
        component_name: ev.component_name || "system",
        operation_name: ev.operation_name || ev.event_type || "operation",
        duration_ms: ev.duration_ms,
        status: ev.status || "OK",
        parent_span_id: ev.parent_span_id || null,
        is_orphan: ev.evidence_status === "DISCONNECTED_PARENT" || ev.evidence_status === "NO_CORRESPONDING_SPAN" || Boolean(ev.parent_span_id),
        children: [],
      }));
    }
  }

  if (treeRoots.length === 0) {
    treeContainer.innerHTML = '<div class="empty-muted">No hierarchical spans or events persisted for this task.</div>';
    return;
  }

  // Prevent duplicate rendering
  const renderedSpanIds = new Set();

  function _buildDomNode(node, isRoot = false) {
    if (node.span_id && renderedSpanIds.has(node.span_id)) {
      return null;
    }
    if (node.span_id && node.span_id !== "unlinked") {
      renderedSpanIds.add(node.span_id);
    }

    const el = document.createElement("div");
    el.className = `obs-tree-node ${isRoot ? "root-node" : ""}`;
    const dur = (node.duration_ms !== null && node.duration_ms !== undefined) ? `${Number(node.duration_ms).toFixed(1)} ms` : "--";
    const hasChildren = Array.isArray(node.children) && node.children.length > 0;

    let orphanTag = "";
    if (node.is_orphan) {
      const parentLabel = node.parent_span_id ? `Parent: ${escapeHtml(node.parent_span_id)}` : "Missing Parent";
      orphanTag = `<span class="kpi-tag tag-amber" title="Parent span not found in recorded trace">Orphan (${parentLabel})</span>`;
    }

    let cycleTag = node.cycle_detected ? '<span class="kpi-tag tag-red">Cycle Detected</span>' : '';

    el.innerHTML = `
      <div class="obs-tree-label ${hasChildren ? 'has-children' : ''}">
        ${hasChildren ? '<button class="obs-tree-toggle" title="Toggle branch" type="button">▼</button>' : '<span class="obs-tree-leaf-bullet">•</span>'}
        <span class="module-badge">${escapeHtml(node.component_name || "module")}</span>
        <strong class="obs-tree-op">${escapeHtml(node.operation_name || "operation")}</strong>
        <span class="obs-dim-text">(${dur})</span>
        <span class="status-badge ${node.status === 'ERROR' ? 'failed' : 'completed'}">${escapeHtml(node.status || 'OK')}</span>
        ${orphanTag}
        ${cycleTag}
      </div>
      <div class="obs-tree-children"></div>
    `;

    const childrenContainer = el.querySelector(".obs-tree-children");
    const toggleBtn = el.querySelector(".obs-tree-toggle");

    if (hasChildren) {
      node.children.forEach((child) => {
        const childDom = _buildDomNode(child, false);
        if (childDom) childrenContainer.appendChild(childDom);
      });

      if (toggleBtn) {
        toggleBtn.addEventListener("click", (e) => {
          e.stopPropagation();
          const isCollapsed = childrenContainer.classList.toggle("collapsed");
          toggleBtn.textContent = isCollapsed ? "▶" : "▼";
          toggleBtn.classList.toggle("collapsed", isCollapsed);
        });
      }
    }

    return el;
  }

  treeRoots.forEach((root) => {
    const rootDom = _buildDomNode(root, true);
    if (rootDom) treeContainer.appendChild(rootDom);
  });
}

async function loadTaskReplay(taskId, stepIndex = 1) {
  const stepCard = document.getElementById("replayStepCard");
  if (!taskId) {
    if (stepCard) stepCard.innerHTML = '<div class="empty-muted">Select a task above to inspect historical replay.</div>';
    return;
  }

  try {
    const data = await apiFetch(`/api/diagnostics/tasks/${encodeURIComponent(taskId)}/replay?step_index=${stepIndex}`);
    obsCurrentReplayStep = data.requested_step || stepIndex || 1;
    obsTotalReplaySteps = data.total_steps || 1;

    document.getElementById("replayStepIndicator").textContent = `Step ${obsCurrentReplayStep} of ${obsTotalReplaySteps}`;
    const pct = obsTotalReplaySteps > 0 ? (obsCurrentReplayStep / obsTotalReplaySteps) * 100 : 0;
    document.getElementById("replayProgressBar").style.width = `${pct}%`;

    // Button states
    document.getElementById("replayFirstBtn").disabled = obsCurrentReplayStep <= 1;
    document.getElementById("replayPrevBtn").disabled = obsCurrentReplayStep <= 1;
    document.getElementById("replayNextBtn").disabled = obsCurrentReplayStep >= obsTotalReplaySteps;
    document.getElementById("replayLastBtn").disabled = obsCurrentReplayStep >= obsTotalReplaySteps;

    const step = data.step || (data.playback_steps ? data.playback_steps[obsCurrentReplayStep - 1] : null);
    if (!step) {
      stepCard.innerHTML = '<div class="empty-muted">No step details found for this index.</div>';
      return;
    }

    document.getElementById("replayPhaseBadge").textContent = step.phase || "EXECUTION";
    document.getElementById("replayComponentBadge").textContent = step.component || "striker";
    document.getElementById("replayOperationText").textContent = step.operation || "action";

    const sBadge = document.getElementById("replayStepStatusBadge");
    sBadge.textContent = step.status || "COMPLETED";
    sBadge.className = `status-badge ${(step.status || "").toLowerCase()}`;

    document.getElementById("replayStepDuration").textContent = `${step.duration_ms || 0} ms (Total: ${step.cumulative_duration_ms || 0} ms)`;
    document.getElementById("replayStepDesc").textContent = step.description || "No step description.";

    const urlWrap = document.getElementById("replayTargetUrlWrap");
    if (step.target_url) {
      urlWrap.style.display = "block";
      document.getElementById("replayTargetUrl").textContent = step.target_url;
    } else {
      urlWrap.style.display = "none";
    }

    document.getElementById("replayActionInput").textContent = JSON.stringify(step.action_input || {}, null, 2);
    document.getElementById("replayRecordedOutput").textContent = typeof step.recorded_output === "object"
      ? JSON.stringify(step.recorded_output, null, 2)
      : String(step.recorded_output || "Action executed");

    document.getElementById("replayScreenshotNote").textContent = step.has_screenshot
      ? "📷 Screenshot recorded during live execution (Internal path masked)"
      : "No screenshot captured for this step";

    document.getElementById("replayVerificationBadge").textContent = `Verification: ${step.verification_status || "OK"}`;

  } catch (e) {
    stepCard.innerHTML = `<div class="empty-muted stat-red">Failed to load replay: ${escapeHtml(e.message)}</div>`;
  }
}

async function loadTaskDiagnostics(taskId) {
  const assessmentCard = document.getElementById("obsDiagAssessmentCard");
  const evidenceList = document.getElementById("diagEvidenceList");
  const inferencesList = document.getElementById("diagInferencesList");

  if (!taskId) {
    if (evidenceList) evidenceList.innerHTML = '<div class="empty-muted">Select a task above to view diagnostic forensics.</div>';
    if (inferencesList) inferencesList.innerHTML = '<div class="empty-muted">Select a task above to view diagnostic forensics.</div>';
    return;
  }

  try {
    const data = await apiFetch(`/api/diagnostics/tasks/${encodeURIComponent(taskId)}/summary`);

    // Health Assessment Banner
    const health = data.health_assessment || "UNKNOWN";
    const hBadge = document.getElementById("diagHealthBadge");
    hBadge.textContent = health;
    hBadge.className = `status-badge ${health === 'HEALTHY' ? 'completed' : (health === 'CRITICAL' ? 'failed' : 'starting')}`;
    document.getElementById("diagTaskStatus").textContent = data.task_status || "--";

    let icon = "🛡️";
    let desc = "All system modules, telemetry streams, and verification checkpoints operating within expected thresholds.";
    if (health === "CRITICAL") {
      icon = "🚨";
      desc = "Critical fault detected. Module failure, unconfirmed external state, or security policy block occurred.";
    } else if (health === "DEGRADED") {
      icon = "⚠️";
      desc = "Execution degraded. Partial completion, operator cancellation, retry loop, or verification rejection detected.";
    } else if (health === "INCOMPLETE_TELEMETRY") {
      icon = "📡";
      desc = "Task record exists, but execution span telemetry is missing or partially unpersisted.";
    }
    document.getElementById("diagHealthIcon").textContent = icon;
    document.getElementById("diagHealthDesc").textContent = desc;

    // Findings Counts
    const counts = data.summary_counts || {};
    document.getElementById("fCountFailed").textContent = counts.failed_stages || 0;
    document.getElementById("fCountBroken").textContent = counts.broken_relationships || 0;
    document.getElementById("fCountRetries").textContent = counts.retries || 0;
    document.getElementById("fCountRecovery").textContent = counts.recovery_attempts || 0;
    document.getElementById("fCountTimeouts").textContent = counts.timeouts || 0;
    document.getElementById("fCountSecurity").textContent = counts.security_blocks || 0;
    document.getElementById("fCountApproval").textContent = counts.approval_waits || 0;
    document.getElementById("fCountGaps").textContent = counts.telemetry_gaps || 0;
    document.getElementById("fCountRejections").textContent = counts.verification_failures || 0;

    // Distinction Layer: Factual Evidence
    const evidence = data.distinction_layer?.recorded_evidence || [];
    evidenceList.innerHTML = "";
    if (evidence.length === 0) {
      evidenceList.innerHTML = '<div class="empty-muted">No anomalous execution events recorded in database.</div>';
    } else {
      evidence.forEach((ev) => {
        const item = document.createElement("div");
        item.className = "obs-evidence-item";
        item.innerHTML = `
          <div class="obs-ev-source">${escapeHtml(ev.source)} [${escapeHtml(ev.id || 'N/A')}] · Status: ${escapeHtml(ev.status || 'RECORDED')}</div>
          <div class="obs-ev-fact">${escapeHtml(ev.fact)}</div>
        `;
        evidenceList.appendChild(item);
      });
    }

    // Distinction Layer: Inferred Forensics
    const inferences = data.distinction_layer?.inferred_explanations || [];
    inferencesList.innerHTML = "";
    if (inferences.length === 0) {
      inferencesList.innerHTML = '<div class="empty-muted">No root-cause hypotheses required for this execution.</div>';
    } else {
      inferences.forEach((inf) => {
        const item = document.createElement("div");
        item.className = "obs-inference-card";
        item.innerHTML = `
          <div class="obs-inf-header">
            <span class="obs-inf-diag">${escapeHtml(inf.diagnosis)}</span>
            <span class="kpi-tag tag-purple">Confidence: ${escapeHtml(inf.confidence || 'HIGH')}</span>
          </div>
          <div class="obs-inf-cause"><strong>Inferred Cause:</strong> ${escapeHtml(inf.inferred_cause)}</div>
          <div class="obs-inf-remedy"><strong>Remediation:</strong> ${escapeHtml(inf.recommended_remediation || 'Inspect process logs.')}</div>
        `;
        inferencesList.appendChild(item);
      });
    }

  } catch (e) {
    if (evidenceList) evidenceList.innerHTML = `<div class="empty-muted stat-red">Failed to load diagnostics: ${escapeHtml(e.message)}</div>`;
  }
}

function openTaskObservability(taskId, subPane = "trace") {
  obsActiveTaskId = taskId;
  switchTab("observability");
  setTimeout(() => {
    const selector = document.getElementById("obsTaskSelector");
    if (selector) {
      if (!Array.from(selector.options).some((o) => o.value === taskId)) {
        const opt = document.createElement("option");
        opt.value = taskId;
        opt.textContent = taskId;
        selector.appendChild(opt);
      }
      selector.value = taskId;
    }
    if (typeof switchObsPane === "function") switchObsPane(subPane);
    if (subPane === "trace" && typeof loadObsTrace === "function") loadObsTrace(taskId);
    if (subPane === "replay" && typeof loadObsReplay === "function") loadObsReplay(taskId);
    if (subPane === "diagnostics" && typeof loadObsDiagnostics === "function") loadObsDiagnostics(taskId);
  }, 150);
}

async function loadLocalEngineSettings() {
  try {
    const res = await fetch("/api/health");
    if (!res.ok) return;
    const h = await res.json();
    const setT = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = String(v); };
    setT("setEngineConn", h.status === "ok" || h.status === "healthy" ? "Connected (Local)" : String(h.status || "Connected"));
    setT("setReasonModel", h.ollama_text_model || "qwen2.5:3b (Available)");
    setT("setVisionModel", h.ollama_vision_model ? `${h.ollama_vision_model} (${h.ollama_vision_available === false ? "Standby" : "Ready"})` : "qwen2.5vl:3b (On-demand)");
    setT("setModelReady", h.ollama_available === false ? "Fallback / Warming" : "Ready");
  } catch (e) {
    console.warn("Failed to load local engine status:", e);
  }
}

function _aegisRecordToPrep(rec, intentContract) {
  if (!rec) return null;
  const cList = (intentContract && Array.isArray(intentContract.constraints)) ? intentContract.constraints : [];
  const bud = (intentContract && intentContract.max_budget) ? `Max budget ${intentContract.max_budget} ${intentContract.currency || "INR"}` : "";
  const consText = [bud, ...cList].filter(Boolean).join(" • ") || rec.consequences || "";
  return {
    _reviewId: rec.review_id,
    _actionHash: rec.action_hash,
    state: rec.state || "AWAITING_AUTHORIZED_USER",
    category: rec.category || "action",
    title: rec.entity_identity || rec.original_objective || "Reviewed Item",
    price: rec.observed_price || "",
    details: rec.dates_and_quantities || "",
    availability: rec.availability_evidence || "",
    official_url: rec.official_url || "",
    proposed_action: rec.proposed_action || "",
    constraints: consText,
    verified_at: rec.evidence_timestamp || rec.created_at || "",
  };
}

function renderAegisActionPrepCard(hostEl, prep) {
  if (!hostEl || !prep) return;
  let box = hostEl.querySelector(".aegis-prep-card");
  if (!box) {
    box = document.createElement("div");
    box.className = "aegis-prep-card";
    box.style.cssText = "margin-top:12px;padding:16px 18px;border-radius:12px;border:2px solid var(--accent-purple, #8B5CF6);background:var(--surface-elevated, #f8fafc);color:var(--text-primary, #0f172a);display:flex;flex-direction:column;gap:8px;";
    hostEl.appendChild(box);
  }
  const fields = [
    ["Selected Result", prep.title],
    ["Verified Details", prep.details || prep.availability],
    ["Variant", prep.variant],
    ["Seller", prep.seller],
    ["Quantity", prep.quantity],
    ["Route", prep.route],
    ["Dates", prep.dates],
    ["Guests / Passengers", prep.guests || prep.passengers],
    ["Room Type", prep.room_type],
    ["Observed Price", prep.price],
    ["Delivery", prep.delivery],
    ["Baggage", prep.baggage],
    ["Taxes & Fees", prep.taxes],
    ["Cancellation", prep.cancellation],
    ["Estimated Total", prep.estimated_total],
    ["Verified At", prep.verified_at],
  ].filter(([, v]) => v !== undefined && v !== null && v !== "");

  const draw = (curState) => {
    const isDone = curState === "HANDED_OFF" || curState === "OUTCOME_UNVERIFIED";
    const isCancel = curState === "CANCELLED" || curState === "EXPIRED";
    box.style.borderColor = isDone ? "#10b981" : (isCancel ? "var(--border-color, #cbd5e1)" : "var(--accent-purple, #8B5CF6)");
    box.style.background = isDone ? "var(--status-success-bg, #ecfdf5)" : (isCancel ? "var(--card-bg, #f8fafc)" : "var(--surface-elevated, #eff6ff)");
    const gridHtml = fields.map(([k, v]) => `<span><strong>${escapeHtml(k)}:</strong> ${escapeHtml(String(v))}</span>`).join(" • ");
    const offUrl = prep.official_url && prep.official_url.startsWith("http") ? prep.official_url : "";
    const headingText = (!isDone && !isCancel) ? "Human Review Required" : `Aegis Human Review (${String(prep.category || "action").toUpperCase()})`;
    box.innerHTML = `
      <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
        <strong style="font-size:14px;color:${isDone ? "var(--status-success-fg, #065f46)" : (isCancel ? "var(--text-secondary, #475569)" : "var(--accent-purple, #6d28d9)")};">🛡 ${escapeHtml(headingText)}</strong>
        <span class="badge aegis-review-state" style="font-size:11px;padding:2px 8px;border-radius:999px;background:var(--border-color, #e2e8f0);color:var(--text-primary, #0f172a);">${escapeHtml(curState)}</span>
      </div>
      <div style="font-size:12.5px;color:var(--text-primary, #334155);">${gridHtml}</div>
      ${offUrl ? `<div style="font-size:12px;color:var(--text-secondary, #475569);"><strong>Source URL:</strong> <a href="${escapeHtml(offUrl)}" target="_blank" rel="noopener noreferrer">${escapeHtml(offUrl)}</a></div>` : ""}
      ${prep.proposed_action ? `<div style="font-size:12px;color:var(--text-secondary, #475569);"><strong>Proposed Action:</strong> ${escapeHtml(prep.proposed_action)}</div>` : ""}
      ${prep.constraints ? `<div style="font-size:12px;color:var(--text-secondary, #475569);"><strong>Constraints:</strong> ${escapeHtml(prep.constraints)}</div>` : ""}
      <div style="font-size:12px;color:var(--text-secondary, #475569);">Prices and availability are read-only observations. Authorized adult review is required to complete any transaction on the official site.</div>
      ${isDone ? `<div style="font-size:12.5px;font-weight:600;color:var(--status-success-fg, #065f46);">Handed off to authorized user.${offUrl ? ` <a href="${escapeHtml(offUrl)}" target="_blank" rel="noopener noreferrer">Open Official Destination ↗</a>` : ""}</div>` : ""}
      ${isCancel ? `<div style="font-size:12.5px;color:var(--text-secondary, #64748b);">Human review ${curState === "EXPIRED" ? "expired" : "cancelled"}. No external handoff occurred.</div>` : ""}
      ${(!isDone && !isCancel) ? `
        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:4px;">
          <button type="button" class="btn btn-sm btn-primary" data-aegis-handoff>Approve Handoff</button>
          <button type="button" class="btn btn-sm btn-secondary" data-aegis-cancel>Cancel</button>
        </div>` : ""}
    `;
    const hoBtn = box.querySelector("[data-aegis-handoff]");
    if (hoBtn) hoBtn.addEventListener("click", async () => {
      if (prep._reviewId && prep._actionHash) {
        try {
          const r = await fetch(`/api/aegis/review/${encodeURIComponent(prep._reviewId)}/decide`, {
            method: "POST",
            headers: getAuthHeaders({ "Content-Type": "application/json" }),
            credentials: "include",
            body: JSON.stringify({ decision: "handoff", action_hash: prep._actionHash }),
          });
          if (r.ok) {
            const upd = await r.json();
            draw(upd.state || "HANDED_OFF");
            if (typeof syncTaskStatus === "function") {
              syncTaskStatus("COMPLETED", { message: "Approved official website handoff", progress: 100 });
            }
            if (offUrl) {
              try { window.open(offUrl, "_blank", "noopener,noreferrer"); } catch (_) {}
            }
            return;
          }
        } catch (e) {}
      }
      draw("HANDED_OFF");
      if (offUrl) {
        try { window.open(offUrl, "_blank", "noopener,noreferrer"); } catch (_) {}
      }
    });
    const cnBtn = box.querySelector("[data-aegis-cancel]");
    if (cnBtn) cnBtn.addEventListener("click", async () => {
      if (prep._reviewId && prep._actionHash) {
        try {
          await fetch(`/api/aegis/review/${encodeURIComponent(prep._reviewId)}/decide`, {
            method: "POST",
            headers: getAuthHeaders({ "Content-Type": "application/json" }),
            credentials: "include",
            body: JSON.stringify({ decision: "cancel", action_hash: prep._actionHash }),
          });
        } catch (e) {}
      }
      draw("CANCELLED");
      if (typeof syncTaskStatus === "function") {
        syncTaskStatus("CANCELLED", { message: "Human review cancelled", progress: 100, browserLabel: "Cancelled" });
      }
    });
  };

  // Persist real HIL review record via /api/aegis/review/prepare when task & official URL exist
  const tId = (typeof activeTaskId !== "undefined" && activeTaskId) ? activeTaskId : (window.currentTaskId || "");
  if (tId && prep.official_url && prep.official_url.startsWith("http") && !prep._reviewId) {
    fetch("/api/aegis/review/prepare", {
      method: "POST",
      headers: getAuthHeaders({ "Content-Type": "application/json" }),
      credentials: "include",
      body: JSON.stringify({
        task_id: tId,
        category: prep.category || "shopping",
        original_objective: prep.title || "",
        payload: {
          entity_identity: prep.title || "",
          official_url: prep.official_url,
          observed_price: prep.price || "",
          additional_charges: prep.taxes || "",
          availability_evidence: prep.delivery || prep.baggage || "Read-only listing observation",
          dates_and_quantities: prep.dates || prep.guests || prep.quantity || "",
          evidence_timestamp: prep.verified_at || "",
        },
      }),
    }).then((r) => (r.ok ? r.json() : null)).then((rec) => {
      if (rec && rec.review_id) {
        prep._reviewId = rec.review_id;
        prep._actionHash = rec.action_hash;
        draw(rec.state || "AWAITING_AUTHORIZED_USER");
      } else {
        draw(prep.state || "AWAITING_AUTHORIZED_USER");
      }
    }).catch(() => draw(prep.state || "AWAITING_AUTHORIZED_USER"));
  } else {
    draw(prep.state || "AWAITING_AUTHORIZED_USER");
  }
}

function getThemePreference() {
  const saved = localStorage.getItem("bennie_theme_pref");
  return (saved === "dark" || saved === "light" || saved === "system") ? saved : "light";
}

function resolveEffectiveTheme(pref) {
  if (pref === "system") {
    return (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) ? "dark" : "light";
  }
  return pref === "dark" ? "dark" : "light";
}

function syncThemeUI(pref, effective) {
  document.documentElement.setAttribute("data-theme", effective);
  const logoSrc = effective === "dark" ? "/assets/brand/bennie-logo-dark.png" : "/assets/brand/bennie-logo-light.png";
  document.querySelectorAll("img.theme-logo").forEach((img) => {
    if (img.getAttribute("src") !== logoSrc) img.setAttribute("src", logoSrc);
  });
  const toggleBtn = document.getElementById("themeToggleBtn");
  if (toggleBtn) {
    const moon = toggleBtn.querySelector(".theme-icon-moon");
    const sun = toggleBtn.querySelector(".theme-icon-sun");
    if (moon) moon.style.display = effective === "dark" ? "none" : "block";
    if (sun) sun.style.display = effective === "dark" ? "block" : "none";
    const lbl = effective === "dark" ? "Switch to light theme" : "Switch to dark theme";
    toggleBtn.setAttribute("aria-label", lbl);
    toggleBtn.setAttribute("title", lbl);
  }
  const sel = document.getElementById("prefAppearance");
  if (sel && sel.value !== pref) {
    sel.value = pref;
  }
}

function applyThemePreference(pref, persist = true) {
  const normalized = (pref === "dark" || pref === "light" || pref === "system") ? pref : "light";
  if (persist) {
    localStorage.setItem("bennie_theme_pref", normalized);
  }
  const effective = resolveEffectiveTheme(normalized);
  syncThemeUI(normalized, effective);
}

function toggleGlobalTheme() {
  const curEffective = document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
  const nextPref = curEffective === "dark" ? "light" : "dark";
  applyThemePreference(nextPref, true);
}

document.addEventListener("DOMContentLoaded", () => {
  applyThemePreference(getThemePreference(), false);
  const themeBtn = document.getElementById("themeToggleBtn");
  if (themeBtn) themeBtn.addEventListener("click", toggleGlobalTheme);
  if (window.matchMedia) {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const onSysChange = () => {
      if (getThemePreference() === "system") applyThemePreference("system", false);
    };
    if (typeof mq.addEventListener === "function") mq.addEventListener("change", onSysChange);
  }

  const refEng = document.getElementById("refreshEngineStatusBtn");
  if (refEng) refEng.addEventListener("click", loadLocalEngineSettings);
  const bindPref = (id, key, onChange) => {
    const el = document.getElementById(id);
    if (!el) return;
    const saved = localStorage.getItem(key);
    if (saved) el.value = saved;
    el.addEventListener("change", () => {
      localStorage.setItem(key, el.value);
      if (onChange) onChange(el.value);
    });
  };
  bindPref("prefDefaultMode", "bennie_preferred_mode", (v) => { if (typeof setMode === "function") setMode(v); });
  bindPref("prefResponseLang", "bennie_pref_lang");
  bindPref("prefAppearance", "bennie_theme_pref", (v) => applyThemePreference(v, true));
  bindPref("prefResponseDetail", "bennie_pref_detail");
  const clrBtn = document.getElementById("clearChatHistoryBtn");
  if (clrBtn) {
    clrBtn.addEventListener("click", async () => {
      if (!confirm("Clear your local conversation history?")) return;
      try {
        await fetch("/api/chats", { method: "DELETE", headers: getAuthHeaders(), credentials: "include" }).catch(() => {});
        localStorage.removeItem("bennie_chat_sessions");
        alert("Conversation history cleared.");
      } catch (e) {}
    });
  }
  setTimeout(loadLocalEngineSettings, 800);
});

function updateMissionInspector(data) {
  if (!data || typeof data !== "object") return;
  const setTxt = (id, val) => {
    const el = document.getElementById(id);
    if (el && val !== undefined && val !== null && val !== "") el.textContent = String(val);
  };
  if (data.active_module) setTxt("mcActiveModule", data.active_module);
  if (data.perception_method) setTxt("mcPerceptionMethod", data.perception_method);
  if (data.detected_elements !== undefined) setTxt("mcDetectedElements", data.detected_elements);
  if (data.selected_target) setTxt("mcSelectedTarget", data.selected_target);
  if (data.grounding_method) setTxt("mcGroundingMethod", data.grounding_method);
  if (data.vision_fallback_reason) setTxt("mcVisionReason", data.vision_fallback_reason);
  if (data.latency_ms !== undefined) setTxt("mcLatencyMs", `${Math.round(Number(data.latency_ms))} ms`);
  if (data.recovery_attempts !== undefined) setTxt("mcRecoveryAttempts", data.recovery_attempts);

  const overlay = document.getElementById("mcBboxOverlay");
  const img = document.getElementById("liveScreenshotImg");
  if (overlay && img && data.bbox && Number(data.bbox.width) > 0 && Number(data.bbox.height) > 0) {
    const vw = Number(data.bbox.vw || 1280);
    const vh = Number(data.bbox.vh || 720);
    const leftPct = Math.max(0, Math.min(98, (Number(data.bbox.left ?? data.bbox.x ?? 0) / vw) * 100));
    const topPct = Math.max(0, Math.min(98, (Number(data.bbox.top ?? data.bbox.y ?? 0) / vh) * 100));
    const wPct = Math.max(1, Math.min(100 - leftPct, (Number(data.bbox.width) / vw) * 100));
    const hPct = Math.max(1, Math.min(100 - topPct, (Number(data.bbox.height) / vh) * 100));
    overlay.style.left = `${leftPct}%`;
    overlay.style.top = `${topPct}%`;
    overlay.style.width = `${wPct}%`;
    overlay.style.height = `${hPct}%`;
    overlay.style.display = "block";
  }
}

async function prepareAegisDemoApproval(taskId, demoType, preparedAction, hostEl) {
  try {
    const res = await fetch("/api/aegis/demo/prepare", {
      method: "POST",
      headers: getAuthHeaders({ "Content-Type": "application/json" }),
      credentials: "include",
      body: JSON.stringify({ task_id: taskId, demo_type: demoType, prepared_action: preparedAction }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      alert(err.detail || "Failed to prepare Aegis demo approval.");
      return;
    }
    const rec = await res.json();
    renderAegisDemoApprovalCard(hostEl, rec);
  } catch (e) {
    console.warn("Aegis demo prepare error:", e);
  }
}

function renderAegisDemoApprovalCard(hostEl, rec) {
  if (!hostEl || !rec) return;
  let box = hostEl.querySelector(".aegis-demo-card");
  if (!box) {
    box = document.createElement("div");
    box.className = "aegis-demo-card";
    box.style.cssText = "margin-top:12px;padding:14px 16px;border-radius:12px;border:1px solid #f59e0b;background:#fffbeb;color:#0f172a;display:flex;flex-direction:column;gap:8px;";
    hostEl.appendChild(box);
  }
  const pa = rec.prepared_action || {};
  const detailLines = Object.entries(pa)
    .filter(([, v]) => v !== "" && v !== null && v !== undefined)
    .map(([k, v]) => `<span><strong>${escapeHtml(k.replace(/_/g, " "))}:</strong> ${escapeHtml(String(v))}</span>`)
    .join(" • ");

  if (rec.state === "COMPLETED" && rec.simulated_receipt) {
    const rc = rec.simulated_receipt;
    box.style.borderColor = "#10b981";
    box.style.background = "#ecfdf5";
    box.innerHTML = `
      <div style="font-weight:700;color:#065f46;">✓ Simulated Confirmation (${escapeHtml(rc.receipt_id)})</div>
      <div style="font-size:12.5px;color:#047857;">${escapeHtml(rc.disclaimer || "")}</div>
      <div style="font-size:13px;">${escapeHtml(rc.summary || "")}</div>
      <div style="font-size:12px;color:#475569;">${detailLines}</div>
    `;
    return;
  }
  if (rec.state === "REJECTED" || rec.state === "EXPIRED") {
    box.style.borderColor = "#cbd5e1";
    box.style.background = "#f8fafc";
    box.innerHTML = `
      <div style="font-weight:700;color:#334155;">Aegis Demo ${escapeHtml(rec.state)}</div>
      <div style="font-size:12.5px;color:#64748b;">${escapeHtml(rec.review_summary || "")} — No simulated action executed.</div>
    `;
    return;
  }

  box.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
      <strong style="color:#92400e;">🛡 Aegis Approval Required (${escapeHtml(String(rec.demo_type || "demo").toUpperCase())})</strong>
      <span style="font-size:11px;color:#78350f;">ID: ${escapeHtml(rec.approval_id || "")}</span>
    </div>
    <div style="font-size:12px;font-weight:600;color:#b45309;">${escapeHtml(rec.notice || "SIMULATED DEMO — No real purchase or reservation will occur.")}</div>
    <div style="font-size:13px;">${escapeHtml(rec.review_summary || "")}</div>
    <div style="font-size:12px;color:#475569;display:flex;flex-wrap:wrap;gap:10px;">${detailLines}</div>
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:4px;">
      <button type="button" class="btn btn-sm btn-primary" data-aegis-dec="approve">Approve Demo</button>
      <button type="button" class="btn btn-sm btn-danger" data-aegis-dec="reject">Reject</button>
      <button type="button" class="btn btn-sm btn-secondary" data-aegis-dec="revise">Revise</button>
    </div>
  `;
  box.querySelectorAll("[data-aegis-dec]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const dec = btn.getAttribute("data-aegis-dec");
      try {
        const res = await fetch(`/api/aegis/demo/${encodeURIComponent(rec.approval_id)}/decide`, {
          method: "POST",
          headers: getAuthHeaders({ "Content-Type": "application/json" }),
          credentials: "include",
          body: JSON.stringify({ decision: dec, action_hash: rec.action_hash }),
        });
        const upd = await res.json();
        if (!res.ok) {
          alert(upd.detail || "Approval decision failed.");
          return;
        }
        renderAegisDemoApprovalCard(hostEl, upd);
      } catch (e) {
        console.warn("Aegis decision error:", e);
      }
    });
  });
}



