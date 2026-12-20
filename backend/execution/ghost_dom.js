/**
 * Ghost-DOM Accessibility Overlay — Bennie 2.0
 * Injected into browser context to expose hidden/invisible elements for grounding.
 * Adds temporary ARIA attributes and visual markers for elements that are:
 * - Display: none / visibility: hidden / opacity: 0
 * - Outside viewport but in DOM
 * - Obscured by other elements
 * - Dynamically loaded (SPA shadow DOM, etc.)
 *
 * This script is injected via page.add_init_script() or page.evaluate()
 * and provides window.bennieGhostDOM API for the agent.
 */

(function() {
  'use strict';

  const GHOST_ATTR = 'data-bennie-ghost';
  const GHOST_ID_ATTR = 'data-bennie-ghost-id';
  const ORIGINAL_STYLE_ATTR = 'data-bennie-original-style';

  let ghostIdCounter = 1;
  let ghostElements = new Map(); // ghostId -> element info
  let observer = null;
  let isActive = false;

  // Configuration
  const CONFIG = {
    maxGhostElements: 200,
    revealOpacity: 0.15,
    revealOutline: '2px dashed #ff6b00',
    revealBackground: 'rgba(255, 107, 0, 0.1)',
    includeSelectors: [
      'a[href]', 'button', 'input', 'textarea', 'select',
      '[role="button"]', '[role="link"]', '[role="textbox"]',
      '[role="checkbox"]', '[role="menuitem"]', '[role="tab"]',
      '[role="option"]', '[role="menu"]', '[role="dialog"]',
      '[role="alert"]', '[role="status"]', '[role="tooltip"]',
      '[tabindex]:not([tabindex="-1"])',
      'details > summary', 'label[for]', '[onclick]',
      '[data-testid]', '[data-cy]', '[data-test]',
    ],
    excludeSelectors: [
      'script', 'style', 'noscript', 'meta', 'link',
      '[data-bennie-id]', '[data-bennie-ghost]', '[data-bennie-original-style]',
    ],
  };

  /**
   * Check if element is visually hidden
   */
  function isVisuallyHidden(el) {
    if (!el || el.nodeType !== Node.ELEMENT_NODE) return true;

    const style = window.getComputedStyle(el);

    // Explicitly hidden
    if (style.display === 'none') return true;
    if (style.visibility === 'hidden') return true;
    if (style.opacity === '0' || style.opacity === 0) return true;

    // Zero size
    const rect = el.getBoundingClientRect();
    if (rect.width === 0 && rect.height === 0) return true;

    // Off-screen (but not just scrolled out)
    if (rect.right <= 0 || rect.bottom <= 0 ||
        rect.left >= window.innerWidth || rect.top >= window.innerHeight) {
      // Allow if it's just scrolled out (has scrollable parent)
      const scrollParent = getScrollParent(el);
      if (!scrollParent) return true;
    }

    // Covered by another element (z-index check)
    if (isCoveredByOtherElement(el, rect)) return true;

    return false;
  }

  /**
   * Get nearest scrollable parent
   */
  function getScrollParent(el) {
    while (el && el !== document.body) {
      const style = window.getComputedStyle(el);
      const overflow = style.overflow + style.overflowY + style.overflowX;
      if (/(auto|scroll)/.test(overflow)) return el;
      el = el.parentElement;
    }
    return document.scrollingElement || document.body;
  }

  /**
   * Check if element is covered by another element at its center point
   */
  function isCoveredByOtherElement(el, rect) {
    const centerX = rect.left + rect.width / 2;
    const centerY = rect.top + rect.height / 2;

    const topEl = document.elementFromPoint(centerX, centerY);
    if (!topEl || topEl === el) return false;

    // Check if top element is a descendant (then it's not covering, it's inside)
    if (el.contains(topEl)) return false;

    // Check if top element is transparent/overlay
    const topStyle = window.getComputedStyle(topEl);
    if (topStyle.pointerEvents === 'none') return false;

    // If top element has higher z-index and opaque background, we're covered
    const topZ = parseInt(topStyle.zIndex, 10) || 0;
    const elZ = parseInt(style.zIndex, 10) || 0;
    if (topZ > elZ) {
      const bg = topStyle.backgroundColor;
      if (bg && bg !== 'rgba(0, 0, 0, 0)' && bg !== 'transparent') {
        return true;
      }
    }

    return false;
  }

  /**
   * Generate unique ghost ID
   */
  function generateGhostId() {
    return `ghost_${ghostIdCounter++}`;
  }

  /**
   * Extract element info for grounding
   */
  function extractElementInfo(el, ghostId) {
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);

    return {
      ghostId,
      tag: el.tagName.toLowerCase(),
      id: el.id || null,
      className: el.className || '',
      role: el.getAttribute('role') || el.tagName.toLowerCase(),
      name: el.getAttribute('name') || el.getAttribute('aria-label') ||
            el.getAttribute('title') || el.getAttribute('placeholder') || '',
      text: (el.innerText || el.textContent || '').trim().substring(0, 100),
      value: el.value || '',
      placeholder: el.getAttribute('placeholder') || '',
      href: el.getAttribute('href') || '',
      type: el.getAttribute('type') || '',
      isHidden: true,
      bbox: {
        x: Math.round(rect.left + rect.width / 2),
        y: Math.round(rect.top + rect.height / 2),
        left: Math.round(rect.left),
        top: Math.round(rect.top),
        width: Math.round(rect.width),
        height: Math.round(rect.height),
        scrollX: Math.round(window.scrollX || 0),
        scrollY: Math.round(window.scrollY || 0),
        viewportWidth: window.innerWidth,
        viewportHeight: window.innerHeight,
      },
      computedStyle: {
        display: style.display,
        visibility: style.visibility,
        opacity: style.opacity,
        position: style.position,
        zIndex: style.zIndex,
      },
    };
  }

  /**
   * Apply visual reveal for debugging (optional)
   */
  function applyGhostReveal(el, ghostId) {
    const originalStyle = {
      outline: el.style.outline,
      outlineOffset: el.style.outlineOffset,
      backgroundColor: el.style.backgroundColor,
      opacity: el.style.opacity,
      visibility: el.style.visibility,
      display: el.style.display,
      pointerEvents: el.style.pointerEvents,
      zIndex: el.style.zIndex,
    };

    // Store original style
    el.setAttribute(ORIGINAL_STYLE_ATTR, JSON.stringify(originalStyle));

    // Apply reveal styles (only visual, doesn't affect layout)
    el.style.outline = CONFIG.revealOutline;
    el.style.outlineOffset = '2px';
    el.style.backgroundColor = CONFIG.revealBackground;
    el.style.opacity = Math.max(parseFloat(el.style.opacity) || 1, CONFIG.revealOpacity);
    el.style.visibility = 'visible';
    el.style.display = style.display === 'none' ? 'block' : style.display;
    el.style.pointerEvents = 'auto';

    // Ensure it's in a visible stacking context
    const currentZ = parseInt(el.style.zIndex, 10) || 0;
    el.style.zIndex = Math.max(currentZ, 9999);
  }

  /**
   * Remove ghost reveal
   */
  function removeGhostReveal(el) {
    const originalStyleStr = el.getAttribute(ORIGINAL_STYLE_ATTR);
    if (originalStyleStr) {
      try {
        const originalStyle = JSON.parse(originalStyleStr);
        Object.assign(el.style, originalStyle);
      } catch (e) {
        // Ignore parse errors
      }
      el.removeAttribute(ORIGINAL_STYLE_ATTR);
    }
    el.style.outline = '';
    el.style.outlineOffset = '';
    el.style.backgroundColor = '';
    el.removeAttribute(GHOST_ATTR);
    el.removeAttribute(GHOST_ID_ATTR);
  }

  /**
   * Scan DOM for ghost elements
   */
  function scanForGhosts() {
    if (!isActive) return;

    const candidates = document.querySelectorAll(CONFIG.includeSelectors.join(', '));
    let found = 0;

    candidates.forEach((el) => {
      if (found >= CONFIG.maxGhostElements) return;
      if (el.hasAttribute(GHOST_ATTR)) return;
      if (el.closest(CONFIG.excludeSelectors.join(', '))) return;

      if (isVisuallyHidden(el)) {
        const ghostId = generateGhostId();
        el.setAttribute(GHOST_ATTR, 'true');
        el.setAttribute(GHOST_ID_ATTR, ghostId);

        const info = extractElementInfo(el, ghostId);
        ghostElements.set(ghostId, { element: el, info });

        // Optionally apply visual reveal for debugging
        // applyGhostReveal(el, ghostId);

        found++;
      }
    });
  }

  /**
   * Get all ghost elements for grounding
   */
  function getGhostElements() {
    const result = [];
    ghostElements.forEach((value, ghostId) => {
      if (value.element && value.element.isConnected) {
        // Update bbox in case of scroll
        const rect = value.element.getBoundingClientRect();
        value.info.bbox = {
          x: Math.round(rect.left + rect.width / 2),
          y: Math.round(rect.top + rect.height / 2),
          left: Math.round(rect.left),
          top: Math.round(rect.top),
          width: Math.round(rect.width),
          height: Math.round(rect.height),
          scrollX: Math.round(window.scrollX || 0),
          scrollY: Math.round(window.scrollY || 0),
          viewportWidth: window.innerWidth,
          viewportHeight: window.innerHeight,
        };
        result.push(value.info);
      } else {
        // Clean up disconnected elements
        ghostElements.delete(ghostId);
      }
    });
    return result;
  }

  /**
   * Get ghost element by ID
   */
  function getGhostElementById(ghostId) {
    const value = ghostElements.get(ghostId);
    if (value && value.element && value.element.isConnected) {
      return value.element;
    }
    return null;
  }

  /**
   * Reveal ghost element temporarily for interaction
   */
  function revealGhostElement(ghostId) {
    const value = ghostElements.get(ghostId);
    if (value && value.element) {
      applyGhostReveal(value.element, ghostId);
      // Scroll into view if needed
      value.element.scrollIntoView({ behavior: 'auto', block: 'center' });
      return true;
    }
    return false;
  }

  /**
   * Hide ghost element after interaction
   */
  function hideGhostElement(ghostId) {
    const value = ghostElements.get(ghostId);
    if (value && value.element) {
      removeGhostReveal(value.element);
      return true;
    }
    return false;
  }

  /**
   * Clear all ghost elements
   */
  function clearGhosts() {
    ghostElements.forEach((value) => {
      if (value.element) {
        removeGhostReveal(value.element);
      }
    });
    ghostElements.clear();
    ghostIdCounter = 1;
  }

  /**
   * Mutation observer for dynamic content
   */
  function setupMutationObserver() {
    if (observer) return;

    observer = new MutationObserver((mutations) => {
      if (!isActive) return;

      let shouldRescan = false;
      mutations.forEach((mutation) => {
        if (mutation.type === 'childList' && mutation.addedNodes.length > 0) {
          mutation.addedNodes.forEach((node) => {
            if (node.nodeType === Node.ELEMENT_NODE) {
              // Check if added node or its descendants match our selectors
              const matches = node.matches && node.matches(CONFIG.includeSelectors.join(', '));
              const descendants = node.querySelectorAll ?
                node.querySelectorAll(CONFIG.includeSelectors.join(', ')).length > 0 : false;
              if (matches || descendants) {
                shouldRescan = true;
              }
            }
          });
        }
      });

      if (shouldRescan) {
        // Debounce rescan
        clearTimeout(scanForGhosts.debounceTimer);
        scanForGhosts.debounceTimer = setTimeout(scanForGhosts, 100);
      }
    });

    observer.observe(document.body || document.documentElement, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ['style', 'class', 'hidden', 'aria-hidden'],
    });
  }

  /**
   * Activate ghost DOM scanning
   */
  function activate() {
    if (isActive) return;
    isActive = true;
    setupMutationObserver();
    scanForGhosts();
  }

  /**
   * Deactivate ghost DOM scanning
   */
  function deactivate() {
    if (!isActive) return;
    isActive = false;
    if (observer) {
      observer.disconnect();
      observer = null;
    }
    clearGhosts();
  }

  /**
   * Public API
   */
  window.bennieGhostDOM = {
    activate,
    deactivate,
    scan: scanForGhosts,
    getAll: getGhostElements,
    getById: getGhostElementById,
    reveal: revealGhostElement,
    hide: hideGhostElement,
    clear: clearGhosts,
    isActive: () => isActive,
    config: CONFIG,
  };

  // Auto-activate on load
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', activate);
  } else {
    activate();
  }

})();