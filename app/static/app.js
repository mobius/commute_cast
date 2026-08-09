const $ = (selector) => document.querySelector(selector);

const themeColor = document.querySelector('meta[name="theme-color"]');

function setTheme(theme) {
  const selected = theme === "dark" ? "dark" : "light";
  document.documentElement.dataset.theme = selected;
  localStorage.setItem("commute-cast-theme", selected);
  themeColor?.setAttribute("content", selected === "dark" ? "#101713" : "#f4efe6");
  document.querySelectorAll("[data-theme-toggle]").forEach((button) => {
    const next = selected === "dark" ? "浅色" : "深色";
    button.textContent = next;
    button.setAttribute("aria-label", `切换为${next}模式`);
    button.setAttribute("aria-pressed", String(selected === "dark"));
  });
}

function setVoiceStatus(message, phase = "idle") {
  $("#voiceStatusText").textContent = message;
  const labels = {
    idle: "讨论未激活",
    activating: "讨论激活中",
    active: "讨论已激活",
    listening: "正在倾听",
    transforming: "AI 正在生成回答",
    answering: "AI 正在回答",
    error: "讨论发生错误",
  };
  const icon = $("#discussionStatusIcon");
  icon.dataset.phase = phase;
  icon.setAttribute("aria-label", labels[phase] || labels.idle);
}

function setVoiceButtonLabel(label) {
  const labelElement = $("#voiceButton .voice-button-label");
  if (labelElement) labelElement.textContent = label;
}

function savedSpeed(key) {
  const value = Number(localStorage.getItem(key) || 1);
  return [0.75, 1, 1.25, 1.5, 1.75, 2].includes(value) ? value : 1;
}

function initializePlaybackSpeeds() {
  const podcastRate = savedSpeed("commute-cast-podcast-speed");
  const assistantRate = savedSpeed("commute-cast-assistant-speed");
  setSpeedButton($("#podcastSpeed"), podcastRate, "节目");
  setSpeedButton($("#assistantSpeed"), assistantRate, "讨论");
  $("#podcastPlayer").playbackRate = podcastRate;
  $("#assistantAudio").playbackRate = assistantRate;
}

function setSpeedButton(button, rate, label) {
  button.dataset.rate = String(rate);
  button.textContent = `${label} ${rate}×`;
}

function cycleSpeed(button, storageKey, audio, label) {
  const rates = [0.75, 1, 1.25, 1.5, 1.75, 2];
  const current = Number(button.dataset.rate || 1);
  const rate = rates[(rates.indexOf(current) + 1) % rates.length];
  audio.playbackRate = rate;
  localStorage.setItem(storageKey, String(rate));
  setSpeedButton(button, rate, label);
}

const state = {
  currentEpisode: null,
  peer: null,
  channel: null,
  mic: null,
  contextTimer: null,
  realtimeConfigured: false,
  realtimeProvider: "",
  realtimeSocket: null,
  realtimeInputContext: null,
  realtimeInputProcessor: null,
  realtimeInputSource: null,
  realtimeInputMute: null,
  realtimeOutputContext: null,
  realtimeAudioSources: new Set(),
  realtimeNextAudioTime: 0,
  realtimeResponseActive: false,
  realtimeAudioDone: false,
  realtimeInputSpeaking: false,
  realtimeActiveTurnIndex: -1,
  realtimeDraftAnswer: "",
  realtimeTextDraft: "",
  realtimeAudioTranscriptDraft: "",
  realtimeSawAudioTranscript: false,
  realtimeSessionReady: false,
  realtimeFallbackNotice: "",
  localRecorder: null,
  localChunks: [],
  localMic: null,
  localAudioContext: null,
  vadFrame: null,
  vadSpeaking: false,
  vadLastVoiceAt: 0,
  vadSpeechStartedAt: 0,
  vadNoiseFloor: 0,
  vadThreshold: 0.05,
  vadCalibrationUntil: 0,
  voiceSessionActive: false,
  voiceBusy: false,
  assistantPlaying: false,
  assistantPlaybackResolver: null,
  voiceTurnSequence: 0,
  activeVoiceTurn: 0,
  voiceRequestController: null,
  vadCandidateStartedAt: 0,
  vadCandidateLastVoiceAt: 0,
  resumeAfterDiscussion: false,
  discussionResumeTimer: null,
  subtitleCues: [],
  contentMode: "subtitles",
  discussionTurns: [],
  activeSubtitle: -1,
  activeWord: -1,
  episodes: new Map(),
  recommendationDates: [],
  currentRecommendationDate: null,
  today: null,
  chapters: [],
  activeChapter: -1,
  workingsets: [],
  workingsetOperationId: null,
  workingsetPollTimer: null,
};

async function api(path, options = {}) {
  const response = await fetch(path, options);
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try { detail = (await response.json()).detail || detail; } catch (_) {}
    throw new Error(detail);
  }
  return response.json();
}

function escapeHtml(value = "") {
  const div = document.createElement("div");
  div.textContent = value;
  return div.innerHTML;
}

const workingSetStatusLabels = {
  idle: "稳定",
  switching: "切换中",
  queued: "排队中",
  running: "执行中",
  active: "已激活",
  failed: "失败",
  restored: "已恢复",
  interrupted: "已中断",
};

function workingsetNotice(message, kind = "") {
  const notice = $("#workingsetNotice");
  notice.hidden = !message;
  notice.className = `notice ${kind}`.trim();
  notice.textContent = message || "";
}

function workingSetServiceSummary(service) {
  const placement = (service.nodes || []).join(", ");
  const model = service.model || "未指定模型";
  const lora = service.lora ? ` · ${service.lora}` : "";
  return `${service.engine || "existing"} · ${model}${lora} · ${placement || "未分配节点"}`;
}

function renderWorkingsets(data) {
  state.workingsets = data.workingsets || [];
  $("#workingsetExecutionMode").textContent = `执行器：${data.execution_mode || "unknown"}`;
  const active = state.workingsets.find((item) => item.id === data.active_id);
  $("#activeWorkingsetName").textContent = active?.name || data.active_id || "暂无 active 工作集";
  $("#activeWorkingsetMeta").textContent = active
    ? `${active.node_count} 台节点 · ${active.service_count} 个服务 · ${workingSetStatusLabels[data.status] || data.status}`
    : "控制面尚未记录 active 工作集";
  $("#activeWorkingsetDescription").textContent = active?.description || "—";

  const list = $("#workingsetsList");
  if (!state.workingsets.length) {
    list.innerHTML = '<div class="empty-state">没有配置工作集。</div>';
    return;
  }
  list.innerHTML = state.workingsets.map((item) => `
    <article class="workingset-card${item.active ? " active" : ""}">
      <div class="workingset-card-heading">
        <div>
          <p class="eyebrow">${item.active ? "ACTIVE" : "AVAILABLE"}</p>
          <h3>${escapeHtml(item.name)}</h3>
        </div>
        <span class="workingset-badge">${item.node_count} 节点</span>
      </div>
      <p>${escapeHtml(item.description || "")}</p>
      <div class="workingset-services">
        ${(item.services || []).map((service) => `<span>${escapeHtml(workingSetServiceSummary(service))}</span>`).join("")}
      </div>
      <div class="workingset-card-footer">
        <small>${escapeHtml((item.mode || "all_nodes") === "all_nodes" ? "整组切换" : item.mode)}</small>
        ${item.active
          ? '<button class="secondary-button" type="button" disabled>当前 active</button>'
          : `<button class="primary-button workingset-switch" type="button" data-workingset-id="${escapeHtml(item.id)}">切换到此方案</button>`}
      </div>
    </article>
  `).join("");
  list.querySelectorAll(".workingset-switch").forEach((button) => {
    button.addEventListener("click", () => switchWorkingset(button.dataset.workingsetId));
  });
}

async function loadWorkingsets() {
  try {
    const data = await api("/api/workingsets");
    renderWorkingsets(data);
  } catch (error) {
    workingsetNotice(`工作集状态读取失败：${error.message}`, "error");
  }
}

function renderWorkingsetOperation(operation) {
  if (!operation) return;
  state.workingsetOperationId = operation.id;
  const target = state.workingsets.find((item) => item.id === operation.target_id);
  $("#workingsetOperation").hidden = false;
  $("#workingsetOperationTitle").textContent = target?.name || operation.target_id;
  $("#workingsetOperationStatus").textContent = workingSetStatusLabels[operation.status] || operation.status;
  $("#workingsetOperationProgress").style.width = `${Math.max(0, Math.min(100, operation.progress || 0))}%`;
  $("#workingsetOperationMessage").textContent = operation.error
    ? `${operation.message}：${operation.error}`
    : operation.message || "—";
  $("#workingsetOperationEvents").innerHTML = (operation.events || []).slice(-6).reverse().map((event) => `
    <div class="operation-event">
      <span>${escapeHtml(workingSetStatusLabels[event.status] || event.status)}</span>
      <strong>${escapeHtml(event.message)}</strong>
      <small>${escapeHtml(event.phase)}</small>
    </div>
  `).join("");
  const canRollback = operation.status === "active" && Boolean(operation.previous_id);
  $("#rollbackWorkingset").hidden = !canRollback;
  $("#rollbackWorkingset").dataset.operationId = operation.id;
}

async function pollWorkingsetOperation(operationId) {
  if (state.workingsetPollTimer) window.clearTimeout(state.workingsetPollTimer);
  try {
    const operation = await api(`/api/workingset-operations/${encodeURIComponent(operationId)}`);
    renderWorkingsetOperation(operation);
    if (["active", "failed", "restored", "interrupted"].includes(operation.status)) {
      await loadWorkingsets();
      return;
    }
    state.workingsetPollTimer = window.setTimeout(() => pollWorkingsetOperation(operationId), 800);
  } catch (error) {
    workingsetNotice(`切换进度读取失败：${error.message}`, "error");
  }
}

async function switchWorkingset(workingsetId) {
  const target = state.workingsets.find((item) => item.id === workingsetId);
  if (!target) return;
  workingsetNotice("正在执行切换前预检查…");
  try {
    const validation = await api(`/api/workingsets/${encodeURIComponent(workingsetId)}/validate`, { method: "POST" });
    if (!validation.ok) {
      workingsetNotice(`预检查未通过：${validation.errors.join("；")}`, "error");
      return;
    }
    const confirmed = window.confirm(
      `确定切换到“${target.name}”吗？这会停止当前工作集，并等待目标工作集完成 warm-up。`,
    );
    if (!confirmed) {
      workingsetNotice("已取消切换。");
      return;
    }
    const operation = await api(`/api/workingsets/${encodeURIComponent(workingsetId)}/switch`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ confirm: true }),
    });
    workingsetNotice("");
    renderWorkingsetOperation(operation);
    await pollWorkingsetOperation(operation.id);
  } catch (error) {
    workingsetNotice(`切换请求失败：${error.message}`, "error");
  }
}

function duration(seconds) {
  if (!seconds) return "未知时长";
  return `${Math.ceil(seconds / 60)} 分钟`;
}

async function loadStatus() {
  try {
    const [health, config] = await Promise.all([api("/api/health"), api("/api/config/public")]);
    $("#schedule").textContent = `每天 ${config.daily_time} · ${config.timezone}`;
    state.realtimeConfigured = config.realtime_configured;
    state.realtimeProvider = config.realtime_provider || "";
    $("#clusterModel").textContent = health.llm.model;
    $("#clusterDot").className = `status-dot ${health.llm.ok ? "ok" : "bad"}`;
    $("#clusterStatus").textContent = health.llm.ok ? "spark0 + spark1 在线" : "本地模型暂不可达";
    if (!config.realtime_configured) {
      $("#voiceButton").disabled = true;
      setVoiceStatus("本地语音节点未配置。", "error");
    } else if (state.realtimeProvider === "stepfun") {
      setVoiceStatus("播放过程中可随时进行 StepFun 双向讨论。", "idle");
    }
  } catch (error) {
    $("#clusterDot").className = "status-dot bad";
    $("#clusterStatus").textContent = "服务状态读取失败";
  }
}

function cardTemplate(item) {
  const highlights = item.highlights.map((h) => `<span class="highlight">${escapeHtml(h)}</span>`).join("");
  return `
    <article class="episode-card">
      <div>
        <div class="episode-meta">${escapeHtml(item.podcast_title)} · ${duration(item.duration_seconds)} · ${Math.round(item.score * 100)}% MATCH</div>
        <h3>${escapeHtml(item.title)}</h3>
        <p>${escapeHtml(item.reason)}</p>
        ${highlights ? `<div class="highlights">${highlights}</div>` : ""}
      </div>
      <button class="play-button" data-episode-id="${item.id}">播放这一期</button>
    </article>`;
}

function updateDateNavigation() {
  const index = state.recommendationDates.indexOf(state.currentRecommendationDate);
  $("#previousDay").disabled = index <= 0;
  $("#nextDay").disabled = index < 0 || index >= state.recommendationDates.length - 1;
  $("#datePosition").textContent = index >= 0
    ? `${index + 1} / ${state.recommendationDates.length}`
    : "暂无历史";
}

async function loadRecommendationDates(preferredDate = null) {
  const data = await api("/api/recommendations/dates");
  state.today = data.today;
  state.recommendationDates = [...data.dates].reverse();
  const target = preferredDate && state.recommendationDates.includes(preferredDate)
    ? preferredDate
    : (state.recommendationDates.includes(data.today)
      ? data.today
      : state.recommendationDates.at(-1) || data.today);
  await loadRecommendations(target);
}

async function loadRecommendations(date = state.currentRecommendationDate) {
  const container = $("#recommendations");
  try {
    const query = date ? `?date=${encodeURIComponent(date)}` : "";
    const data = await api(`/api/recommendations/today${query}`);
    state.currentRecommendationDate = data.date;
    $("#todayTitle").textContent = data.date === data.today ? "今日推荐" : `${data.date} 的推荐`;
    updateDateNavigation();
    if (!data.recommendations.length) {
      container.innerHTML = `<div class="empty-state">这一天没有保存的推荐。</div>`;
      return;
    }
    state.episodes = new Map(data.recommendations.map((item) => [String(item.id), item]));
    container.innerHTML = data.recommendations.map(cardTemplate).join("");
    container.querySelectorAll(".play-button").forEach((button) => {
      button.addEventListener("click", () => {
        const episode = state.episodes.get(button.dataset.episodeId);
        if (episode) selectEpisode(episode);
      });
    });
  } catch (error) {
    container.innerHTML = `<div class="empty-state">读取失败：${escapeHtml(error.message)}</div>`;
  }
}

async function selectEpisode(item) {
  stopVoice();
  state.currentEpisode = item;
  document.body.classList.add("player-mode");
  $("#playerDock").hidden = false;
  $("#playerPodcast").textContent = item.podcast_title;
  $("#playerTitle").textContent = item.title;
  $("#playerImage").src = item.image_url || "/static/icon.svg";
  $("#podcastPlayer").src = item.audio_url;
  $("#podcastPlayer").playbackRate = Number($("#podcastSpeed").dataset.rate);
  resetSubtitles();
  resetDiscussion();
  resetChapters();
  $("#podcastPlayer").play().catch(() => {});
  if (!history.state?.player) history.pushState({ player: true }, "", `#episode-${item.id}`);
  await sendFeedback("play");
  if (item.has_transcript) {
    loadTranscript(item.id);
  } else if (state.realtimeConfigured) {
    prepareTranscript(item.id);
  } else {
    showSubtitleMessage("这期节目没有可用字幕");
  }
}

function exitPlayer({ fromHistory = false } = {}) {
  if (!state.currentEpisode) return;
  stopVoice();
  $("#podcastPlayer").pause();
  document.body.classList.remove("player-mode");
  $("#playerDock").hidden = true;
  state.currentEpisode = null;
  if (!fromHistory && history.state?.player) history.back();
}

function resetSubtitles() {
  state.subtitleCues = [];
  state.activeSubtitle = -1;
  state.activeWord = -1;
  showSubtitleMessage("正在准备字幕…");
}

function resetDiscussion() {
  state.discussionTurns = [];
  $("#discussionTranscript").innerHTML = '<span class="subtitle-placeholder">开始讨论后，这里会显示你和 AI 的对话。</span>';
  setContentMode("subtitles");
}

function scrollDiscussionToLatest(behavior = "smooth") {
  const view = $("#discussionTranscript");
  requestAnimationFrame(() => {
    requestAnimationFrame(() => {
      view.scrollTo({ top: view.scrollHeight, behavior });
    });
  });
}

function setContentMode(mode) {
  state.contentMode = mode === "discussion" ? "discussion" : "subtitles";
  const showingDiscussion = state.contentMode === "discussion";
  $("#podcastTranscript").hidden = showingDiscussion;
  $("#discussionTranscript").hidden = !showingDiscussion;
  $("#subtitleButton").textContent = showingDiscussion ? "讨论" : "字幕";
  $("#subtitleButton").setAttribute("aria-pressed", String(!showingDiscussion));
  $("#subtitleButton").setAttribute(
    "aria-label",
    showingDiscussion ? "当前显示讨论，点击切换到字幕" : "当前显示字幕，点击切换到讨论",
  );
  if (showingDiscussion) scrollDiscussionToLatest();
}

function renderDiscussion() {
  const view = $("#discussionTranscript");
  if (!state.discussionTurns.length) {
    view.innerHTML = '<span class="subtitle-placeholder">还没有讨论内容。</span>';
    return;
  }
  view.innerHTML = state.discussionTurns.map((turn, index) => `
    <section class="discussion-turn${index === state.discussionTurns.length - 1 ? " active" : ""}">
      <div class="discussion-line user"><small>你</small><p>${escapeHtml(turn.question || "正在识别…")}</p></div>
      <div class="discussion-line assistant"><small>AI</small><p>${escapeHtml(turn.answer || "正在回答…")}</p></div>
    </section>
  `).join("");
  scrollDiscussionToLatest();
}

function resetChapters() {
  state.chapters = [];
  state.activeChapter = -1;
  $("#previousCue").disabled = true;
  $("#nextCue").disabled = true;
  $("#chapterInfo").innerHTML = "<small>CHAPTER</small><strong>正在准备语义章节…</strong><span>DeepSeek 将按实际话题转折生成章节总结。</span>";
}

function showSubtitleMessage(message) {
  $("#podcastTranscript").innerHTML = `<span class="subtitle-placeholder">${escapeHtml(message)}</span>`;
}

function parseTranscript(text) {
  const maxCueChars = 120;
  const maxCueSeconds = 30;
  const fragments = [];
  const pattern = /^\[(\d+):(\d{2})(?:\.(\d+))?\]\s*(?:\{(host\d+)\}\s*)?(.+)$/;
  let activeSpeaker = "";
  for (const line of text.split(/\r?\n/)) {
    const match = line.trim().match(pattern);
    if (!match) continue;
    if (match[4]) activeSpeaker = match[4];
    fragments.push({
      start: Number(match[1]) * 60 + Number(match[2]) + Number(`0.${match[3] || 0}`),
      speaker: activeSpeaker,
      text: match[5],
    });
  }
  const boundedFragments = fragments.flatMap((fragment, index) => {
    const chunks = [];
    let remaining = fragment.text.trim();
    while (remaining.length > maxCueChars) {
      const window = remaining.slice(0, maxCueChars + 1);
      const candidates = ["。", "！", "？", ".", "!", "?", "；", ";", "，", ",", " "]
        .map((mark) => window.lastIndexOf(mark));
      let cut = Math.max(...candidates);
      if (cut < maxCueChars / 2) cut = maxCueChars;
      else if (window[cut] !== " ") cut += 1;
      chunks.push(remaining.slice(0, cut).trim());
      remaining = remaining.slice(cut).trim();
    }
    if (remaining) chunks.push(remaining);
    if (chunks.length === 1) return [{ ...fragment, text: chunks[0] }];
    const nextStart = fragments[index + 1]?.start;
    const availableDuration = Math.max(
      chunks.length,
      Number.isFinite(nextStart) ? nextStart - fragment.start : chunks.length * 3,
    );
    return chunks.map((chunk, chunkIndex) => ({
      ...fragment,
      start: fragment.start + availableDuration * chunkIndex / chunks.length,
      text: chunk,
    }));
  });
  const cues = [];
  const endsSentence = (value) => /[。！？.!?][”’"')\]】]*$/.test(value.trim());
  for (const fragment of boundedFragments) {
    const current = cues.at(-1);
    const combinedLength = current ? current.text.length + fragment.text.length + 1 : 0;
    const combinedDuration = current ? fragment.start - current.start : 0;
    if (
      current
      && current.speaker === fragment.speaker
      && !endsSentence(current.text)
      && combinedLength <= maxCueChars
      && combinedDuration <= maxCueSeconds
    ) {
      const separator = /^[，。！？,.!?;；:：]/.test(fragment.text) ? "" : " ";
      current.text += `${separator}${fragment.text}`;
    } else {
      cues.push({ ...fragment });
    }
  }
  return cues.map((cue, index) => ({
    ...cue,
    end: cues[index + 1]?.start ?? Number.POSITIVE_INFINITY,
  }));
}

function renderTranscript(text) {
  state.subtitleCues = parseTranscript(text);
  state.activeSubtitle = -1;
  state.activeWord = -1;
  const view = $("#podcastTranscript");
  if (!state.subtitleCues.length) {
    view.innerHTML = `<span class="subtitle-cue">${escapeHtml(text || "字幕为空")}</span>`;
    return;
  }
  view.innerHTML = state.subtitleCues.map((cue, index) => {
    const minute = String(Math.floor(cue.start / 60)).padStart(2, "0");
    const second = String(Math.floor(cue.start % 60)).padStart(2, "0");
    const tokens = cue.text.match(/[\p{Script=Han}]|[A-Za-z0-9]+(?:['’][A-Za-z]+)?|\s+|[^\s]/gu) || [cue.text];
    const wordCount = tokens.filter((token) => /[\p{L}\p{N}]/u.test(token)).length;
    let wordIndex = 0;
    const words = tokens.map((token) => {
      if (!/[\p{L}\p{N}]/u.test(token)) return escapeHtml(token);
      const current = wordIndex++;
      return `<span class="subtitle-word" data-word="${current}" data-word-count="${wordCount}">${escapeHtml(token)}</span>`;
    }).join("");
    const speaker = cue.speaker ? `<span class="subtitle-speaker">${escapeHtml(cue.speaker)}</span>` : "";
    return `<span class="subtitle-cue" data-cue="${index}"><span class="subtitle-time">${minute}:${second}${speaker}</span><span class="subtitle-text">${words}</span></span>`;
  }).join("");
  syncSubtitle();
}

function syncSubtitle() {
  if (!state.subtitleCues.length) return;
  const current = $("#podcastPlayer").currentTime || 0;
  const index = state.subtitleCues.findIndex((cue) => current >= cue.start && current < cue.end);
  if (index < 0) {
    syncChapter();
    return;
  }
  if (index !== state.activeSubtitle) {
    const transcript = $("#podcastTranscript");
    transcript.querySelectorAll(".subtitle-cue").forEach((line, lineIndex) => {
      const offset = lineIndex - index;
      const distance = Math.abs(offset);
      line.classList.toggle("visible", offset >= -2 && offset <= 3);
      line.classList.toggle("active", distance === 0);
      line.classList.toggle("near-1", distance === 1);
      line.classList.toggle("near-2", distance === 2);
      line.classList.toggle("near-3", offset === 3);
    });
    transcript.querySelectorAll(".subtitle-word.current, .subtitle-word.spoken").forEach((word) => {
      word.classList.remove("current", "spoken");
    });
    state.activeWord = -1;
  }
  const active = $("#podcastTranscript").querySelector(`[data-cue="${index}"]`);
  if (index !== state.activeSubtitle) active?.scrollIntoView({ block: "center", behavior: "smooth" });
  state.activeSubtitle = index;
  syncChapter();
  const words = active?.querySelectorAll(".subtitle-word") || [];
  if (!words.length) return;
  const cue = state.subtitleCues[index];
  const fallbackEnd = cue.start + Math.max(2, words.length * 0.32);
  const end = Number.isFinite(cue.end) ? cue.end : ($("#podcastPlayer").duration || fallbackEnd);
  const progress = Math.max(0, Math.min(0.999, (current - cue.start) / Math.max(0.2, end - cue.start)));
  const wordIndex = Math.min(words.length - 1, Math.floor(progress * words.length));
  if (wordIndex === state.activeWord) return;
  words.forEach((word, position) => {
    word.classList.toggle("spoken", position < wordIndex);
    word.classList.toggle("current", position === wordIndex);
  });
  state.activeWord = wordIndex;
}

function syncChapter() {
  if (!state.chapters.length) return;
  const current = $("#podcastPlayer").currentTime || 0;
  let index = 0;
  state.chapters.forEach((chapter, chapterIndex) => {
    if (current >= chapter.start_seconds) index = chapterIndex;
  });
  if (index !== state.activeChapter) {
    state.activeChapter = index;
    const chapter = state.chapters[index];
    $("#chapterInfo").innerHTML = `<small>CHAPTER ${index + 1} / ${state.chapters.length}</small><strong>${escapeHtml(chapter.title)}</strong><span>${escapeHtml(chapter.summary)}</span>`;
  }
  $("#previousCue").disabled = index <= 0;
  $("#nextCue").disabled = index >= state.chapters.length - 1;
}

function jumpChapter(direction) {
  if (!state.chapters.length) return;
  const player = $("#podcastPlayer");
  let index = Math.max(0, state.activeChapter);
  if (direction < 0 && player.currentTime > state.chapters[index].start_seconds + 5) {
    player.currentTime = state.chapters[index].start_seconds;
  } else {
    index = Math.max(0, Math.min(state.chapters.length - 1, index + direction));
    player.currentTime = state.chapters[index].start_seconds;
  }
  syncChapter();
}

async function loadChapters(episodeId) {
  try {
    const result = await api(`/api/episodes/${episodeId}/chapters`);
    if (state.currentEpisode?.id !== episodeId) return;
    if (!result.available) {
      $("#chapterInfo").innerHTML = "<small>CHAPTER</small><strong>章节正在生成</strong><span>生成完成后重新进入本期即可查看。</span>";
      return;
    }
    state.chapters = result.chapters;
    state.activeChapter = -1;
    syncChapter();
  } catch (_) {}
}

async function loadTranscript(episodeId) {
  try {
    const result = await api(`/api/episodes/${episodeId}/transcript`);
    if (state.currentEpisode?.id !== episodeId) return;
    if (result.available) renderTranscript(result.transcript);
    else showSubtitleMessage("这期节目没有可用字幕");
    await loadChapters(episodeId);
  } catch (error) {
    if (state.currentEpisode?.id === episodeId) showSubtitleMessage(`字幕读取失败：${error.message}`);
  }
}

async function prepareTranscript(episodeId) {
  const voice = $("#voiceButton");
  voice.disabled = true;
  setVoiceStatus("这期没有随 RSS 提供逐字稿，Spark2 正在生成字幕…");
  showSubtitleMessage("Spark2 正在生成字幕，长节目需要等待几分钟…");
  try {
    const result = await api(`/api/episodes/${episodeId}/transcribe`, { method: "POST" });
    if (state.currentEpisode?.id !== episodeId) return;
    if (result.transcribed) {
      state.currentEpisode.has_transcript = 1;
      setVoiceStatus("字幕已准备好，可以基于完整内容讨论。");
      await loadTranscript(episodeId);
    } else {
      setVoiceStatus(`未生成逐字稿：${result.reason}。仍可根据节目简介讨论。`, "error");
      showSubtitleMessage(`未生成字幕：${result.reason}`);
    }
  } catch (error) {
    if (state.currentEpisode?.id === episodeId) setVoiceStatus(`逐字稿准备失败：${error.message}`, "error");
    if (state.currentEpisode?.id === episodeId) showSubtitleMessage(`字幕生成失败：${error.message}`);
  } finally {
    if (state.currentEpisode?.id === episodeId) voice.disabled = false;
  }
}

async function sendFeedback(action) {
  if (!state.currentEpisode) return;
  try {
    await api("/api/feedback", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        episode_id: state.currentEpisode.id,
        action,
        position_seconds: Math.floor($("#podcastPlayer").currentTime || 0),
      }),
    });
  } catch (_) {}
}

async function startVoice() {
  if (!state.currentEpisode) return;
  if (!window.isSecureContext) {
    setVoiceStatus("麦克风需要 HTTPS（localhost 除外）。请用文档中的 Caddy 地址打开。", "error");
    return;
  }
  const button = $("#voiceButton");
  button.disabled = true;
  setVoiceStatus("正在打开麦克风…", "activating");
  try {
    const mic = await navigator.mediaDevices.getUserMedia({
      audio: {
        channelCount: 1,
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      },
    });
    state.localMic = mic;
    state.voiceSessionActive = true;
    state.realtimeFallbackNotice = "";
    if (state.realtimeProvider === "stepfun") {
      try {
        await startStepFunRealtime(mic);
      } catch (error) {
        // A StepFun account can be configured correctly but still reject the
        // realtime handshake (for example, HTTP 402 quota_exceeded). Keep the
        // microphone session alive and fall back to the local Spark pipeline
        // instead of ending discussion before VAD can start.
        switchToLocalVoice(`StepFun 暂不可用（${error.message}）`);
      }
    } else {
      startVoiceActivityDetection(mic);
    }
    setVoiceButtonLabel("结束");
    button.classList.add("active");
    if (state.realtimeProvider !== "stepfun" && !state.realtimeFallbackNotice) {
      setVoiceStatus("正在等待你说话。检测到语音会自动暂停节目。", "active");
    }
  } catch (error) {
    stopVoice();
    setVoiceStatus(`无法开始语音讨论：${error.message}`, "error");
  } finally {
    button.disabled = false;
  }
}

function switchToLocalVoice(reason) {
  const mic = state.localMic;
  // Set the active transport before closing the socket so its onclose handler
  // doesn't recursively trigger another fallback.
  state.realtimeProvider = "local";
  state.realtimeFallbackNotice = reason;
  stopStepFunRealtime();
  if (!state.voiceSessionActive || !mic) return;
  // Once we fall back from Realtime, pause the podcast immediately. Browser
  // echo cancellation isn't reliable on every device, and keeping the player
  // running can make the local VAD treat the podcast itself as a question.
  startVoiceActivityDetection(mic, { pausePlayback: true });
  setVoiceStatus(`${reason}，已切换到本地语音；正在等待你说话。`, "active");
}

function bytesToBase64(bytes) {
  let result = "";
  const chunkSize = 0x8000;
  for (let index = 0; index < bytes.length; index += chunkSize) {
    result += String.fromCharCode(...bytes.subarray(index, Math.min(index + chunkSize, bytes.length)));
  }
  return btoa(result);
}

function base64ToBytes(value) {
  const binary = atob(value);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
  return bytes;
}

function downsampleAudio(input, inputRate, outputRate = 24000) {
  if (inputRate === outputRate) return input;
  const ratio = inputRate / outputRate;
  const outputLength = Math.max(1, Math.round(input.length / ratio));
  const output = new Float32Array(outputLength);
  for (let index = 0; index < outputLength; index += 1) {
    const sourceIndex = index * ratio;
    const left = Math.floor(sourceIndex);
    const right = Math.min(left + 1, input.length - 1);
    const weight = sourceIndex - left;
    output[index] = input[left] * (1 - weight) + input[right] * weight;
  }
  return output;
}

function encodePcm16(samples) {
  const bytes = new Uint8Array(samples.length * 2);
  const view = new DataView(bytes.buffer);
  for (let index = 0; index < samples.length; index += 1) {
    const clipped = Math.max(-1, Math.min(1, samples[index]));
    view.setInt16(index * 2, clipped < 0 ? clipped * 0x8000 : clipped * 0x7fff, true);
  }
  return bytesToBase64(bytes);
}

function sendRealtimeEvent(event) {
  if (state.realtimeSocket?.readyState === WebSocket.OPEN) {
    state.realtimeSocket.send(JSON.stringify(event));
  }
}

function ensureRealtimeOutputContext() {
  if (!state.realtimeOutputContext) {
    const AudioContextClass = window.AudioContext || window.webkitAudioContext;
    state.realtimeOutputContext = new AudioContextClass();
  }
  state.realtimeOutputContext.resume().catch(() => {});
  return state.realtimeOutputContext;
}

function maybeRealtimeOutputFinished() {
  if (!state.realtimeAudioDone || state.realtimeResponseActive || state.assistantPlaying) return;
  const hasAnswer = state.realtimeActiveTurnIndex >= 0
    && state.discussionTurns[state.realtimeActiveTurnIndex]?.answer;
  if (hasAnswer && state.voiceSessionActive) scheduleDiscussionResume();
}

function stopRealtimeAudioOutput() {
  for (const source of state.realtimeAudioSources) {
    try { source.stop(); } catch (_) {}
  }
  state.realtimeAudioSources.clear();
  state.realtimeNextAudioTime = 0;
  state.assistantPlaying = false;
}

function playRealtimePcm16(encoded) {
  const bytes = base64ToBytes(encoded);
  if (bytes.byteLength < 2) return;
  const context = ensureRealtimeOutputContext();
  const sampleCount = Math.floor(bytes.byteLength / 2);
  const buffer = context.createBuffer(1, sampleCount, 24000);
  const channel = buffer.getChannelData(0);
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  for (let index = 0; index < sampleCount; index += 1) {
    channel[index] = view.getInt16(index * 2, true) / 0x8000;
  }
  const source = context.createBufferSource();
  source.buffer = buffer;
  const rate = Number($("#assistantSpeed").dataset.rate || 1);
  source.playbackRate.value = rate;
  source.connect(context.destination);
  const startAt = Math.max(context.currentTime + 0.04, state.realtimeNextAudioTime || 0);
  state.realtimeNextAudioTime = startAt + (buffer.duration / rate);
  state.realtimeAudioSources.add(source);
  state.assistantPlaying = true;
  setVoiceStatus("AI 正在回答…", "answering");
  source.onended = () => {
    state.realtimeAudioSources.delete(source);
    state.assistantPlaying = state.realtimeAudioSources.size > 0;
    maybeRealtimeOutputFinished();
  };
  source.start(startAt);
}

function ensureRealtimeDiscussionTurn() {
  if (state.realtimeActiveTurnIndex >= 0 && state.discussionTurns[state.realtimeActiveTurnIndex]) {
    return state.discussionTurns[state.realtimeActiveTurnIndex];
  }
  state.discussionTurns.push({ question: "", answer: "" });
  state.realtimeActiveTurnIndex = state.discussionTurns.length - 1;
  return state.discussionTurns[state.realtimeActiveTurnIndex];
}

function handleRealtimeSpeechStarted() {
  if (state.realtimeInputSpeaking) return;
  state.realtimeInputSpeaking = true;
  state.voiceBusy = false;
  state.realtimeResponseActive = false;
  state.realtimeAudioDone = false;
  state.realtimeActiveTurnIndex = -1;
  state.realtimeDraftAnswer = "";
  state.realtimeTextDraft = "";
  state.realtimeAudioTranscriptDraft = "";
  state.realtimeSawAudioTranscript = false;
  if (state.assistantPlaying) {
    sendRealtimeEvent({ type: "response.cancel", event_id: `cancel-${Date.now()}` });
    stopRealtimeAudioOutput();
  }
  cancelDiscussionResume();
  if (!$("#podcastPlayer").paused) state.resumeAfterDiscussion = true;
  $("#podcastPlayer").pause();
  setContentMode("discussion");
  setVoiceStatus("正在聆听…", "listening");
}

function handleRealtimeEvent(event) {
  if (!event?.type) return;
  switch (event.type) {
    case "session.created":
    case "session.updated":
      state.realtimeSessionReady = true;
      setVoiceStatus("正在等待你说话。检测到语音会自动暂停节目。", "active");
      break;
    case "input_audio_buffer.speech_started":
      handleRealtimeSpeechStarted();
      break;
    case "input_audio_buffer.speech_stopped":
      state.realtimeInputSpeaking = false;
      state.voiceBusy = true;
      state.realtimeResponseActive = true;
      state.realtimeAudioDone = false;
      state.realtimeDraftAnswer = "";
      state.realtimeTextDraft = "";
      state.realtimeAudioTranscriptDraft = "";
      state.realtimeSawAudioTranscript = false;
      setVoiceStatus("正在理解你的问题…", "transforming");
      break;
    case "conversation.item.input_audio_transcription.completed": {
      const question = String(event.transcript || "").trim();
      if (!question) break;
      const turn = ensureRealtimeDiscussionTurn();
      turn.question = question;
      renderDiscussion();
      break;
    }
    case "response.audio_transcript.delta": {
      const turn = ensureRealtimeDiscussionTurn();
      if (!state.realtimeSawAudioTranscript) {
        state.realtimeSawAudioTranscript = true;
        state.realtimeAudioTranscriptDraft = "";
      }
      state.realtimeAudioTranscriptDraft += event.delta || "";
      turn.answer = state.realtimeAudioTranscriptDraft;
      state.realtimeDraftAnswer = turn.answer;
      renderDiscussion();
      break;
    }
    case "response.text.delta": {
      const turn = ensureRealtimeDiscussionTurn();
      // Some StepFun model variants emit text deltas instead of (or before)
      // audio transcript deltas. Do not duplicate text once audio transcription
      // has started.
      if (!state.realtimeSawAudioTranscript) {
        state.realtimeTextDraft += event.delta || "";
        turn.answer = state.realtimeTextDraft;
        renderDiscussion();
      }
      break;
    }
    case "response.audio.delta":
      state.realtimeAudioDone = false;
      playRealtimePcm16(event.delta);
      break;
    case "response.audio.done":
      state.realtimeAudioDone = true;
      maybeRealtimeOutputFinished();
      break;
    case "response.audio_transcript.done": {
      const transcript = String(event.transcript || "").trim();
      if (transcript) {
        const turn = ensureRealtimeDiscussionTurn();
        state.realtimeSawAudioTranscript = true;
        state.realtimeAudioTranscriptDraft = transcript;
        turn.answer = transcript;
        renderDiscussion();
      }
      break;
    }
    case "response.done":
      state.voiceBusy = false;
      state.realtimeResponseActive = false;
      state.realtimeAudioDone = true;
      renderDiscussion();
      maybeRealtimeOutputFinished();
      break;
    case "error":
      if (state.voiceSessionActive && state.realtimeProvider === "stepfun") {
        switchToLocalVoice(`StepFun 实时语音失败：${event.error?.message || "未知错误"}`);
      } else {
        setVoiceStatus(`StepFun 实时语音失败：${event.error?.message || "未知错误"}`, "error");
        state.voiceBusy = false;
      }
      break;
    default:
      break;
  }
}

function startRealtimeInputCapture(mic, socket) {
  const AudioContextClass = window.AudioContext || window.webkitAudioContext;
  const context = new AudioContextClass();
  const source = context.createMediaStreamSource(mic);
  // ~21 ms at the common 48 kHz device rate, keeping VAD and barge-in responsive.
  const processor = context.createScriptProcessor(1024, 1, 1);
  const mute = context.createGain();
  mute.gain.value = 0;
  processor.onaudioprocess = (event) => {
    if (socket.readyState !== WebSocket.OPEN || !state.voiceSessionActive) return;
    const samples = downsampleAudio(event.inputBuffer.getChannelData(0), context.sampleRate, 24000);
    if (samples.length) sendRealtimeEvent({
      type: "input_audio_buffer.append",
      event_id: `audio-${Date.now()}-${Math.random().toString(16).slice(2)}`,
      audio: encodePcm16(samples),
    });
  };
  source.connect(processor);
  processor.connect(mute);
  mute.connect(context.destination);
  context.resume().catch(() => {});
  state.realtimeInputContext = context;
  state.realtimeInputSource = source;
  state.realtimeInputProcessor = processor;
  state.realtimeInputMute = mute;
}

async function startStepFunRealtime(mic) {
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  const socket = new WebSocket(`${protocol}//${window.location.host}/api/local-voice/realtime`);
  state.realtimeSocket = socket;
  state.realtimeSessionReady = false;
  state.realtimeResponseActive = false;
  state.realtimeAudioDone = true;
  return new Promise((resolve, reject) => {
    let settled = false;
    socket.onopen = () => {
      sendRealtimeEvent({
        type: "session.start",
        episode_id: state.currentEpisode.id,
        position_seconds: Math.floor($("#podcastPlayer").currentTime || 0),
      });
      startRealtimeInputCapture(mic, socket);
      setVoiceStatus("正在连接 StepFun Realtime…", "activating");
      settled = true;
      resolve();
    };
    socket.onmessage = (message) => {
      try { handleRealtimeEvent(JSON.parse(message.data)); }
      catch (_) { setVoiceStatus("收到无法解析的实时语音事件。", "error"); }
    };
    socket.onerror = () => {
      if (!settled) reject(new Error("StepFun Realtime 连接失败"));
      else setVoiceStatus("StepFun Realtime 网络连接中断。", "error");
    };
    socket.onclose = () => {
      if (!settled || !state.voiceSessionActive) return;
      if (state.realtimeProvider === "stepfun") {
        switchToLocalVoice("StepFun Realtime 会话已中断");
      }
    };
  });
}

function cancelDiscussionResume() {
  if (state.discussionResumeTimer) window.clearTimeout(state.discussionResumeTimer);
  state.discussionResumeTimer = null;
}

function scheduleDiscussionResume() {
  cancelDiscussionResume();
  setVoiceStatus("AI 回答完成。10 秒内可以继续说话，否则将恢复节目。", "active");
  state.discussionResumeTimer = window.setTimeout(() => {
    state.discussionResumeTimer = null;
    if (
      !state.voiceSessionActive
      || state.voiceBusy
      || state.vadSpeaking
      || state.realtimeInputSpeaking
      || state.realtimeResponseActive
      || !state.resumeAfterDiscussion
    ) return;
    setContentMode("subtitles");
    $("#podcastPlayer").play().catch(() => {});
    state.resumeAfterDiscussion = false;
    setVoiceStatus("节目已继续。正在等待你再次说话。", "active");
  }, 10000);
}

function startVoiceActivityDetection(mic, options = {}) {
  const AudioContextClass = window.AudioContext || window.webkitAudioContext;
  const context = new AudioContextClass();
  const source = context.createMediaStreamSource(mic);
  const analyser = context.createAnalyser();
  analyser.fftSize = 1024;
  analyser.smoothingTimeConstant = .45;
  source.connect(analyser);
  context.resume().catch(() => {});
  state.localAudioContext = context;
  state.vadNoiseFloor = 0;
  state.vadThreshold = 0.05;
  // Give the browser a short quiet window to measure device noise. This keeps
  // laptop fans, room hum, and residual speaker bleed from becoming a turn.
  state.vadCalibrationUntil = performance.now() + 700;
  if (options.pausePlayback && !$("#podcastPlayer").paused) {
    state.resumeAfterDiscussion = true;
    $("#podcastPlayer").pause();
  }
  const samples = new Uint8Array(analyser.fftSize);

  const monitor = () => {
    if (!state.voiceSessionActive) return;
    analyser.getByteTimeDomainData(samples);
    let energy = 0;
    for (const sample of samples) {
      const normalized = (sample - 128) / 128;
      energy += normalized * normalized;
    }
    const volume = Math.sqrt(energy / samples.length);
    const now = performance.now();
    if (now < state.vadCalibrationUntil) {
      state.vadNoiseFloor = state.vadNoiseFloor
        ? state.vadNoiseFloor * 0.92 + volume * 0.08
        : volume;
      state.vadThreshold = Math.max(0.05, state.vadNoiseFloor * 2.6);
      state.vadCandidateStartedAt = 0;
      state.vadCandidateLastVoiceAt = 0;
      state.vadFrame = requestAnimationFrame(monitor);
      return;
    }
    const threshold = Math.max(0.05, state.vadThreshold, state.vadNoiseFloor * 2.6);
    if (volume > threshold) {
      if (!state.vadCandidateStartedAt) {
        state.vadCandidateStartedAt = now;
        // Start buffering on the first plausible speech frame. We still wait
        // before declaring a turn, but Whisper now receives the initial
        // consonants instead of audio beginning ~280 ms into the sentence.
        if (!state.voiceBusy || state.assistantPlaying) beginVoiceCapture();
      }
      state.vadCandidateLastVoiceAt = now;
    } else {
      if (
        !state.vadSpeaking
        && state.vadCandidateStartedAt
        && now - state.vadCandidateLastVoiceAt > 220
        && state.localRecorder?.state === "recording"
      ) {
        // Only discard after a short grace period. Natural speech regularly
        // dips below the threshold between syllables; resetting immediately
        // used to throw away the beginning of short questions.
        state.localRecorder._discardCapture = true;
        state.localRecorder.stop();
        state.vadCandidateStartedAt = 0;
        state.vadCandidateLastVoiceAt = 0;
      }
    }
    const candidateIsRecent = state.vadCandidateLastVoiceAt > 0
      && now - state.vadCandidateLastVoiceAt <= 220;
    const speechCandidate = state.vadCandidateStartedAt > 0
      && now - state.vadCandidateStartedAt > 280
      && candidateIsRecent;
    const canListen = !state.voiceBusy || state.assistantPlaying;
    if (!state.vadSpeaking && canListen && speechCandidate) {
      if (state.assistantPlaying) {
        // Barge-in: stop the current answer as soon as real microphone speech is detected.
        // Invalidate the previous turn before resolving its playback promise so its
        // finally block cannot clear the chunks of the new user utterance.
        state.activeVoiceTurn = ++state.voiceTurnSequence;
        state.voiceRequestController?.abort();
        state.voiceRequestController = null;
        state.assistantPlaybackResolver?.();
        state.assistantPlaybackResolver = null;
        const assistant = $("#assistantAudio");
        assistant.pause();
        assistant.currentTime = 0;
        setVoiceStatus("已打断回答，正在聆听…", "listening");
      }
      state.vadSpeaking = true;
      state.vadSpeechStartedAt = now;
      state.vadLastVoiceAt = state.vadCandidateLastVoiceAt;
      cancelDiscussionResume();
      if (!$("#podcastPlayer").paused) state.resumeAfterDiscussion = true;
      $("#podcastPlayer").pause();
      beginVoiceCapture();
      setVoiceStatus("正在聆听…", "listening");
    }
    if (state.vadSpeaking) {
      if (volume > threshold) state.vadLastVoiceAt = now;
      if (
        volume <= threshold
      && now - state.vadLastVoiceAt > 1000
      && now - state.vadSpeechStartedAt > 500
      ) {
        state.vadSpeaking = false;
        state.vadCandidateStartedAt = 0;
        state.vadCandidateLastVoiceAt = 0;
        if (state.localRecorder?.state === "recording") {
          state.voiceBusy = true;
          state.localRecorder.stop();
        }
      }
    }
    state.vadFrame = requestAnimationFrame(monitor);
  };
  monitor();
}

function beginVoiceCapture() {
  if (!state.localMic || state.localRecorder?.state === "recording") return;
  const recorder = new MediaRecorder(state.localMic);
  const chunks = [];
  recorder._discardCapture = false;
  state.localChunks = chunks;
  recorder.ondataavailable = (event) => { if (event.data.size) chunks.push(event.data); };
  recorder.onstop = () => {
    const shouldSubmit = !recorder._discardCapture;
    // An older recorder may finish after a newer candidate has already
    // started. Never let the old callback clear the new recorder or chunks.
    if (state.localRecorder === recorder) state.localRecorder = null;
    if (shouldSubmit && state.voiceSessionActive && chunks.length) {
      submitLocalVoiceTurn(chunks);
    } else if (state.localChunks === chunks) {
      state.localChunks = [];
    }
  };
  recorder.start(200);
  state.localRecorder = recorder;
}

async function submitLocalVoiceTurn(recordedChunks) {
  const button = $("#voiceButton");
  const turnId = ++state.voiceTurnSequence;
  state.activeVoiceTurn = turnId;
  state.voiceBusy = true;
  state.assistantPlaying = false;
  let answerCompleted = false;
  setVoiceStatus("Spark2 正在识别，Spark0/1 正在思考…", "transforming");
  const controller = new AbortController();
  state.voiceRequestController = controller;
  try {
    const blob = new Blob(recordedChunks, { type: recordedChunks[0]?.type || "audio/webm" });
    const form = new FormData();
    form.append("audio", blob, "question.webm");
    form.append("episode_id", String(state.currentEpisode.id));
    form.append("position_seconds", String(Math.floor($("#podcastPlayer").currentTime || 0)));
    const response = await fetch("/api/local-voice/discuss-stream", {
      method: "POST",
      body: form,
      signal: controller.signal,
    });
    if (!response.ok) {
      let message = `HTTP ${response.status}`;
      try { message = (await response.json()).detail || message; } catch (_) { /* keep status */ }
      throw new Error(message);
    }

    const assistant = $("#assistantAudio");
    assistant.playbackRate = Number($("#assistantSpeed").dataset.rate);
    const audioQueue = [];
    let streamFinished = false;
    let playbackFinished = false;
    let discussionTurn = null;
    let resolvePlayback;
    const playbackDone = new Promise((resolve) => { resolvePlayback = resolve; });
    const finishPlayback = () => {
      if (playbackFinished) return;
      playbackFinished = true;
      audioQueue.length = 0;
      assistant.onended = null;
      assistant.onerror = null;
      if (state.assistantPlaybackResolver === finishPlayback) state.assistantPlaybackResolver = null;
      state.assistantPlaying = false;
      resolvePlayback();
    };
    const playNext = () => {
      if (playbackFinished || state.activeVoiceTurn !== turnId) return finishPlayback();
      const next = audioQueue.shift();
      if (!next) {
        if (streamFinished) finishPlayback();
        else {
          // TTS generation can be slower than playback. Mark the player idle
          // so the next arriving chunk restarts the queue instead of stalling.
          state.assistantPlaying = false;
          setVoiceStatus("正在生成下一段回答…", "transforming");
        }
        return;
      }
      assistant.src = `data:${next.audio_type};base64,${next.audio_base64}`;
      assistant.playbackRate = Number($("#assistantSpeed").dataset.rate);
      state.assistantPlaying = true;
      setVoiceStatus("AI 正在回答…", "answering");
      assistant.onended = playNext;
      assistant.onerror = playNext;
      assistant.play().catch(playNext);
    };
    state.assistantPlaybackResolver = finishPlayback;

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
      const lines = buffer.split("\n");
      buffer = done ? "" : lines.pop();
      for (const raw of lines) {
        if (!raw.trim()) continue;
        const event = JSON.parse(raw);
        if (event.type === "error") throw new Error(event.message || "流式语音生成失败");
        if (event.type === "transcript") {
          discussionTurn = { question: event.text, answer: "" };
          state.discussionTurns.push(discussionTurn);
          renderDiscussion();
          setContentMode("discussion");
          setVoiceStatus("已识别，AI 正在组织回答…", "transforming");
        } else if (event.type === "text_delta" && discussionTurn) {
          discussionTurn.answer += event.text;
          renderDiscussion();
        } else if (event.type === "audio") {
          audioQueue.push(event);
          if (!state.assistantPlaying) playNext();
        }
      }
      if (done) break;
    }
    streamFinished = true;
    if (!state.assistantPlaying && !audioQueue.length) finishPlayback();
    await playbackDone;
    answerCompleted = !state.assistantPlaying;
  } catch (error) {
    if (error?.name === "AbortError" || state.activeVoiceTurn !== turnId) return;
    setVoiceStatus(`本地语音讨论失败：${error.message}`, "error");
  } finally {
    if (state.activeVoiceTurn !== turnId) return;
    state.voiceBusy = false;
    state.assistantPlaying = false;
    state.voiceRequestController = null;
    if (state.localChunks === recordedChunks) state.localChunks = [];
    if (state.voiceSessionActive) {
      const shouldResume = state.resumeAfterDiscussion;
      if (shouldResume && answerCompleted) scheduleDiscussionResume();
      else if (shouldResume) {
        setContentMode("subtitles");
        $("#podcastPlayer").play().catch(() => {});
        state.resumeAfterDiscussion = false;
        setVoiceStatus("讨论未完成，节目已继续。正在等待你再次说话。", "active");
      } else {
        setVoiceStatus("讨论完成。正在等待你再次说话。", "active");
      }
      setVoiceButtonLabel("结束");
      button.classList.add("active");
    }
  }
}

function stopStepFunRealtime() {
  const socket = state.realtimeSocket;
  if (socket?.readyState === WebSocket.OPEN) {
    sendRealtimeEvent({ type: "input_audio_buffer.clear", event_id: `clear-${Date.now()}` });
    socket.close(1000, "discussion ended");
  }
  state.realtimeSocket = null;
  state.realtimeSessionReady = false;
  state.realtimeInputSource?.disconnect();
  state.realtimeInputProcessor?.disconnect();
  state.realtimeInputMute?.disconnect();
  state.realtimeInputContext?.close().catch(() => {});
  state.realtimeInputSource = null;
  state.realtimeInputProcessor = null;
  state.realtimeInputMute = null;
  state.realtimeInputContext = null;
  stopRealtimeAudioOutput();
  state.realtimeResponseActive = false;
  state.realtimeAudioDone = true;
  state.realtimeInputSpeaking = false;
  state.realtimeActiveTurnIndex = -1;
  state.realtimeTextDraft = "";
  state.realtimeAudioTranscriptDraft = "";
  state.realtimeSawAudioTranscript = false;
}

function stopVoice() {
  cancelDiscussionResume();
  state.voiceSessionActive = false;
  if (state.realtimeProvider === "stepfun" || state.realtimeSocket) stopStepFunRealtime();
  state.activeVoiceTurn = ++state.voiceTurnSequence;
  state.voiceBusy = false;
  state.voiceRequestController?.abort();
  state.voiceRequestController = null;
  state.assistantPlaybackResolver?.();
  state.assistantPlaybackResolver = null;
  state.assistantPlaying = false;
  state.vadSpeaking = false;
  state.vadCandidateStartedAt = 0;
  state.vadCandidateLastVoiceAt = 0;
  setContentMode("subtitles");
  if (state.vadFrame) cancelAnimationFrame(state.vadFrame);
  state.vadFrame = null;
  if (state.localRecorder && state.localRecorder.state !== "inactive") {
    state.localRecorder.onstop = null;
    state.localRecorder.stop();
  }
  if (state.localMic) state.localMic.getTracks().forEach((track) => track.stop());
  state.localMic = null;
  state.localAudioContext?.close().catch(() => {});
  state.localAudioContext = null;
  $("#assistantAudio").pause();
  if (state.resumeAfterDiscussion) $("#podcastPlayer").play().catch(() => {});
  state.resumeAfterDiscussion = false;
  if (state.contextTimer) window.clearInterval(state.contextTimer);
  if (state.channel) state.channel.close();
  if (state.peer) state.peer.close();
  if (state.mic) state.mic.getTracks().forEach((track) => track.stop());
  state.contextTimer = null;
  state.channel = null;
  state.peer = null;
  state.mic = null;
  const button = $("#voiceButton");
  setVoiceButtonLabel("讨论");
  button.classList.remove("active");
  if (!state.localRecorder) setVoiceStatus("播放过程中可随时与本地 AI 讨论。");
}

async function openSettings() {
  const profile = await api("/api/profile");
  $("#preferences").value = profile.preferences;
  $("#feedUrls").value = profile.feed_urls.join("\n");
  $("#voice").value = profile.voice || "Vivian";
  $("#settingsDialog").showModal();
}

$("#settingsForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const feedUrls = $("#feedUrls").value.split(/\n|,/).map((url) => url.trim()).filter(Boolean);
  $("#saveStatus").textContent = "正在保存…";
  try {
    await api("/api/profile", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        preferences: $("#preferences").value,
        feed_urls: feedUrls,
        voice: $("#voice").value,
      }),
    });
    $("#saveStatus").textContent = "正在抓取并分析，可能需要一两分钟…";
    await api("/api/jobs/morning", { method: "POST" });
    $("#settingsDialog").close();
    await loadRecommendationDates();
  } catch (error) {
    $("#saveStatus").textContent = `失败：${error.message}`;
  }
});

$("#refreshButton").addEventListener("click", async () => {
  const button = $("#refreshButton");
  button.disabled = true;
  button.textContent = "DeepSeek 正在分析…";
  try {
    const result = await api("/api/jobs/morning", { method: "POST" });
    if (result.refresh.errors.length) {
      $("#notice").hidden = false;
      $("#notice").textContent = `${result.refresh.errors.length} 个 RSS 抓取失败，其余内容已继续处理。`;
    }
    await loadRecommendationDates();
  } catch (error) {
    $("#notice").hidden = false;
    $("#notice").textContent = `刷新失败：${error.message}`;
  } finally {
    button.disabled = false;
    button.textContent = "刷新并重新分析";
  }
});

$("#refreshWorkingsets").addEventListener("click", async () => {
  const button = $("#refreshWorkingsets");
  button.disabled = true;
  button.textContent = "读取中…";
  await loadWorkingsets();
  button.disabled = false;
  button.textContent = "刷新状态";
});

$("#rollbackWorkingset").addEventListener("click", async () => {
  const operationId = $("#rollbackWorkingset").dataset.operationId;
  if (!operationId || !window.confirm("确定回滚到这次切换之前的工作集吗？")) return;
  try {
    const operation = await api(`/api/workingset-operations/${encodeURIComponent(operationId)}/rollback`, { method: "POST" });
    renderWorkingsetOperation(operation);
    await pollWorkingsetOperation(operation.id);
  } catch (error) {
    workingsetNotice(`回滚请求失败：${error.message}`, "error");
  }
});

$("#settingsButton").addEventListener("click", () => openSettings().catch((e) => alert(e.message)));
$("#previousDay").addEventListener("click", () => {
  const index = state.recommendationDates.indexOf(state.currentRecommendationDate);
  if (index > 0) void loadRecommendations(state.recommendationDates[index - 1]);
});
$("#nextDay").addEventListener("click", () => {
  const index = state.recommendationDates.indexOf(state.currentRecommendationDate);
  if (index >= 0 && index < state.recommendationDates.length - 1) {
    void loadRecommendations(state.recommendationDates[index + 1]);
  }
});
document.querySelectorAll("[data-theme-toggle]").forEach((button) => {
  button.addEventListener("click", () => setTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark"));
});
$("#closeSettings").addEventListener("click", () => $("#settingsDialog").close());
$("#voiceButton").addEventListener("click", () => state.voiceSessionActive ? stopVoice() : startVoice());
$("#backToList").addEventListener("click", () => exitPlayer());
$("#subtitleButton").addEventListener("click", () => {
  setContentMode(state.contentMode === "subtitles" ? "discussion" : "subtitles");
});
$("#previousCue").addEventListener("click", () => jumpChapter(-1));
$("#nextCue").addEventListener("click", () => jumpChapter(1));
$("#podcastSpeed").addEventListener("click", () => {
  cycleSpeed($("#podcastSpeed"), "commute-cast-podcast-speed", $("#podcastPlayer"), "节目");
});
$("#assistantSpeed").addEventListener("click", () => {
  cycleSpeed($("#assistantSpeed"), "commute-cast-assistant-speed", $("#assistantAudio"), "讨论");
});
document.querySelectorAll(".reaction[data-action]").forEach((button) => button.addEventListener("click", () => sendFeedback(button.dataset.action)));
$("#podcastPlayer").addEventListener("ended", () => sendFeedback("complete"));
$("#podcastPlayer").addEventListener("timeupdate", syncSubtitle);
$("#podcastTranscript").addEventListener("click", (event) => {
  const cue = event.target.closest(".subtitle-cue[data-cue]");
  if (cue) $("#podcastPlayer").currentTime = state.subtitleCues[Number(cue.dataset.cue)].start;
});
window.addEventListener("beforeunload", stopVoice);
window.addEventListener("popstate", () => {
  if (state.currentEpisode && !history.state?.player) exitPlayer({ fromHistory: true });
});

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/static/sw.js").catch(() => {});
setTheme(document.documentElement.dataset.theme);
initializePlaybackSpeeds();
await Promise.all([loadStatus(), loadRecommendationDates(), loadWorkingsets()]);
