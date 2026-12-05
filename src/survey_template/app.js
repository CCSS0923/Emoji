(() => {
  const CFG = window.SURVEY_CONFIG || {};
  const LIMITS = CFG.limits || { minTotal: 1, maxTotal: 0, maxStatic: 0, maxAnimated: 0 };
  const STORAGE_KEY = "er_emoji_survey_selected_v1";
  const VOTER_TOKEN_KEY = "er_emoji_survey_voter_token_v1";
  const BATCH_SIZE = 120;

  const GRADE_RANK = { Custom: 4, Legendary: 3, Rare: 2, Common: 1, Unknown: 0 };
  const MACRO_META = {
    custom: { label: "커스텀 업로드 (Custom)", order: 0 },
    character: { label: "캐릭터별", order: 1 },
    collab: { label: "콜라보 · ER콘 · 스페셜 팩", order: 2 },
    erpass: { label: "ER 패스 (ERPASS)", order: 3 },
    event: { label: "이벤트 (Event)", order: 4 },
    season: { label: "시즌 · 이스포츠 · 랭크 보상", order: 5 },
    misc: { label: "크리에이터 · 기본 · 공용", order: 6 },
  };

  let catalogClientVersion = "?";
  let baseCategories = [];
  let uploadLastAutoPrefix = "";
  let currentCustomTag = "";

  const CROP_VIEWPORT_SIZE = 224;
  const cropState = {
    file: null,
    objectUrl: "",
    isAnimated: false,
    naturalW: 0,
    naturalH: 0,
    zoom: 1.0,
    offsetX: 0.0,
    offsetY: 0.0,
    snapLock: true,
    dragging: false,
    pointerId: null,
    startX: 0,
    startY: 0,
    startOffX: 0,
    startOffY: 0,
  };

  let allItems = [];
  let itemById = new Map();
  let filteredItems = [];
  let renderedGroups = []; // [{ key, title, extraClass, items }]
  let renderedGroupIdx = 0;
  let renderedFlatCount = 0;
  let flatGridEl = null;
  let collapsedGroups = new Set();

  let selectedOrder = [];
  let selectedSet = new Set();
  let hasSubmitted = false;

  let currentTab = "all";
  let currentMacro = "";
  let currentSearch = "";
  let currentCategory = "";
  let currentGrade = "";
  let currentGroup = CFG.defaultGroup || "category";
  let currentSort = CFG.defaultSort || "newest";
  let currentZoomId = null;
  let spriteMeta = null;
  let animAutoplay = false;

  const els = {
    title: document.getElementById("survey-title"),
    desc: document.getElementById("survey-desc"),
    clientBadge: document.getElementById("client-badge"),
    participantsBadge: document.getElementById("participants-badge"),
    openUploadBtn: document.getElementById("open-upload-btn"),
    bgToggleBtn: document.getElementById("bg-toggle-btn"),
    mobileFilterBtn: document.getElementById("mobile-filter-btn"),
    mobileCollapsible: document.getElementById("mobile-collapsible"),
    cntAll: document.getElementById("cnt-all"),
    cntStatic: document.getElementById("cnt-static"),
    cntAnimated: document.getElementById("cnt-animated"),
    cntSelected: document.getElementById("cnt-selected"),
    cntCustom: document.getElementById("cnt-custom"),
    cntCustomTab: document.getElementById("cnt-custom-tab"),
    searchInput: document.getElementById("search-input"),
    categorySelect: document.getElementById("category-select"),
    gradeSelect: document.getElementById("grade-select"),
    groupSelect: document.getElementById("group-select"),
    sortSelect: document.getElementById("sort-select"),
    collapseAllBtn: document.getElementById("collapse-all-btn"),
    animModeBtn: document.getElementById("anim-mode-btn"),
    resultStatus: document.getElementById("result-status"),
    limitHint: document.getElementById("limit-hint"),
    container: document.getElementById("emoji-container"),
    emptyState: document.getElementById("empty-state"),
    sentinel: document.getElementById("load-more-sentinel"),
    selTotalText: document.getElementById("sel-total-text"),
    selDetailText: document.getElementById("sel-detail-text"),
    submittedPill: document.getElementById("submitted-pill"),
    clearBtn: document.getElementById("clear-btn"),
    reviewBtn: document.getElementById("review-btn"),
    openSubmitBtn: document.getElementById("open-submit-btn"),
    zoomModal: document.getElementById("zoom-modal"),
    zoomTitle: document.getElementById("zoom-title"),
    zoomMeta: document.getElementById("zoom-meta"),
    zoomImg: document.getElementById("zoom-img"),
    zoomChar: document.getElementById("zoom-char"),
    zoomSource: document.getElementById("zoom-source"),
    zoomTagsRow: document.getElementById("zoom-tags-row"),
    zoomTags: document.getElementById("zoom-tags"),
    zoomSlug: document.getElementById("zoom-slug"),
    zoomId: document.getElementById("zoom-id"),
    zoomSpecRow: document.getElementById("zoom-spec-row"),
    zoomSpec: document.getElementById("zoom-spec"),
    zoomUploaderRow: document.getElementById("zoom-uploader-row"),
    zoomUploader: document.getElementById("zoom-uploader"),
    zoomTypeBadge: document.getElementById("zoom-type-badge"),
    zoomSelectBtn: document.getElementById("zoom-select-btn"),
    uploadModal: document.getElementById("upload-modal"),
    uploadDropzone: document.getElementById("upload-dropzone"),
    uploadFileInput: document.getElementById("upload-file-input"),
    cropEditorWrap: document.getElementById("crop-editor-wrap"),
    cropViewport: document.getElementById("crop-viewport"),
    cropImg: document.getElementById("crop-img"),
    cropHintText: document.getElementById("crop-hint-text"),
    cropZoomSlider: document.getElementById("crop-zoom-slider"),
    cropZoomVal: document.getElementById("crop-zoom-val"),
    cropSnapBtn: document.getElementById("crop-snap-btn"),
    cropCoverBtn: document.getElementById("crop-cover-btn"),
    cropContainBtn: document.getElementById("crop-contain-btn"),
    cropCenterBtn: document.getElementById("crop-center-btn"),
    cropBgBtn: document.getElementById("crop-bg-btn"),
    uploadFileName: document.getElementById("upload-file-name"),
    uploadFileInfo: document.getElementById("upload-file-info"),
    uploadChangeBtn: document.getElementById("upload-change-btn"),
    uploadCharSelect: document.getElementById("upload-char-select"),
    uploadCharCustom: document.getElementById("upload-char-custom"),
    uploadDnInput: document.getElementById("upload-dn-input"),
    uploadTagsInput: document.getElementById("upload-tags-input"),
    uploadSlugInput: document.getElementById("upload-slug-input"),
    uploadLiveDn: document.getElementById("upload-live-dn"),
    uploadLiveSlug: document.getElementById("upload-live-slug"),
    uploadNickInput: document.getElementById("upload-nick-input"),
    uploadAutoselect: document.getElementById("upload-autoselect"),
    uploadError: document.getElementById("upload-error"),
    confirmUploadBtn: document.getElementById("confirm-upload-btn"),
    submitModal: document.getElementById("submit-modal"),
    submitSummary: document.getElementById("submit-summary"),
    selectedPreviewList: document.getElementById("selected-preview-list"),
    nicknameField: document.getElementById("nickname-field"),
    nicknameLabel: document.getElementById("nickname-label"),
    nicknameInput: document.getElementById("nickname-input"),
    commentField: document.getElementById("comment-field"),
    commentLabel: document.getElementById("comment-label"),
    commentInput: document.getElementById("comment-input"),
    submitError: document.getElementById("submit-error"),
    submitSuccess: document.getElementById("submit-success"),
    copyIdsBtn: document.getElementById("copy-ids-btn"),
    confirmSubmitBtn: document.getElementById("confirm-submit-btn"),
    toast: document.getElementById("toast"),
  };

  function getOrCreateVoterToken() {
    try {
      let tok = localStorage.getItem(VOTER_TOKEN_KEY);
      if (!tok || tok.length < 16) {
        if (window.crypto && crypto.randomUUID) {
          tok = crypto.randomUUID();
        } else {
          tok = "vt-" + Math.random().toString(36).slice(2) + "-" + Date.now().toString(36);
        }
        localStorage.setItem(VOTER_TOKEN_KEY, tok);
      }
      return tok;
    } catch {
      return "vt-" + Math.random().toString(36).slice(2) + "-" + Date.now().toString(36);
    }
  }

  const voterToken = getOrCreateVoterToken();

  let toastTimer = null;
  function showToast(msg) {
    els.toast.textContent = msg;
    els.toast.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => els.toast.classList.add("hidden"), 2500);
  }

  function applyConfig() {
    if (CFG.title) {
      document.title = CFG.title;
      els.title.textContent = CFG.title;
    }
    if (CFG.description) {
      els.desc.textContent = CFG.description;
    }

    const parts = [];
    if (LIMITS.minTotal > 0) parts.push(`최소 ${LIMITS.minTotal}개`);
    if (LIMITS.maxTotal > 0) parts.push(`최대 총 ${LIMITS.maxTotal}개`);
    if (LIMITS.maxStatic > 0) parts.push(`정적 최대 ${LIMITS.maxStatic}개`);
    if (LIMITS.maxAnimated > 0) parts.push(`동적 최대 ${LIMITS.maxAnimated}개`);
    els.limitHint.textContent = parts.length ? `선택 조건: ${parts.join(" · ")}` : "선택 개수 제한 없음";

    if (CFG.askNickname === false) {
      els.nicknameField.classList.add("hidden");
    } else {
      if (CFG.nicknameLabel) els.nicknameLabel.textContent = CFG.nicknameLabel;
      if (CFG.nicknamePlaceholder) els.nicknameInput.placeholder = CFG.nicknamePlaceholder;
    }
    if (CFG.askComment === false) {
      els.commentField.classList.add("hidden");
    } else {
      if (CFG.commentLabel) els.commentLabel.textContent = CFG.commentLabel;
      if (CFG.commentPlaceholder) els.commentInput.placeholder = CFG.commentPlaceholder;
    }
  }

  function saveSelection() {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(selectedOrder));
    } catch {}
  }

  function loadSelection() {
    try {
      const raw = JSON.parse(localStorage.getItem(STORAGE_KEY) || "[]");
      if (Array.isArray(raw)) {
        selectedOrder = raw.filter((id) => itemById.has(id));
        selectedSet = new Set(selectedOrder);
      }
    } catch {}
  }

  function countSelectionByType() {
    let sCount = 0;
    let aCount = 0;
    for (const id of selectedOrder) {
      const it = itemById.get(id);
      if (!it) continue;
      if (it.t === "a") aCount++;
      else sCount++;
    }
    return { total: sCount + aCount, staticCount: sCount, animCount: aCount };
  }

  function refreshGroupSelectedBadges() {
    if (currentGroup === "none") return;
    const sections = els.container.querySelectorAll(".emoji-group");
    sections.forEach((sec) => {
      const gKey = sec.dataset.groupKey;
      const gObj = renderedGroups.find((g) => g.key === gKey);
      if (!gObj) return;
      let selCnt = 0;
      for (const it of gObj.items) {
        if (selectedSet.has(it.id)) selCnt++;
      }
      const badge = sec.querySelector(".g-pill-sel");
      if (badge) {
        if (selCnt > 0) {
          badge.textContent = `${selCnt}개 선택`;
          badge.classList.remove("hidden");
        } else {
          badge.classList.add("hidden");
        }
      }
    });
  }

  function toggleSelect(id) {
    const item = itemById.get(id);
    if (!item) return;

    if (selectedSet.has(id)) {
      selectedSet.delete(id);
      selectedOrder = selectedOrder.filter((x) => x !== id);
    } else {
      const { total, staticCount, animCount } = countSelectionByType();
      if (LIMITS.maxTotal > 0 && total >= LIMITS.maxTotal) {
        showToast(`최대 ${LIMITS.maxTotal}개까지만 선택할 수 있습니다.`);
        return;
      }
      if (item.t === "s" && LIMITS.maxStatic > 0 && staticCount >= LIMITS.maxStatic) {
        showToast(`정적 이모티콘은 최대 ${LIMITS.maxStatic}개까지 선택 가능합니다.`);
        return;
      }
      if (item.t === "a" && LIMITS.maxAnimated > 0 && animCount >= LIMITS.maxAnimated) {
        showToast(`동적 이모티콘은 최대 ${LIMITS.maxAnimated}개까지 선택 가능합니다.`);
        return;
      }
      selectedSet.add(id);
      selectedOrder.push(id);
    }

    saveSelection();
    updateSelectionUI();

    if (currentTab === "selected") {
      applyFilters();
    } else {
      const cards = els.container.querySelectorAll(".emoji-card");
      cards.forEach((card) => {
        const cid = card.dataset.id;
        const idx = selectedOrder.indexOf(cid);
        const badge = card.querySelector(".check-badge");
        if (idx >= 0) {
          card.classList.add("selected");
          if (badge) badge.textContent = String(idx + 1);
        } else {
          card.classList.remove("selected");
          if (badge) badge.textContent = "✓";
        }
      });
      refreshGroupSelectedBadges();
    }

    if (currentZoomId === id && !els.zoomModal.classList.contains("hidden")) {
      updateZoomButtonState();
    }
  }

  function updateSelectionUI() {
    const { total, staticCount, animCount } = countSelectionByType();
    els.cntSelected.textContent = String(total);
    els.selTotalText.textContent = `${total}개 선택됨`;
    els.selDetailText.textContent = `(정적 ${staticCount} · 동적 ${animCount})`;
    els.clearBtn.disabled = total === 0;
    els.reviewBtn.disabled = total === 0;
    els.openSubmitBtn.disabled = total === 0;
    els.openSubmitBtn.textContent = hasSubmitted ? "제출 내용 수정하기" : "설문 제출하기";
    els.confirmSubmitBtn.textContent = hasSubmitted ? "수정 제출하기" : "제출하기";
    if (hasSubmitted) {
      els.submittedPill.classList.remove("hidden");
    }
  }

  function updateMobileFilterButton() {
    if (!els.mobileFilterBtn || !els.mobileCollapsible) return;
    let activeCount = 0;
    if (currentSearch.trim()) activeCount++;
    if (currentMacro) activeCount++;
    if (currentCategory) activeCount++;
    if (currentGrade) activeCount++;
    const isOpen = els.mobileCollapsible.classList.contains("open");
    const suffix = activeCount > 0 ? ` (${activeCount})` : "";
    els.mobileFilterBtn.textContent = isOpen ? `필터${suffix} ▴` : `필터${suffix} ▾`;
    els.mobileFilterBtn.setAttribute("aria-expanded", String(isOpen));
  }

  function updateCollapseAllButton() {
    updateMobileFilterButton();
    if (currentGroup === "none" || renderedGroups.length === 0) {
      els.collapseAllBtn.classList.add("hidden");
      return;
    }
    els.collapseAllBtn.classList.remove("hidden");
    const allCollapsed = renderedGroups.every((g) => collapsedGroups.has(g.key));
    els.collapseAllBtn.textContent = allCollapsed ? "모두 펼치기" : "모두 접기";
  }

  function activateCardAnim(stage) {
    const animSrc = stage.dataset.animSrc;
    if (!animSrc || stage.querySelector(".emoji-anim-overlay")) return;
    const baseThumb = stage.querySelector(".emoji-sprite, .emoji-base-img");
    const animImg = document.createElement("img");
    animImg.className = "emoji-anim-overlay";
    animImg.alt = "";
    animImg.decoding = "async";
    animImg.onload = () => {
      if (animImg.isConnected && baseThumb) baseThumb.style.visibility = "hidden";
    };
    animImg.onerror = () => {
      animImg.remove();
      if (baseThumb) baseThumb.style.visibility = "";
    };
    animImg.src = animSrc;
    stage.appendChild(animImg);
  }

  function deactivateCardAnim(stage) {
    const ov = stage.querySelector(".emoji-anim-overlay");
    if (ov) ov.remove();
    const baseThumb = stage.querySelector(".emoji-sprite, .emoji-base-img");
    if (baseThumb) baseThumb.style.visibility = "";
  }

  // Strictly play animated WebP only while visible in viewport when autoplay mode is enabled
  const animObserver = new IntersectionObserver(
    (entries) => {
      if (!animAutoplay) return;
      for (const entry of entries) {
        const stage = entry.target;
        if (entry.isIntersecting) {
          activateCardAnim(stage);
        } else {
          deactivateCardAnim(stage);
        }
      }
    },
    { rootMargin: "0px" }
  );

  const sentinelObserver = new IntersectionObserver(
    (entries) => {
      if (entries.some((e) => e.isIntersecting)) {
        renderMore();
      }
    },
    { rootMargin: "450px 0px" }
  );
  sentinelObserver.observe(els.sentinel);

  function createCard(item) {
    const card = document.createElement("div");
    card.className = "emoji-card";
    card.dataset.id = item.id;
    const selIdx = selectedOrder.indexOf(item.id);
    if (selIdx >= 0) card.classList.add("selected");

    const stage = document.createElement("div");
    stage.className = "card-stage";

    const useSprite =
      spriteMeta &&
      Array.isArray(spriteMeta.sheets) &&
      Array.isArray(item.sp) &&
      item.sp.length === 3 &&
      spriteMeta.sheets[item.sp[0]];

    if (useSprite) {
      const [sheetIdx, col, row] = item.sp;
      const cols = Math.max(2, Number(spriteMeta.cols) || 10);
      const rows = Math.max(2, Number(spriteMeta.rows) || 10);
      const sp = document.createElement("div");
      sp.className = "emoji-sprite";
      sp.setAttribute("role", "img");
      sp.setAttribute("aria-label", item.dn || item.id);
      sp.style.backgroundImage = `url("${spriteMeta.sheets[sheetIdx]}")`;
      sp.style.backgroundSize = `${cols * 100}% ${rows * 100}%`;
      sp.style.backgroundPosition = `${(col / (cols - 1)) * 100}% ${(row / (rows - 1)) * 100}%`;
      stage.appendChild(sp);
    } else {
      const img = document.createElement("img");
      img.className = "emoji-base-img";
      img.alt = item.dn || item.id;
      img.loading = "lazy";
      img.decoding = "async";
      img.src = item.t === "a" ? item.th || item.p : item.p;
      stage.appendChild(img);
    }

    if (item.t === "a") {
      stage.dataset.animSrc = item.p;
      card.addEventListener("pointerenter", () => activateCardAnim(stage));
      card.addEventListener("pointerleave", () => {
        if (!animAutoplay) deactivateCardAnim(stage);
      });
      if (animAutoplay) {
        animObserver.observe(stage);
      }
    }

    if (item.t === "a") {
      const tp = document.createElement("span");
      tp.className = "pill-type";
      tp.textContent = "GIF";
      stage.appendChild(tp);
    }

    if (item.custom) {
      const cp = document.createElement("span");
      cp.className = "pill-custom";
      cp.textContent = "CUSTOM";
      stage.appendChild(cp);
    } else if (item.g && item.g !== "Unknown") {
      const gr = document.createElement("span");
      gr.className = `pill-grade ${item.g}`;
      gr.title = item.g;
      stage.appendChild(gr);
    }

    const chk = document.createElement("span");
    chk.className = "check-badge";
    chk.textContent = selIdx >= 0 ? String(selIdx + 1) : "✓";
    stage.appendChild(chk);

    const zbtn = document.createElement("button");
    zbtn.type = "button";
    zbtn.className = "zoom-btn";
    zbtn.title = "크게 보기";
    zbtn.textContent = "🔍";
    zbtn.addEventListener("click", (e) => {
      e.stopPropagation();
      openZoomModal(item.id);
    });
    stage.appendChild(zbtn);

    const cap = document.createElement("div");
    cap.className = "card-caption";
    const catEl = document.createElement("div");
    catEl.className = "card-cat";
    catEl.textContent = item.dn || item.n;
    catEl.title = item.dn || item.n;

    const srcEl = document.createElement("div");
    srcEl.className = item.custom ? "card-src is-custom" : "card-src";
    srcEl.textContent = item.src || item.ck || item.c;
    srcEl.title = item.src || item.ck || item.c;

    const idEl = document.createElement("div");
    idEl.className = "card-id";
    idEl.textContent = item.slug ? `:${item.slug}:` : item.id;
    idEl.title = `${item.dn || item.n} | ${item.src || item.ck || item.c} | ${item.id}`;

    cap.appendChild(catEl);
    cap.appendChild(srcEl);
    cap.appendChild(idEl);

    card.appendChild(stage);
    card.appendChild(cap);

    card.addEventListener("click", () => toggleSelect(item.id));
    return card;
  }

  function createGroupSection(group) {
    const sec = document.createElement("section");
    sec.className = `emoji-group ${group.extraClass || ""}`.trim();
    sec.dataset.groupKey = group.key;
    if (collapsedGroups.has(group.key)) {
      sec.classList.add("collapsed");
    }

    const animCnt = group.items.filter((x) => x.t === "a").length;
    const selCnt = group.items.filter((x) => selectedSet.has(x.id)).length;

    const header = document.createElement("button");
    header.type = "button";
    header.className = "group-header";

    const titleWrap = document.createElement("div");
    titleWrap.className = "group-title-wrap";
    const chev = document.createElement("span");
    chev.className = "group-chevron";
    chev.textContent = "▾";
    const title = document.createElement("span");
    title.className = "group-title";
    title.textContent = group.title;
    titleWrap.appendChild(chev);
    titleWrap.appendChild(title);

    const badges = document.createElement("div");
    badges.className = "group-badges";

    const selPill = document.createElement("span");
    selPill.className = `g-pill g-pill-sel ${selCnt > 0 ? "" : "hidden"}`.trim();
    selPill.textContent = `${selCnt}개 선택`;
    badges.appendChild(selPill);

    if (animCnt > 0) {
      const gifPill = document.createElement("span");
      gifPill.className = "g-pill g-pill-gif";
      gifPill.textContent = `GIF ${animCnt}`;
      badges.appendChild(gifPill);
    }

    const totalPill = document.createElement("span");
    totalPill.className = "g-pill";
    totalPill.textContent = `${group.items.length}종`;
    badges.appendChild(totalPill);

    if (group.isCustomSection) {
      const upBtn = document.createElement("button");
      upBtn.type = "button";
      upBtn.className = "group-header-upload-btn";
      upBtn.textContent = "+ 업로드";
      upBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        openUploadModal();
      });
      badges.appendChild(upBtn);
    }

    header.appendChild(titleWrap);
    header.appendChild(badges);

    const body = document.createElement("div");
    body.className = "group-body";

    // Dedicated clickable tag filter bar inside the custom emoji classification section
    if (group.isCustomSection) {
      const tagCounts = new Map();
      for (const it of allItems) {
        if (!it.custom) continue;
        for (const tg of it.tags || []) {
          tagCounts.set(tg, (tagCounts.get(tg) || 0) + 1);
        }
      }
      if (tagCounts.size > 0) {
        const tagBar = document.createElement("div");
        tagBar.className = "custom-tag-bar";
        const allChip = document.createElement("button");
        allChip.type = "button";
        allChip.className = `custom-tag-chip ${!currentCustomTag ? "active" : ""}`.trim();
        allChip.textContent = "전체 태그";
        allChip.addEventListener("click", () => {
          currentCustomTag = "";
          applyFilters();
        });
        tagBar.appendChild(allChip);

        const sortedTags = Array.from(tagCounts.entries()).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], "ko"));
        for (const [tg, cnt] of sortedTags.slice(0, 20)) {
          const chip = document.createElement("button");
          chip.type = "button";
          chip.className = `custom-tag-chip ${currentCustomTag === tg ? "active" : ""}`.trim();
          chip.textContent = `#${tg} (${cnt})`;
          chip.addEventListener("click", () => {
            currentCustomTag = currentCustomTag === tg ? "" : tg;
            applyFilters();
          });
          tagBar.appendChild(chip);
        }
        body.appendChild(tagBar);
      }
    }

    const grid = document.createElement("div");
    grid.className = "emoji-grid";

    // Lazily populate cards if group starts collapsed; otherwise populate immediately
    let populated = false;
    function ensurePopulated() {
      if (populated) return;
      populated = true;
      const frag = document.createDocumentFragment();
      for (const it of group.items) {
        frag.appendChild(createCard(it));
      }
      grid.appendChild(frag);
    }

    if (!sec.classList.contains("collapsed")) {
      ensurePopulated();
    }

    header.addEventListener("click", () => {
      const nowCollapsed = sec.classList.toggle("collapsed");
      if (nowCollapsed) {
        collapsedGroups.add(group.key);
      } else {
        collapsedGroups.delete(group.key);
        ensurePopulated();
      }
      updateCollapseAllButton();
    });

    body.appendChild(grid);
    sec.appendChild(header);
    sec.appendChild(body);
    return sec;
  }

  function renderMore() {
    if (currentGroup === "none") {
      if (!flatGridEl || renderedFlatCount >= filteredItems.length) return;
      const end = Math.min(filteredItems.length, renderedFlatCount + BATCH_SIZE);
      const frag = document.createDocumentFragment();
      for (let i = renderedFlatCount; i < end; i++) {
        frag.appendChild(createCard(filteredItems[i]));
      }
      flatGridEl.appendChild(frag);
      renderedFlatCount = end;
      return;
    }

    if (renderedGroupIdx >= renderedGroups.length) return;
    const frag = document.createDocumentFragment();
    let cardBudget = 0;
    while (renderedGroupIdx < renderedGroups.length && cardBudget < BATCH_SIZE) {
      const g = renderedGroups[renderedGroupIdx++];
      frag.appendChild(createGroupSection(g));
      cardBudget += collapsedGroups.has(g.key) ? 4 : g.items.length;
    }
    els.container.appendChild(frag);
  }

  function sortItems(arr) {
    if (currentTab === "selected") {
      arr.sort((a, b) => selectedOrder.indexOf(a.id) - selectedOrder.indexOf(b.id));
    } else if (currentSort === "newest") {
      arr.sort((a, b) => (b.r || 0) - (a.r || 0) || b.id.localeCompare(a.id));
    } else if (currentSort === "oldest") {
      arr.sort((a, b) => (a.r || 0) - (b.r || 0) || a.id.localeCompare(b.id));
    } else if (currentSort === "anim_first") {
      arr.sort((a, b) => {
        const ta = a.t === "a" ? 0 : 1;
        const tb = b.t === "a" ? 0 : 1;
        return ta - tb || (b.r || 0) - (a.r || 0) || a.id.localeCompare(b.id);
      });
    } else if (currentSort === "category") {
      arr.sort(
        (a, b) =>
          (a.ck || a.c).localeCompare(b.ck || b.c, "ko") ||
          (b.r || 0) - (a.r || 0) ||
          a.id.localeCompare(b.id)
      );
    } else if (currentSort === "grade_desc") {
      arr.sort(
        (a, b) =>
          (GRADE_RANK[b.g] || 0) - (GRADE_RANK[a.g] || 0) ||
          (b.r || 0) - (a.r || 0) ||
          a.id.localeCompare(b.id)
      );
    } else if (currentSort === "id_asc") {
      arr.sort((a, b) => a.id.localeCompare(b.id));
    }
  }

  function buildGroups(items) {
    const customItems = items.filter((it) => it.custom);
    const officialItems = items.filter((it) => !it.custom);
    const map = new Map();

    for (const it of officialItems) {
      let key, title, extraClass = "", fixedOrder = 999;
      if (currentGroup === "category") {
        key = `cat:${it.c}`;
        title = it.ck || it.c;
      } else if (currentGroup === "macro") {
        const m = MACRO_META[it.m] || { label: "기타", order: 99 };
        key = `macro:${it.m || "misc"}`;
        title = m.label;
        fixedOrder = m.order;
      } else if (currentGroup === "type") {
        key = it.t === "a" ? "type:a" : "type:s";
        title = it.t === "a" ? "동적 이모티콘 (GIF)" : "정적 이모티콘 (PNG)";
        fixedOrder = it.t === "a" ? 1 : 2;
      } else if (currentGroup === "grade") {
        const g = it.g || "Unknown";
        key = `grade:${g}`;
        title = g === "Unknown" ? "기타 등급" : `${g} 등급`;
        extraClass = `grade-${g}`;
        fixedOrder = 10 - (GRADE_RANK[g] || 0);
      }

      if (!map.has(key)) {
        map.set(key, {
          key,
          title,
          extraClass,
          fixedOrder,
          maxR: it.r || 0,
          minR: it.r || 0,
          hasAnim: it.t === "a",
          items: [],
        });
      }
      const grp = map.get(key);
      grp.items.push(it);
      if ((it.r || 0) > grp.maxR) grp.maxR = it.r || 0;
      if ((it.r || 0) < grp.minR) grp.minR = it.r || 0;
      if (it.t === "a") grp.hasAnim = true;
    }

    const groups = Array.from(map.values());

    if (currentGroup === "macro" || currentGroup === "type" || currentGroup === "grade") {
      groups.sort((a, b) => a.fixedOrder - b.fixedOrder);
    } else if (currentSort === "newest") {
      groups.sort((a, b) => b.maxR - a.maxR || a.title.localeCompare(b.title, "ko"));
    } else if (currentSort === "oldest") {
      groups.sort((a, b) => a.minR - b.minR || a.title.localeCompare(b.title, "ko"));
    } else if (currentSort === "anim_first") {
      groups.sort(
        (a, b) =>
          (a.hasAnim ? 0 : 1) - (b.hasAnim ? 0 : 1) ||
          b.maxR - a.maxR ||
          a.title.localeCompare(b.title, "ko")
      );
    } else {
      groups.sort((a, b) => a.title.localeCompare(b.title, "ko"));
    }

    // Dedicated Custom Emoji classification section pinned at top whenever custom items match
    if (customItems.length > 0) {
      groups.unshift({
        key: "custom:section",
        title: "✨ 커스텀 이모지 (사용자 업로드)",
        extraClass: "group-custom",
        isCustomSection: true,
        fixedOrder: -1,
        maxR: Math.max(...customItems.map((x) => x.r || 0)),
        minR: Math.min(...customItems.map((x) => x.r || 0)),
        hasAnim: customItems.some((x) => x.t === "a"),
        items: customItems,
      });
    }

    return groups;
  }

  function applyFilters() {
    const q = currentSearch.trim().toLowerCase();

    filteredItems = allItems.filter((item) => {
      if (currentTab === "static" && item.t !== "s") return false;
      if (currentTab === "animated" && item.t !== "a") return false;
      if (currentTab === "custom" && !item.custom) return false;
      if (currentTab === "selected" && !selectedSet.has(item.id)) return false;
      if (currentMacro && item.m !== currentMacro) return false;
      if (currentCategory && item.c !== currentCategory) return false;
      if (currentGrade && item.g !== currentGrade) return false;
      if (currentCustomTag && item.custom) {
        if (!(item.tags || []).includes(currentCustomTag)) return false;
      }
      if (q && !item._search.includes(q)) return false;
      return true;
    });

    sortItems(filteredItems);

    els.container.innerHTML = "";
    renderedGroups = [];
    renderedGroupIdx = 0;
    renderedFlatCount = 0;
    flatGridEl = null;

    if (filteredItems.length === 0) {
      els.emptyState.classList.remove("hidden");
      if (currentTab === "custom" && !currentSearch && !currentCustomTag) {
        els.emptyState.innerHTML =
          '아직 등록된 커스텀 이모지가 없습니다.<br/><button type="button" id="empty-upload-cta" class="btn-upload" style="margin-top:12px;">+ 첫 번째 커스텀 이모지 업로드하기</button>';
        const cta = document.getElementById("empty-upload-cta");
        if (cta) cta.addEventListener("click", openUploadModal);
      } else {
        els.emptyState.textContent = "조건에 맞는 이모티콘이 없습니다.";
      }
      els.resultStatus.textContent = `표시 중: 0개 / 전체 ${allItems.length.toLocaleString()}개`;
      updateCollapseAllButton();
      return;
    }

    els.emptyState.classList.add("hidden");

    if (currentGroup === "none") {
      const customOnly = filteredItems.filter((x) => x.custom);
      const officialOnly = filteredItems.filter((x) => !x.custom);
      if (customOnly.length > 0) {
        const customGrp = {
          key: "custom:section",
          title: "✨ 커스텀 이모지 (사용자 업로드)",
          extraClass: "group-custom",
          isCustomSection: true,
          items: customOnly,
        };
        renderedGroups = [customGrp];
        els.container.appendChild(createGroupSection(customGrp));
      }
      if (officialOnly.length > 0) {
        filteredItems = officialOnly;
        flatGridEl = document.createElement("div");
        flatGridEl.className = "emoji-grid";
        els.container.appendChild(flatGridEl);
        renderMore();
      }
      els.resultStatus.textContent = `표시 중: ${(customOnly.length + officialOnly.length).toLocaleString()}개 / 전체 ${allItems.length.toLocaleString()}개`;
    } else {
      renderedGroups = buildGroups(filteredItems);
      renderMore();
      els.resultStatus.textContent = `표시 중: ${filteredItems.length.toLocaleString()}개 (${renderedGroups.length}개 그룹) / 전체 ${allItems.length.toLocaleString()}개`;
    }

    updateCollapseAllButton();
  }

  function buildSearchString(it) {
    const tagsStr = Array.isArray(it.tags) ? it.tags.map((t) => `${t} #${t}`).join(" ") : "";
    return `${it.id || ""} ${it.dn || ""} ${it.n || ""} ${it.ch || ""} ${it.src || ""} ${tagsStr} ${it.slug || ""} :${it.slug || ""}: ${it.c || ""} ${it.ck || ""} ${it.g || ""} ${it.uploader || ""}`.toLowerCase();
  }

  function refreshCatalogCounts() {
    const staticCnt = allItems.filter((x) => x.t === "s").length;
    const animCnt = allItems.filter((x) => x.t === "a").length;
    const customCnt = allItems.filter((x) => x.custom).length;
    els.cntAll.textContent = String(allItems.length);
    els.cntStatic.textContent = String(staticCnt);
    els.cntAnimated.textContent = String(animCnt);
    if (els.cntCustom) els.cntCustom.textContent = String(customCnt);
    if (els.cntCustomTab) els.cntCustomTab.textContent = String(customCnt);
    els.clientBadge.textContent = `ER v${catalogClientVersion} · ${allItems.length.toLocaleString()}종`;
  }

  function populateCategories(categories) {
    const prevVal = els.categorySelect.value;
    els.categorySelect.innerHTML = '<option value="">전체 캐릭터 / 카테고리</option>';

    const customCats = categories.filter((c) => c.key === "CustomUpload");
    const chars = categories.filter((c) => c.group === "character");
    const groups = categories.filter((c) => c.group !== "character" && c.key !== "CustomUpload");

    if (customCats.length) {
      const og = document.createElement("optgroup");
      og.label = "✨ 커스텀 이모지";
      for (const c of customCats) {
        const opt = document.createElement("option");
        opt.value = c.key;
        opt.textContent = `${c.label} (${c.count})`;
        og.appendChild(opt);
      }
      els.categorySelect.appendChild(og);
    }

    if (groups.length) {
      const og = document.createElement("optgroup");
      og.label = "콜라보 · 패스 · 이벤트 · 시즌";
      for (const c of groups) {
        const opt = document.createElement("option");
        opt.value = c.key;
        opt.textContent = `${c.label} (${c.count})`;
        og.appendChild(opt);
      }
      els.categorySelect.appendChild(og);
    }

    if (chars.length) {
      const og = document.createElement("optgroup");
      og.label = "캐릭터별";
      for (const c of chars) {
        const opt = document.createElement("option");
        opt.value = c.key;
        opt.textContent = `${c.label} (${c.count})`;
        og.appendChild(opt);
      }
      els.categorySelect.appendChild(og);
    }
    if (prevVal) els.categorySelect.value = prevVal;

    // Populate character dropdown in upload modal once
    if (els.uploadCharSelect && els.uploadCharSelect.options.length <= 2 && chars.length) {
      const og = document.createElement("optgroup");
      og.label = "이터널 리턴 캐릭터";
      for (const c of chars) {
        const koName = (c.label || c.key).replace(/\s*\([^)]+\)\s*$/, "").trim();
        const opt = document.createElement("option");
        opt.value = koName;
        opt.dataset.eng = c.key.toLowerCase();
        opt.textContent = c.label;
        og.appendChild(opt);
      }
      els.uploadCharSelect.appendChild(og);
    }
  }

  function updateZoomButtonState() {
    if (!currentZoomId) return;
    if (selectedSet.has(currentZoomId)) {
      els.zoomSelectBtn.textContent = "선택 해제";
      els.zoomSelectBtn.className = "btn-secondary";
    } else {
      els.zoomSelectBtn.textContent = "선택하기";
      els.zoomSelectBtn.className = "btn-primary";
    }
  }

  function openZoomModal(id) {
    const item = itemById.get(id);
    if (!item) return;
    currentZoomId = id;
    els.zoomTitle.textContent = item.dn || item.n || item.id;
    els.zoomMeta.textContent = item.src || item.ck || item.c || "";
    els.zoomImg.src = item.p;
    if (els.zoomChar) els.zoomChar.textContent = item.ch || item.ck || "-";
    if (els.zoomSource) els.zoomSource.textContent = item.src || item.ck || "-";
    if (els.zoomTagsRow && els.zoomTags) {
      const tags = Array.isArray(item.tags) ? item.tags : [];
      if (tags.length > 0) {
        els.zoomTags.innerHTML = "";
        for (const tg of tags) {
          const sp = document.createElement("span");
          sp.className = "zoom-tag-pill";
          sp.textContent = `#${tg}`;
          els.zoomTags.appendChild(sp);
        }
        els.zoomTagsRow.classList.remove("hidden");
      } else {
        els.zoomTagsRow.classList.add("hidden");
      }
    }
    if (els.zoomSlug) els.zoomSlug.textContent = item.slug ? `:${item.slug}:` : "-";
    els.zoomId.textContent = item.id;
    if (els.zoomSpecRow && els.zoomSpec) {
      if (item.custom && item.file_size > 0) {
        els.zoomSpec.textContent = `${item.dimensions || "128x128"} · ${(item.file_size / 1024).toFixed(1)} KB (Discord 규격)`;
        els.zoomSpecRow.classList.remove("hidden");
      } else {
        els.zoomSpecRow.classList.add("hidden");
      }
    }
    if (els.zoomTypeBadge) {
      els.zoomTypeBadge.textContent = `${item.t === "a" ? "동적 GIF" : "정적 PNG"} · ${item.g || "Common"}`;
    }
    if (els.zoomUploaderRow && els.zoomUploader) {
      if (item.custom) {
        els.zoomUploader.textContent = `${item.uploader || "(익명)"} (${item.created_at || ""})`;
        els.zoomUploaderRow.classList.remove("hidden");
      } else {
        els.zoomUploaderRow.classList.add("hidden");
      }
    }
    updateZoomButtonState();
    els.zoomModal.classList.remove("hidden");
  }

  function getSelectedUploadChar() {
    const val = els.uploadCharSelect ? els.uploadCharSelect.value : "공용";
    if (val === "__custom__") {
      return (els.uploadCharCustom.value || "").trim() || "공용";
    }
    return val || "공용";
  }

  function encodeUtf8Base64(str) {
    const bytes = new TextEncoder().encode(str);
    let bin = "";
    for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
    return btoa(bin);
  }

  function updateUploadLivePreview() {
    const ch = getSelectedUploadChar();
    const dn = (els.uploadDnInput.value || "").trim();
    const fallbackName = cropState.file ? cropState.file.name.replace(/\.[^.]+$/, "").slice(0, 24) : "";
    const effectiveDn = dn || fallbackName || "자동 생성";
    const fullDn =
      effectiveDn === "자동 생성"
        ? "자동 생성"
        : ch === "공용" || effectiveDn.startsWith(ch)
          ? effectiveDn
          : `${ch} · ${effectiveDn}`;
    els.uploadLiveDn.textContent = fullDn;

    const rawSlug = (els.uploadSlugInput.value || "")
      .trim()
      .toLowerCase()
      .replace(/^custom_/, "")
      .replace(/[\s-]+/g, "_")
      .replace(/[^a-z0-9_]/g, "")
      .replace(/_+/g, "_")
      .replace(/^_+|_+$/g, "");
    els.uploadLiveSlug.textContent = rawSlug ? `:custom_${rawSlug.slice(0, 25)}:` : ":custom_자동생성:";
  }

  function getCropViewportSize() {
    const w = els.cropViewport ? els.cropViewport.clientWidth : 0;
    return w > 0 ? w : CROP_VIEWPORT_SIZE;
  }

  function getCropCoverZoom() {
    if (!cropState.naturalW || !cropState.naturalH) return 1.0;
    const raw = Math.max(cropState.naturalW, cropState.naturalH) / Math.min(cropState.naturalW, cropState.naturalH);
    return Math.min(20.0, Math.max(1.0, raw));
  }

  function getCropZoomBounds() {
    const cover = getCropCoverZoom();
    const min = cropState.snapLock ? cover : 0.4;
    const max = Math.min(20.0, Math.max(4.0, cover * 4.0));
    return { min, max, cover };
  }

  function getCropOffsetBounds(zoom = cropState.zoom) {
    if (!cropState.naturalW || !cropState.naturalH) {
      return { maxOffX: 0, maxOffY: 0 };
    }
    const maxDim = Math.max(cropState.naturalW, cropState.naturalH);
    const visW = (zoom * cropState.naturalW) / maxDim;
    const visH = (zoom * cropState.naturalH) / maxDim;
    if (cropState.snapLock) {
      // Discord-style frame lock: image shorter/longer sides never pull inside the square frame
      return {
        maxOffX: Math.max(0, (visW - 1.0) / 2),
        maxOffY: Math.max(0, (visH - 1.0) / 2),
      };
    }
    const freeX = Math.max(0.85, (visW + 0.8) / 2);
    const freeY = Math.max(0.85, (visH + 0.8) / 2);
    return { maxOffX: Math.min(9.5, freeX), maxOffY: Math.min(9.5, freeY) };
  }

  function clampCropState(snapCenter = false) {
    const { min, max } = getCropZoomBounds();
    cropState.zoom = Math.max(min, Math.min(max, Number(cropState.zoom) || min));
    const { maxOffX, maxOffY } = getCropOffsetBounds(cropState.zoom);
    let ox = Math.max(-maxOffX, Math.min(maxOffX, cropState.offsetX));
    let oy = Math.max(-maxOffY, Math.min(maxOffY, cropState.offsetY));
    if (snapCenter) {
      if (maxOffX > 0.03 && Math.abs(ox) < 0.015) ox = 0;
      if (maxOffY > 0.03 && Math.abs(oy) < 0.015) oy = 0;
    }
    cropState.offsetX = ox;
    cropState.offsetY = oy;
  }

  function updateCropSnapUI() {
    const locked = Boolean(cropState.snapLock);
    if (els.cropSnapBtn) {
      els.cropSnapBtn.textContent = locked ? "프레임 고정: ON" : "프레임 고정: OFF";
      els.cropSnapBtn.classList.toggle("active", locked);
      els.cropSnapBtn.setAttribute("aria-pressed", locked ? "true" : "false");
    }
    if (els.cropViewport) {
      els.cropViewport.classList.toggle("free-mode", !locked);
    }
    if (els.cropHintText) {
      els.cropHintText.textContent = locked
        ? "드래그로 위치 이동 · 프레임 경계 자동 고정 스냅"
        : "자유 배치 모드 · 휠/슬라이더로 투명 여백 포함 축소 가능";
    }
    if (els.cropZoomSlider) {
      const { min, max } = getCropZoomBounds();
      els.cropZoomSlider.min = String(Number(min.toFixed(4)));
      els.cropZoomSlider.max = String(Number(max.toFixed(4)));
      els.cropZoomSlider.step = String(Number(((max - min) / 300).toFixed(4)) || 0.01);
    }
  }

  function renderCropViewport() {
    if (!cropState.naturalW || !cropState.naturalH || !els.cropImg) return;
    clampCropState(false);
    const V = getCropViewportSize();
    const maxDim = Math.max(cropState.naturalW, cropState.naturalH);
    const scale = (cropState.zoom * V) / maxDim;
    const dstW = cropState.naturalW * scale;
    const dstH = cropState.naturalH * scale;
    const dstX = (0.5 + cropState.offsetX) * V - dstW / 2;
    const dstY = (0.5 + cropState.offsetY) * V - dstH / 2;

    els.cropImg.style.width = `${dstW}px`;
    els.cropImg.style.height = `${dstH}px`;
    els.cropImg.style.left = `${dstX}px`;
    els.cropImg.style.top = `${dstY}px`;
    const { min, max, cover } = getCropZoomBounds();
    if (els.cropZoomSlider) {
      els.cropZoomSlider.min = String(Number(min.toFixed(4)));
      els.cropZoomSlider.max = String(Number(max.toFixed(4)));
      els.cropZoomSlider.value = String(cropState.zoom);
    }
    if (els.cropZoomVal) {
      const displayPct = cropState.snapLock
        ? Math.round((cropState.zoom / Math.max(0.0001, cover)) * 100)
        : Math.round(cropState.zoom * 100);
      els.cropZoomVal.textContent = `${displayPct}%`;
    }
  }

  function setCropZoom(newZoom, preserveCenter = true) {
    const { min, max } = getCropZoomBounds();
    const prevZoom = cropState.zoom || min;
    const nextZoom = Math.max(min, Math.min(max, Number(newZoom) || min));
    if (preserveCenter && prevZoom > 0 && nextZoom !== prevZoom) {
      const ratio = nextZoom / prevZoom;
      cropState.offsetX *= ratio;
      cropState.offsetY *= ratio;
    }
    cropState.zoom = nextZoom;
    clampCropState(false);
    renderCropViewport();
  }

  function revokeCropUrl() {
    if (cropState.objectUrl) {
      try {
        URL.revokeObjectURL(cropState.objectUrl);
      } catch {}
      cropState.objectUrl = "";
    }
  }

  function resetUploadForm() {
    revokeCropUrl();
    cropState.file = null;
    cropState.isAnimated = false;
    cropState.naturalW = 0;
    cropState.naturalH = 0;
    cropState.zoom = 1.0;
    cropState.offsetX = 0.0;
    cropState.offsetY = 0.0;
    cropState.snapLock = true;
    cropState.dragging = false;
    uploadLastAutoPrefix = "";
    updateCropSnapUI();

    els.uploadFileInput.value = "";
    els.uploadDropzone.classList.remove("hidden");
    els.cropEditorWrap.classList.add("hidden");
    els.cropImg.removeAttribute("src");
    els.uploadCharSelect.value = "공용";
    els.uploadCharCustom.value = "";
    els.uploadCharCustom.classList.add("hidden");
    els.uploadDnInput.value = "";
    if (els.uploadTagsInput) els.uploadTagsInput.value = "";
    els.uploadSlugInput.value = "";
    if (els.nicknameInput && els.nicknameInput.value && !els.uploadNickInput.value) {
      els.uploadNickInput.value = els.nicknameInput.value;
    }
    els.uploadError.classList.add("hidden");
    els.confirmUploadBtn.disabled = false;
    els.confirmUploadBtn.textContent = "업로드 등록";
    updateUploadLivePreview();
  }

  function openUploadModal() {
    resetUploadForm();
    els.uploadModal.classList.remove("hidden");
  }

  async function detectAnimatedFile(file) {
    if (file.type === "image/gif") return true;
    if (file.type === "image/webp") {
      try {
        const buf = await file.slice(0, 512).arrayBuffer();
        const txt = new TextDecoder("latin1").decode(buf);
        return txt.includes("ANIM");
      } catch {
        return false;
      }
    }
    return false;
  }

  async function handleUploadFile(file) {
    if (!file) return;
    els.uploadError.classList.add("hidden");
    if (!/^image\/(png|gif|webp|jpeg)$/i.test(file.type)) {
      els.uploadError.textContent = "PNG, GIF, WEBP, JPG 이미지 파일만 업로드할 수 있습니다.";
      els.uploadError.classList.remove("hidden");
      return;
    }
    if (file.size > 50 * 1024 * 1024) {
      els.uploadError.textContent = "메모리 보호를 위해 50MB 이하의 이미지 파일만 처리할 수 있습니다.";
      els.uploadError.classList.remove("hidden");
      return;
    }

    const isAnim = await detectAnimatedFile(file);
    revokeCropUrl();
    const objUrl = URL.createObjectURL(file);
    cropState.file = file;
    cropState.objectUrl = objUrl;
    cropState.isAnimated = isAnim;
    cropState.zoom = 1.0;
    cropState.offsetX = 0.0;
    cropState.offsetY = 0.0;

    els.cropImg.onload = () => {
      cropState.naturalW = els.cropImg.naturalWidth || 128;
      cropState.naturalH = els.cropImg.naturalHeight || 128;
      cropState.snapLock = true;
      cropState.zoom = getCropCoverZoom();
      cropState.offsetX = 0.0;
      cropState.offsetY = 0.0;
      const sizeStr =
        file.size >= 1024 * 1024
          ? `${(file.size / (1024 * 1024)).toFixed(2)} MB`
          : `${(file.size / 1024).toFixed(1)} KB`;
      els.uploadFileName.textContent = file.name;
      els.uploadFileInfo.textContent = `${file.type.replace("image/", "").toUpperCase()} · ${cropState.naturalW}×${cropState.naturalH} · ${sizeStr}${isAnim ? " · 움짤(GIF)" : ""}`;
      els.uploadDropzone.classList.add("hidden");
      els.cropEditorWrap.classList.remove("hidden");
      updateCropSnapUI();
      renderCropViewport();
      updateUploadLivePreview();
    };
    els.cropImg.onerror = () => {
      els.uploadError.textContent = "이미지를 미리보기할 수 없습니다. 다른 파일을 선택해주세요.";
      els.uploadError.classList.remove("hidden");
    };
    els.cropImg.src = objUrl;
  }

  async function renderClientCroppedPngBlob() {
    const S = 256;
    const canvas = document.createElement("canvas");
    canvas.width = S;
    canvas.height = S;
    const ctx = canvas.getContext("2d");
    ctx.clearRect(0, 0, S, S);
    const maxDim = Math.max(cropState.naturalW, cropState.naturalH);
    const scale = (cropState.zoom * S) / maxDim;
    const dstW = cropState.naturalW * scale;
    const dstH = cropState.naturalH * scale;
    const dstX = (0.5 + cropState.offsetX) * S - dstW / 2;
    const dstY = (0.5 + cropState.offsetY) * S - dstH / 2;
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(els.cropImg, dstX, dstY, dstW, dstH);
    return await new Promise((resolve, reject) => {
      canvas.toBlob((blob) => {
        if (blob) resolve(blob);
        else reject(new Error("이미지 크롭 변환 실패"));
      }, "image/png");
    });
  }

  async function submitCustomEmoji() {
    els.uploadError.classList.add("hidden");
    if (!cropState.file) {
      els.uploadError.textContent = "업로드할 이미지 파일을 먼저 선택해주세요.";
      els.uploadError.classList.remove("hidden");
      return;
    }

    const displayName = (els.uploadDnInput.value || "").trim();
    const rawSlug = (els.uploadSlugInput.value || "").trim();
    const characterName = getSelectedUploadChar();
    const tags = (els.uploadTagsInput?.value || "").trim();
    const uploaderNickname = (els.uploadNickInput.value || "").trim();

    if (displayName && displayName.length > 24) {
      els.uploadError.textContent = "이모지 이름은 최대 24자까지 입력할 수 있습니다.";
      els.uploadError.classList.remove("hidden");
      els.uploadDnInput.focus();
      return;
    }
    if (rawSlug && /[^a-zA-Z0-9_\-\s]/.test(rawSlug)) {
      els.uploadError.textContent = "디스코드 코드명은 영문 소문자(a-z), 숫자(0-9), 언더스코어(_)만 사용할 수 있습니다.";
      els.uploadError.classList.remove("hidden");
      els.uploadSlugInput.focus();
      return;
    }

    els.confirmUploadBtn.disabled = true;
    els.confirmUploadBtn.textContent = "리사이징 · 압축 중...";

    try {
      let uploadBlob = cropState.file;
      let cropPayload = {
        zoom: Number(cropState.zoom.toFixed(4)),
        offset_x: Number(cropState.offsetX.toFixed(4)),
        offset_y: Number(cropState.offsetY.toFixed(4)),
      };

      // For huge static images (>8MB), pre-crop on client canvas to avoid slow upload / OOM
      if (!cropState.isAnimated && cropState.file.size > 8 * 1024 * 1024) {
        uploadBlob = await renderClientCroppedPngBlob();
        cropPayload = { zoom: 1.0, offset_x: 0.0, offset_y: 0.0 };
      }

      const metaObj = {
        display_name: displayName,
        slug: rawSlug,
        character_name: characterName,
        tags,
        filename: cropState.file.name,
        uploader_nickname: uploaderNickname,
        voter_token: voterToken,
        crop: cropPayload,
      };

      const res = await fetch("/api/custom-emoji", {
        method: "POST",
        headers: {
          "Content-Type": "application/octet-stream",
          "X-Emoji-Meta": encodeUtf8Base64(JSON.stringify(metaObj)),
        },
        body: uploadBlob,
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) {
        throw new Error(data.error || `서버 오류 (${res.status})`);
      }

      const newItem = {
        ...data.item,
        _search: buildSearchString(data.item),
      };
      allItems.unshift(newItem);
      itemById.set(newItem.id, newItem);

      const customCnt = allItems.filter((x) => x.custom).length;
      const cats = baseCategories.filter((c) => c.key !== "CustomUpload");
      if (customCnt > 0) {
        cats.unshift({
          key: "CustomUpload",
          label: "커스텀 업로드 (Custom)",
          group: "other",
          count: customCnt,
        });
      }
      populateCategories(cats);
      refreshCatalogCounts();

      if (uploaderNickname && !els.nicknameInput.value) {
        els.nicknameInput.value = uploaderNickname;
      }

      closeModal("upload-modal");
      if (els.uploadAutoselect.checked) {
        toggleSelect(newItem.id);
      }
      applyFilters();
      const kbStr = newItem.file_size ? ` · ${(newItem.file_size / 1024).toFixed(1)}KB` : "";
      showToast(`커스텀 이모지 등록 완료! (${newItem.dn}${kbStr})`);
    } catch (err) {
      els.uploadError.textContent = err.message;
      els.uploadError.classList.remove("hidden");
    } finally {
      els.confirmUploadBtn.disabled = false;
      els.confirmUploadBtn.textContent = "업로드 등록";
    }
  }

  function renderSelectedPreviewList() {
    els.selectedPreviewList.innerHTML = "";
    for (const id of selectedOrder) {
      const item = itemById.get(id);
      if (!item) continue;
      const chip = document.createElement("div");
      chip.className = "sel-chip";
      chip.title = `${item.id} (클릭하여 제거)`;
      const img = document.createElement("img");
      img.src = item.p;
      img.alt = item.id;
      const x = document.createElement("span");
      x.className = "chip-x";
      x.textContent = "×";
      chip.appendChild(img);
      chip.appendChild(x);
      chip.addEventListener("click", () => {
        toggleSelect(id);
        renderSelectedPreviewList();
        const { total, staticCount, animCount } = countSelectionByType();
        els.submitSummary.textContent = `총 ${total}개 선택 (정적 ${staticCount}개 · 동적 ${animCount}개)`;
        if (total === 0) closeModal("submit-modal");
      });
      els.selectedPreviewList.appendChild(chip);
    }
  }

  function openSubmitModal() {
    const { total, staticCount, animCount } = countSelectionByType();
    els.submitSummary.textContent = `총 ${total}개 선택 (정적 ${staticCount}개 · 동적 ${animCount}개)`;
    els.submitError.classList.add("hidden");
    els.submitSuccess.classList.add("hidden");
    els.confirmSubmitBtn.disabled = false;
    renderSelectedPreviewList();
    els.submitModal.classList.remove("hidden");
  }

  function closeModal(modalId) {
    const m = document.getElementById(modalId);
    if (m) m.classList.add("hidden");
  }

  function copySelectionToClipboard() {
    const staticList = [];
    const animList = [];
    for (const id of selectedOrder) {
      const it = itemById.get(id);
      if (!it) continue;
      if (it.t === "a") animList.push(id);
      else staticList.push(id);
    }
    const lines = [];
    const nick = (els.nicknameInput.value || "").trim();
    const comment = (els.commentInput.value || "").trim();
    if (nick) lines.push(`닉네임: ${nick}`);
    lines.push(`총 ${staticList.length + animList.length}개 (정적 ${staticList.length} / 동적 ${animList.length})`);
    if (staticList.length) lines.push(`[정적] ${staticList.join(", ")}`);
    if (animList.length) lines.push(`[동적] ${animList.join(", ")}`);
    if (comment) lines.push(`[의견] ${comment}`);
    const text = lines.join("\n");
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(() => showToast("선택한 이모티콘 목록을 복사했습니다."));
    } else {
      window.prompt("아래 텍스트를 복사하세요:", text);
    }
  }

  async function submitVote() {
    els.submitError.classList.add("hidden");
    els.submitSuccess.classList.add("hidden");

    const { total } = countSelectionByType();
    if (LIMITS.minTotal > 0 && total < LIMITS.minTotal) {
      els.submitError.textContent = `최소 ${LIMITS.minTotal}개 이상의 이모티콘을 선택해주세요.`;
      els.submitError.classList.remove("hidden");
      return;
    }

    const nickname = (els.nicknameInput.value || "").trim();
    const comment = (els.commentInput.value || "").trim();
    if (CFG.askNickname !== false && CFG.requireNickname && !nickname) {
      els.submitError.textContent = "닉네임 / 식별자를 입력해주세요.";
      els.submitError.classList.remove("hidden");
      els.nicknameInput.focus();
      return;
    }

    els.confirmSubmitBtn.disabled = true;
    els.confirmSubmitBtn.textContent = "제출 중...";

    try {
      const res = await fetch("/api/submit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          voter_token: voterToken,
          nickname,
          comment,
          emoji_ids: selectedOrder,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok || !data.ok) {
        throw new Error(data.error || `서버 오류 (${res.status})`);
      }

      hasSubmitted = true;
      updateSelectionUI();
      if (data.summary && typeof data.summary.total_submissions === "number") {
        els.participantsBadge.textContent = `${data.summary.total_submissions.toLocaleString()}명 참여`;
        els.participantsBadge.classList.remove("hidden");
      }

      els.submitSuccess.textContent = data.updated
        ? "기존 제출 내역이 새로운 선택으로 수정되었습니다! 감사합니다."
        : "설문이 정상적으로 제출되었습니다! 참여해 주셔서 감사합니다. (나중에 다시 수정할 수도 있습니다.)";
      els.submitSuccess.classList.remove("hidden");
      showToast(data.updated ? "제출 내용이 수정되었습니다!" : "설문이 제출되었습니다!");
    } catch (err) {
      els.submitError.textContent = `제출 실패: ${err.message}`;
      els.submitError.classList.remove("hidden");
    } finally {
      els.confirmSubmitBtn.disabled = false;
      els.confirmSubmitBtn.textContent = hasSubmitted ? "수정 제출하기" : "제출하기";
    }
  }

  async function syncServerState() {
    try {
      const [statsRes, myRes] = await Promise.all([
        fetch("/api/stats"),
        fetch(`/api/my-vote?voter_token=${encodeURIComponent(voterToken)}`),
      ]);
      if (statsRes.ok) {
        const st = await statsRes.json();
        if (typeof st.total_submissions === "number") {
          els.participantsBadge.textContent = `${st.total_submissions.toLocaleString()}명 참여`;
          els.participantsBadge.classList.remove("hidden");
        }
      }
      if (myRes.ok) {
        const mine = await myRes.json();
        if (mine.found) {
          hasSubmitted = true;
          if (selectedOrder.length === 0 && Array.isArray(mine.emoji_ids)) {
            selectedOrder = mine.emoji_ids.filter((id) => itemById.has(id));
            selectedSet = new Set(selectedOrder);
            saveSelection();
          }
          if (mine.nickname && !els.nicknameInput.value) els.nicknameInput.value = mine.nickname;
          if (mine.comment && !els.commentInput.value) els.commentInput.value = mine.comment;
          updateSelectionUI();
          applyFilters();
        }
      }
    } catch {
      // Static preview without API server
    }
  }

  function bindEvents() {
    document.querySelectorAll(".tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        currentTab = btn.dataset.tab;
        applyFilters();
      });
    });

    document.querySelectorAll(".macro-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".macro-chip").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        currentMacro = btn.dataset.macro;
        // Clear specific category dropdown when switching macro filter
        if (currentCategory) {
          currentCategory = "";
          els.categorySelect.value = "";
        }
        applyFilters();
      });
    });

    let searchTimer = null;
    els.searchInput.addEventListener("input", () => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        currentSearch = els.searchInput.value;
        applyFilters();
      }, 100);
    });

    els.categorySelect.addEventListener("change", () => {
      currentCategory = els.categorySelect.value;
      if (currentCategory && currentMacro) {
        currentMacro = "";
        document.querySelectorAll(".macro-chip").forEach((b) =>
          b.classList.toggle("active", b.dataset.macro === "")
        );
      }
      applyFilters();
    });

    els.gradeSelect.addEventListener("change", () => {
      currentGrade = els.gradeSelect.value;
      applyFilters();
    });

    if (els.groupSelect) {
      els.groupSelect.value = currentGroup;
      els.groupSelect.addEventListener("change", () => {
        currentGroup = els.groupSelect.value;
        collapsedGroups.clear();
        applyFilters();
      });
    }

    if (els.sortSelect) {
      els.sortSelect.value = currentSort;
      els.sortSelect.addEventListener("change", () => {
        currentSort = els.sortSelect.value;
        applyFilters();
      });
    }

    els.collapseAllBtn.addEventListener("click", () => {
      const allCollapsed = renderedGroups.every((g) => collapsedGroups.has(g.key));
      if (allCollapsed) {
        collapsedGroups.clear();
      } else {
        for (const g of renderedGroups) collapsedGroups.add(g.key);
      }
      applyFilters();
    });

    if (els.animModeBtn) {
      els.animModeBtn.addEventListener("click", () => {
        animAutoplay = !animAutoplay;
        els.animModeBtn.textContent = animAutoplay ? "움짤: 자동 재생" : "움짤: 호버 재생";
        const stages = els.container.querySelectorAll(".card-stage[data-anim-src]");
        if (animAutoplay) {
          stages.forEach((st) => animObserver.observe(st));
        } else {
          stages.forEach((st) => {
            animObserver.unobserve(st);
            deactivateCardAnim(st);
          });
        }
      });
    }

    document.querySelectorAll(".size-toggle button").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".size-toggle button").forEach((b) => b.classList.remove("active"));
        btn.classList.add("active");
        els.container.className = `emoji-container size-${btn.dataset.size}`;
      });
    });

    els.bgToggleBtn.addEventListener("click", () => {
      const isLight = document.body.classList.toggle("light-cards");
      els.bgToggleBtn.textContent = isLight ? "배경: 라이트" : "배경: 다크";
    });

    if (els.mobileFilterBtn && els.mobileCollapsible) {
      els.mobileFilterBtn.addEventListener("click", () => {
        els.mobileCollapsible.classList.toggle("open");
        updateMobileFilterButton();
      });
    }

    els.clearBtn.addEventListener("click", () => {
      if (!selectedOrder.length) return;
      if (!window.confirm(`선택한 ${selectedOrder.length}개를 모두 초기화할까요?`)) return;
      selectedOrder = [];
      selectedSet.clear();
      saveSelection();
      updateSelectionUI();
      applyFilters();
      showToast("선택을 초기화했습니다.");
    });

    els.reviewBtn.addEventListener("click", openSubmitModal);
    els.openSubmitBtn.addEventListener("click", openSubmitModal);

    els.zoomSelectBtn.addEventListener("click", () => {
      if (currentZoomId) toggleSelect(currentZoomId);
    });

    els.copyIdsBtn.addEventListener("click", copySelectionToClipboard);
    els.confirmSubmitBtn.addEventListener("click", submitVote);

    if (els.openUploadBtn) {
      els.openUploadBtn.addEventListener("click", openUploadModal);
    }
    if (els.uploadDropzone) {
      els.uploadDropzone.addEventListener("click", (e) => {
        if (e.target === els.uploadChangeBtn) return;
        els.uploadFileInput.click();
      });
      els.uploadDropzone.addEventListener("dragover", (e) => {
        e.preventDefault();
        els.uploadDropzone.classList.add("dragover");
      });
      els.uploadDropzone.addEventListener("dragleave", () => {
        els.uploadDropzone.classList.remove("dragover");
      });
      els.uploadDropzone.addEventListener("drop", (e) => {
        e.preventDefault();
        els.uploadDropzone.classList.remove("dragover");
        const f = e.dataTransfer?.files?.[0];
        if (f) handleUploadFile(f);
      });
    }
    if (els.uploadChangeBtn) {
      els.uploadChangeBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        els.uploadFileInput.click();
      });
    }
    if (els.uploadFileInput) {
      els.uploadFileInput.addEventListener("change", () => {
        const f = els.uploadFileInput.files?.[0];
        if (f) handleUploadFile(f);
      });
    }
    if (els.uploadCharSelect) {
      els.uploadCharSelect.addEventListener("change", () => {
        const isCustom = els.uploadCharSelect.value === "__custom__";
        els.uploadCharCustom.classList.toggle("hidden", !isCustom);
        const selOpt = els.uploadCharSelect.options[els.uploadCharSelect.selectedIndex];
        const eng = selOpt?.dataset?.eng || "";
        const curSlug = els.uploadSlugInput.value.trim();
        if (eng && (!curSlug || curSlug === uploadLastAutoPrefix)) {
          uploadLastAutoPrefix = `${eng}_`;
          els.uploadSlugInput.value = uploadLastAutoPrefix;
        }
        updateUploadLivePreview();
      });
    }
    if (els.uploadCharCustom) {
      els.uploadCharCustom.addEventListener("input", updateUploadLivePreview);
    }
    if (els.uploadDnInput) {
      els.uploadDnInput.addEventListener("input", updateUploadLivePreview);
    }
    if (els.uploadSlugInput) {
      els.uploadSlugInput.addEventListener("input", updateUploadLivePreview);
    }
    if (els.cropZoomSlider) {
      els.cropZoomSlider.addEventListener("input", () => setCropZoom(els.cropZoomSlider.value, true));
    }
    if (els.cropSnapBtn) {
      els.cropSnapBtn.addEventListener("click", () => {
        cropState.snapLock = !cropState.snapLock;
        updateCropSnapUI();
        clampCropState(false);
        renderCropViewport();
      });
    }
    if (els.cropCoverBtn) {
      els.cropCoverBtn.addEventListener("click", () => {
        if (!cropState.naturalW || !cropState.naturalH) return;
        cropState.snapLock = true;
        cropState.offsetX = 0;
        cropState.offsetY = 0;
        cropState.zoom = getCropCoverZoom();
        updateCropSnapUI();
        renderCropViewport();
      });
    }
    if (els.cropContainBtn) {
      els.cropContainBtn.addEventListener("click", () => {
        cropState.snapLock = false;
        cropState.offsetX = 0;
        cropState.offsetY = 0;
        cropState.zoom = 1.0;
        updateCropSnapUI();
        renderCropViewport();
      });
    }
    if (els.cropCenterBtn) {
      els.cropCenterBtn.addEventListener("click", () => {
        cropState.offsetX = 0;
        cropState.offsetY = 0;
        renderCropViewport();
      });
    }
    if (els.cropBgBtn && els.cropViewport) {
      els.cropBgBtn.addEventListener("click", () => {
        els.cropViewport.classList.toggle("light-bg");
      });
    }
    if (els.cropViewport) {
      els.cropViewport.addEventListener("pointerdown", (e) => {
        if (!cropState.file) return;
        cropState.dragging = true;
        cropState.pointerId = e.pointerId;
        cropState.startX = e.clientX;
        cropState.startY = e.clientY;
        cropState.startOffX = cropState.offsetX;
        cropState.startOffY = cropState.offsetY;
        els.cropViewport.classList.add("dragging");
        try {
          els.cropViewport.setPointerCapture(e.pointerId);
        } catch {}
      });
      els.cropViewport.addEventListener("pointermove", (e) => {
        if (!cropState.dragging) return;
        const V = getCropViewportSize();
        const dx = (e.clientX - cropState.startX) / V;
        const dy = (e.clientY - cropState.startY) / V;
        cropState.offsetX = cropState.startOffX + dx;
        cropState.offsetY = cropState.startOffY + dy;
        clampCropState(true);
        renderCropViewport();
      });
      const endDrag = () => {
        if (!cropState.dragging) return;
        cropState.dragging = false;
        els.cropViewport.classList.remove("dragging");
      };
      els.cropViewport.addEventListener("pointerup", endDrag);
      els.cropViewport.addEventListener("pointercancel", endDrag);
      els.cropViewport.addEventListener(
        "wheel",
        (e) => {
          if (!cropState.file) return;
          e.preventDefault();
          const { cover } = getCropZoomBounds();
          const step = (cropState.snapLock ? cover : 1.0) * 0.1;
          const delta = e.deltaY < 0 ? step : -step;
          setCropZoom(cropState.zoom + delta, true);
        },
        { passive: false }
      );
    }
    if (els.confirmUploadBtn) {
      els.confirmUploadBtn.addEventListener("click", submitCustomEmoji);
    }

    document.querySelectorAll("[data-close]").forEach((el) => {
      el.addEventListener("click", () => closeModal(el.dataset.close));
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        closeModal("zoom-modal");
        closeModal("submit-modal");
        closeModal("upload-modal");
      }
    });
  }

  async function init() {
    applyConfig();
    bindEvents();

    try {
      let res = await fetch("/api/catalog", { cache: "no-store" });
      if (!res.ok) {
        res = await fetch("data/emojis.json");
      }
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();

      catalogClientVersion = data.client?.version || "?";
      spriteMeta = data.sprites || null;
      baseCategories = (data.categories || []).filter((c) => c.key !== "CustomUpload");

      allItems = data.items.map((it) => ({
        ...it,
        _search: buildSearchString(it),
      }));
      itemById = new Map(allItems.map((it) => [it.id, it]));

      refreshCatalogCounts();
      populateCategories(data.categories || []);
      loadSelection();
      updateSelectionUI();
      applyFilters();
      await syncServerState();
    } catch (err) {
      els.resultStatus.textContent = `이모티콘 데이터를 불러오지 못했습니다: ${err.message}`;
      els.emptyState.textContent = "서버가 실행 중인지 확인해 주세요. (start_survey.bat)";
      els.emptyState.classList.remove("hidden");
    }
  }

  init();
})();
