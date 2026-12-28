    const PAGE_PARAMS = new URLSearchParams(window.location.search);
    const SAVED_TRADES_KEY = "kingons:saved-trades";
    let STATE = { giveaways: [], trades: [], audits: [], sync: {}, community: {} };
    let FILTER = "live";
    let VIEW = PAGE_PARAMS.get("view") === "trades" ? "trades" : "giveaways";
    let TRADE_QUERY = PAGE_PARAMS.get("q") || "";
    let TRADE_GAME = ["SAB", "MM2"].includes(PAGE_PARAMS.get("game")) ? PAGE_PARAMS.get("game") : "all";
    let TRADE_STATUS = ["completed", "all"].includes(PAGE_PARAMS.get("status")) ? PAGE_PARAMS.get("status") : "active";
    let FAVORITES_ONLY = PAGE_PARAMS.get("saved") === "1";
    let SAVED_TRADES = loadSavedTrades();
    let loaded = false;
    let refreshing = false;
    let previousGiveaways = null;
    let ENTRY_INCREASES = new Set();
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
        const url = new URL(String(value || ""));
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

    function saveSavedTrades() {
      try {
        localStorage.setItem(SAVED_TRADES_KEY, JSON.stringify([...SAVED_TRADES]));
        return true;
      } catch (error) {
        console.error("Saved trades could not be stored in this browser.", error);
        return false;
      }
    }

    function updateTradeUrl() {
      const url = new URL(window.location.href);
      url.searchParams.set("view", "trades");
      for (const [key, value, defaultValue] of [
        ["q", TRADE_QUERY.trim(), ""],
        ["game", TRADE_GAME, "all"],
        ["status", TRADE_STATUS, "active"],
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
      join.hidden = !invite;
      if (invite) join.href = invite;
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
      const current = FILTER === "live" ? active : FILTER === "upcoming" ? upcoming : archive;
      const grid = document.getElementById("giveawayGrid");
      grid.classList.toggle("archive-view", FILTER === "archive");
      document.getElementById("statLive").textContent = active.length;
      document.getElementById("statEntries").textContent = active.reduce((sum,g) => sum + (Number(g.entries_count) || 0), 0);
      document.getElementById("navGiveaways").textContent = active.length;
      document.getElementById("boardSubtitle").textContent = FILTER === "live"
        ? `${active.length} live event${active.length === 1 ? "" : "s"} · sorted by closing time`
        : FILTER === "upcoming"
          ? `${upcoming.length} scheduled event${upcoming.length === 1 ? "" : "s"} · opening soon`
          : `${archive.length} past event${archive.length === 1 ? "" : "s"} · winners and results`;
      renderFeatured(active, giveaways);
      grid.innerHTML = current.length
        ? current.map((g,i) => renderGiveawayCard(g,i,maxEntries)).join("")
        : FILTER === "live"
          ? emptyState("No live giveaways just yet", "New events show up here as soon as they launch. Join the Discord so you don't miss the next one.")
          : FILTER === "upcoming"
            ? emptyState("Nothing scheduled yet", "Upcoming giveaways will appear here before they open.")
            : emptyState("The archive is waiting", "Completed giveaways and their winner announcements will be collected here.");
      updateCountdowns();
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
      const statusLabel = status === "active" ? "Open" : status === "completed" ? "Completed" : "Expired";
      const url = safeHttpUrl(trade.discord_url);
      const isSaved = SAVED_TRADES.has(id);
      return `
        <article class="trade-card trade-game-${game.toLowerCase()}">
          <div class="card-top">
            <span class="game-badge">${esc(game)}</span>
            <span class="status-badge ${status === "active" ? "status-live" : "status-ended"}">${statusLabel}</span>
          </div>
          <h3 class="trade-member">${esc(trade.username || "Community member")}</h3>
          <div class="trade-detail"><span>Offering</span><p>${esc(trade.offering || "Not specified")}</p></div>
          <div class="trade-detail"><span>Looking for</span><p>${esc(trade.wanting || "Not specified")}</p></div>
          <div class="trade-meta">Updated ${esc(relativeTime(trade.last_bump || trade.created_at))}</div>
          <div class="trade-card-actions">
            <button class="text-action" type="button" data-favorite-trade="${esc(id)}" aria-pressed="${isSaved}">${isSaved ? "Saved" : "Save"}</button>
            <button class="text-action" type="button" data-copy-trade="${esc(id)}">Copy post</button>
            ${url ? `<a class="discord-link" href="${esc(url)}" target="_blank" rel="noopener noreferrer">Open in Discord<svg class="icon"><use href="#i-arrow"/></svg></a>` : ""}
          </div>
        </article>
      `;
    }

    function renderTrades() {
      const trades = Array.isArray(STATE.trades) ? STATE.trades : [];
      const query = TRADE_QUERY.trim().toLowerCase();
      const visible = trades.filter(trade => {
        const status = String(trade.status || "active").toLowerCase();
        const matchesStatus = TRADE_STATUS === "all" || status === TRADE_STATUS;
        const matchesGame = TRADE_GAME === "all" || String(trade.game || "").toUpperCase() === TRADE_GAME;
        const matchesSaved = !FAVORITES_ONLY || SAVED_TRADES.has(String(trade.message_id || ""));
        const haystack = [trade.username, trade.game, trade.offering, trade.wanting].join(" ").toLowerCase();
        return matchesStatus && matchesGame && matchesSaved && haystack.includes(query);
      }).sort((a, b) => Number(b.last_bump || b.created_at) - Number(a.last_bump || a.created_at));
      const activeCount = trades.filter(trade => String(trade.status).toLowerCase() === "active").length;
      document.getElementById("navTrades").textContent = activeCount;
      document.getElementById("tradeGrid").innerHTML = visible.length
        ? visible.map(renderTradeCard).join("")
        : emptyState(
          FAVORITES_ONLY ? "No saved listings match" : "No trades found",
          FAVORITES_ONLY ? "Save a listing to keep it here in this browser." : "Try another search or check back when new listings are posted.",
          "i-trade"
        );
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
      document.getElementById("pageTitle").textContent = view === "giveaways" ? "Giveaways" : view === "trades" ? "Trades" : "Activity";
      const url = new URL(window.location.href);
      if (view === "trades") url.searchParams.set("view", "trades");
      else url.searchParams.delete("view");
      window.history.replaceState({}, "", url);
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
        document.getElementById("syncDot").className = fresh ? "status-dot is-live" : "status-dot offline";
        document.getElementById("syncTitle").textContent = fresh ? "Live connection" : "Sync delayed";
        document.getElementById("syncMeta").textContent = STATE.sync && STATE.sync.last_sync
          ? `Last updated ${relativeTime(STATE.sync.last_sync)}`
          : "Waiting for bot updates";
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
    document.querySelectorAll(".segment").forEach(button => button.addEventListener("click", () => {
      FILTER = button.dataset.filter;
      document.querySelectorAll(".segment").forEach(segment => {
        const selected = segment === button;
        segment.classList.toggle("active", selected);
        segment.setAttribute("aria-pressed", String(selected));
      });
      if (loaded) renderGiveaways();
    }));
    document.getElementById("refreshBtn").addEventListener("click", refresh);
    document.getElementById("tradeSearch").value = TRADE_QUERY;
    document.getElementById("tradeGameFilter").value = TRADE_GAME;
    document.getElementById("tradeStatusFilter").value = TRADE_STATUS;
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

    setView(VIEW);
    startLoaderTips();
    setTimeout(hidePageLoader, 4500);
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
      stream.onmessage = refresh;
    } catch (error) {
      console.warn("Live event stream unavailable; periodic refresh remains active.", error);
    }
