// Bennie Companion Bridge — MV3 Background Service Worker
console.log("[Bennie Extension] Background service worker initialized.");

chrome.runtime.onInstalled.addListener((details) => {
  console.log("[Bennie Extension] Extension installed/updated:", details.reason);
});

chrome.runtime.onStartup.addListener(() => {
  console.log("[Bennie Extension] Browser startup completed.");
});

