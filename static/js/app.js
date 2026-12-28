    const PAGE_PARAMS = new URLSearchParams(window.location.search);
    const MEMBER_PAGE_ID = window.location.pathname.match(/^\/members\/(\d+)\/?$/)?.[1] || "";
    const SAVED_TRADES_KEY = "kingons:saved-trades";
    const THEME_KEY = "kingons:theme";
    let THEME = loadTheme();
    let STATE = { giveaways: [], trades: [], audits: [], sync: {}, community: {} };
    let FILTER = "live";
    let VIEW = MEMBER_PAGE_ID ? "profile" : ["trades", "ideas"].includes(PAGE_PARAMS.get("view")) ? PAGE_PARAMS.get("view") : "giveaways";
    let TRADE_QUERY = PAGE_PARAMS.get("q") || "";
    let TRADE_GAME = ["SAB", "MM2"].includes(PAGE_PARAMS.get("game")) ? PAGE_PARAMS.get("game") : "all";
    let TRADE_STATUS = ["completed", "all"].includes(PAGE_PARAMS.get("status")) ? PAGE_PARAMS.get("status") : "active";
    let TRADE_CATEGORY = ["pets", "weapons", "collectibles", "currency", "other"].includes(PAGE_PARAMS.get("category")) ? PAGE_PARAMS.get("category") : "all";
    let TRADE_DIRECTION = ["offering", "wanting"].includes(PAGE_PARAMS.get("direction")) ? PAGE_PARAMS.get("direction") : "all";
    let TRADE_SORT = ["newest", "expiring"].includes(PAGE_PARAMS.get("sort")) ? PAGE_PARAMS.get("sort") : "updated";
    let FAVORITES_ONLY = PAGE_PARAMS.get("saved") === "1";
    let SAVED_TRADES = loadSavedTrades();
    let loaded = false;
    let refreshing = false;
    let DISCORD_LOGIN_ENABLED = false;
    let previousGiveaways = null;
    let ENTRY_INCREASES = new Set();
    let ACCOUNT = null;
    let ACCOUNT_LISTINGS = [];
    let MEMBER_REPORTS = [];
    let STAFF_REPORTS = [];
    let STAFF_LISTINGS = [];
    let STAFF_SUGGESTIONS = [];
    let MEMBER_NOTIFICATIONS = null;
    let PUSH_PUBLIC_KEY = "";
    let PUSH_CONFIGURED = false;
    let EDITING_LISTING_ID = "";
    let PREVIEW_OBJECT_URLS = [];
    let loaderTipTimer = null;
    const LOADER_TIPS = [
      "Finding the latest community drops",
      "Checking the SAB and MM2 boards",
      "Good trades start with clear offers",
      "Never share passwords or login codes"
    ];

    document.getElementById("brandAvatar").addEventListener("error", event => {
      event.currentTarget.hidden = true;
    }, { once: true });

    const cursorLight = document.getElementById("cursorLight");
    if (cursorLight &&
      window.matchMedia("(hover: hover) and (pointer: fine)").matches &&
      !window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
      let pointerFramePending = false;
      let pointerX = 0;
      let pointerY = 0;
      document.addEventListener("pointermove", event => {
        if (event.pointerType !== "mouse") return;
        pointerX = event.clientX;
        pointerY = event.clientY;
        if (pointerFramePending) return;
        pointerFramePending = true;
        window.requestAnimationFrame(() => {
          document.documentElement.style.setProperty("--cursor-x", `${pointerX}px`);
          document.documentElement.style.setProperty("--cursor-y", `${pointerY}px`);
          cursorLight.classList.add("is-visible");
          pointerFramePending = false;
        });
      });
      document.addEventListener("pointerout", event => {
        if (!event.relatedTarget) cursorLight.classList.remove("is-visible");
      });
    }

    const esc = value => String(value ?? "").replace(/[&<>"']/g, c =>
      ({ "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;" }[c])
    );
    const safeHttpUrl = value => {
      try {
        const url = new URL(String(value || ""), window.location.origin);
        return url.protocol === "https:" || url.protocol === "http:" ? url.href : "";
      } catch (_) {
        return "";
      }
    };
    const liveGiveaway = (giveaway, now = Date.now() / 1000) =>
      giveaway.status === "open" && Number(giveaway.starts_at || 0) <= now && Number(giveaway.ends_at) > now;
    const upcomingGiveaway = (giveaway, now = Date.now() / 1000) =>
      giveaway.status === "upcoming" || Number(giveaway.starts_at || 0) > now;
    const gameName = game => {
      const value = String(game || "MIXED").toUpperCase();
      return value === "SAB" || value === "MM2" ? value : "COMMUNITY";
    };
    const ITEM_ALIASES = new Map([
      ["sbe", "strawberry elephant"],
      ["strawberryelephant", "strawberry elephant"],
      ["sab", "steal a brainrot"],
      ["mm2", "murder mystery 2"],
      ["harv", "harvester"],
      ["icep", "icepiercer"],
      ["cds", "candy set"]
    ]);

    function normalizeSearchText(value) {
      return String(value || "")
        .normalize("NFD")
        .replace(/[\u0300-\u036f]/g, "")
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, " ")
        .trim()
        .replace(/\s+/g, " ");
    }

    function searchVariants(value) {
      const normalized = normalizeSearchText(value);
      if (!normalized) return [];
      const variants = new Set([normalized]);
      const words = normalized.split(" ").map(word => ITEM_ALIASES.get(word) || word);
      variants.add(words.join(" "));
      for (const word of normalized.split(" ")) {
        if (ITEM_ALIASES.has(word)) variants.add(ITEM_ALIASES.get(word));
      }
      for (const [alias, canonical] of ITEM_ALIASES) {
        if (normalized === canonical) variants.add(alias);
      }
      return [...variants];
    }

    function tradeCategory(trade) {
      const declared = normalizeSearchText(trade.category);
      if (["pets", "weapons", "collectibles", "currency"].includes(declared)) return declared;
      const text = normalizeSearchText(`${trade.offering || ""} ${trade.wanting || ""}`);
      if (/\b(pet|pets|brainrot|elephant|dragon|trait|adopt)\b/.test(text)) return "pets";
      if (/\b(weapon|weapons|knife|knives|blade|gun|revolver|sword)\b/.test(text)) return "weapons";
      if (/\b(currency|gem|gems|coin|coins|cash|token|candy)\b/.test(text)) return "currency";
      if (/\b(collectible|collectibles|limited|crate|crates|box|boxes|skin|skins)\b/.test(text)) return "collectibles";
      return "other";
    }

    function editDistance(left, right) {
      if (Math.abs(left.length - right.length) > 2) return 3;
      const previous = Array.from({ length: right.length + 1 }, (_, index) => index);
      for (let i = 1; i <= left.length; i += 1) {
        const current = [i];
        for (let j = 1; j <= right.length; j += 1) {
          current[j] = Math.min(
            current[j - 1] + 1,
            previous[j] + 1,
            previous[j - 1] + (left[i - 1] === right[j - 1] ? 0 : 1)
          );
        }
        previous.splice(0, previous.length, ...current);
      }
      return previous[right.length];
    }

    function likelySearchMatches(query, trades) {
      const words = normalizeSearchText(query).split(" ").filter(word => word.length >= 4);
      if (!words.length) return [];
      const candidates = new Set();
      for (const trade of trades) {
        for (const phrase of [trade.offering, trade.wanting]) {
          const normalized = normalizeSearchText(phrase);
          if (normalized) candidates.add(normalized);
        }
      }
      return [...candidates]
        .map(candidate => {
          const candidateWords = candidate.split(" ");
          const score = Math.min(...words.map(word => Math.min(...candidateWords.map(item => editDistance(word, item)))));
          return { candidate, score };
        })
        .filter(item => item.score > 0 && item.score <= 2)
        .sort((left, right) => left.score - right.score || left.candidate.localeCompare(right.candidate))
        .slice(0, 3)
        .map(item => item.candidate);
    }

    function toast(message) {
      const el = document.getElementById("toast");
      el.textContent = message;
      el.classList.add("show");
      clearTimeout(toast.timer);
      toast.timer = setTimeout(() => el.classList.remove("show"), 2000);
    }

    function hidePageLoader() {
      const loader = document.getElementById("pageLoader");
      if (!loader || loader.dataset.dismissed === "true") return;
      loader.dataset.dismissed = "true";
      clearInterval(loaderTipTimer);
      loader.classList.add("is-hidden");
      setTimeout(() => { loader.hidden = true; }, 500);
    }

    function startLoaderTips() {
      const tip = document.getElementById("loaderTip");
      if (!tip) return;
      loaderTipTimer = setInterval(() => {
        if (document.getElementById("pageLoader").hidden) return;
        const nextTip = (LOADER_TIPS.indexOf(tip.textContent) + 1) % LOADER_TIPS.length;
        tip.textContent = LOADER_TIPS[nextTip];
      }, 1350);
    }

    function loadSavedTrades() {
      try {
        const saved = JSON.parse(localStorage.getItem(SAVED_TRADES_KEY) || "[]");
        return new Set(Array.isArray(saved) ? saved.map(String) : []);
      } catch (error) {
        console.warn("Saved trades could not be loaded from this browser.", error);
        return new Set();
      }
    }

    function loadTheme() {
      try {
        return localStorage.getItem(THEME_KEY) === "light" ? "light" : "dark";
      } catch (error) {
        console.warn("Theme preference could not be loaded from this browser.", error);
        return "dark";
      }
    }

    function applyTheme() {
      document.documentElement.dataset.theme = THEME;
      const lightActive = THEME === "light";
      const button = document.getElementById("themeToggle");
      button.textContent = lightActive ? "☾" : "☼";
      button.setAttribute("aria-label", `Switch to ${lightActive ? "dark" : "light"} theme`);
      button.title = `Switch to ${lightActive ? "dark" : "light"} theme`;
      document.querySelector('meta[name="theme-color"]').content = lightActive ? "#f3f2f8" : "#090a12";
    }

    function saveSavedTrades() {
      try {
        localStorage.setItem(SAVED_TRADES_KEY, JSON.stringify([...SAVED_TRADES]));
        return true;
      } catch (error) {
        console.error("Saved trades could not be stored in this browser.", error);
        return false;
      }
    }

    async function loadAccount() {
      try {
        const featuresResponse = await fetch("/api/features", { cache: "no-store" });
        if (!featuresResponse.ok) throw new Error(`Feature settings request failed (${featuresResponse.status})`);
        const features = await featuresResponse.json();
        DISCORD_LOGIN_ENABLED = Boolean(features.discord_login_enabled);
        PUSH_PUBLIC_KEY = String(features.vapid_public_key || "");
        PUSH_CONFIGURED = Boolean(features.browser_push_enabled && PUSH_PUBLIC_KEY);
        configureCommunityLinks(STATE.community || {});
        document.getElementById("suggestionSignInHint").textContent = features.discord_login_enabled
          ? "Sign in with Discord to submit or vote. New ideas appear after staff review."
          : "Discord login is not configured yet, so idea submission and voting are unavailable.";
        document.getElementById("pushEnableBtn").disabled = !PUSH_CONFIGURED;
        document.getElementById("pushTestBtn").disabled = !PUSH_CONFIGURED;
        if (!features.discord_login_enabled) return;

        const response = await fetch("/api/me", { cache: "no-store" });
        if (response.status === 401) return;
        if (!response.ok) throw new Error(`Account request failed (${response.status})`);
        ACCOUNT = await response.json();
        configureCommunityLinks(STATE.community || {});
        const accountButton = document.getElementById("accountBtn");
        accountButton.hidden = false;
        accountButton.textContent = ACCOUNT.display_name || ACCOUNT.username || "Account";
        document.getElementById("accountIdentity").textContent = `Signed in as ${ACCOUNT.display_name || ACCOUNT.username}`;
        document.getElementById("publicProfileToggle").checked = Boolean(ACCOUNT.public_profile);
        document.getElementById("profileAccentSelect").value = ACCOUNT.accent_color || "violet";
        const profileLink = document.getElementById("publicProfileLink");
        profileLink.href = `/members/${encodeURIComponent(ACCOUNT.id)}`;
        profileLink.hidden = !ACCOUNT.public_profile;
        document.getElementById("createListingBtn").hidden = false;
        document.getElementById("staffDashboardBtn").hidden = !ACCOUNT.staff;
        await loadAccountListings();
        await loadAccountReports();
        await loadNotificationSettings();
        if (PAGE_PARAMS.has("signed-in") || PAGE_PARAMS.get("account") === "1") {
          document.getElementById("accountDialog").showModal();
        }
      } catch (error) {
        console.error("Could not load website account settings.", error);
      }
    }

    async function accountApi(path, options = {}) {
      const response = await fetch(path, {
        ...options,
        headers: { "Content-Type": "application/json", ...(options.headers || {}) },
        cache: "no-store"
      });
      let payload = {};
      try {
        payload = await response.json();
      } catch (error) {
        if (response.ok) throw new Error("The server returned an invalid account response.");
      }
      if (!response.ok) throw new Error(payload.detail || `Account request failed (${response.status}).`);
      return payload;
    }

    async function loadAccountListings() {
      try {
        const result = await accountApi("/api/me/trades");
        ACCOUNT_LISTINGS = Array.isArray(result.trades) ? result.trades : [];
        renderAccountListings();
      } catch (error) {
        console.error("Could not load member listings.", error);
        document.getElementById("accountListings").textContent = "Your listings could not be loaded.";
      }
    }

    async function loadAccountReports() {
      try {
        const result = await accountApi("/api/me/reports");
        MEMBER_REPORTS = Array.isArray(result.reports) ? result.reports : [];
        document.getElementById("accountReports").innerHTML = MEMBER_REPORTS.length
          ? MEMBER_REPORTS.map(report => `<div class="notification-history-row"><strong>Report #${esc(report.id)} · ${esc(report.status)}</strong>${esc(report.reason)} · ${esc(relativeTime(report.created_at))}</div>`).join("")
          : `<p class="account-privacy-note">You have no submitted reports.</p>`;
      } catch (error) {
        console.error("Could not load report status.", error);
        document.getElementById("accountReports").textContent = "Your report statuses could not be loaded.";
      }
    }

    function renderStaffDashboard() {
      const status = document.getElementById("staffReportStatusFilter").value;
      const dateValue = document.getElementById("staffReportDateFilter").value;
      const after = dateValue ? Date.parse(`${dateValue}T00:00:00Z`) / 1000 : 0;
      const reports = STAFF_REPORTS.filter(report =>
        (status === "all" || report.status === status) && Number(report.created_at) >= after
      );
      document.getElementById("staffSummary").textContent =
        `${STAFF_REPORTS.filter(report => report.status === "open").length} open reports · ${STAFF_REPORTS.length} recent reports · ${STAFF_LISTINGS.length} website listings · ${STAFF_SUGGESTIONS.length} ideas awaiting review`;
      document.getElementById("staffReports").innerHTML = reports.length
        ? reports.map(report => {
          const proof = safeHttpUrl(report.proof_url);
          return `<article class="staff-item"><strong>Report #${esc(report.id)} · ${esc(report.status)}</strong><p>Reporter ${esc(report.reporter_id)} → ${esc(report.target_id)}<br>${esc(report.reason)}</p>${proof ? `<a class="text-action" href="${esc(proof)}" target="_blank" rel="noopener noreferrer">Open evidence</a>` : ""}<div class="staff-item-actions"><select aria-label="Status for report ${esc(report.id)}" data-report-status="${esc(report.id)}"><option value="open">Open</option><option value="reviewing">Reviewing</option><option value="resolved">Resolved</option><option value="dismissed">Dismissed</option></select><button type="button" data-save-report="${esc(report.id)}">Save status</button></div></article>`;
        }).join("")
        : `<p class="account-privacy-note">No reports match these filters.</p>`;
      document.querySelectorAll("[data-report-status]").forEach(select => {
        const report = STAFF_REPORTS.find(item => String(item.id) === select.dataset.reportStatus);
        if (report) select.value = report.status;
      });
      document.getElementById("staffListings").innerHTML = STAFF_LISTINGS.length
        ? STAFF_LISTINGS.map(trade => `<article class="staff-item"><strong>${esc(trade.game)} · ${esc(trade.offering)}</strong><p>${esc(trade.username)} wants ${esc(trade.wanting)} · ${esc(trade.status)}</p><div class="staff-item-actions"><select aria-label="Status for listing ${esc(trade.id)}" data-trade-status="${esc(trade.id)}"><option value="active">Visible</option><option value="completed">Completed</option><option value="hidden">Hide for review</option></select><button type="button" data-moderate-trade="${esc(trade.id)}">Save listing status</button></div></article>`).join("")
        : `<p class="account-privacy-note">No website listings to review.</p>`;
      document.querySelectorAll("[data-trade-status]").forEach(select => {
        const trade = STAFF_LISTINGS.find(item => String(item.id) === select.dataset.tradeStatus);
        if (trade) select.value = trade.status === "hidden" ? "hidden" : trade.status === "completed" ? "completed" : "active";
      });
      document.getElementById("staffSuggestions").innerHTML = STAFF_SUGGESTIONS.length
        ? STAFF_SUGGESTIONS.map(suggestion => `<article class="staff-item"><strong>${esc(suggestion.title)}</strong><p>${esc(suggestion.details)}</p><p>Submitted ${esc(relativeTime(suggestion.created_at))}</p><div class="staff-item-actions"><button type="button" data-review-suggestion="${esc(suggestion.id)}" data-review-status="approved">Approve</button><button type="button" data-review-suggestion="${esc(suggestion.id)}" data-review-status="rejected">Reject</button></div></article>`).join("")
        : `<p class="account-privacy-note">No ideas are waiting for review.</p>`;
    }

    async function loadStaffDashboard() {
      try {
        const [reports, listings, notice, suggestions, botActivity] = await Promise.all([
          accountApi("/api/staff/reports"),
          accountApi("/api/staff/trades"),
          accountApi("/api/staff/notice"),
          accountApi("/api/staff/suggestions"),
          accountApi("/api/staff/bot-activity")
        ]);
        STAFF_REPORTS = Array.isArray(reports.reports) ? reports.reports : [];
        STAFF_LISTINGS = Array.isArray(listings.trades) ? listings.trades : [];
        STAFF_SUGGESTIONS = Array.isArray(suggestions.suggestions) ? suggestions.suggestions : [];
        document.getElementById("botActivityType").value = botActivity.activity.type || "playing";
        document.getElementById("botActivityText").value = botActivity.activity.text || "";
        document.getElementById("botActivityStreamUrl").value = botActivity.activity.url || "";
        syncBotActivityFields();
        if (notice.notice) {
          document.getElementById("siteNoticeTitleInput").value = notice.notice.title;
          document.getElementById("siteNoticeBodyInput").value = notice.notice.body;
          document.getElementById("siteNoticeSeverity").value = notice.notice.severity;
          document.getElementById("siteNoticeActive").checked = Boolean(notice.notice.active);
        }
        renderStaffDashboard();
        updateSiteNoticePreview();
      } catch (error) {
        console.error("Staff dashboard could not be loaded.", error);
        document.getElementById("staffReports").textContent = error.message;
      }
    }

    function renderNotificationHistory() {
      const container = document.getElementById("notificationHistory");
      const history = MEMBER_NOTIFICATIONS?.history || [];
      container.innerHTML = history.length
        ? history.map(item => `<div class="notification-history-row"><strong>${esc(item.title)} · ${esc(item.status)}</strong>${esc(item.body)} · ${esc(relativeTime(item.created_at))}</div>`).join("")
        : `<p class="account-privacy-note">No browser alerts have been sent yet.</p>`;
    }

    async function loadNotificationSettings() {
      try {
        MEMBER_NOTIFICATIONS = await accountApi("/api/me/notifications");
        const selectedGames = new Set(MEMBER_NOTIFICATIONS.games || ["SAB", "MM2"]);
        const mutedCategories = new Set(MEMBER_NOTIFICATIONS.muted_categories || []);
        document.querySelectorAll('input[name="notifyGame"]').forEach(input => { input.checked = selectedGames.has(input.value); });
        document.querySelectorAll('input[name="mutedCategory"]').forEach(input => { input.checked = mutedCategories.has(input.value); });
        document.getElementById("eventReminderToggle").checked = Boolean(MEMBER_NOTIFICATIONS.event_reminders);
        document.getElementById("quietStart").value = MEMBER_NOTIFICATIONS.quiet_start || "";
        document.getElementById("quietEnd").value = MEMBER_NOTIFICATIONS.quiet_end || "";
        const isSubscribed = Number(MEMBER_NOTIFICATIONS.subscription_count) > 0;
        document.getElementById("pushStatus").textContent = !PUSH_CONFIGURED
          ? "Push alerts are unavailable until the server’s VAPID keys are configured."
          : isSubscribed
            ? "At least one browser is subscribed. Quiet hours use UTC."
            : "No browser is subscribed yet. Enable notifications on this browser to receive alerts.";
        document.getElementById("pushDisableBtn").disabled = !isSubscribed;
        document.getElementById("pushTestBtn").disabled = !PUSH_CONFIGURED || !isSubscribed;
        renderNotificationHistory();
      } catch (error) {
        console.error("Could not load notification settings.", error);
        document.getElementById("pushStatus").textContent = error.message;
      }
    }

    function collectNotificationPreferences(pushEnabled) {
      return {
        push_enabled: pushEnabled,
        games: [...document.querySelectorAll('input[name="notifyGame"]:checked')].map(input => input.value),
        muted_categories: [...document.querySelectorAll('input[name="mutedCategory"]:checked')].map(input => input.value),
        event_reminders: document.getElementById("eventReminderToggle").checked,
        quiet_start: document.getElementById("quietStart").value,
        quiet_end: document.getElementById("quietEnd").value
      };
    }

    function decodeApplicationKey(value) {
      const base64 = value.replace(/-/g, "+").replace(/_/g, "/");
      const decoded = atob(base64 + "=".repeat((4 - base64.length % 4) % 4));
      return Uint8Array.from(decoded, character => character.charCodeAt(0));
    }

    function renderAccountListings() {
      const container = document.getElementById("accountListings");
      if (!ACCOUNT_LISTINGS.length) {
        container.innerHTML = `<p class="account-listing-copy">You haven’t posted any listings yet.</p>`;
        return;
      }
      container.innerHTML = ACCOUNT_LISTINGS.map(trade => {
        const websiteListing = trade.source === "website";
        const canEdit = websiteListing && ["active", "expired"].includes(String(trade.status).toLowerCase());
        const expiryLabel = Number(trade.expires_at) > Date.now() / 1000
          ? `in ${durationLabel(trade.expires_at)}`
          : `expired ${relativeTime(trade.expires_at)}`;
        const actions = canEdit
          ? `${trade.status === "expired" ? `<button type="button" data-renew-listing="${esc(trade.id)}">Renew 24h</button>` : ""}<button type="button" data-edit-listing="${esc(trade.id)}">Edit</button><button type="button" data-withdraw-listing="${esc(trade.id)}">Close</button>`
          : `<span class="account-listing-copy"><small>Manage in Discord</small></span>`;
        return `<div class="account-listing-row"><div class="account-listing-copy">${esc(trade.game)} · ${esc(trade.offering)}<small>${esc(trade.status)} · ${esc(expiryLabel)}</small></div><div class="account-listing-actions">${actions}</div></div>`;
      }).join("");
    }

    function openListingForm(trade = null) {
      const form = document.getElementById("listingForm");
      form.reset();
      EDITING_LISTING_ID = trade ? String(trade.id) : "";
      document.getElementById("listingDialogTitle").textContent = trade ? "Edit your listing" : "Create a listing";
      document.getElementById("listingSubmitBtn").textContent = trade ? "Save listing changes" : "Publish listing";
      if (trade) {
        document.getElementById("listingGame").value = trade.game;
        document.getElementById("listingCategory").value = trade.category || "other";
        document.getElementById("listingOffering").value = trade.offering || "";
        document.getElementById("listingWanting").value = trade.wanting || "";
        document.getElementById("listingNotes").value = trade.notes || "";
      }
      updateListingPreview();
      document.getElementById("listingDialog").showModal();
    }

    function updateListingPreview() {
      document.getElementById("listingPreviewTitle").textContent = `${document.getElementById("listingGame").value} listing`;
      document.getElementById("listingPreviewOffering").textContent = document.getElementById("listingOffering").value.trim() || "Your offer";
      document.getElementById("listingPreviewWanting").textContent = document.getElementById("listingWanting").value.trim() || "Your request";
      const notes = document.getElementById("listingPreviewNotes");
      notes.textContent = document.getElementById("listingNotes").value.trim();
      notes.hidden = !notes.textContent;
      PREVIEW_OBJECT_URLS.forEach(URL.revokeObjectURL);
      PREVIEW_OBJECT_URLS = [];
      const preview = document.getElementById("listingPreviewImages");
      preview.replaceChildren();
      for (const file of Array.from(document.getElementById("listingImages").files || []).slice(0, 3)) {
        const imageUrl = URL.createObjectURL(file);
        PREVIEW_OBJECT_URLS.push(imageUrl);
        const image = document.createElement("img");
        image.src = imageUrl;
        image.alt = `Preview of ${file.name}`;
        preview.append(image);
      }
    }

    function readImageFile(file) {
      return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.addEventListener("load", () => resolve(reader.result));
        reader.addEventListener("error", () => reject(new Error(`Could not read ${file.name}.`)));
        reader.readAsDataURL(file);
      });
    }

    function updateTradeUrl() {
      const url = new URL(window.location.href);
      url.searchParams.set("view", "trades");
      for (const [key, value, defaultValue] of [
        ["q", TRADE_QUERY.trim(), ""],
        ["game", TRADE_GAME, "all"],
        ["status", TRADE_STATUS, "active"],
        ["category", TRADE_CATEGORY, "all"],
        ["direction", TRADE_DIRECTION, "all"],
        ["sort", TRADE_SORT, "updated"],
        ["saved", FAVORITES_ONLY ? "1" : "", ""]
      ]) {
        if (value && value !== defaultValue) url.searchParams.set(key, value);
        else url.searchParams.delete(key);
      }
      window.history.replaceState({}, "", url);
      return url;
    }

    async function copyText(value, successMessage) {
      try {
        await navigator.clipboard.writeText(value);
        toast(successMessage);
      } catch (error) {
        console.error("Clipboard write failed.", error);
        toast("Copy failed. Check your browser clipboard permission.");
      }
    }

    function durationLabel(seconds) {
      const remaining = Math.max(0, Math.floor(Number(seconds) - Date.now() / 1000));
      if (!remaining) return "Ending now";
      const days = Math.floor(remaining / 86400);
      const hours = Math.floor((remaining % 86400) / 3600);
      const minutes = Math.floor((remaining % 3600) / 60);
      const secs = remaining % 60;
      if (days) return `${days}d ${hours}h left`;
      if (hours) return `${hours}h ${minutes}m left`;
      if (minutes) return `${minutes}m ${secs}s left`;
      return `${secs}s left`;
    }

    function relativeTime(seconds) {
      if (!Number(seconds)) return "Recently";
      const delta = Math.max(0, Date.now() / 1000 - Number(seconds));
      if (delta < 60) return "Just now";
      if (delta < 3600) return `${Math.floor(delta / 60)}m ago`;
      if (delta < 86400) return `${Math.floor(delta / 3600)}h ago`;
      return `${Math.floor(delta / 86400)}d ago`;
    }

    function configureCommunityLinks(community = {}) {
      const invite = safeHttpUrl(community.invite_url);
      const join = document.getElementById("joinDiscord");
      const useOAuth = DISCORD_LOGIN_ENABLED && !ACCOUNT;
      join.hidden = !useOAuth && !invite;
      if (useOAuth) {
        join.href = "/auth/discord";
        join.removeAttribute("target");
        join.removeAttribute("rel");
      } else if (invite) {
        join.href = invite;
        join.target = "_blank";
        join.rel = "noopener noreferrer";
      }
      document.getElementById("joinDiscordLabel").textContent = ACCOUNT ? "Open Discord" : "Join Discord";
      const links = [
        ["sab_channel_url", "sideSab", "calloutSab"],
        ["mm2_channel_url", "sideMm2", "calloutMm2"]
      ];
      for (const [key, ...ids] of links) {
        const url = safeHttpUrl(community[key]);
        for (const id of ids) {
          const link = document.getElementById(id);
          link.classList.toggle("visible", Boolean(url));
          if (url) link.href = url;
        }
      }
    }

    function giveawayStatus(giveaway) {
      if (upcomingGiveaway(giveaway)) return { label: "Upcoming", className: "status-upcoming" };
      if (liveGiveaway(giveaway)) {
        const remaining = Number(giveaway.ends_at) - Date.now() / 1000;
        return remaining <= 300
          ? { label: "Last call", className: "status-soon last-call-badge" }
          : remaining <= 3600
            ? { label: "Ending soon", className: "status-soon" }
          : { label: "Live now", className: "status-live" };
      }
      if (giveaway.status === "empty" || giveaway.status === "no_entries") return { label: "No entries", className: "status-empty" };
      return { label: "Ended", className: "status-ended" };
    }

    function emptyState(title, message, icon = "i-gift") {
      return `<div class="empty-state"><div class="empty-inner"><span class="empty-icon"><svg class="icon"><use href="#${icon}"/></svg></span><strong>${esc(title)}</strong><p>${esc(message)}</p></div></div>`;
    }

    function renderFeatured(active, allGiveaways) {
      const root = document.getElementById("featured");
      const featured = active[0];
      if (!featured) {
        root.classList.remove("last-call");
        const scheduled = allGiveaways.find(g => upcomingGiveaway(g));
        const latest = allGiveaways.find(g => !liveGiveaway(g) && !upcomingGiveaway(g));
        const scheduledLink = scheduled && safeHttpUrl(scheduled.discord_url);
        const scheduledImage = scheduled && safeHttpUrl(scheduled.image_url);
        const inviteLink = safeHttpUrl(STATE.community && STATE.community.invite_url);
        root.classList.toggle("featured-empty", !scheduled);
        root.innerHTML = `
          <div class="featured-copy">
            <span class="featured-label"><svg class="icon"><use href="#i-spark"/></svg>${scheduled ? "COMING UP NEXT" : "YOUR NEXT LUCKY MOMENT"}</span>
            <h2>${scheduled ? esc(scheduled.prize || "The next giveaway") : latest ? "The next giveaway is just around the corner." : "A little luck is on its way."}</h2>
            <p class="featured-desc">${scheduled ? `The next event starts in ${Number(scheduled.starts_at) > 0 ? durationLabel(scheduled.starts_at).replace(/ left$/, "") : "a little while"}. Get ready to join the fun.` : latest ? `Our latest event was ${esc(latest.prize)}. Keep an eye on the server for the next one.` : "There isn't a live giveaway right now. Join the community and be first to hear when one starts."}</p>
            <div class="featured-actions">${scheduledLink ? `<a class="button secondary" href="${esc(scheduledLink)}" target="_blank" rel="noopener noreferrer"><svg class="icon"><use href="#i-discord"/></svg>View in Discord</a>` : inviteLink ? `<a class="button primary" href="${esc(inviteLink)}" target="_blank" rel="noopener noreferrer"><svg class="icon"><use href="#i-discord"/></svg>Join the community</a>` : ""}</div>
          </div>
          ${scheduled ? `<div class="featured-art${scheduledImage ? " has-prize-image" : ""}" aria-hidden="true"><div class="art-glow"></div><div class="art-orbit"></div>${scheduledImage ? `<img class="featured-prize-image" src="${esc(scheduledImage)}" alt="${esc(scheduled.prize || "Giveaway prize")}" loading="lazy" decoding="async" referrerpolicy="no-referrer">` : `<svg class="gift-art icon" viewBox="0 0 24 24"><use href="#i-gift"/></svg>`}</div>` : ""}
        `;
        return;
      }

      root.classList.remove("featured-empty");
      const link = safeHttpUrl(featured.discord_url);
      const prizeImage = safeHttpUrl(featured.image_url);
      const remaining = Number(featured.ends_at) - Date.now() / 1000;
      const lastCall = remaining > 0 && remaining <= 300;
      root.classList.toggle("last-call", lastCall);
      const statusText = lastCall ? "LAST CALL" : remaining <= 3600 ? "ENDING SOON" : "LIVE GIVEAWAY";
      const urgencyText = lastCall ? "Last call—under 5 minutes to enter on Discord. " : "";
      const boosterText = Number(featured.booster_mult) > 1
        ? `Server boosters receive ${Number(featured.booster_mult)}× raffle weight. `
        : "";
      const featuredEntryClass = ENTRY_INCREASES.has(String(featured.message_id)) ? " entry-updated" : "";
      root.innerHTML = `
        <div class="featured-copy">
          <span class="featured-label"><span class="live-pip"></span>${statusText} <span>·</span> ${esc(gameName(featured.game))}</span>
          <h2>${esc(featured.prize || "Mystery prize")}</h2>
          <p class="featured-desc">${esc(urgencyText + boosterText)}A little Kingons luck could be yours. Enter in Discord and check back here for the winner announcement.</p>
          <div class="featured-meta">
            <div class="feature-stat"><strong>${esc(featured.winners_count || 1)}</strong><span>lucky winner(s)</span></div>
            <div class="feature-stat"><strong class="feature-entry-count${featuredEntryClass}">${esc(featured.entries_count || 0)}</strong><span>entries so far</span></div>
            <div class="feature-stat"><strong class="countdown-value" data-countdown="${esc(featured.ends_at)}" data-countdown-closing="true">${durationLabel(featured.ends_at)}</strong><span>until it closes</span></div>
          </div>
          <div class="featured-actions">
            ${link ? `<a class="button primary" href="${esc(link)}" target="_blank" rel="noopener noreferrer"><svg class="icon"><use href="#i-discord"/></svg>Enter in Discord</a>` : `<span class="button secondary"><svg class="icon"><use href="#i-discord"/></svg>Enter in Discord</span>`}
          </div>
        </div>
        <div class="featured-art${prizeImage ? " has-prize-image" : ""}" aria-hidden="true">
          <div class="art-glow"></div><div class="art-orbit"></div>
          <span class="art-spark one"></span><span class="art-spark two"></span><span class="art-spark three"></span>
          ${prizeImage ? `<img class="featured-prize-image" src="${esc(prizeImage)}" alt="${esc(featured.prize || "Giveaway prize")}" loading="lazy" decoding="async" referrerpolicy="no-referrer">` : ""}
          <svg class="gift-art" viewBox="0 0 220 220" fill="none">
            <defs>
              <linearGradient id="box" x1="52" y1="98" x2="165" y2="183" gradientUnits="userSpaceOnUse"><stop stop-color="#B9A8FF"/><stop offset="1" stop-color="#7560CB"/></linearGradient>
              <linearGradient id="lid" x1="40" y1="74" x2="179" y2="112" gradientUnits="userSpaceOnUse"><stop stop-color="#D2C7FF"/><stop offset="1" stop-color="#9A86F4"/></linearGradient>
              <linearGradient id="ribbon" x1="105" y1="62" x2="119" y2="173" gradientUnits="userSpaceOnUse"><stop stop-color="#F6D599"/><stop offset="1" stop-color="#D89E56"/></linearGradient>
            </defs>
            <ellipse cx="110" cy="184" rx="72" ry="15" fill="#05050B" fill-opacity=".4"/>
            <path d="M53 103h114v69a10 10 0 0 1-10 10H63a10 10 0 0 1-10-10v-69Z" fill="url(#box)" stroke="#D6CEFF" stroke-opacity=".44" stroke-width="2"/>
            <path d="M104 103h18v79h-18z" fill="url(#ribbon)"/>
            <path d="M42 84a8 8 0 0 1 8-8h120a8 8 0 0 1 8 8v22H42V84Z" fill="url(#lid)" stroke="#E3DCFF" stroke-opacity=".68" stroke-width="2"/>
            <path d="M103 77h20v29h-20z" fill="url(#ribbon)"/>
            <path d="M112 77c-28 1-42-9-34-22 8-13 31-4 34 22Z" fill="#E8BC78" stroke="#FFE4B7" stroke-width="2"/>
            <path d="M114 77c28 1 42-9 34-22-8-13-31-4-34 22Z" fill="#D9A760" stroke="#FFE4B7" stroke-width="2"/>
            <path d="M83 146h10m44 0h10" stroke="#E7DEFF" stroke-opacity=".48" stroke-width="3" stroke-linecap="round"/>
          </svg>
        </div>
      `;
    }

    function renderGiveawayCard(giveaway, index, maxEntries) {
      const status = giveawayStatus(giveaway);
      const active = liveGiveaway(giveaway);
      const upcoming = upcomingGiveaway(giveaway);
      const createdAt = Number(giveaway.created_at) || 0;
      const now = Date.now() / 1000;
      const isNew = createdAt > 0 && createdAt <= now && now - createdAt <= 86400;
      const entries = Math.max(0, Number(giveaway.entries_count) || 0);
      const activity = active && maxEntries ? Math.max(5, Math.round(entries / maxEntries * 100)) : 0;
      const winnerCount = Math.max(0, Number(giveaway.winner_count_announced) || 0);
      const messageUrl = safeHttpUrl(giveaway.discord_url);
      const prizeImage = safeHttpUrl(giveaway.image_url);
      const countdownTarget = upcoming ? giveaway.starts_at : giveaway.ends_at;
      const timeLabel = active
        ? `<span class="countdown-value" data-countdown="${esc(countdownTarget)}" data-countdown-closing="true">${durationLabel(countdownTarget)}</span>`
        : upcoming && Number(countdownTarget) > 0
          ? `<span class="countdown-value" data-countdown="${esc(countdownTarget)}">${durationLabel(countdownTarget)}</span>`
          : `<span class="countdown-value">${upcoming ? "Scheduled" : relativeTime(giveaway.updated_at)}</span>`;
      const winnerLabel = winnerCount
        ? "Winner announced · see Discord"
        : status.label === "No entries" ? "No valid entries" : "";
      const lastCall = active && Number(giveaway.ends_at) - Date.now() / 1000 <= 300;
      const entryClass = ENTRY_INCREASES.has(String(giveaway.message_id)) ? " entry-updated" : "";
      const resultNote = !active && !upcoming && winnerCount && messageUrl
        ? `<div class="result-note">Congratulations to the winner${winnerCount > 1 ? "s" : ""}! See the verified result in Discord.</div>`
        : "";
      return `
        <article class="giveaway-card${lastCall ? " last-call-card" : ""}" style="animation-delay:${Math.min(index,8) * 35}ms">
          <div class="card-top">
            <span style="display:inline-flex;gap:6px;flex-wrap:wrap"><span class="game-badge">${esc(gameName(giveaway.game))}</span>${Number(giveaway.booster_mult) > 1 ? `<span class="game-badge perk-badge">Boosters ${esc(giveaway.booster_mult)}×</span>` : ""}${isNew ? `<span class="new-badge">NEW</span>` : ""}</span>
            <span class="status-badge ${status.className}">${esc(status.label)}</span>
          </div>
          ${prizeImage ? `<img class="giveaway-prize-image" src="${esc(prizeImage)}" alt="${esc(giveaway.prize || "Giveaway prize")}" loading="lazy" decoding="async" referrerpolicy="no-referrer">` : ""}
          <h3 class="prize-title">${esc(giveaway.prize || "Mystery prize")}</h3>
          <div class="host-line">${esc(giveaway.winners_count || 1)} winner${Number(giveaway.winners_count || 1) === 1 ? "" : "s"}${giveaway.host_id ? " · hosted by a community member" : ""}</div>
          <div class="countdown-row">
            <span class="countdown-label"><svg class="icon"><use href="#i-clock"/></svg>${upcoming ? "Starts in" : active ? "Closes in" : "Updated"}</span>
            ${timeLabel}
          </div>
          <div class="entries-row"><span class="entry-count${entryClass}">${entries} ${entries === 1 ? "entry" : "entries"}</span><span>${active ? "relative activity" : "total entries"}</span></div>
          ${active ? `<div class="entry-track" role="progressbar" aria-label="Entry activity relative to current giveaways" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${activity}"><div class="entry-fill${entryClass}" style="width:${activity}%"></div></div>` : ""}
          <div class="card-bottom">
            <span class="winner-line">${esc(winnerLabel)}</span>
            <span class="card-actions">
              <button class="text-action" type="button" data-copy-giveaway="${esc(giveaway.message_id)}">Copy details</button>
              ${messageUrl ? `<a class="discord-link" href="${esc(messageUrl)}" target="_blank" rel="noopener noreferrer">${active ? "View in Discord" : "Verify result"}<svg class="icon"><use href="#i-arrow"/></svg></a>` : ""}
            </span>
          </div>
          ${resultNote}
        </article>
      `;
    }

    function renderGiveaways() {
      const now = Date.now() / 1000;
      const giveaways = Array.isArray(STATE.giveaways) ? STATE.giveaways : [];
      const active = giveaways.filter(g => liveGiveaway(g, now)).sort((a,b) => Number(a.ends_at) - Number(b.ends_at));
      const upcoming = giveaways.filter(g => upcomingGiveaway(g, now)).sort((a,b) => Number(a.starts_at) - Number(b.starts_at));
      const archive = giveaways.filter(g => !liveGiveaway(g, now) && !upcomingGiveaway(g, now)).sort((a,b) => Number(b.updated_at || b.ends_at) - Number(a.updated_at || a.ends_at));
      const maxEntries = Math.max(0, ...active.map(g => Number(g.entries_count) || 0));
      const current = FILTER === "live" ? active : FILTER === "upcoming" ? upcoming : FILTER === "calendar" ? [...active, ...upcoming] : archive;
      const grid = document.getElementById("giveawayGrid");
      grid.classList.toggle("archive-view", FILTER === "archive");
      document.getElementById("calendarExportBtn").disabled = currentCalendarEvents(giveaways, now).length === 0;
      document.getElementById("statLive").textContent = active.length;
      document.getElementById("statEntries").textContent = active.reduce((sum,g) => sum + (Number(g.entries_count) || 0), 0);
      document.getElementById("navGiveaways").textContent = active.length;
      document.getElementById("boardSubtitle").textContent = FILTER === "live"
        ? `${active.length} live event${active.length === 1 ? "" : "s"} · sorted by closing time`
        : FILTER === "upcoming"
          ? `${upcoming.length} scheduled event${upcoming.length === 1 ? "" : "s"} · opening soon`
          : FILTER === "calendar"
            ? `${active.length + upcoming.length} live or upcoming event${active.length + upcoming.length === 1 ? "" : "s"} · grouped by month`
          : `${archive.length} past event${archive.length === 1 ? "" : "s"} · winners and results`;
      renderFeatured(active, giveaways);
      grid.innerHTML = FILTER === "calendar"
        ? renderCalendarEvents(current)
        : current.length
        ? current.map((g,i) => renderGiveawayCard(g,i,maxEntries)).join("")
        : FILTER === "live"
          ? emptyState("No live giveaways just yet", "New events show up here as soon as they launch. Join the Discord so you don't miss the next one.")
          : FILTER === "upcoming"
            ? emptyState("Nothing scheduled yet", "Upcoming giveaways will appear here before they open.")
            : emptyState("The archive is waiting", "Completed giveaways and their winner announcements will be collected here.");
      updateCountdowns();
    }

    function currentCalendarEvents(giveaways = STATE.giveaways || [], now = Date.now() / 1000) {
      return giveaways
        .filter(giveaway => {
          const end = Number(giveaway.ends_at);
          return Number.isFinite(end) && end > now &&
            (liveGiveaway(giveaway, now) || upcomingGiveaway(giveaway, now));
        })
        .sort((left, right) => Number(left.starts_at || 0) - Number(right.starts_at || 0));
    }

    function renderCalendarEvents(events) {
      if (!events.length) return emptyState("No upcoming events", "Scheduled giveaways will appear here with their start times.", "i-clock");
      const groups = new Map();
      events.forEach(event => {
        const startsAt = Number(event.starts_at) || 0;
        const date = startsAt > 0 ? new Date(startsAt * 1000) : null;
        const month = date && Number.isFinite(date.getTime())
          ? date.toLocaleDateString(undefined, { month: "long", year: "numeric" })
          : "Date to be announced";
        if (!groups.has(month)) groups.set(month, []);
        groups.get(month).push({ event, date });
      });
      return `<div class="event-calendar">${[...groups.entries()].map(([month, items]) => `
        <section class="calendar-month" aria-label="${esc(month)}">
          <h3>${esc(month)}</h3>
          ${items.map(({ event, date }) => {
            const dateLabel = date
              ? date.toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" })
              : "Start time to be announced";
            const discordUrl = safeHttpUrl(event.discord_url);
            return `<article class="calendar-event-row">
              <div class="calendar-event-copy"><strong>${esc(event.prize || "Community giveaway")}</strong><span>${esc(gameName(event.game))} · ${esc(dateLabel)}</span></div>
              <div class="card-actions"><button class="text-action" type="button" data-copy-giveaway="${esc(event.message_id)}">Copy details</button>${discordUrl ? `<a class="discord-link" href="${esc(discordUrl)}" target="_blank" rel="noopener noreferrer">Discord</a>` : ""}</div>
            </article>`;
          }).join("")}
        </section>`).join("")}</div>`;
    }

    function escapeCalendarText(value) {
      return String(value || "")
        .replace(/\\/g, "\\\\")
        .replace(/\r?\n/g, "\\n")
        .replace(/,/g, "\\,")
        .replace(/;/g, "\\;");
    }

    function foldCalendarLine(line) {
      const encoder = new TextEncoder();
      let output = "";
      let chunk = "";
      let bytes = 0;
      for (const character of line) {
        const size = encoder.encode(character).length;
        if (bytes + size > 75) {
          output += `${chunk}\r\n `;
          chunk = character;
          bytes = size;
        } else {
          chunk += character;
          bytes += size;
        }
      }
      return output + chunk;
    }

    function calendarTimestamp(seconds) {
      return new Date(seconds * 1000).toISOString().replace(/[-:]/g, "").replace(/\.\d{3}Z$/, "Z");
    }

    function downloadGiveawayCalendar() {
      const now = Date.now() / 1000;
      const events = currentCalendarEvents(STATE.giveaways || [], now);
      if (!events.length) {
        toast("There are no upcoming events to download.");
        return;
      }
      const lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//KINGONS//Community Events//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH"
      ];
      events.forEach(event => {
        const start = Number(event.starts_at) > 0 ? Number(event.starts_at) : now;
        const end = Number(event.ends_at);
        const discordUrl = safeHttpUrl(event.discord_url);
        const description = `${gameName(event.game)} community giveaway${discordUrl ? ` · ${discordUrl}` : ""}`;
        lines.push(
          "BEGIN:VEVENT",
          `UID:${escapeCalendarText(event.message_id || `${event.game}-${event.ends_at}`)}@kingons`,
          `DTSTAMP:${calendarTimestamp(now)}`,
          `DTSTART:${calendarTimestamp(start)}`,
          `DTEND:${calendarTimestamp(end)}`,
          `SUMMARY:${escapeCalendarText(event.prize || "KINGONS community giveaway")}`,
          `DESCRIPTION:${escapeCalendarText(description)}`
        );
        if (discordUrl) lines.push(`URL:${discordUrl}`);
        lines.push("END:VEVENT");
      });
      lines.push("END:VCALENDAR");
      const blob = new Blob([lines.map(foldCalendarLine).join("\r\n") + "\r\n"], { type: "text/calendar;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "kingons-events.ics";
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }

    function renderActivity() {
      const audits = Array.isArray(STATE.audits) ? STATE.audits : [];
      const activity = audits
        .map(event => ({ type: "Community update", text: String(event.action || "A community event was updated"), time: event.created_at }))
        .sort((a,b) => Number(b.time || 0) - Number(a.time || 0));
      document.getElementById("navActivity").textContent = activity.length;
      document.getElementById("activityGrid").innerHTML = activity.length
        ? activity.map(event => `<article class="activity-card"><div class="activity-top"><span>${esc(event.type)}</span><time>${esc(relativeTime(event.time))}</time></div><div class="activity-text">${esc(event.text)}</div></article>`).join("")
        : emptyState("All quiet around here", "Recent community and bot activity will show up here.", "i-activity");
    }

    function renderTradeCard(trade) {
      const id = String(trade.message_id || "");
      const game = gameName(trade.game);
      const status = String(trade.status || "active").toLowerCase();
      const statusLabel = status === "active" ? "Open" : status === "completed" ? "Completed" : status === "withdrawn" ? "Withdrawn" : "Expired";
      const url = safeHttpUrl(trade.discord_url);
      const contactUrl = safeHttpUrl(trade.contact_url) || url;
      const isSaved = SAVED_TRADES.has(id);
      const profileUrl = /^\d+$/.test(String(trade.profile_id || "")) ? `/members/${trade.profile_id}` : "";
      const images = (Array.isArray(trade.images) ? trade.images : [])
        .map(safeHttpUrl)
        .filter(Boolean)
        .slice(0, 3);
      return `
        <article class="trade-card trade-game-${game.toLowerCase()}">
          <div class="card-top">
            <span class="game-badge">${esc(game)}</span>
            <span class="status-badge ${status === "active" ? "status-live" : "status-ended"}">${statusLabel}</span>
          </div>
          ${images.length ? `<div class="trade-images">${images.map((image, index) => `<img class="trade-image" src="${esc(image)}" alt="${esc(trade.offering || "Trade")} screenshot ${index + 1}" loading="lazy" decoding="async" referrerpolicy="no-referrer">`).join("")}</div>` : ""}
          <h3 class="trade-member">${profileUrl ? `<a href="${esc(profileUrl)}">${esc(trade.username || "Community member")}</a>` : esc(trade.username || "Community member")}</h3>
          <div class="trade-detail"><span>Offering</span><p>${esc(trade.offering || "Not specified")}</p></div>
          <div class="trade-detail"><span>Looking for</span><p>${esc(trade.wanting || "Not specified")}</p></div>
          ${trade.notes ? `<div class="trade-detail"><span>Notes</span><p>${esc(trade.notes)}</p></div>` : ""}
          <div class="trade-meta">${trade.source === "website" ? "Member listing" : "Discord listing"} · Updated ${esc(relativeTime(trade.updated_at || trade.last_bump || trade.created_at))}</div>
          <div class="trade-card-actions">
            <button class="text-action" type="button" data-favorite-trade="${esc(id)}" aria-pressed="${isSaved}">${isSaved ? "Saved" : "Save"}</button>
            <button class="text-action" type="button" data-copy-trade="${esc(id)}">Copy post</button>
            <button class="text-action" type="button" data-share-trade="${esc(trade.id || id)}">Share</button>
            ${contactUrl ? `<a class="discord-link" href="${esc(contactUrl)}" target="_blank" rel="noopener noreferrer">${url ? "Open in Discord" : "Contact in Discord"}<svg class="icon"><use href="#i-arrow"/></svg></a>` : ""}
          </div>
        </article>
      `;
    }

    function renderTrades() {
      const trades = Array.isArray(STATE.trades) ? STATE.trades : [];
      const query = normalizeSearchText(TRADE_QUERY);
      const variants = searchVariants(query);
      const filtered = trades.filter(trade => {
        const status = String(trade.status || "active").toLowerCase();
        const matchesStatus = TRADE_STATUS === "all" || status === TRADE_STATUS;
        const matchesGame = TRADE_GAME === "all" || String(trade.game || "").toUpperCase() === TRADE_GAME;
        const matchesCategory = TRADE_CATEGORY === "all" || tradeCategory(trade) === TRADE_CATEGORY;
        const matchesSaved = !FAVORITES_ONLY || SAVED_TRADES.has(String(trade.message_id || ""));
        return matchesStatus && matchesGame && matchesCategory && matchesSaved;
      });
      const visible = filtered.filter(trade => {
        const searchField = TRADE_DIRECTION === "offering"
          ? [trade.offering]
          : TRADE_DIRECTION === "wanting"
            ? [trade.wanting]
            : [trade.username, trade.game, trade.offering, trade.wanting];
        const haystack = normalizeSearchText(searchField.join(" "));
        const queryMatches = !query || variants.some(variant => haystack.includes(variant));
        return queryMatches;
      }).sort((a, b) => {
        if (TRADE_SORT === "newest") return Number(b.created_at || 0) - Number(a.created_at || 0);
        if (TRADE_SORT === "expiring") {
          const aExpiry = Number(a.expires_at) || Number.MAX_SAFE_INTEGER;
          const bExpiry = Number(b.expires_at) || Number.MAX_SAFE_INTEGER;
          return aExpiry - bExpiry;
        }
        return Number(b.last_bump || b.created_at) - Number(a.last_bump || a.created_at);
      });
      const activeCount = trades.filter(trade => String(trade.status).toLowerCase() === "active").length;
      document.getElementById("navTrades").textContent = activeCount;
      const grid = document.getElementById("tradeGrid");
      grid.innerHTML = visible.length
        ? visible.map(renderTradeCard).join("")
        : emptyState(
          FAVORITES_ONLY ? "No saved listings match" : "No trades found",
          FAVORITES_ONLY ? "Save a listing to keep it here in this browser." : "Try another game, category, or search term.",
          "i-trade"
        );
      const suggestions = document.getElementById("tradeSuggestions");
      const likelyMatches = !visible.length && query ? likelySearchMatches(query, filtered) : [];
      if (likelyMatches.length) {
        suggestions.innerHTML = `<strong>Did you mean?</strong>${likelyMatches.map(match => `<button type="button" data-search-suggestion="${esc(match)}">${esc(match)}</button>`).join("")}`;
        suggestions.hidden = false;
      } else if (!visible.length && (query || TRADE_CATEGORY !== "all" || TRADE_DIRECTION !== "all" || TRADE_GAME !== "all" || TRADE_STATUS !== "active" || FAVORITES_ONLY)) {
        suggestions.innerHTML = `<strong>${query ? "Try a shorter search or another spelling." : "Try broadening your filters."}</strong>${query ? `<button type="button" data-clear-search>Clear search</button>` : ""}<button type="button" data-trade-filter="clear">Show all listings</button>`;
        suggestions.hidden = false;
      } else {
        suggestions.textContent = "";
        suggestions.hidden = true;
      }
    }

    async function loadPublicProfile() {
      if (!MEMBER_PAGE_ID) return;
      const name = document.getElementById("memberDisplayName");
      const grid = document.getElementById("memberTradeGrid");
      try {
        const response = await fetch(`/api/members/${encodeURIComponent(MEMBER_PAGE_ID)}`, { cache: "no-store" });
        if (response.status === 404) throw new Error("This profile is private or unavailable.");
        if (!response.ok) throw new Error(`Member profile request failed (${response.status}).`);
        const result = await response.json();
        name.textContent = result.profile.display_name || result.profile.username || "KINGONS member";
        document.getElementById("memberUsername").textContent = `@${result.profile.username}`;
        document.getElementById("profileView").dataset.accent = result.profile.accent_color || "violet";
        const avatar = document.getElementById("memberAvatar");
        const avatarUrl = safeHttpUrl(result.profile.avatar_url);
        avatar.hidden = !avatarUrl;
        if (avatarUrl) {
          avatar.src = avatarUrl;
          avatar.alt = `${result.profile.display_name || result.profile.username} avatar`;
        }
        const trades = Array.isArray(result.trades) ? result.trades : [];
        grid.innerHTML = trades.length
          ? trades.map(renderTradeCard).join("")
          : emptyState("No active listings", "This member has no active website listings right now.", "i-trade");
        document.title = `${name.textContent} · KINGONS member profile`;
      } catch (error) {
        console.error("Public member profile could not be loaded.", error);
        name.textContent = "Profile unavailable";
        document.getElementById("memberUsername").textContent = error.message;
        grid.innerHTML = "";
      }
    }

    async function loadCommunitySuggestions() {
      const list = document.getElementById("suggestionList");
      try {
        const response = await fetch("/api/community/suggestions", { cache: "no-store" });
        if (!response.ok) throw new Error(`Idea board request failed (${response.status}).`);
        const result = await response.json();
        const suggestions = Array.isArray(result.suggestions) ? result.suggestions : [];
        document.getElementById("navIdeas").textContent = suggestions.length;
        list.innerHTML = suggestions.length
          ? suggestions.map(suggestion => `
            <article class="suggestion-card">
              <div class="suggestion-copy"><h2>${esc(suggestion.title)}</h2><p>${esc(suggestion.details)}</p><time>${esc(relativeTime(suggestion.created_at))}</time></div>
              <button class="suggestion-vote" type="button" data-vote-suggestion="${esc(suggestion.id)}" aria-pressed="${Boolean(suggestion.viewer_voted)}" ${suggestion.viewer_voted ? "disabled" : ""}>
                ${suggestion.viewer_voted ? "Voted" : "Vote"} <span>${esc(suggestion.vote_count)}</span>
              </button>
            </article>
          `).join("")
          : emptyState("No approved ideas yet", "Share a suggestion above. Once staff review it, the community can vote.", "i-spark");
      } catch (error) {
        console.error("Community ideas could not be loaded.", error);
        document.getElementById("navIdeas").textContent = "—";
        list.innerHTML = `<div class="error-state"><div><strong>Idea board unavailable</strong><p>${esc(error.message || "Try again shortly.")}</p><button class="button secondary" type="button" data-retry-ideas>Try again</button></div></div>`;
      }
    }

    function updateSiteNoticePreview() {
      const preview = document.getElementById("siteNoticePreview");
      const title = document.getElementById("siteNoticeTitleInput").value.trim();
      const body = document.getElementById("siteNoticeBodyInput").value.trim();
      preview.hidden = !title && !body;
      preview.dataset.severity = document.getElementById("siteNoticeSeverity").value;
      preview.replaceChildren();
      if (title) {
        const heading = document.createElement("strong");
        heading.textContent = title;
        preview.append(heading);
      }
      if (body) {
        const message = document.createElement("span");
        message.textContent = body;
        preview.append(message);
      }
    }

    async function loadSiteNotice() {
      try {
        const response = await fetch("/api/notice", { cache: "no-store" });
        if (!response.ok) throw new Error(`Notice request failed (${response.status}).`);
        const result = await response.json();
        const banner = document.getElementById("siteNotice");
        if (!result.notice) {
          banner.hidden = true;
          return;
        }
        document.getElementById("siteNoticeTitle").textContent = result.notice.title;
        document.getElementById("siteNoticeBody").textContent = result.notice.body;
        banner.dataset.severity = result.notice.severity;
        banner.hidden = false;
      } catch (error) {
        console.error("Site notice could not be loaded.", error);
      }
    }

    function updateCountdowns() {
      document.querySelectorAll("[data-countdown]").forEach(el => {
        const target = Number(el.dataset.countdown);
        const remaining = target - Date.now() / 1000;
        el.textContent = durationLabel(target);
        el.classList.toggle("countdown-urgent", el.dataset.countdownClosing === "true" && remaining > 0 && remaining <= 300);
      });
    }

    function celebrateNewGiveaways(previous, next) {
      if (!previous) return;
      const before = new Map(previous.map(g => [String(g.message_id), g]));
      const started = next.find(g => {
        const old = before.get(String(g.message_id));
        return liveGiveaway(g) && (!old || !liveGiveaway(old));
      });
      if (!started) return;
      toast(`Fresh Drop: ${started.prize || "A new prize"} just landed. Enter in Discord!`);
      const root = document.getElementById("featured");
      root.classList.remove("prize-unveil");
      void root.offsetWidth;
      root.classList.add("prize-unveil");
      setTimeout(() => root.classList.remove("prize-unveil"), 900);
      if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
      const layer = document.getElementById("confettiLayer");
      const colors = ["#b8a8ff", "#e8bc78", "#f4efff"];
      for (let i = 0; i < 18; i++) {
        const star = document.createElement("span");
        star.className = "starfall-piece";
        star.style.left = `${Math.random() * 100}%`;
        star.style.background = colors[i % colors.length];
        star.style.setProperty("--drift", `${Math.random() * 150 - 75}px`);
        star.style.animationDelay = `${Math.random() * .35}s`;
        layer.appendChild(star);
        setTimeout(() => star.remove(), 2400);
      }
    }

    function celebrateEndedGiveaways(previous, next) {
      if (!previous) return;
      const before = new Map(previous.map(g => [String(g.message_id), g]));
      const announced = next.find(g => {
        const old = before.get(String(g.message_id));
        return old && old.status === "open" && g.status !== "open" && Number(g.winner_count_announced) > 0;
      });
      if (!announced) return;
      toast(safeHttpUrl(announced.discord_url)
        ? "Winner announced! See the verified result in Discord."
        : "Winner announced! Congratulations to the winner.");
      if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
      const layer = document.getElementById("confettiLayer");
      const colors = ["#b8a8ff", "#e8bc78", "#f4efff", "#8c78e5"];
      for (let i = 0; i < 48; i++) {
        const piece = document.createElement("span");
        piece.className = "confetti-piece";
        piece.style.left = `${Math.random() * 100}%`;
        piece.style.background = colors[i % colors.length];
        piece.style.setProperty("--drift", `${Math.random() * 180 - 90}px`);
        piece.style.setProperty("--spin", `${Math.random() * 720 - 360}deg`);
        piece.style.animationDelay = `${Math.random() * .45}s`;
        layer.appendChild(piece);
        setTimeout(() => piece.remove(), 3000);
      }
    }

    function setView(view) {
      VIEW = view;
      document.querySelectorAll(".nav-btn").forEach(button => {
        const selected = button.dataset.view === view;
        button.classList.toggle("active", selected);
        if (selected) button.setAttribute("aria-current", "page");
        else button.removeAttribute("aria-current");
      });
      document.getElementById("giveawayView").classList.toggle("active", view === "giveaways");
      document.getElementById("activityView").classList.toggle("active", view === "activity");
      document.getElementById("tradeView").classList.toggle("active", view === "trades");
      document.getElementById("ideasView").classList.toggle("active", view === "ideas");
      document.getElementById("profileView").classList.toggle("active", view === "profile");
      document.getElementById("pageTitle").textContent =
        ({ giveaways: "Giveaways", trades: "Trades", activity: "Activity", ideas: "Community ideas", profile: "Member profile" })[view] || "Giveaways";
      const url = new URL(window.location.href);
      if (view === "trades" || view === "ideas") url.searchParams.set("view", view);
      else url.searchParams.delete("view");
      window.history.replaceState({}, "", url);
      if (view === "ideas") loadCommunitySuggestions();
    }

    async function refresh() {
      if (refreshing) return;
      refreshing = true;
      const button = document.getElementById("refreshBtn");
      button.style.transform = "rotate(180deg)";
      try {
        const response = await fetch("/api/overview", { cache: "no-store" });
        if (!response.ok) throw new Error(`Dashboard request failed (${response.status})`);
        const data = await response.json();
        if (!data || !Array.isArray(data.giveaways)) throw new Error("Dashboard returned invalid giveaway data");
        const nextGiveaways = data.giveaways.map(g => ({
          ...g,
          winner_count_announced: Math.max(0, Number(g.winner_count_announced) || 0)
        }));
        const previousById = new Map((previousGiveaways || []).map(g => [String(g.message_id), g]));
        ENTRY_INCREASES = new Set(nextGiveaways
          .filter(g => previousById.has(String(g.message_id)) &&
            (Number(g.entries_count) || 0) > (Number(previousById.get(String(g.message_id)).entries_count) || 0))
          .map(g => String(g.message_id)));
        celebrateNewGiveaways(previousGiveaways, nextGiveaways);
        celebrateEndedGiveaways(previousGiveaways, nextGiveaways);
        previousGiveaways = nextGiveaways;
        STATE = { ...STATE, ...data, giveaways: nextGiveaways };
        configureCommunityLinks(STATE.community || {});
        renderGiveaways();
        renderTrades();
        renderActivity();
        loaded = true;
        const fresh = Boolean(STATE.sync && STATE.sync.fresh);
        const lastSync = Number(STATE.sync && STATE.sync.last_sync);
        const hasValidSyncTimestamp = Number.isSafeInteger(lastSync) && lastSync >= 1000000000;
        document.getElementById("syncDot").className = fresh ? "status-dot is-live" : "status-dot offline";
        document.getElementById("syncTitle").textContent = fresh ? "Live connection" : "Sync delayed";
        document.getElementById("syncMeta").textContent = hasValidSyncTimestamp
          ? `Last successful bot sync ${relativeTime(lastSync)}`
          : "No recent bot sync recorded";
        hidePageLoader();
      } catch (error) {
        hidePageLoader();
        document.getElementById("syncDot").className = "status-dot offline";
        document.getElementById("syncTitle").textContent = "Connection lost";
        document.getElementById("syncMeta").textContent = "Retrying automatically";
        if (!loaded) {
          document.getElementById("featured").innerHTML = `<div class="featured-copy"><span class="featured-label">Dashboard unavailable</span><h2>Couldn't reach the giveaway board.</h2><p class="featured-desc">Check your connection and try again in a moment.</p><div class="featured-actions"><button class="button secondary" type="button" data-retry>Try again</button></div></div>`;
          document.getElementById("giveawayGrid").innerHTML = `<div class="error-state"><div><strong>Unable to load giveaways</strong><p>${esc(error.message || "Please try again shortly.")}</p></div></div>`;
        } else {
          toast("Couldn't refresh right now. Showing the latest data.");
        }
      } finally {
        refreshing = false;
        setTimeout(() => { button.style.transform = ""; }, 220);
      }
    }

    document.querySelectorAll(".nav-btn").forEach(button => button.addEventListener("click", () => setView(button.dataset.view)));
    document.getElementById("themeToggle").addEventListener("click", () => {
      THEME = THEME === "light" ? "dark" : "light";
      applyTheme();
      try {
        localStorage.setItem(THEME_KEY, THEME);
      } catch (error) {
        console.error("Theme preference could not be saved.", error);
        toast("Theme changed, but this browser could not save the preference.");
      }
    });
    document.getElementById("suggestionForm").addEventListener("submit", async event => {
      event.preventDefault();
      const button = event.currentTarget.querySelector('button[type="submit"]');
      button.disabled = true;
      try {
        await accountApi("/api/community/suggestions", {
          method: "POST",
          body: JSON.stringify({
            title: document.getElementById("suggestionTitle").value,
            details: document.getElementById("suggestionDetails").value
          })
        });
        event.currentTarget.reset();
        toast("Idea sent for staff review.");
      } catch (error) {
        console.error("Community idea could not be submitted.", error);
        toast(error.message);
      } finally {
        button.disabled = false;
      }
    });
    document.addEventListener("click", async event => {
      const retryButton = event.target.closest("[data-retry-ideas]");
      const voteButton = event.target.closest("[data-vote-suggestion]");
      const reviewButton = event.target.closest("[data-review-suggestion]");
      if (retryButton) {
        await loadCommunitySuggestions();
        return;
      }
      if (!voteButton && !reviewButton) return;
      const button = voteButton || reviewButton;
      button.disabled = true;
      try {
        if (voteButton) {
          await accountApi(`/api/community/suggestions/${encodeURIComponent(voteButton.dataset.voteSuggestion)}/vote`, {
            method: "POST",
            body: JSON.stringify({})
          });
          await loadCommunitySuggestions();
        } else {
          await accountApi(`/api/staff/suggestions/${encodeURIComponent(reviewButton.dataset.reviewSuggestion)}`, {
            method: "PATCH",
            body: JSON.stringify({ status: reviewButton.dataset.reviewStatus })
          });
          await Promise.all([loadStaffDashboard(), loadCommunitySuggestions()]);
          toast("Idea review saved.");
        }
      } catch (error) {
        console.error("Community idea action failed.", error);
        toast(error.message);
        button.disabled = false;
      }
    });
    document.querySelectorAll(".segment").forEach(button => button.addEventListener("click", () => {
      FILTER = button.dataset.filter;
      document.querySelectorAll(".segment").forEach(segment => {
        const selected = segment === button;
        segment.classList.toggle("active", selected);
        segment.setAttribute("aria-pressed", String(selected));
      });
      if (loaded) renderGiveaways();
    }));
    document.getElementById("calendarExportBtn").addEventListener("click", downloadGiveawayCalendar);
    document.getElementById("refreshBtn").addEventListener("click", refresh);
    document.getElementById("tradeSearch").value = TRADE_QUERY;
    document.getElementById("tradeGameFilter").value = TRADE_GAME;
    document.getElementById("tradeStatusFilter").value = TRADE_STATUS;
    document.getElementById("tradeCategoryFilter").value = TRADE_CATEGORY;
    document.getElementById("tradeDirectionFilter").value = TRADE_DIRECTION;
    document.getElementById("tradeSortFilter").value = TRADE_SORT;
    document.querySelectorAll(".quick-filter[data-trade-filter]").forEach(button => {
      const selected = button.dataset.tradeFilter === "game"
        ? TRADE_GAME === button.dataset.tradeValue
        : button.dataset.tradeFilter === "direction" && TRADE_DIRECTION === button.dataset.tradeValue;
      button.setAttribute("aria-pressed", String(selected));
    });
    document.getElementById("favoriteTradesBtn").classList.toggle("active", FAVORITES_ONLY);
    document.getElementById("favoriteTradesBtn").setAttribute("aria-pressed", String(FAVORITES_ONLY));
    document.getElementById("tradeSearch").addEventListener("input", event => {
      TRADE_QUERY = event.currentTarget.value;
      updateTradeUrl();
      renderTrades();
    });
    document.getElementById("tradeGameFilter").addEventListener("change", event => {
      TRADE_GAME = event.currentTarget.value;
      updateTradeUrl();
      renderTrades();
    });
    document.getElementById("tradeStatusFilter").addEventListener("change", event => {
      TRADE_STATUS = event.currentTarget.value;
      updateTradeUrl();
      renderTrades();
    });
    document.getElementById("tradeCategoryFilter").addEventListener("change", event => {
      TRADE_CATEGORY = event.currentTarget.value;
      updateTradeUrl();
      renderTrades();
    });
    document.getElementById("tradeDirectionFilter").addEventListener("change", event => {
      TRADE_DIRECTION = event.currentTarget.value;
      updateTradeUrl();
      renderTrades();
    });
    document.getElementById("tradeSortFilter").addEventListener("change", event => {
      TRADE_SORT = event.currentTarget.value;
      updateTradeUrl();
      renderTrades();
    });
    document.addEventListener("click", event => {
      const preset = event.target.closest("[data-trade-filter]");
      if (preset) {
        const filter = preset.dataset.tradeFilter;
        const value = preset.dataset.tradeValue;
        if (filter === "clear") {
          TRADE_QUERY = "";
          TRADE_GAME = "all";
          TRADE_STATUS = "active";
          TRADE_CATEGORY = "all";
          TRADE_DIRECTION = "all";
          TRADE_SORT = "updated";
          FAVORITES_ONLY = false;
          document.getElementById("tradeSearch").value = "";
          document.getElementById("tradeGameFilter").value = TRADE_GAME;
          document.getElementById("tradeStatusFilter").value = TRADE_STATUS;
          document.getElementById("tradeCategoryFilter").value = TRADE_CATEGORY;
          document.getElementById("tradeDirectionFilter").value = TRADE_DIRECTION;
          document.getElementById("tradeSortFilter").value = TRADE_SORT;
          document.getElementById("favoriteTradesBtn").classList.remove("active");
          document.getElementById("favoriteTradesBtn").setAttribute("aria-pressed", "false");
        } else if (filter === "game") {
          TRADE_GAME = TRADE_GAME === value ? "all" : value;
          document.getElementById("tradeGameFilter").value = TRADE_GAME;
        } else if (filter === "direction") {
          TRADE_DIRECTION = TRADE_DIRECTION === value ? "all" : value;
          document.getElementById("tradeDirectionFilter").value = TRADE_DIRECTION;
        }
        document.querySelectorAll(".quick-filter[data-trade-filter]").forEach(button => {
          const selected = button.dataset.tradeFilter === "game"
            ? TRADE_GAME === button.dataset.tradeValue
            : button.dataset.tradeFilter === "direction" && TRADE_DIRECTION === button.dataset.tradeValue;
          button.setAttribute("aria-pressed", String(selected));
        });
        updateTradeUrl();
        renderTrades();
        return;
      }
      const suggestion = event.target.closest("[data-search-suggestion]");
      if (suggestion) {
        TRADE_QUERY = suggestion.dataset.searchSuggestion;
        document.getElementById("tradeSearch").value = TRADE_QUERY;
        updateTradeUrl();
        renderTrades();
        return;
      }
      if (event.target.closest("[data-clear-search]")) {
        TRADE_QUERY = "";
        document.getElementById("tradeSearch").value = "";
        updateTradeUrl();
        renderTrades();
      }
    });
    document.getElementById("favoriteTradesBtn").addEventListener("click", event => {
      FAVORITES_ONLY = !FAVORITES_ONLY;
      event.currentTarget.classList.toggle("active", FAVORITES_ONLY);
      event.currentTarget.setAttribute("aria-pressed", String(FAVORITES_ONLY));
      updateTradeUrl();
      renderTrades();
    });
    document.getElementById("shareTradeFiltersBtn").addEventListener("click", async () => {
      setView("trades");
      await copyText(updateTradeUrl().href, "Trade filters link copied");
    });
    document.getElementById("copyTradeTemplateBtn").addEventListener("click", () => {
      copyText("Game: \nOffering: \nLooking for: \nPlease reply in the trade channel before sending a DM.", "Trade post template copied");
    });
    document.addEventListener("click", event => {
      const favoriteButton = event.target.closest("[data-favorite-trade]");
      if (favoriteButton) {
        const id = String(favoriteButton.dataset.favoriteTrade);
        const wasSaved = SAVED_TRADES.has(id);
        if (wasSaved) SAVED_TRADES.delete(id);
        else SAVED_TRADES.add(id);
        if (!saveSavedTrades()) {
          if (wasSaved) SAVED_TRADES.add(id);
          else SAVED_TRADES.delete(id);
          toast("Your browser couldn't save this listing.");
          return;
        }
        renderTrades();
        return;
      }
      const copyTradeButton = event.target.closest("[data-copy-trade]");
      if (copyTradeButton) {
        const trade = STATE.trades.find(item => String(item.message_id) === String(copyTradeButton.dataset.copyTrade));
        if (trade) copyText(
          `${gameName(trade.game)} trade\nOffering: ${trade.offering || "Not specified"}\nLooking for: ${trade.wanting || "Not specified"}\nPosted by: ${trade.username || "Community member"}\n${safeHttpUrl(trade.discord_url)}`,
          "Trade post copied"
        );
        return;
      }
      const shareTradeButton = event.target.closest("[data-share-trade]");
      if (shareTradeButton) {
        const trade = STATE.trades.find(item => String(item.id || item.message_id) === String(shareTradeButton.dataset.shareTrade));
        if (trade) copyText(
          new URL(`/trades/${encodeURIComponent(trade.id || trade.message_id)}`, window.location.origin).href,
          "Trade link copied"
        );
        return;
      }
      const copyGiveawayButton = event.target.closest("[data-copy-giveaway]");
      if (copyGiveawayButton) {
        const giveaway = STATE.giveaways.find(item => String(item.message_id) === String(copyGiveawayButton.dataset.copyGiveaway));
        if (giveaway) copyText(
          `${gameName(giveaway.game)} giveaway: ${giveaway.prize || "Mystery prize"}\n${Number(giveaway.winners_count || 1)} winner(s)\n${safeHttpUrl(giveaway.discord_url)}`,
          "Giveaway details copied"
        );
      }
    });
    document.getElementById("exportBtn").addEventListener("click", () => {
      const url = URL.createObjectURL(new Blob([JSON.stringify(STATE, null, 2)], { type:"application/json" }));
      const link = document.createElement("a");
      link.href = url;
      link.download = "kingons-community.json";
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast("Community data exported");
    });
    document.addEventListener("click", event => {
      if (event.target.closest("[data-retry]")) refresh();
    });
    document.getElementById("accountBtn").addEventListener("click", async () => {
      document.getElementById("accountDialog").showModal();
      await Promise.all([loadAccountListings(), loadAccountReports(), loadNotificationSettings()]);
    });
    document.getElementById("staffDashboardBtn").addEventListener("click", async () => {
      document.getElementById("staffDialog").showModal();
      await loadStaffDashboard();
    });
    document.addEventListener("keydown", event => {
      if (event.key !== "F8" || event.repeat || !ACCOUNT?.staff) return;
      event.preventDefault();
      const dialog = document.getElementById("staffDialog");
      if (dialog.open) dialog.close();
      else document.getElementById("staffDashboardBtn").click();
    });
    function syncBotActivityFields() {
      const type = document.getElementById("botActivityType").value;
      const clear = type === "none";
      document.getElementById("botActivityText").required = !clear;
      const streamField = document.getElementById("botActivityStreamUrlField");
      streamField.hidden = type !== "streaming";
      document.getElementById("botActivityStreamUrl").required = type === "streaming";
    }
    document.getElementById("botActivityType").addEventListener("change", syncBotActivityFields);
    document.getElementById("botActivityForm").addEventListener("submit", async event => {
      event.preventDefault();
      const status = document.getElementById("botActivityStatus");
      try {
        await accountApi("/api/staff/bot-activity", {
          method: "PATCH",
          body: JSON.stringify({
            type: document.getElementById("botActivityType").value,
            text: document.getElementById("botActivityText").value,
            url: document.getElementById("botActivityStreamUrl").value
          })
        });
        status.textContent = "Bot activity updated and saved.";
        toast("Bot activity updated.");
      } catch (error) {
        console.error("Bot activity could not be updated.", error);
        status.textContent = error.message;
        toast(error.message);
      }
    });
    document.getElementById("staffReportStatusFilter").addEventListener("change", renderStaffDashboard);
    document.getElementById("staffReportDateFilter").addEventListener("change", renderStaffDashboard);
    ["siteNoticeTitleInput", "siteNoticeBodyInput", "siteNoticeSeverity"].forEach(id => {
      document.getElementById(id).addEventListener("input", updateSiteNoticePreview);
      document.getElementById(id).addEventListener("change", updateSiteNoticePreview);
    });
    document.getElementById("siteNoticeForm").addEventListener("submit", async event => {
      event.preventDefault();
      try {
        await accountApi("/api/staff/notice", {
          method: "PATCH",
          body: JSON.stringify({
            title: document.getElementById("siteNoticeTitleInput").value,
            body: document.getElementById("siteNoticeBodyInput").value,
            severity: document.getElementById("siteNoticeSeverity").value,
            active: document.getElementById("siteNoticeActive").checked
          })
        });
        await loadSiteNotice();
        toast("Public notice updated.");
      } catch (error) {
        console.error("Site notice could not be saved.", error);
        toast(error.message);
      }
    });
    document.addEventListener("click", async event => {
      const reportButton = event.target.closest("[data-save-report]");
      const listingButton = event.target.closest("[data-moderate-trade]");
      try {
        if (reportButton) {
          const id = reportButton.dataset.saveReport;
          const status = document.querySelector(`[data-report-status="${CSS.escape(id)}"]`).value;
          await accountApi(`/api/staff/reports/${encodeURIComponent(id)}`, {
            method: "PATCH",
            body: JSON.stringify({ status })
          });
          toast("Report status updated.");
          await Promise.all([loadStaffDashboard(), loadAccountReports()]);
        } else if (listingButton) {
          const id = listingButton.dataset.moderateTrade;
          const status = document.querySelector(`[data-trade-status="${CSS.escape(id)}"]`).value;
          await accountApi(`/api/staff/trades/${encodeURIComponent(id)}`, {
            method: "PATCH",
            body: JSON.stringify({ status })
          });
          toast("Listing moderation status updated.");
          await Promise.all([loadStaffDashboard(), refresh()]);
        }
      } catch (error) {
        console.error("Staff moderation action failed.", error);
        toast(error.message);
      }
    });
    document.getElementById("createListingBtn").addEventListener("click", () => {
      setView("trades");
      openListingForm();
    });
    ["listingGame", "listingOffering", "listingWanting", "listingNotes", "listingImages"].forEach(id => {
      document.getElementById(id).addEventListener("input", updateListingPreview);
      document.getElementById(id).addEventListener("change", updateListingPreview);
    });
    document.getElementById("listingForm").addEventListener("submit", async event => {
      event.preventDefault();
      const button = document.getElementById("listingSubmitBtn");
      const files = Array.from(document.getElementById("listingImages").files || []);
      if (files.length > 3) {
        toast("Choose no more than three screenshots.");
        return;
      }
      if (files.some(file => file.size > 2_000_000 || !["image/png", "image/jpeg", "image/webp"].includes(file.type))) {
        toast("Screenshots must be PNG, JPEG, or WebP and no larger than 2 MB each.");
        return;
      }
      button.disabled = true;
      try {
        const payload = {
          game: document.getElementById("listingGame").value,
          category: document.getElementById("listingCategory").value,
          offering: document.getElementById("listingOffering").value,
          wanting: document.getElementById("listingWanting").value,
          notes: document.getElementById("listingNotes").value,
          expires_in_hours: Number(document.getElementById("listingExpiry").value),
          images: await Promise.all(files.map(readImageFile))
        };
        if (EDITING_LISTING_ID) {
          await accountApi(`/api/trades/${encodeURIComponent(EDITING_LISTING_ID)}`, {
            method: "PATCH",
            body: JSON.stringify(payload)
          });
        } else {
          await accountApi("/api/trades", { method: "POST", body: JSON.stringify(payload) });
        }
        document.getElementById("listingDialog").close();
        EDITING_LISTING_ID = "";
        toast("Your listing has been saved.");
        await Promise.all([refresh(), loadAccountListings()]);
      } catch (error) {
        console.error("Trade listing could not be saved.", error);
        toast(error.message);
      } finally {
        button.disabled = false;
      }
    });
    document.addEventListener("click", async event => {
      const editButton = event.target.closest("[data-edit-listing]");
      if (editButton) {
        const trade = ACCOUNT_LISTINGS.find(item => String(item.id) === editButton.dataset.editListing);
        if (trade) openListingForm(trade);
        return;
      }
      const renewButton = event.target.closest("[data-renew-listing]");
      const closeButton = event.target.closest("[data-withdraw-listing]");
      try {
        if (renewButton) {
          await accountApi(`/api/trades/${encodeURIComponent(renewButton.dataset.renewListing)}/renew`, {
            method: "POST",
            body: JSON.stringify({ expires_in_hours: 24 })
          });
          toast("Listing renewed for 24 hours.");
          await Promise.all([loadAccountListings(), refresh()]);
        } else if (closeButton && window.confirm("Close this listing?")) {
          await accountApi(`/api/trades/${encodeURIComponent(closeButton.dataset.withdrawListing)}`, { method: "DELETE" });
          toast("Listing closed.");
          await Promise.all([loadAccountListings(), refresh()]);
        }
      } catch (error) {
        console.error("Listing action failed.", error);
        toast(error.message);
      }
    });
    document.getElementById("profileSettingsForm").addEventListener("submit", async event => {
      event.preventDefault();
      try {
        const result = await accountApi("/api/me/profile", {
          method: "PATCH",
          body: JSON.stringify({
            public_profile: document.getElementById("publicProfileToggle").checked,
            accent_color: document.getElementById("profileAccentSelect").value
          })
        });
        ACCOUNT.public_profile = result.public_profile;
        ACCOUNT.accent_color = result.accent_color;
        const profileLink = document.getElementById("publicProfileLink");
        profileLink.hidden = !result.public_profile;
        toast("Profile settings saved.");
      } catch (error) {
        console.error("Profile settings could not be saved.", error);
        toast(error.message);
      }
    });
    document.getElementById("notificationSettingsForm").addEventListener("submit", async event => {
      event.preventDefault();
      try {
        await accountApi("/api/me/notifications", {
          method: "PATCH",
          body: JSON.stringify(collectNotificationPreferences(Boolean(MEMBER_NOTIFICATIONS?.push_enabled)))
        });
        toast("Notification preferences saved.");
        await loadNotificationSettings();
      } catch (error) {
        console.error("Notification preferences could not be saved.", error);
        toast(error.message);
      }
    });
    document.getElementById("pushEnableBtn").addEventListener("click", async () => {
      try {
        if (!PUSH_CONFIGURED || !("Notification" in window) || !("serviceWorker" in navigator) || !("PushManager" in window)) {
          throw new Error("Browser notifications are not configured or supported here.");
        }
        const permission = await Notification.requestPermission();
        if (permission !== "granted") throw new Error("Allow notifications in your browser to continue.");
        const registration = await navigator.serviceWorker.ready;
        const existing = await registration.pushManager.getSubscription();
        const subscription = existing || await registration.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: decodeApplicationKey(PUSH_PUBLIC_KEY)
        });
        await accountApi("/api/push/subscribe", {
          method: "POST",
          body: JSON.stringify(subscription.toJSON())
        });
        await accountApi("/api/me/notifications", {
          method: "PATCH",
          body: JSON.stringify(collectNotificationPreferences(true))
        });
        toast("Browser alerts are enabled.");
        await loadNotificationSettings();
      } catch (error) {
        console.error("Browser notifications could not be enabled.", error);
        toast(error.message);
      }
    });
    document.getElementById("pushDisableBtn").addEventListener("click", async () => {
      try {
        if ("serviceWorker" in navigator) {
          const registration = await navigator.serviceWorker.getRegistration();
          const subscription = registration ? await registration.pushManager.getSubscription() : null;
          if (subscription) {
            await accountApi("/api/push/subscribe", {
              method: "DELETE",
              body: JSON.stringify({ endpoint: subscription.endpoint })
            });
            await subscription.unsubscribe();
          }
        }
        toast("Browser alerts are disabled on this browser.");
        await loadNotificationSettings();
      } catch (error) {
        console.error("Browser alerts could not be disabled.", error);
        toast(error.message);
      }
    });
    document.getElementById("pushTestBtn").addEventListener("click", async () => {
      try {
        await accountApi("/api/push/test", { method: "POST" });
        toast("Test alert sent.");
      } catch (error) {
        console.error("Test alert failed.", error);
        toast(error.message);
      }
    });
    document.getElementById("accountExportBtn").addEventListener("click", async () => {
      try {
        const response = await fetch("/api/me/export", { cache: "no-store" });
        if (!response.ok) {
          const error = await response.json().catch(() => ({}));
          throw new Error(error.detail || `Account export failed (${response.status}).`);
        }
        const file = URL.createObjectURL(await response.blob());
        const link = document.createElement("a");
        link.href = file;
        link.download = "kingons-account-export.json";
        link.click();
        setTimeout(() => URL.revokeObjectURL(file), 1000);
        toast("Your account export is ready.");
      } catch (error) {
        console.error("Account export failed.", error);
        toast(error.message);
      }
    });
    document.getElementById("accountLogoutBtn").addEventListener("click", async () => {
      try {
        await accountApi("/auth/logout", { method: "POST" });
        window.location.assign("/");
      } catch (error) {
        console.error("Sign-out failed.", error);
        toast(error.message);
      }
    });
    document.getElementById("accountDeleteBtn").addEventListener("click", async () => {
      if (!window.confirm("Delete your KINGONS website account, profile, preferences, website-created listings, and submitted reports? Discord posts and server records remain on Discord.")) return;
      try {
        await accountApi("/api/me", { method: "DELETE" });
        window.location.assign("/");
      } catch (error) {
        console.error("Account deletion failed.", error);
        toast(error.message);
      }
    });

    applyTheme();
    setView(VIEW);
    startLoaderTips();
    setTimeout(hidePageLoader, 4500);
    loadAccount();
    loadPublicProfile();
    loadSiteNotice();
    setInterval(updateCountdowns, 1000);
    refresh();
    setInterval(refresh, 30000);
    if ("serviceWorker" in navigator && window.isSecureContext) {
      navigator.serviceWorker.register("/service-worker.js").catch(error => {
        console.warn("Offline shell could not be registered.", error);
      });
    }
    try {
      const stream = new EventSource("/api/stream");
      stream.onmessage = event => {
        refresh();
        try {
          const update = JSON.parse(event.data);
          if (update.kind === "notice") loadSiteNotice();
          if (update.kind === "report" && ACCOUNT) loadAccountReports();
          if (update.kind === "idea") {
            if (VIEW === "ideas") loadCommunitySuggestions();
            if (ACCOUNT?.staff && document.getElementById("staffDialog").open) loadStaffDashboard();
          }
        } catch (error) {
          console.warn("Live update message was invalid.", error);
        }
      };
    } catch (error) {
      console.warn("Live event stream unavailable; periodic refresh remains active.", error);
    }
