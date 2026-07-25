const $ = (selector) => document.querySelector(selector);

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
      $("#voiceStatus").textContent = "本地语音节点未配置。";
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
      <div class="rank">${String(item.rank).padStart(2, "0")}</div>
      <div>
        <div class="episode-meta">${escapeHtml(item.podcast_title)} · ${duration(item.duration_seconds)} · ${Math.round(item.score * 100)}% MATCH</div>
        <h3>${escapeHtml(item.title)}</h3>
        <p>${escapeHtml(item.reason)}</p>
        ${highlights ? `<div class="highlights">${highlights}</div>` : ""}
      </div>
      <button class="play-button" data-episode='${escapeHtml(JSON.stringify(item))}'>播放这一期</button>
    </article>`;
}

async function loadRecommendations() {
  const container = $("#recommendations");
  try {
    const data = await api("/api/recommendations/today");
    $("#todayTitle").textContent = `${data.date} 的推荐`;
    if (!data.recommendations.length) {
      container.innerHTML = `<div class="empty-state">今天还没有推荐。先在“设置”中填写偏好和 RSS，然后点击“刷新并重新分析”。</div>`;
      return;
    }
    container.innerHTML = data.recommendations.map(cardTemplate).join("");
    container.querySelectorAll(".play-button").forEach((button) => {
      button.addEventListener("click", () => selectEpisode(JSON.parse(button.dataset.episode)));
    });
  } catch (error) {
    container.innerHTML = `<div class="empty-state">读取失败：${escapeHtml(error.message)}</div>`;
  }
}

async function selectEpisode(item) {
  stopVoice();
  state.currentEpisode = item;
  $("#playerDock").hidden = false;
  $("#playerPodcast").textContent = item.podcast_title;
  $("#playerTitle").textContent = item.title;
  $("#playerImage").src = item.image_url || "/static/icon.svg";
  $("#podcastPlayer").src = item.audio_url;
  $("#podcastPlayer").play().catch(() => {});
  await sendFeedback("play");
  if (!item.has_transcript && state.realtimeConfigured) prepareTranscript(item.id);
}

async function prepareTranscript(episodeId) {
  const voice = $("#voiceButton");
  voice.disabled = true;
  $("#voiceStatus").textContent = "这期没有随 RSS 提供逐字稿，正在后台准备讨论上下文…";
  try {
    const result = await api(`/api/episodes/${episodeId}/transcribe`, { method: "POST" });
    if (state.currentEpisode?.id !== episodeId) return;
    if (result.transcribed) {
      state.currentEpisode.has_transcript = 1;
      $("#voiceStatus").textContent = "逐字稿已准备好，可以基于完整内容讨论。";
    } else {
      $("#voiceStatus").textContent = `未生成逐字稿：${result.reason}。仍可根据节目简介讨论。`;
    }
  } catch (error) {
    if (state.currentEpisode?.id === episodeId) $("#voiceStatus").textContent = `逐字稿准备失败：${error.message}`;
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
    $("#voiceStatus").textContent = "麦克风需要 HTTPS（localhost 除外）。请用文档中的 Caddy 地址打开。";
    return;
  }
  const button = $("#voiceButton");
  button.disabled = true;
  $("#voiceStatus").textContent = "正在打开麦克风…";
  try {
    const mic = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true } });
    const recorder = new MediaRecorder(mic);
    state.localChunks = [];
    recorder.ondataavailable = (event) => { if (event.data.size) state.localChunks.push(event.data); };
    recorder.onstop = submitLocalVoiceTurn;
    recorder.start(250);
    state.localRecorder = recorder;
    state.localMic = mic;
    button.textContent = "说完了";
    button.classList.add("active");
    $("#voiceStatus").textContent = "正在聆听。说完后点击“说完了”。";
  } catch (error) {
    stopVoice();
    $("#voiceStatus").textContent = `无法开始本地语音讨论：${error.message}`;
  } finally {
    button.disabled = false;
  }
}

async function submitLocalVoiceTurn() {
  const button = $("#voiceButton");
  button.disabled = true;
  $("#voiceStatus").textContent = "Spark2 正在识别，Spark0/1 正在思考…";
  try {
    const blob = new Blob(state.localChunks, { type: state.localChunks[0]?.type || "audio/webm" });
    const form = new FormData();
    form.append("audio", blob, "question.webm");
    form.append("episode_id", String(state.currentEpisode.id));
    form.append("position_seconds", String(Math.floor($("#podcastPlayer").currentTime || 0)));
    const result = await api("/api/local-voice/discuss", { method: "POST", body: form });
    const view = $("#liveTranscript");
    view.hidden = false;
    view.textContent = `你：${result.transcript}\n\nAI：${result.answer}`;
    $("#assistantAudio").src = `data:${result.audio_type};base64,${result.audio_base64}`;
    await $("#assistantAudio").play();
    $("#voiceStatus").textContent = "回答完成。点击可继续提问。";
  } catch (error) {
    $("#voiceStatus").textContent = `本地语音讨论失败：${error.message}`;
  } finally {
    button.disabled = false;
    button.textContent = "继续提问";
    button.classList.remove("active");
    state.localRecorder = null;
    state.localChunks = [];
  }
}

function stopVoice() {
  if (state.localRecorder && state.localRecorder.state !== "inactive") {
    state.localRecorder.stop();
  }
  if (state.localMic) state.localMic.getTracks().forEach((track) => track.stop());
  state.localMic = null;
  if (state.contextTimer) window.clearInterval(state.contextTimer);
  if (state.channel) state.channel.close();
  if (state.peer) state.peer.close();
  if (state.mic) state.mic.getTracks().forEach((track) => track.stop());
  state.contextTimer = null;
  state.channel = null;
  state.peer = null;
  state.mic = null;
  const button = $("#voiceButton");
  button.textContent = "开始语音讨论";
  button.classList.remove("active");
  if (!state.localRecorder) $("#voiceStatus").textContent = "播放过程中可随时与本地 AI 讨论。建议佩戴耳机。";
}

async function openSettings() {
  const profile = await api("/api/profile");
  $("#preferences").value = profile.preferences;
  $("#feedUrls").value = profile.feed_urls.join("\n");
  $("#voice").value = profile.voice || "zf_xiaobei";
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
    await loadRecommendations();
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
    await loadRecommendations();
  } catch (error) {
    $("#notice").hidden = false;
    $("#notice").textContent = `刷新失败：${error.message}`;
  } finally {
    button.disabled = false;
    button.textContent = "刷新并重新分析";
  }
});

$("#settingsButton").addEventListener("click", () => openSettings().catch((e) => alert(e.message)));
$("#closeSettings").addEventListener("click", () => $("#settingsDialog").close());
$("#voiceButton").addEventListener("click", () => state.localRecorder ? stopVoice() : startVoice());
document.querySelectorAll(".reaction").forEach((button) => button.addEventListener("click", () => sendFeedback(button.dataset.action)));
$("#podcastPlayer").addEventListener("ended", () => sendFeedback("complete"));
window.addEventListener("beforeunload", stopVoice);

if ("serviceWorker" in navigator) navigator.serviceWorker.register("/static/sw.js").catch(() => {});
await Promise.all([loadStatus(), loadRecommendations()]);
