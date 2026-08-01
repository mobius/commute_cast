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
  localRecorder: null,
  localChunks: [],
  localMic: null,
  localAudioContext: null,
  vadFrame: null,
  vadSpeaking: false,
  vadLastVoiceAt: 0,
  vadSpeechStartedAt: 0,
  voiceSessionActive: false,
  voiceBusy: false,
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

function duration(seconds) {
  if (!seconds) return "未知时长";
  return `${Math.ceil(seconds / 60)} 分钟`;
}

async function loadStatus() {
  try {
    const [health, config] = await Promise.all([api("/api/health"), api("/api/config/public")]);
    $("#schedule").textContent = `每天 ${config.daily_time} · ${config.timezone}`;
    state.realtimeConfigured = config.realtime_configured;
    $("#clusterModel").textContent = health.llm.model;
    $("#clusterDot").className = `status-dot ${health.llm.ok ? "ok" : "bad"}`;
    $("#clusterStatus").textContent = health.llm.ok ? "spark0 + spark1 在线" : "本地模型暂不可达";
    if (!config.realtime_configured) {
      $("#voiceButton").disabled = true;
      setVoiceStatus("本地语音节点未配置。", "error");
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
      <div class="discussion-line user"><small>你</small><p>${escapeHtml(turn.question)}</p></div>
      <div class="discussion-line assistant"><small>AI</small><p>${escapeHtml(turn.answer)}</p></div>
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
    const mic = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
    state.localMic = mic;
    state.voiceSessionActive = true;
    startVoiceActivityDetection(mic);
    setVoiceButtonLabel("结束");
    button.classList.add("active");
    setVoiceStatus("正在等待你说话。检测到语音会自动暂停节目。", "active");
  } catch (error) {
    stopVoice();
    setVoiceStatus(`无法开始本地语音讨论：${error.message}`, "error");
  } finally {
    button.disabled = false;
  }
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
      || !state.resumeAfterDiscussion
    ) return;
    setContentMode("subtitles");
    $("#podcastPlayer").play().catch(() => {});
    state.resumeAfterDiscussion = false;
    setVoiceStatus("节目已继续。正在等待你再次说话。", "active");
  }, 10000);
}

function startVoiceActivityDetection(mic) {
  const AudioContextClass = window.AudioContext || window.webkitAudioContext;
  const context = new AudioContextClass();
  const source = context.createMediaStreamSource(mic);
  const analyser = context.createAnalyser();
  analyser.fftSize = 1024;
  analyser.smoothingTimeConstant = .45;
  source.connect(analyser);
  state.localAudioContext = context;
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
    if (!state.voiceBusy && volume > .035) {
      if (!state.vadSpeaking) {
        state.vadSpeaking = true;
        state.vadSpeechStartedAt = now;
        cancelDiscussionResume();
        if (!$("#podcastPlayer").paused) state.resumeAfterDiscussion = true;
        $("#podcastPlayer").pause();
        beginVoiceCapture();
        setVoiceStatus("正在聆听…", "listening");
      }
      state.vadLastVoiceAt = now;
    } else if (
      state.vadSpeaking
      && now - state.vadLastVoiceAt > 900
      && now - state.vadSpeechStartedAt > 300
    ) {
      state.vadSpeaking = false;
      if (state.localRecorder?.state === "recording") {
        state.voiceBusy = true;
        state.localRecorder.stop();
      }
    }
    state.vadFrame = requestAnimationFrame(monitor);
  };
  monitor();
}

function beginVoiceCapture() {
  if (!state.localMic || state.localRecorder?.state === "recording") return;
  const recorder = new MediaRecorder(state.localMic);
  state.localChunks = [];
  recorder.ondataavailable = (event) => { if (event.data.size) state.localChunks.push(event.data); };
  recorder.onstop = () => {
    state.localRecorder = null;
    if (state.voiceSessionActive && state.localChunks.length) submitLocalVoiceTurn();
  };
  recorder.start(200);
  state.localRecorder = recorder;
}

async function submitLocalVoiceTurn() {
  const button = $("#voiceButton");
  state.voiceBusy = true;
  let answerCompleted = false;
  setVoiceStatus("Spark2 正在识别，Spark0/1 正在思考…", "transforming");
  try {
    const blob = new Blob(state.localChunks, { type: state.localChunks[0]?.type || "audio/webm" });
    const form = new FormData();
    form.append("audio", blob, "question.webm");
    form.append("episode_id", String(state.currentEpisode.id));
    form.append("position_seconds", String(Math.floor($("#podcastPlayer").currentTime || 0)));
    const result = await api("/api/local-voice/discuss", { method: "POST", body: form });
    state.discussionTurns.push({ question: result.transcript, answer: result.answer });
    renderDiscussion();
    setContentMode("discussion");
    const assistant = $("#assistantAudio");
    assistant.src = `data:${result.audio_type};base64,${result.audio_base64}`;
    assistant.playbackRate = Number($("#assistantSpeed").dataset.rate);
    setVoiceStatus("AI 正在回答…", "answering");
    await new Promise((resolve) => {
      assistant.onended = resolve;
      assistant.onerror = resolve;
      assistant.play().catch(resolve);
    });
    answerCompleted = true;
  } catch (error) {
    setVoiceStatus(`本地语音讨论失败：${error.message}`, "error");
  } finally {
    state.voiceBusy = false;
    state.localRecorder = null;
    state.localChunks = [];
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

function stopVoice() {
  cancelDiscussionResume();
  state.voiceSessionActive = false;
  state.voiceBusy = false;
  state.vadSpeaking = false;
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
await Promise.all([loadStatus(), loadRecommendationDates()]);
